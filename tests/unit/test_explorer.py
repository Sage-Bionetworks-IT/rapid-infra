import io
import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

import explorer
import finalize
import prepare
import render
from src.config_schema import check

MACHINE = "arn:aws:states:us-east-1:111111111111:stateMachine:Sync"
STARTED = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
STOPPED = STARTED + timedelta(minutes=3)
TRACE = "452c6fdd25eb227293c8d4b9f5094020"
PREFIX = "src-01/fx-01/"


def _arn(run_id):
    return f"arn:aws:states:us-east-1:111111111111:execution:Sync:{run_id}"


def row(path, status="REGISTERED", **fields):
    """A row as Finalize records it in outcome.json: every column, the annotations and error."""
    registered = status == "REGISTERED"
    return {
        "batchId": "fx-01",
        "relativePath": path,
        "status": status,
        "expectedSize": 10,
        "observedSize": 10,
        "expectedMd5": "0123456789abcdef0123456789abcdef",
        "checksumVerification": "UNVERIFIED",
        "s3VersionId": None,
        "fileHandleId": "7001" if registered else None,
        "entityId": "syn9001.1" if registered else None,
        "message": "created" if registered else None,
        "annotations": {
            "modality": "clinical_tabular",
            "rddcClass": "TabularFile",
            "synthetic": True,
        },
        "error": None,
        **fields,
    }


def outcome(**changes):
    """A run's outcome.json: findings, a registered file, what it published."""
    return {
        "runId": "run-1",
        "bucket": "provider-a",
        "prefix": PREFIX,
        "sidecarKey": f"{PREFIX}_sidecar.json",
        "batchId": "fx-01",
        "outcome": "SUCCEEDED_WITH_FINDINGS",
        "cause": None,
        "rejected": False,
        "submittedBy": "7000001",
        "submitter": "SYNAPSE_SUBMISSION",
        "activityId": "42",
        "published": {
            "recordSetId": "syn20",
            "recordSetVersion": 3,
            "fileHandleId": "fh9",
            "batchFolderId": "syn7",
        },
        "rows": [
            row("a.csv"),
            row("b.csv", "MISSING", observedSize=None, message="in the sidecar, not in S3"),
            row(
                "c.csv", "SIZE_MISMATCH", observedSize=12, message="S3 has 12 bytes, the sidecar 10"
            ),
        ],
        **changes,
    }


def execution(run_id="run-1", status="SUCCEEDED", started=STARTED, stopped=STOPPED, **fields):
    """
    A DescribeExecution (and ListExecutions) result. Its input is the run's invocation, which
    names no folder; a succeeded execution's output is its state, Prepare's run context and what
    later states added.
    """
    found = {
        "executionArn": _arn(run_id),
        "name": run_id,
        "status": status,
        "startDate": started,
        "input": json.dumps(
            {
                "taskId": 42,
                "taskRunId": 7,
                "tokenRef": "arn:secret:run",
                "traceparent": "",
            }
        ),
        **fields,
    }
    if status == "SUCCEEDED":
        found.setdefault("output", json.dumps(RUN_CONTEXT | {"runId": run_id}))
    if stopped:
        found["stopDate"] = stopped
    return found


RUN_CONTEXT = {
    "runId": "run-1",
    "bucket": "provider-a",
    "prefix": PREFIX,
    "sidecarKey": f"{PREFIX}_sidecar.json",
    "batchId": "fx-01",
}


def event(kind, seconds, **details):
    """An execution history event, seconds after the start."""
    key = re.sub(r"(?<!^)(?=[A-Z])", "_", kind).lower().split("_")
    name = {
        "TaskStateEntered": "stateEnteredEventDetails",
        "MapStateEntered": "stateEnteredEventDetails",
        "FailStateEntered": "stateEnteredEventDetails",
        "SucceedStateEntered": "stateEnteredEventDetails",
        "TaskStateExited": "stateExitedEventDetails",
        "MapStateExited": "stateExitedEventDetails",
    }.get(kind, key[0] + "".join(k.title() for k in key[1:]) + "EventDetails")
    return {"type": kind, "timestamp": STARTED + timedelta(seconds=seconds), name: details}


HISTORY = [
    event("ExecutionStarted", 0),
    event("TaskStateEntered", 0, name="Prepare"),
    event("LambdaFunctionScheduled", 0),
    # The Lambda timed out, and was retried
    event("LambdaFunctionFailed", 5, error="Sandbox.Timedout", cause="Task timed out"),
    event("LambdaFunctionScheduled", 10),
    event("LambdaFunctionSucceeded", 12),
    event("TaskStateExited", 12, name="Prepare"),
    event("MapStateEntered", 13, name="SyncFiles"),
    event(
        "MapRunStarted", 13, mapRunArn="arn:aws:states:us-east-1:111111111111:mapRun:Sync/m-1:r-1"
    ),
    event("MapStateExited", 100, name="SyncFiles"),
    event("TaskStateEntered", 100, name="Finalize"),
    event("LambdaFunctionScheduled", 100),
    event("TaskStateExited", 180, name="Finalize"),
    event("SucceedStateEntered", 180, name="Synced"),
]


