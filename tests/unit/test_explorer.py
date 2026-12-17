import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

import explorer
import finalize
import prepare
import render
from tests.unit.fakes import FakeS3

RESULTS = "rapid-test-sync-results-111111111111"
STARTED = datetime(2026, 12, 17, tzinfo=timezone.utc)
STOPPED = STARTED + timedelta(minutes=3)
PREFIX = "src-01/fx-01/"
# The run's state as Finalize gets it
CONTEXT = {
    "run_id": "run-1",
    "bucket": "provider-a",
    "prefix": PREFIX,
    "sidecar_key": f"{PREFIX}_sidecar.json",
    "batch_id": "fx-01",
    "rejected": False,
    "start_time": STARTED.isoformat(),
    "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    "uploader": {"submitted_by": "7000001", "recorded": True},
    "storage": {"activity_id": "42"},
}
PUBLISHED = {"record_set_id": "syn20", "record_set_version": 3}


def _arn(run_id):
    return f"arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:{run_id}"


def row(path, status="REGISTERED", **fields):
    """A report row, as Finalize completes it."""
    found = prepare.row_of(path, status=status, expectedSize=10, observedSize=10)
    if status == "REGISTERED":
        found.update(entityId="syn9001.1", message="created")
    return {**found, "expectedMd5": "0" * 32, **fields}


def rows():
    """A registered file, and two with findings."""
    return [
        row("a.csv"),
        row("b.csv", "MISSING", observedSize=None, message="not in S3"),
        row("c.csv", "SIZE_MISMATCH", observedSize=12, message="S3 has 12 bytes, the sidecar 10 B"),
    ]


def outcome(files=None, result=None, published=PUBLISHED, **context):
    """A run's outcome.json, as finalize.write_outcome writes it."""
    s3, event = FakeS3(), {**CONTEXT, **context}
    if event["rejected"]:
        # A rejected batch names no batch, and WaitForSubmitter does not run
        event = {k: v for k, v in event.items() if k != "uploader"} | {"batch_id": None}
    result = result or {"outcome": "SUCCEEDED_WITH_FINDINGS"}
    with patch.object(finalize, "s3", s3):
        finalize.write_outcome(event, files or rows(), result, published)
    return s3.json(RESULTS, "runs/run-1/outcome.json")


def execution(run_id="run-1", status="SUCCEEDED", started=STARTED, stopped=STOPPED, **fields):
    """A DescribeExecution result; its input is the sidecar's S3 event's detail."""
    detail = {"bucket": {"name": "provider-a"}, "object": {"key": f"{PREFIX}_sidecar.json"}}
    found = {"executionArn": _arn(run_id), "name": run_id, "status": status, "startDate": started}
    return {**found, "input": json.dumps(detail), **fields} | (
        {"stopDate": stopped} if stopped else {}
    )


def event(kind, seconds, **details):
    """An execution history event, seconds after the start."""
    name = re.sub(r"^(Task|Map|Succeed|Fail)State", "state", kind)
    key = name[0].lower() + name[1:] + "EventDetails"
    return {"type": kind, "timestamp": STARTED + timedelta(seconds=seconds), key: details}


HISTORY = [
    event("ExecutionStarted", 0),
    event("TaskStateEntered", 0, name="Prepare"),
    event("LambdaFunctionScheduled", 0),
    # The Lambda timed out, and was retried
    event("LambdaFunctionFailed", 5, error="Sandbox.Timedout", cause="Task timed out"),
    event("LambdaFunctionScheduled", 10),
    event("TaskStateExited", 12, name="Prepare"),
    event("MapStateEntered", 13, name="SyncFiles"),
    event("MapStateExited", 100, name="SyncFiles"),
    event("TaskStateEntered", 100, name="Finalize"),
    event("LambdaFunctionScheduled", 100),
    event("TaskStateExited", 180, name="Finalize"),
    event("SucceedStateEntered", 180, name="Synced"),
]