def log_line(seconds, fields, level="INFO", request="req-1"):
    """A Logs Insights row of one of the pipeline's lines, seconds after the start."""
    at = (STARTED + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    message = (
        json.dumps(fields)
        if level is None
        else f"[{level}]\t{at}Z\t{request}\t{json.dumps(fields)}"
    )
    return {"@timestamp": at, "@message": message}


class FakeAws:
    """
    Step Functions, Logs Insights and the results bucket behind the explorer's clients: its
    executions (newest first), histories by ARN, objects by key, and each kind of query's rows.
    """

    def __init__(self):
        self.executions, self.histories, self.objects = [], {}, {}
        self.rows = {"runs": [], "lines": [], "calls": [], "trace": [], "file": []}
        self.queries = []
        self.status = "Complete"  # every query's
        self.stopped = []

    @staticmethod
    def kind(text):
        if "run_finalized" in text:
            return "runs"
        if "| stats sum(" in text:
            return "calls"
        if "rapid.run.id" in text:
            return "trace"
        if 'and event = "file_sync"' in text:
            return "file"
        return "lines"

    def get_paginator(self, name):
        pages = {
            # As ListExecutions does, without each execution's input and output
            "list_executions": lambda **_: [
                {
                    "executions": [
                        {k: v for k, v in e.items() if k not in ("input", "output")}
                        for e in self.executions
                    ]
                }
            ],
            "get_execution_history": lambda executionArn, includeExecutionData, **_: [
                {
                    "events": (
                        self.histories.get(executionArn, []) if not includeExecutionData else None
                    )
                }
            ],
        }
        return SimpleNamespace(paginate=pages[name])

    def describe_execution(self, executionArn):
        found = [e for e in self.executions if e["executionArn"] == executionArn]
        if not found:
            raise ClientError({"Error": {"Code": "ExecutionDoesNotExist"}}, "DescribeExecution")
        return found[0]

    def start_query(self, logGroupNames, startTime, endTime, queryString, limit):
        self.queries.append(
            (self.kind(queryString), logGroupNames, startTime, endTime, queryString)
        )
        return {"queryId": str(len(self.queries) - 1)}

    def get_query_results(self, queryId):
        kind = self.queries[int(queryId)][0]
        results = [[{"field": k, "value": v} for k, v in r.items()] for r in self.rows[kind]]
        return {"status": self.status, "results": results, "statistics": {"bytesScanned": 1000}}

    def stop_query(self, queryId):
        self.stopped.append(queryId)

    def get_object(self, Bucket, Key):
        assert Bucket == "results"
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(json.dumps(self.objects[Key]).encode())}


@pytest.fixture
def aws(monkeypatch):
    fake = FakeAws()
    for client in ("sfn", "logs", "s3"):
        monkeypatch.setattr(explorer, client, fake)
    return fake


class Context:
    invoked_function_arn = "arn:aws:lambda:us-east-1:111111111111:function:customWidget-explorer"

    @staticmethod
    def get_remaining_time_in_millis():
        return 60000


def show(params=None, form=None):
    """The widget's HTML for these params, in a dashboard over 2026-12-10."""
    widget = {
        "timezone": {"offsetInMinutes": 0},
        "timeRange": {
            "start": STARTED.timestamp() * 1000,
            "end": (STARTED + timedelta(days=1)).timestamp() * 1000,
        },
        "forms": {"all": form or {}},
        "params": {},
    }
    return explorer.handler({**(params or {}), "widgetContext": widget}, Context())


def with_record(aws, record=None):
    """aws with run-1, its history, its outcome.json, its lines, its calls and its trace."""
    aws.executions = [execution()]
    aws.histories[_arn("run-1")] = HISTORY
    aws.objects["runs/run-1/outcome.json"] = record or outcome()
    aws.rows["calls"] = [
        {"@requestId": "req-1", "mine": "3", "throttled": "2", "failed": "1", "registered": "1"},
        # Another run's request
        {"@requestId": "req-9", "mine": "0", "throttled": "5", "failed": "5", "registered": "9"},
    ]
    aws.rows["trace"] = [{"traceId": TRACE}]
    aws.rows["lines"] = [
        log_line(0, {"event": "batch_prepared", "runId": "run-1", "itemCount": 2, "issues": 0}),
        log_line(1, {"event": "lock_taken_over", "runId": "run-1", "holder": "run-0"}, "WARNING"),
        # A Map batch's attempt that timed out
        {
            "@timestamp": "2026-12-10 00:01:00.000",
            "@message": json.dumps(
                {
                    "type": "LambdaFunctionFailed",
                    "execution_arn": "arn:aws:states:us-east-1:111111111111:execution:Sync/m-1:b-1",
                    "details": {"error": "Sandbox.Timedout", "cause": "Task timed out"},
                }
            ),
        },
    ]
    return aws


class Parsed(HTMLParser):
    """A page's tags, their attributes, and each call action's params."""

    def __init__(self, text):
        super().__init__()
        self.tags, self.calls, self._call = [], [], None
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "cwdb-action" and attrs.get("action") == "call":
            self._call = ""

    def handle_endtag(self, tag):
        if tag == "cwdb-action" and self._call is not None:
            self.calls.append(json.loads(self._call))
            self._call = None

    def handle_data(self, data):
        if self._call is not None:
            self._call += data

    def titles(self, tag, cls=None):
        return [
            a.get("title")
            for t, a in self.tags
            if t == tag and (cls is None or cls in a.get("class", ""))
        ]


def test_the_synthetic_outcome_follows_its_schema():
    check("RunOutcome", outcome())


def test_describe_returns_the_docs_and_a_yaml_example_of_the_params():
    docs = explorer.handler({"describe": True}, Context())
    assert docs.startswith("## RAPID intake run explorer")
    assert "``` yaml\nview: runs\n```" in docs


def test_all_runs_lists_each_execution_with_its_run_finalized_numbers(aws):
    finalized = {
        "event": "run_finalized",
        "runId": "run-1",
        "bucket": "provider-a",
        "prefix": PREFIX,
        "batchId": "fx-01",
        "rejected": False,
        "submitter": "SYNAPSE_SUBMISSION",
        "Outcome": "SUCCEEDED_WITH_FINDINGS",
        "Files": 5,
        "REGISTERED": 2,
        "MISSING": 2,
        "ERROR": 1,
    }
    aws.rows["runs"] = [log_line(170, finalized, level=None)]
    aws.executions = [
        execution("run-4", "FAILED", STARTED + timedelta(hours=4)),
        execution("run-3", "ABORTED", STARTED + timedelta(hours=3)),
        # Succeeded without Finalize: BatchBusy
        execution("run-2", "SUCCEEDED", STARTED + timedelta(hours=2)),
        execution("run-1"),
        # Before the dashboard's time range
        execution("run-0", started=STARTED - timedelta(hours=1)),
    ]

    page = Parsed(show())

    # Only Finalize's log group, from the range's start
    ((_, groups, start, _, _),) = aws.queries
    assert (groups, start) == (["finalize-logs"], int(STARTED.timestamp()) - 1)
    badges = [
        (a["class"], a["title"])
        for t, a in page.tags
        if t == "span" and "badge" in a.get("class", "")
    ]
    assert [cls for cls, _ in badges] == [
        "badge FAILED",
        "badge ABORTED",
        "badge BUSY",
        "badge SUCCEEDED_WITH_FINDINGS",
    ]
    # Each outcome's help is its schema value's
    assert badges[3][1] == render.value_tip("Outcome", "SUCCEEDED_WITH_FINDINGS")
    # Each run ID opens the run, with the filters
    assert [c for c in page.calls if c.get("view") == "run"] == [
        {"view": "run", "runId": f"run-{i}"} for i in (4, 3, 2, 1)
    ]
    text = show()
    assert "provider-a/src-01/fx-01/" in text
    # Registered, with findings (5 - 2 - 1), with errors
    assert re.search(r">2</td><td[^>]*>2</td><td[^>]*>1</td>", text)
    # Level 1 reads the outcome.json of each run that succeeded or failed without a line (run-2
    # and run-4): neither has one, so run-2 is busy, and its execution is read for its folder
    assert "Read 2 Step Functions pages, 2 objects of the results bucket" in text


def test_all_runs_filters_by_folder_batch_id_and_outcome(aws):
    aws.rows["runs"] = [
        log_line(
            0,
            {
                "event": "run_finalized",
                "runId": f"run-{i}",
                "bucket": "b",
                "prefix": f"fx-0{i}/",
                "batchId": f"fx-0{i}",
                "Outcome": "SUCCEEDED",
                "rejected": i == 2,
            },
            level=None,
        )
        for i in (1, 2)
    ]
    aws.executions = [execution("run-2"), execution("run-1")]

    def listed(form):
        return [c["runId"] for c in Parsed(show(form=form)).calls if c.get("view") == "run"]

    assert listed({"folder": "FX-01", "batch": "", "outcome": ""}) == ["run-1"]
    assert listed({"folder": "", "batch": "02", "outcome": ""}) == ["run-2"]
    assert listed({"folder": "", "batch": "", "outcome": "REJECTED"}) == ["run-2"]
    assert listed({"folder": "", "batch": "", "outcome": "FAILED"}) == []
    # Each link keeps the filters, so the way back does too
    (call,) = [c for c in Parsed(show(form={"folder": "fx-01"})).calls if c.get("view") == "run"]
    assert call == {"view": "run", "runId": "run-1", "folder": "fx-01"}