def log_line(seconds, fields, level="INFO"):
    """A Logs Insights row of a line, seconds after the start: a Lambda's, or (level None) bare."""
    at = (STARTED + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    text = json.dumps(fields)
    return {"@timestamp": at, "@message": f"[{level}]\t{at}Z\treq-1\t{text}" if level else text}


class FakeAws:
    """Step Functions and Logs Insights: executions (newest first), histories, each query's rows."""

    def __init__(self):
        self.executions, self.histories, self.queries, self.stopped = [], {}, [], []
        self.rows, self.status, self.s3 = (
            {"runs": [], "lines": [], "calls": []},
            "Complete",
            FakeS3(),
        )

    def get_paginator(self, name):
        def history(executionArn, includeExecutionData):
            assert not includeExecutionData
            return [{"events": self.histories.get(executionArn, [])}]

        # ListExecutions gives no execution's input
        listed = [{k: v for k, v in e.items() if k != "input"} for e in self.executions]
        executions = lambda **_: [{"executions": listed}]  # noqa: E731
        return SimpleNamespace(paginate=executions if name == "list_executions" else history)

    def describe_execution(self, executionArn):
        for found in self.executions:
            if found["executionArn"] == executionArn:
                return found
        raise ClientError({"Error": {"Code": "ExecutionDoesNotExist"}}, "DescribeExecution")

    def start_query(self, logGroupNames, startTime, endTime, queryString, limit):
        kind = "calls" if "stats" in queryString else "lines"
        kind = "runs" if "run_finalized" in queryString else kind
        self.queries.append((kind, logGroupNames, startTime, endTime, queryString))
        return {"queryId": str(len(self.queries) - 1)}

    def get_query_results(self, queryId):
        found = self.rows[self.queries[int(queryId)][0]]
        results = [[{"field": k, "value": v} for k, v in r.items()] for r in found]
        return {"status": self.status, "results": results}

    def stop_query(self, queryId):
        self.stopped.append(queryId)

    def put(self, run_id, record):
        self.s3.objects[(RESULTS, f"runs/{run_id}/outcome.json")] = json.dumps(record).encode()


@pytest.fixture
def aws(monkeypatch):
    fake = FakeAws()
    for client, value in (("sfn", fake), ("logs", fake), ("s3", fake.s3)):
        monkeypatch.setattr(explorer, client, value)
    return fake


class Context:
    invoked_function_arn = "arn:aws:lambda:us-east-1:111111111111:function:customWidget-explorer"

    @staticmethod
    def get_remaining_time_in_millis():
        return 60000


def show(params=None, form=None):
    """The widget's HTML for these params, in a dashboard over 2026-12-17."""
    window = {"start": STARTED.timestamp() * 1000, "end": STARTED.timestamp() * 1000 + 864e5}
    widget = {"timezone": {"offsetInMinutes": 0}, "timeRange": window, "forms": {"all": form or {}}}
    return explorer.handler({**(params or {}), "widgetContext": widget}, Context())


def with_record(aws, record=None):
    """aws with run-1, its history, its outcome.json, its lines and its calls."""
    aws.executions = [execution()]
    aws.histories[_arn("run-1")] = HISTORY
    aws.put("run-1", record or outcome())
    aws.rows["calls"] = [
        {"@requestId": "req-1", "mine": "3", "throttled": "2", "failed": "1"},
        # Another run's request
        {"@requestId": "req-9", "mine": "0", "throttled": "5", "failed": "5"},
    ]
    failed = {"error": "Sandbox.Timedout", "cause": "Task timed out", "files": 2, "first_key": "a"}
    aws.rows["lines"] = [
        log_line(1, {"event": "lock_taken_over", "run_id": "run-1", "holder": "run-0"}, "WARNING"),
        # A Map batch that failed every attempt
        log_line(60, {"event": "batch_failed", "run_id": "run-1", **failed}, "WARNING"),
    ]
    return aws


class Parsed(HTMLParser):
    """A page's tags, their attributes, and each call action's params."""

    def __init__(self, text):
        super().__init__()
        self.tags, self.calls, self._call = [], [], None
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._call = "" if tag == "cwdb-action" else self._call

    def handle_endtag(self, tag):
        if tag == "cwdb-action":
            self.calls.append(json.loads(self._call))
            self._call = None

    def handle_data(self, data):
        self._call = None if self._call is None else self._call + data

    def titles(self, tag):
        return [a.get("title") for t, a in self.tags if t == tag]

    def runs(self):
        return [c["run_id"] for c in self.calls if c.get("view") == "run"]


def test_all_runs_lists_each_execution_with_its_run_finalized_numbers(aws):
    files = [*rows(), row("d.csv", "ERROR", message="indexing failed (ValueError)")]
    line = finalize.run_metrics(CONTEXT, files, "SUCCEEDED_WITH_FINDINGS", 0)
    aws.rows["runs"] = [log_line(170, line, level=None)]
    aws.executions = [
        execution("run-4", "FAILED", STARTED + timedelta(hours=4)),
        execution("run-3", "ABORTED", STARTED + timedelta(hours=3)),
        # Succeeded without Finalize: BatchBusy
        execution("run-2", "SUCCEEDED", STARTED + timedelta(hours=2)),
        execution("run-1"),
        # Before the dashboard's time range
        execution("run-0", started=STARTED - timedelta(hours=1)),
    ]

    text = show()
    page = Parsed(text)

    ((_, groups, start, _, _),) = aws.queries
    assert (groups, start) == ([explorer.FINALIZE_LOGS], int(STARTED.timestamp()) - 1)
    badges = [a["class"] for t, a in page.tags if "badge" in a.get("class", "")]
    assert badges == [
        "badge FAILED",
        "badge ABORTED",
        "badge BUSY",
        "badge SUCCEEDED_WITH_FINDINGS",
    ]
    assert page.runs() == ["run-4", "run-3", "run-2", "run-1"]
    # Registered, with findings, with errors; the busy run's folder is from its input
    assert re.search(r">1</td><td[^>]*>2</td><td[^>]*>1</td>", text)
    assert page.titles("td").count("provider-a/src-01/fx-01/") == 2


def test_all_runs_filters_by_folder_batch_id_and_outcome(aws):
    aws.executions = [execution("run-3"), execution("run-2"), execution("run-1")]
    aws.put("run-1", outcome(prefix="src-02/fx-01/"))
    aws.put("run-2", outcome(prefix="src-02/fx-02/", rejected=True))

    def listed(**form):
        return Parsed(show(form={"folder": "", "batch": "", "outcome": "", **form})).runs()

    assert listed(folder="SRC-02/FX-01") == ["run-1"]
    assert listed(batch="fx-01") == ["run-3", "run-1"]
    assert listed(outcome="REJECTED") == ["run-2"]
    assert listed(outcome="FAILED") == []
    # run-3 has no outcome.json: it was busy, and its folder and batch are from its input
    assert listed(batch="fx-01", outcome="BUSY") == ["run-3"]
    # Each link keeps the filters, so the way back does too
    (call,) = [c for c in Parsed(show(form={"folder": "src-02/fx-01"})).calls if "run_id" in c]
    assert call == {"view": "run", "run_id": "run-1", "folder": "src-02/fx-01"}


def test_all_runs_marks_the_sidecars_own_finding_beside_the_count_it_is_not_in(aws):
    unknown = row("_sidecar.json", "UPLOADER_UNKNOWN", message="no Synapse user")
    rejected = row("_sidecar.json", "ERROR", message="`url` is wrong")
    aws.executions = [execution("run-2"), execution("run-1")]
    aws.put(
        "run-1", outcome([unknown, row("a.csv")], uploader={"submitted_by": None, "recorded": True})
    )
    aws.put(
        "run-2",
        outcome([rejected, row("a.csv", "ERROR", message=render.REJECTED_FILE)], rejected=True),
    )

    text = show()

    mark = r' <span class="who" title="The sidecar&#x27;s own row, not a file: {}[^"]+">\+ sidecar</span>'
    counts = r"<td[^>]*>{}</td><td[^>]*>{}</td><td[^>]*>{}</td>"
    assert re.search(counts.format(0, 0, "1" + mark.format("ERROR")), text)
    assert re.search(counts.format(1, "0" + mark.format("UPLOADER_UNKNOWN"), 0), text)
    labels = [t for t in Parsed(text).titles("td") if t in dict(render.UPLOADERS.values()).values()]
    assert labels == [render.UPLOADERS["NOT_CHECKED"][1], render.UPLOADERS["OTHER_CREDENTIALS"][1]]


def test_a_run_whose_details_are_pending_is_listed_and_never_filtered_out(aws, monkeypatch):
    # Neither run has a run_finalized line, and run-1's outcome.json is not read
    monkeypatch.setattr(explorer, "MAX_RECORDS", 0)
    aws.executions = [execution("run-2", "RUNNING", stopped=None), execution("run-1")]

    text = show()
    # Each run's folder, batch_id, three counts and uploader, and run-1's outcome
    assert Parsed(text).titles("td").count(render.PENDING) == 6 + 7
    assert '<span class="badge RUNNING"' in text and "<h2>Details pending</h2>" not in text

    for form in ({"batch": "fx-01"}, {"folder": "fx-01"}, {"outcome": "REJECTED"}):
        text = show(form={"folder": "", "batch": "", "outcome": "", **form})
        assert "0 of 2 runs, 2 with details pending" in text
        assert text.index("<h2>Details pending</h2>") < text.index("run-2")
        assert Parsed(text).runs() == ["run-2", "run-1"]
    # A run whose state is known, or cannot be the one filtered by, is not pending
    text = show(form={"folder": "", "batch": "", "outcome": "SUCCEEDED"})
    assert "0 of 2 runs, 1 with details pending" in text and Parsed(text).runs() == ["run-1"]
    text = show(form={"folder": "", "batch": "", "outcome": "RUNNING"})
    assert "1 of 2 runs<" in text and Parsed(text).runs() == ["run-2"]


def test_a_run_with_an_outcome_record_answers_each_question(aws):
    with_record(aws)
    text = show({"view": "run", "run_id": "run-1"})
    page = Parsed(text)

    assert "with findings: 1 MISSING, 1 SIZE_MISMATCH" in text
    assert re.findall(r"<section><h2>([^<]+)</h2>", text) == [
        "What needs fixing",
        "What&#x27;s now in Synapse",
        "Who sent it",
        "How it ran",
    ]
    links = {a["href"] for t, a in page.tags if t == "a" and "href" in a}
    assert {
        "https://www.synapse.org/Synapse:syn20.3",
        "https://www.synapse.org/Synapse:syn9001.1",
        "https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1"
        "#xray:traces/1-0af76519-16cd43dd8448eb211c80319c",
    } <= links
    assert {"view": "runs"} in page.calls
    assert (
        render.STATUS_STEP["MISSING"] in text
        and render.NEXT_STEP["SUCCEEDED_WITH_FINDINGS"] in text
    )
    assert "<dd>7000001</dd>" in text and "took over the lock from run-0" in text
    # Prepare's retry after its timeout, the failed Map batch, and the run's own requests' 429s
    # and 5xx
    facts = dict(re.findall(r"<dt[^>]*>([^<]+)</dt><dd>([^<]*)</dd>", text))
    keys = ("Retries", "Lambda timeouts", "Map batches failed", "Synapse 429s", "Synapse 5xx")
    assert [facts[k] for k in keys] == list("11121")


def test_a_runs_queries_cover_only_its_start_to_its_stop(aws):
    with_record(aws)
    show({"view": "run", "run_id": "run-1"})
    window = (int(STARTED.timestamp()) - 1, int(STOPPED.timestamp()) + 1)
    groups = {kind: (names, (start, end)) for kind, names, start, end, _ in aws.queries}
    assert groups == {
        "lines": (explorer.RUN_LOGS, window),
        "calls": (explorer.RUN_LOGS, window),
    }
    lines = next(text for kind, *_, text in aws.queries if kind == "lines")
    assert 'run_id = "run-1"' in lines


def test_a_rejected_run_lists_every_issue(aws):
    sidecar = row(
        "_sidecar.json", "ERROR", message="schema: 'a' is required; `url` is not s3://b/f/"
    )
    files = [row(p, "ERROR", message=render.REJECTED_FILE) for p in ("a.csv", "b.csv")]
    with_record(aws, outcome([sidecar, *files], rejected=True))

    text = show({"view": "run", "run_id": "run-1"})

    assert "rejected: schema: &#x27;a&#x27; is required</p>" in text
    assert re.findall(r"<li>(.*?)</li>", text) == [
        "schema: &#x27;a&#x27; is required",
        "<code>url</code> is not s3://b/f/",
    ]
    assert render.NEXT_STEP["REJECTED"] in text and "new batchId" in text
    assert "2 files not registered: the sidecar was rejected." in text
    assert render.REJECTED_FILE == prepare.REJECTED


@pytest.mark.parametrize(
    "result, context, heading",
    [
        ({"outcome": "SUCCEEDED"}, {}, "Accepted"),
        ({}, {"rejected": True}, "Why it wasn&#x27;t accepted"),
        ({}, {}, "What needs fixing"),
        ({"outcome": "FAILED", "cause": "IndexingError: no project"}, {}, "Why it failed"),
        (None, {}, "Where it stopped"),
    ],
)
def test_the_first_sections_heading_follows_the_outcome(aws, result, context, heading):
    with_record(aws, outcome(result=result, **context))
    if result is None:
        aws.s3.objects.clear()
    text = show({"view": "run", "run_id": "run-1"})
    assert re.search(r"<section><h2>([^<]+)</h2>", text)[1] == heading


def test_a_failed_runs_reason_is_its_cause(aws):
    with_record(aws, outcome(result={"outcome": "FAILED", "cause": "IndexingError: no project"}))
    text = show({"view": "run", "run_id": "run-1"})
    assert '<span class="badge FAILED"' in text and "</span> IndexingError: no project</p>" in text
    assert render.NEXT_STEP["FAILED"] in text


@pytest.mark.parametrize(
    "status, stopped, arriving",
    [("RUNNING", None, True), ("SUCCEEDED", 1, True), ("SUCCEEDED", 6, False)],
    ids=["running", "stopped a minute ago", "stopped 6 minutes ago"],
)
def test_a_run_whose_logs_may_still_be_arriving_says_so(aws, status, stopped, arriving):
    now = datetime.now(timezone.utc)
    with_record(aws)
    stop = stopped and now - timedelta(minutes=stopped)
    aws.executions = [execution(status=status, started=now - timedelta(minutes=10), stopped=stop)]

    text = show({"view": "run", "run_id": "run-1"})

    note = "Logs still arriving: counts on this page may grow for a few minutes"
    assert (note in text) is arriving
    assert not arriving or text.index(note) < text.index("<section>")


def test_the_sidecars_row_is_not_a_file(aws):
    sidecar = row("_sidecar.json", "UPLOADER_UNKNOWN", message="CloudTrail names no Synapse user")
    files = [row("a.csv"), row("c.csv", "UNEXPECTED", message="not in the sidecar")]
    unknown = {"submitted_by": None, "recorded": False}
    with_record(aws, outcome([sidecar, *files], uploader=unknown))

    text = show({"view": "run", "run_id": "run-1"})

    assert "with findings: 1 UNEXPECTED, the sidecar&#x27;s UPLOADER_UNKNOWN</p>" in text
    first, in_synapse, who, _ = re.findall(r"<section>.*?</section>", text)
    assert "_sidecar.json" not in in_synapse and "_sidecar.json" in first
    step = render.STATUS_STEP["UPLOADER_UNKNOWN"]
    assert f"</span> the sidecar's own row: {step}</p>" in first
    assert "</span> 1 file: " + render.STATUS_STEP["UNEXPECTED"] in first
    assert render.esc(render.UPLOADERS["NO_RECORD"][1]) in who


def test_a_run_that_stopped_before_finalize_shows_what_its_execution_and_logs_have(aws):
    with_record(aws)
    aws.s3.objects.clear()
    aws.executions = [execution(status="ABORTED", cause="stopped by hand")]
    aws.histories[_arn("run-1")] = HISTORY[:7]
    failed = {"event": "file_sync", "run_id": "run-1", "key": f"{PREFIX}a.json", "status": "ERROR"}
    aws.rows["lines"].append(log_line(30, {**failed, "error": "ValueError: boom"}, "ERROR"))

    text = show({"view": "run", "run_id": "run-1"})

    assert '<span class="badge ABORTED"' in text and "</span> stopped by hand</p>" in text
    assert "No outcome record: the run stopped before Finalize wrote one." in text
    assert f"{PREFIX}a.json: ValueError: boom" in text
    # The Map state the execution stopped in ended ABORTED
    assert re.search(r"SyncFiles</td>.*?ABORTED</td>", text)


def test_a_query_still_running_at_the_deadline_is_stopped(aws, monkeypatch):
    with_record(aws)
    aws.status = "Running"
    monkeypatch.setattr(explorer, "QUERY_SECONDS", 0)
    text = show({"view": "run", "run_id": "run-1"})
    assert (
        aws.stopped == ["0", "1"] and "The lines, calls query stopped before it finished." in text
    )


@pytest.mark.parametrize("run_id", ['x" or 1 = 1', "a" * 81, None, ["run-1"]])
def test_a_run_id_that_is_no_execution_name_is_never_queried(aws, run_id):
    assert "Not a run ID" in show({"view": "run", "run_id": run_id})
    assert aws.queries == []


def test_no_such_run(aws):
    assert "No such run" in show({"view": "run", "run_id": "run-404"})


def test_backtick_pairs_become_code_after_the_text_is_escaped(aws):
    issue = "`<script>alert(1)</script>` is not a valid ID"
    with_record(aws, outcome([row("_sidecar.json", "ERROR", message=issue)], rejected=True))
    text = show({"view": "run", "run_id": "run-1"})
    # The reason and the issue
    assert text.count("<code>&lt;script&gt;alert(1)&lt;/script&gt;</code> is not a valid ID") == 2
    assert "script" not in [t for t, _ in Parsed(text).tags]


EVIL_PATH = 'sub/<img src=x onerror="alert(1)">.csv'
EVIL_BATCH = "fx\"'><script>alert(1)</script>"
EVIL_TEXT = '</cwdb-action><cwdb-action action="call" endpoint="arn:evil">{"x": 1}'


def test_contributor_and_synapse_values_render_inert(aws):
    evil = row(EVIL_PATH, "MISSING", message=EVIL_TEXT, error=EVIL_TEXT)
    with_record(aws, outcome([evil], batch_id=EVIL_BATCH, prefix=f"{EVIL_BATCH}/"))
    pages = [
        show(form={"folder": EVIL_BATCH, "batch": EVIL_BATCH, "outcome": EVIL_BATCH}),
        show({"view": "run", "run_id": "run-1", "folder": EVIL_BATCH}),
    ]
    for text in pages:
        page = Parsed(text)
        assert not [t for t, _ in page.tags if t in ("img", "script")]
        assert not [a for _, attrs in page.tags for a in attrs if a.startswith("on")]
        # Every action is one of the page's own, and calls this function
        actions = [a for t, a in page.tags if t == "cwdb-action"]
        assert {(a["action"], a["endpoint"]) for a in actions} == {
            ("call", Context.invoked_function_arn)
        }
    filters, run = (Parsed(text) for text in pages)
    # Each value is the text it was: in a call's params, a form's input, a cell's title
    assert [a.get("value") for t, a in filters.tags if t == "input"] == [EVIL_BATCH, EVIL_BATCH]
    assert {"view": "runs", "folder": EVIL_BATCH} in run.calls
    assert {EVIL_PATH, EVIL_TEXT} <= set(run.titles("td"))


def test_every_column_label_and_badge_has_its_help(aws):
    with_record(aws)
    for text in (show(), show({"view": "run", "run_id": "run-1"})):
        page = Parsed(text)
        helps = page.titles("th") + page.titles("dt") + page.titles("label")
        helps += [a.get("title") for t, a in page.tags if "badge" in a.get("class", "")]
        assert helps and all(helps)


def test_the_theme_is_inlined_scoped_to_the_widget_and_requests_nothing(aws):
    text = show()
    style = re.search(r"<style>(.*?)</style>", text, re.S)[1]
    selectors = [s.strip() for rule in re.findall(r"([^{}]+)\{", style) for s in rule.split(",")]
    assert selectors and all(s.startswith(".rx") for s in selectors)
    assert "--synapse-primary-main" in style and "url(" not in style
    page = Parsed(text)
    assert not [t for t, a in page.tags if t in ("link", "img", "iframe", "script") or "src" in a]