def test_a_busy_run_is_found_by_its_folder_and_batch(aws):
    # run-2 found run-1 holding the batch's lock, so Finalize recorded nothing for it
    aws.rows["runs"] = [
        log_line(
            0,
            {
                "event": "run_finalized",
                "runId": "run-1",
                "bucket": "provider-a",
                "prefix": PREFIX,
                "batchId": "fx-01",
                "Outcome": "SUCCEEDED",
            },
            level=None,
        )
    ]
    aws.executions = [execution("run-2", "SUCCEEDED"), execution("run-1")]

    def listed(form):
        return [c["runId"] for c in Parsed(show(form=form)).calls if c.get("view") == "run"]

    assert listed({"folder": "src-01/fx-01", "batch": "", "outcome": ""}) == ["run-2", "run-1"]
    assert listed({"folder": "", "batch": "fx-01", "outcome": "BUSY"}) == ["run-2"]
    # Its folder is from its output, Prepare's run context, which only DescribeExecution returns
    text = show()
    assert Parsed(text).titles("td").count("provider-a/src-01/fx-01/") == 2
    assert "Read 2 Step Functions pages" in text


def test_a_run_whose_line_has_not_arrived_has_its_outcome_records_details(aws):
    aws.executions = [execution("run-1")]
    aws.objects["runs/run-1/outcome.json"] = outcome()

    text = show(form={"folder": "", "batch": "fx-01", "outcome": ""})

    assert "provider-a/src-01/fx-01/" in text
    assert '<span class="badge SUCCEEDED_WITH_FINDINGS"' in text
    # Registered, with findings, with errors
    assert re.search(r">1</td><td[^>]*>2</td><td[^>]*>0</td>", text)
    assert ">details pending</td>" not in text


def test_a_run_whose_details_are_pending_is_listed_and_never_filtered_out(aws, monkeypatch):
    # Neither run has a run_finalized line; run-1's outcome.json is not read
    monkeypatch.setattr(explorer, "MAX_RECORDS", 0)
    aws.executions = [execution("run-2", "RUNNING", stopped=None), execution("run-1")]

    def listed(text):
        return [c["runId"] for c in Parsed(text).calls if c.get("view") == "run"]

    text = show()
    pending = [t for t, a in Parsed(text).tags if t == "td" and a.get("title") == render.PENDING]
    # Each run's folder, batchId, three counts and uploader, and run-1's outcome; run-2's is Running
    assert len(pending) == 6 + 7 and '<span class="badge RUNNING"' in text
    assert listed(text) == ["run-2", "run-1"] and "<h2>Details pending</h2>" not in text

    for form in ({"batch": "fx-01"}, {"folder": "fx-01"}, {"outcome": "REJECTED"}):
        text = show(form={"folder": "", "batch": "", "outcome": "", **form})
        assert "0 of 2 runs, 2 with details pending" in text
        assert text.index("<h2>Details pending</h2>") < text.index("run-2")
        assert listed(text) == ["run-2", "run-1"]
    # A run whose state is known, or cannot be the one filtered by, is not pending
    text = show(form={"folder": "", "batch": "", "outcome": "SUCCEEDED"})
    assert "0 of 2 runs, 1 with details pending" in text and listed(text) == ["run-1"]
    text = show(form={"folder": "", "batch": "", "outcome": "RUNNING"})
    assert "1 of 2 runs</span>" in text and "<h2>Details pending</h2>" not in text
    assert listed(text) == ["run-2"]


def test_a_run_with_an_outcome_record_answers_each_question(aws):
    with_record(aws)
    text = show({"view": "run", "runId": "run-1"})
    page = Parsed(text)

    assert "with findings: 1 MISSING, 1 SIZE_MISMATCH" in text
    sections = re.findall(r'<h2>([^<]+)</h2><span class="who">asked by ([^<]+)</span>', text)
    assert sections == [
        ("What needs fixing", "a contributor"),
        ("What&#x27;s now in Synapse", "a data manager"),
        ("What data it holds", "a data scientist"),
        (
            "Who sent it, and how sensitive it is",
            "security, governance and the Access and Compliance Team (ACT)",
        ),
        ("How it ran", "IT"),
    ]
    links = {a["href"] for t, a in page.tags if t == "a" and "href" in a}
    assert {
        "https://www.synapse.org/Synapse:syn20.3",
        "https://www.synapse.org/Synapse:syn7",
        "https://www.synapse.org/Synapse:syn9001.1",
        "https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1"
        "#xray:traces/1-452c6fdd-25eb227293c8d4b9f5094020",
    } <= links
    # Each file link carries the run's trace ID, and a link goes back to every run
    files = [c for c in page.calls if c.get("view") == "file"]
    assert {"view": "file", "runId": "run-1", "path": "b.csv", "traceId": TRACE} in files
    assert {"view": "runs"} in page.calls
    # The findings' next step
    assert render.STATUS_STEP["MISSING"] in text
    # The uploader, known from its submission, and the lock the run took over
    assert "<dd>7000001</dd>" in text and "took over the lock from run-0" in text
    # Prepare's retry after its timeout, and the Map batch's; the run's own requests' 429s and 5xx
    facts = dict(re.findall(r"<dt[^>]*>([^<]+)</dt><dd>([^<]*)</dd>", text))
    assert (facts["Retries"], facts["Lambda timeouts"]) == ("2", "2")
    assert (facts["Synapse 429s"], facts["Synapse 5xx"], facts["Lambda invocations"]) == (
        "2",
        "1",
        "1",
    )


def test_a_runs_queries_cover_only_its_start_to_its_stop(aws):
    with_record(aws)
    show({"view": "run", "runId": "run-1"})
    window = (int(STARTED.timestamp()) - 1, int(STOPPED.timestamp()) + 1)
    groups = {kind: (names, (start, end)) for kind, names, start, end, _ in aws.queries}
    lambdas = ["prepare-logs", "sync-logs", "finalize-logs"]
    assert groups == {
        "lines": ([*lambdas, "machine-logs"], window),
        "calls": (lambdas, window),
        "trace": (["aws/spans"], window),
    }
    # The Map Run's batches, by their ARN, and the run's own lines
    lines = next(text for kind, *_, text in aws.queries if kind == "lines")
    assert 'execution_arn like "execution:Sync/m-1:"' in lines and 'runId = "run-1"' in lines


def test_a_rejected_run_lists_every_issue(aws):
    sidecar = row(
        "_sidecar.json", "ERROR", message="schema: $: 'a' is required; `url` is not s3://b/f/"
    )
    files = [row(p, "ERROR", message=render.REJECTED_FILE) for p in ("a.csv", "b.csv")]
    with_record(
        aws,
        outcome(rejected=True, submitter="NOT_CHECKED", submittedBy=None, rows=[sidecar, *files]),
    )

    text = show({"view": "run", "runId": "run-1"})

    assert "rejected: schema: $: &#x27;a&#x27; is required" in text
    assert re.findall(r'<li class="wrap">(.*?)</li>', text) == [
        "schema: $: &#x27;a&#x27; is required",
        "<code>url</code> is not s3://b/f/",
    ]
    assert render.NEXT_STEP["REJECTED"] in text
    assert "2 files not registered: the sidecar was rejected." in text


def test_a_rejected_batchs_file_message_is_the_one_prepare_and_finalize_write():
    # Each bundle has its own copy; the explorer finds a rejected batch's files by this message
    assert render.REJECTED_FILE == prepare.REJECTED == finalize.REJECTED["message"]


@pytest.mark.parametrize(
    "changes, heading",
    [
        ({"outcome": "SUCCEEDED"}, "Accepted"),
        ({"rejected": True}, "Why it wasn&#x27;t accepted"),
        ({}, "What needs fixing"),
        ({"outcome": "FAILED", "cause": "IndexingError: no project"}, "Why it failed"),
        (None, "Where it stopped"),
    ],
)
def test_the_first_sections_heading_follows_the_outcome(aws, changes, heading):
    with_record(aws, outcome(**(changes or {})))
    if changes is None:
        del aws.objects["runs/run-1/outcome.json"]

    text = show({"view": "run", "runId": "run-1"})

    first = re.search(r"<section><div class=\"q\"><h2>([^<]+)</h2>.*?</section>", text)
    assert first[1] == heading
    # The section's help, in a popup
    assert '<cwdb-action action="html" display="popup" event="mouseenter">' in first[0]


def test_the_sensitivity_counts_are_of_the_files_not_the_sidecar(aws):
    sidecar = row("_sidecar.json", "ERROR", message="`url` is not s3://b/f/", annotations={})
    files = [row(p, "ERROR", message=render.REJECTED_FILE) for p in ("a.csv", "b.csv")]
    with_record(aws, outcome(rejected=True, rows=[sidecar, *files]))

    text = show({"view": "run", "runId": "run-1"})

    counts = r"</td><td[^>]*>{}</td><td[^>]*>{}</td><td[^>]*>{}</td>"
    synthetic = render.title("FileAnnotations", "synthetic")
    dates = render.title("FileAnnotations", "containsDates")
    assert re.search(re.escape(synthetic) + counts.format(2, 0, 0), text)
    assert re.search(re.escape(dates) + counts.format(0, 0, 2), text)


def test_backtick_pairs_become_code_after_the_text_is_escaped(aws):
    issue = "`<script>alert(1)</script>` is not a valid ID"
    with_record(aws, outcome(rejected=True, rows=[row("_sidecar.json", "ERROR", message=issue)]))
    code = "<code>&lt;script&gt;alert(1)&lt;/script&gt;</code> is not a valid ID"

    pages = [
        show({"view": "run", "runId": "run-1"}),
        show({"view": "file", "runId": "run-1", "path": "_sidecar.json"}),
    ]

    # The reason, the issue and its row's message; the file's message
    assert pages[0].count(code) == 3 and code in pages[1]
    for text in pages:
        assert "script" not in [t for t, _ in Parsed(text).tags]


def test_a_failed_runs_reason_is_its_cause(aws):
    with_record(aws, outcome(outcome="FAILED", cause="IndexingError: no project"))
    assert '<span class="badge FAILED"' in show({"view": "run", "runId": "run-1"})
    assert "</span> IndexingError: no project</p>" in show({"view": "run", "runId": "run-1"})


@pytest.mark.parametrize(
    "status, stopped, arriving",
    [("RUNNING", None, True), ("SUCCEEDED", 1, True), ("SUCCEEDED", 6, False)],
    ids=["running", "stopped a minute ago", "stopped 6 minutes ago"],
)
def test_a_run_whose_logs_may_still_be_arriving_says_so(aws, status, stopped, arriving):
    now = datetime.now(timezone.utc)
    with_record(aws)
    aws.executions = [
        execution(
            status=status,
            started=now - timedelta(minutes=10),
            stopped=stopped and now - timedelta(minutes=stopped),
        )
    ]

    text = show({"view": "run", "runId": "run-1"})

    note = "Logs still arriving: counts on this page may grow for a few minutes"
    assert (note in text) is arriving
    # Near the top: before the first question
    if arriving:
        assert text.index(note) < text.index("<section>")


def test_the_sidecars_row_is_not_a_file(aws):
    # Prepare writes the sidecar's own row only for a sidecar with an issue, which rejects it
    sidecar = row("_sidecar.json", "ERROR", message="`url` is not s3://b/f/", annotations={})
    files = [row(p, "ERROR", message=render.REJECTED_FILE) for p in ("a.csv", "b.csv")]
    with_record(aws, outcome(rejected=True, rows=[sidecar, *files]))

    text = show({"view": "run", "runId": "run-1"})

    sections = re.findall(r"<section>.*?</section>", text)
    in_synapse = next(s for s in sections if "<h2>What&#x27;s now in Synapse</h2>" in s)
    assert "_sidecar.json" not in in_synapse
    # The sidecar row's finding is listed apart from the files'
    assert "</span> the sidecar's own row: " + render.esc(render.SIDECAR_STEP["ERROR"]) in (
        sections[0]
    )
    assert "_sidecar.json" in sections[0]
    assert "2 files not registered: the sidecar was rejected." in sections[0]


def test_all_runs_counts_data_files_and_marks_the_sidecars_own_finding(aws):
    sidecar = row("_sidecar.json", "ERROR", message="`sourceId` `src-09` is not the bucket's")
    rejected = [row(p, "ERROR", message=render.REJECTED_FILE) for p in ("a.csv", "b.csv")]
    # run-1's details from its outcome.json, run-2's and run-3's from their lines
    aws.objects["runs/run-1/outcome.json"] = outcome(rejected=True, rows=[sidecar, *rejected])
    aws.rows["runs"] = [
        log_line(
            0,
            {
                "event": "run_finalized",
                "runId": run_id,
                "Outcome": "SUCCEEDED_WITH_FINDINGS",
                "rejected": rejected,
                "sidecarStatus": status,
                "Files": 2,
                **counts,
            },
            level=None,
        )
        for run_id, rejected, status, counts in [
            ("run-2", True, "ERROR", {"ERROR": 2}),
            ("run-3", False, None, {"REGISTERED": 1, "MISSING": 1}),
        ]
    ]
    aws.executions = [execution("run-3"), execution("run-2"), execution("run-1")]

    text = show()

    mark = r' <span class="who" title="The sidecar&#x27;s own row, not a file: [^"]+">\+ sidecar</span>'
    counts = r"<td[^>]*>{}</td><td[^>]*>{}</td><td[^>]*>{}</td><td[^>]*>[^<]*</td>"
    # Registered, with findings, with errors: the sidecar's row beside the count it is not in,
    # from an outcome record and from a run_finalized line alike
    assert re.search(counts.format(1, 1, 0), text)
    assert len(re.findall(counts.format(0, 0, "2" + mark), text)) == 2
    # The mark's help is the schema's help for its status
    help_text = "The sidecar's own row, not a file: " + render.value_tip("FileStatus", "ERROR")
    assert help_text in Parsed(text).titles("span")


def test_the_uploader_column_says_how_the_uploader_was_decided(aws):
    submitters = {"SYNAPSE_SUBMISSION": "known", "NOT_CHECKED": "not checked"}
    aws.executions = [execution(f"run-{i}") for i in range(len(submitters))]
    for i, submitter in enumerate(submitters):
        aws.objects[f"runs/run-{i}/outcome.json"] = outcome(runId=f"run-{i}", submitter=submitter)

    text = show()

    labels = "|".join(submitters.values())
    cells = re.findall(rf'<td class="" title="([^"]*)">({labels})</td>', text)
    # Each cell's help is the schema's help for its submitter value
    assert cells == [
        (render.esc(render.value_tip("RunOutcome", submitter, "submitter")), label)
        for submitter, label in submitters.items()
    ]


def test_a_run_that_stopped_before_finalize_shows_what_its_execution_and_logs_have(aws):
    # An execution that did not succeed has no output: its folder is in Prepare's receipt
    aws.executions = [execution(status="ABORTED", cause="stopped by hand")]
    aws.objects["runs/run-1/receipt.json"] = {"runContext": RUN_CONTEXT}
    aws.histories[_arn("run-1")] = HISTORY[:9]
    annotations = {"modality": "clinical_fhir", "containsDates": True}
    aws.objects["runs/run-1/items.json"] = [
        {
            "relativePath": "a.json",
            "key": f"{PREFIX}a.json",
            "size": 3,
            "md5": "0" * 32,
            "annotations": annotations,
        }
    ]
    aws.rows["lines"] = [
        log_line(20, {"event": "batch_prepared", "runId": "run-1", "itemCount": 1, "issues": 0}),
        log_line(
            30,
            {
                "event": "file_sync",
                "runId": "run-1",
                "key": f"{PREFIX}a.json",
                "status": "ERROR",
                "message": "indexing failed (ValueError)",
                "error": "ValueError: boom",
            },
            "ERROR",
        ),
    ]

    text = show({"view": "run", "runId": "run-1"})

    assert '<span class="badge ABORTED"' in text and "stopped by hand" in text
    assert "no outcome record: the run stopped before Finalize" in text
    # The run's files come from their lines, its data from items.json
    assert "ValueError: boom" in text and "clinical_fhir" in text
    # The Map state the execution stopped in ended ABORTED
    assert re.search(r"SyncFiles</td>.*?ABORTED</td>", text)
    assert "Submitted through Synapse</dt><dd>yes</dd>" in text
    # The file's row is by its path in the batch folder, which links to the file
    assert {"view": "file", "runId": "run-1", "path": "a.json"} in Parsed(text).calls
    aws.rows["file"] = aws.rows["lines"]
    text = show({"view": "file", "runId": "run-1", "path": "a.json"})
    assert '<code class="copy">src-01/fx-01/a.json</code>' in text and "ValueError: boom" in text


def test_a_file_shows_its_sizes_md5_version_annotations_entity_and_error(aws):
    failed = row("sub/d.csv", "ERROR", observedSize=12, message="indexing failed (ValueError)")
    with_record(aws, outcome(rows=[failed]))
    aws.rows["file"] = [
        log_line(
            50,
            {
                "event": "file_sync",
                "runId": "run-1",
                "key": f"{PREFIX}sub/d.csv",
                "status": "ERROR",
                "error": "ValueError: boom",
            },
            "ERROR",
        ),
        log_line(
            51,
            {
                "event": "file_sync",
                "runId": "run-1",
                "key": f"{PREFIX}other.csv",
                "status": "ERROR",
                "error": "not this one",
            },
            "ERROR",
        ),
    ]

    text = show({"view": "file", "runId": "run-1", "path": "sub/d.csv", "traceId": TRACE})
    page = Parsed(text)

    facts = dict(re.findall(r"<dt[^>]*>([^<]+)</dt><dd>(.*?)</dd>", text))
    assert facts["Declared size"] == "10"
    assert facts["Actual size"] == '<span class="bad">12</span>'
    assert facts["MD5"] == "0123456789abcdef0123456789abcdef"
    assert facts["Error"] == "ValueError: boom"
    assert "not this one" not in text
    # The file's key, to copy, and links back to its run and to every run
    assert '<code class="copy">src-01/fx-01/sub/d.csv</code>' in text
    assert {"view": "run", "runId": "run-1"} in page.calls and {"view": "runs"} in page.calls
    # Each annotation's help is its schema field's
    assert render.tip("FileAnnotations", "modality") in page.titles("td")
    assert TRACE in text
    # The file's lines: one query of Sync's log group, over the run's window
    ((kind, groups, start, end, _),) = aws.queries
    assert (kind, groups, start, end) == (
        "file",
        ["sync-logs"],
        int(STARTED.timestamp()) - 1,
        int(STOPPED.timestamp()) + 1,
    )


def test_a_registered_file_needs_no_log_query(aws):
    with_record(aws)
    text = show({"view": "file", "runId": "run-1", "path": "a.csv"})
    assert aws.queries == []
    assert "the run's own, 42" in text
    assert 'href="https://www.synapse.org/Synapse:syn9001.1"' in text


@pytest.mark.parametrize("run_id", ['x" or 1 = 1', "a" * 81, None, ["run-1"]])
def test_a_run_id_that_is_no_execution_name_is_never_queried(aws, run_id):
    for view in ("run", "file"):
        assert "Not a run ID" in show({"view": view, "runId": run_id, "path": "a.csv"})
    assert aws.queries == []


def test_no_such_run(aws):
    assert "No such run" in show({"view": "run", "runId": "run-404"})


EVIL_PATH = 'sub/<img src=x onerror="alert(1)">.csv'
EVIL_BATCH = "fx\"'><script>alert(1)</script>"
EVIL_TEXT = '</cwdb-action><cwdb-action action="call" endpoint="arn:evil">{"x": 1}'


def test_contributor_and_synapse_values_render_inert(aws):
    evil = row(
        EVIL_PATH,
        "MISSING",
        batchId=EVIL_BATCH,
        message=EVIL_TEXT,
        annotations={"modality": "<svg onload=alert(1)>", EVIL_BATCH: EVIL_TEXT},
    )
    with_record(aws, outcome(batchId=EVIL_BATCH, prefix=f"{EVIL_BATCH}/", rows=[evil]))
    aws.rows["runs"] = [
        log_line(
            0,
            {
                "event": "run_finalized",
                "runId": "run-1",
                "bucket": "b",
                "prefix": EVIL_BATCH,
                "batchId": EVIL_BATCH,
                "Outcome": "SUCCEEDED",
            },
            level=None,
        )
    ]
    aws.rows["file"] = [
        log_line(
            1,
            {
                "event": "file_sync",
                "runId": "run-1",
                "key": f"{EVIL_BATCH}/{EVIL_PATH}",
                "error": EVIL_TEXT,
            },
            "ERROR",
        )
    ]

    pages = [
        show(form={"folder": EVIL_BATCH, "batch": EVIL_BATCH, "outcome": EVIL_BATCH}),
        show({"view": "run", "runId": "run-1", "folder": EVIL_BATCH}),
        show({"view": "file", "runId": "run-1", "path": EVIL_PATH, "batch": EVIL_BATCH}),
        # No filter: the runs table itself has the hostile batch
        show(),
    ]

    for text in pages:
        page = Parsed(text)
        assert not [t for t, _ in page.tags if t in ("img", "script")]
        assert not [a for _, attrs in page.tags for a in attrs if a.startswith("on")]
        # Every action is one of the page's own, and calls this function
        actions = [a for t, a in page.tags if t == "cwdb-action"]
        assert {a.get("endpoint") for a in actions if a["action"] == "call"} == {
            Context.invoked_function_arn
        }
        assert {a["action"] for a in actions} <= {"call", "html"}
    filters, run, file, runs = (Parsed(text) for text in pages)
    assert any(EVIL_BATCH in (t or "") for t in runs.titles("td"))
    # Each value is the text it was: in a call's params, a form's input, a cell's help
    assert {"view": "file", "runId": "run-1", "path": EVIL_PATH, "folder": EVIL_BATCH} | {
        "traceId": TRACE
    } in run.calls
    assert [a.get("value") for t, a in filters.tags if t == "input"] == [EVIL_BATCH, EVIL_BATCH]
    assert EVIL_TEXT in run.titles("td")
    assert {"view": "run", "runId": "run-1", "batch": EVIL_BATCH} in file.calls
    assert EVIL_TEXT in file.titles("td")


def test_a_query_still_running_at_the_deadline_is_stopped_and_said_so(aws, monkeypatch):
    # Its empty rows are not an all-clear
    with_record(aws)
    aws.status = "Running"
    monkeypatch.setattr(explorer, "QUERY_SECONDS", 0)

    text = show({"view": "run", "runId": "run-1"})

    assert "query stopped before it finished" in text
    assert sorted(aws.stopped) == sorted(str(i) for i in range(len(aws.queries)))


def test_an_execution_that_failed_wins_over_its_recorded_outcome(aws):
    # Finalize recorded SUCCEEDED, then failed to complete the run, which Cleanup completes FAILED
    with_record(aws)
    aws.executions = [execution(status="FAILED")]

    assert "FAILED" in show({"view": "run", "runId": "run-1"})
    assert explorer._state("FAILED", {"Outcome": "SUCCEEDED"}) == "FAILED"
    assert explorer._state("SUCCEEDED", {"Outcome": "SUCCEEDED_WITH_FINDINGS"}) == (
        "SUCCEEDED_WITH_FINDINGS"
    )


def test_every_column_label_and_badge_has_its_help(aws):
    with_record(aws)
    aws.rows["runs"] = [
        log_line(
            0,
            {
                "event": "run_finalized",
                "runId": "run-1",
                "Outcome": "SUCCEEDED",
                "Files": 1,
                "REGISTERED": 1,
            },
            level=None,
        )
    ]
    pages = [
        show(),
        show({"view": "run", "runId": "run-1"}),
        show({"view": "file", "runId": "run-1", "path": "b.csv"}),
    ]
    for text in pages:
        page = Parsed(text)
        helps = page.titles("th") + page.titles("dt") + page.titles("label")
        helps += page.titles("span", "badge")
        assert helps and all(helps)
    # The longer help, in a popup while the pointer is on a ?
    popup = ("cwdb-action", {"action": "html", "display": "popup", "event": "mouseenter"})
    assert all(popup in Parsed(text).tags for text in pages[:2])
    # A column's help is its schema field's
    assert render.value_tip("FileStatus", "REGISTERED") in Parsed(pages[0]).titles("th")


def test_the_theme_is_inlined_scoped_to_the_widget_and_requests_nothing(aws):
    text = show()
    style = re.search(r"<style>(.*?)</style>", text, re.S)[1]
    selectors = [s.strip() for rule in re.findall(r"([^{}]+)\{", style) for s in rule.split(",")]
    assert selectors and all(s.startswith(".rx") for s in selectors)
    assert "--synapse-primary-main" in style
    page = Parsed(text)
    assert not [t for t, a in page.tags if t in ("link", "img", "iframe", "script") or "src" in a]
    assert "url(" not in style
