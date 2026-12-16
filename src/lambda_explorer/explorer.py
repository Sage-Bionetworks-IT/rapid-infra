"""
The dashboard's run explorer: a CloudWatch custom widget (infra/dashboard.py) whose Lambda returns
HTML (render.py), with three levels, each reached from the one above by a cwdb-action call to this
same function with new params:

    {"view": "runs", "folder"?, "batch"?, "outcome"?}   every run in the widget's time range
    {"view": "run", "runId"}                             one run
    {"view": "file", "runId", "path", "traceId"?}        one file of a run

Level 1's filters come from its form (widgetContext.forms.all) once applied, then travel in each
link's params, so every back link keeps them. {"describe": true} returns the widget's docs.

The explorer reads AWS only, never Synapse, and caches nothing:

- Step Functions: ListExecutions (level 1), DescribeExecution and GetExecutionHistory, without
  any state's input or output (the stage timeline).
- runs/<runId>/outcome.json (finalize.write_outcome), and items.json, whose annotations stand in
  for a run that has no outcome.json: one that stopped before Finalize. Level 1 reads outcome.json
  only for a run that succeeded or failed without a run_finalized line, at most MAX_RECORDS.
- Logs Insights: level 1, one query of Finalize's run_finalized lines; level 2, over the window
  from the run's start to its stop only: the run's own events, warnings and errors, its files
  that were not registered and its Map batches' failed attempts (run_lines), its Synapse 429s
  and 5xx by Lambda request (run_calls), and with telemetry one span for its trace ID (trace);
  level 3, the file's own lines (file_lines), when its row does not say it all.

Every query runs at once and is stopped after QUERY_SECONDS, which leaves the widget's call
well inside the function's timeout; a stopped query is shown as incomplete. A run ID goes into
a query only if it has an execution name's form (RUN_ID); a file path never does.
"""

import json
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

import render

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]
FINALIZE_LOGS = os.environ["FINALIZE_LOG_GROUP"]
SYNC_LOGS = os.environ["SYNC_LOG_GROUP"]
# The log groups of the intake Lambdas, whose lines name a run
RUN_LOGS = os.environ["RUN_LOG_GROUPS"].split(",")
STATE_MACHINE_LOGS = os.environ["STATE_MACHINE_LOG_GROUP"]
# aws/spans, with TELEMETRY.enabled; else empty
SPANS = os.environ.get("SPANS_LOG_GROUP", "")
REGION = os.environ["AWS_REGION"]

sfn = boto3.client("stepfunctions")
logs = boto3.client("logs")
s3 = boto3.client("s3")

# The form of the execution names EventBridge gives; only a run ID of this form goes in a query
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
# A Map Run's label in its ARN, mapRun:<state machine>/<label>:<ID>
_MAP_LABEL = re.compile(r":mapRun:[^/]+/([A-Za-z0-9_-]+):")
TRACE_ID = re.compile(r"[0-9a-f]{32}")
QUERY_SECONDS = 40
# Level 1 lists at most this many executions, newest first
MAX_EXECUTIONS = 2000
# Level 1 reads the outcome.json of at most this many runs, the newest without a run_finalized line
MAX_RECORDS = 50
# A run's lines may still be reaching Logs Insights while it runs, and this long after it stops
LOG_DELAY = timedelta(minutes=5)

FINALIZED = 'filter event = "run_finalized"\n| fields @message\n| limit 10000'
# The state machine's events that end an attempt, or a Map batch (a child execution)
_ATTEMPT_ENDS = (
    '["LambdaFunctionFailed", "LambdaFunctionTimedOut", "ExecutionFailed", "ExecutionTimedOut",'
    ' "ExecutionAborted"]'
)


def run_lines(run_id: str, batches: str | None) -> str:
    """
    The run's own lines that are not a registered file's, its warnings and errors, and, when its
    Map ran, the Map batches' (child executions') attempts that ended badly.
    """
    lines = (
        f'(runId = "{run_id}" and (@message like /\\[(ERROR|WARNING)\\]/'
        ' or (ispresent(event) and (event != "file_sync" or status != "REGISTERED"))))'
    )
    if batches:
        lines += f' or (execution_arn like "{batches}" and type in {_ATTEMPT_ENDS})'
    return f"filter {lines}\n| fields @timestamp, @message\n| sort @timestamp asc\n| limit 10000"


def run_calls(run_id: str) -> str:
    """
    Per Lambda request: how many of its lines name the run, and its Synapse calls' 429s and 5xx
    (synapseclient's HTTP Request: lines, which name no run) and its registered files.
    """
    return (
        f'filter runId = "{run_id}" or @message like /HTTP Request: .*"HTTP\\/[0-9.]+ (429|5[0-9]{{2}}) /\n'
        '| parse @message /"HTTP\\/[0-9.]+ (?<code>[0-9]{3}) /\n'
        f'| stats sum(runId = "{run_id}") as mine, sum(code = "429") as throttled,'
        " sum(code like /^5/) as failed,"
        ' sum(event = "file_sync" and status = "REGISTERED") as registered by @requestId\n'
        "| limit 10000"
    )


def trace(run_id: str) -> str:
    # Every span of the run has its ID (telemetry.RunIdProcessor)
    return f'filter `attributes.rapid.run.id` = "{run_id}"\n| fields traceId\n| limit 1'


def file_lines(run_id: str, registered: bool) -> str:
    """The run's file_sync lines: every file's if registered, else only unregistered files'."""
    wanted = "" if registered else ' and status != "REGISTERED"'
    return (
        f'filter runId = "{run_id}" and event = "file_sync"{wanted}\n'
        "| fields @timestamp, @message\n| limit 10000"
    )


def handler(event, context):
    if event.get("describe"):
        return render.DESCRIBE
    started = time.monotonic()
    widget = event.get("widgetContext") or {}
    reads = {"aws": 0, "s3": 0, "scanned": 0, "queries": 0}
    offset = (widget.get("timezone") or {}).get("offsetInMinutes") or 0
    page = render.Page(
        endpoint=context.invoked_function_arn,
        tz=timezone(timedelta(minutes=offset)),
        filters=_filters(event, widget),
        region=REGION,
    )
    deadline = started + min(QUERY_SECONDS, context.get_remaining_time_in_millis() / 1000 - 10)
    view, run_id = event.get("view"), event.get("runId")
    if view in ("run", "file") and not (isinstance(run_id, str) and RUN_ID.fullmatch(run_id)):
        body = page.message("Not a run ID", "A run ID is its Step Functions execution's name.")
    elif view == "run":
        body = page.run(run_view(run_id, deadline, reads))
    elif view == "file":
        trace_id = event.get("traceId")
        trace_id = trace_id if isinstance(trace_id, str) and TRACE_ID.fullmatch(trace_id) else None
        path = str(event.get("path"))[:2048]
        body = page.file(file_view(run_id, path, trace_id, deadline, reads))
    else:
        start, end = _time_range(widget)
        runs = runs_view(start, end, deadline, reads)
        passed = [(run, matches(run, page.filters)) for run in runs]
        shown = [run for run, passes in passed if passes]
        pending = [run for run, passes in passed if passes is None]
        body = page.runs(shown, len(runs), start, end, pending)
    reads["seconds"] = round(time.monotonic() - started, 1)
    return page.html(body, reads)


def _filters(event: dict, widget: dict) -> dict:
    """Level 1's filters: its form's, once applied, else the params'."""
    form = (widget.get("forms") or {}).get("all") or {}
    source = form if any(key in form for key in render.FILTERS) else event
    return {key: str(source.get(key) or "")[:200] for key in render.FILTERS}


def _time_range(widget: dict) -> tuple[datetime, datetime]:
    """The widget's time range (zoomed in, if it is), else the last day."""
    window = widget.get("timeRange") or {}
    window = window.get("zoom") or window
    end = window.get("end") or time.time() * 1000
    start = window.get("start") or end - 86400 * 1000
    return tuple(datetime.fromtimestamp(ms / 1000, timezone.utc) for ms in (start, end))


# ---------------------------------------------------------------- level 1


def runs_view(start: datetime, end: datetime, deadline: float, reads: dict) -> list:
    """
    Each execution started in the range, newest first: ListExecutions is the list of runs. Each
    one's details are its run_finalized line's, else its outcome.json's.
    """
    executions = []
    pages = sfn.get_paginator("list_executions").paginate(
        stateMachineArn=STATE_MACHINE_ARN, PaginationConfig={"PageSize": 1000}
    )
    for listing in pages:
        reads["aws"] += 1
        for execution in listing["executions"]:
            if execution["startDate"] <= end:
                executions.append(execution)
        if not listing["executions"] or listing["executions"][-1]["startDate"] < start:
            break
        if len(executions) >= MAX_EXECUTIONS:
            break
    executions = [e for e in executions if e["startDate"] >= start][:MAX_EXECUTIONS]
    finalized = {}
    if executions:
        # A run's line is logged when it stops, which may be after the range ends
        last = max(e.get("stopDate") or datetime.now(timezone.utc) for e in executions)
        (lines,) = _queries(
            {"runs": ([FINALIZE_LOGS], start, max(end, last), FINALIZED)}, deadline, reads
        ).values()
        for row in lines["rows"]:
            line = _json(row.get("@message", ""))[1]
            if line and "runId" in line:
                finalized[line["runId"]] = line
    # Finalize writes outcome.json before its line, and a run that succeeded or failed stops
    # after Finalize, so such a run without a line gets its outcome.json's details, or {} when it
    # has none. Any other run's details are not known (None).
    unread = [
        e["name"]
        for e in executions
        if e["name"] not in finalized and e["status"] in ("SUCCEEDED", "FAILED")
    ]
    for run_id in unread[:MAX_RECORDS]:
        if time.monotonic() > deadline:
            break
        record = _read_json(f"runs/{run_id}/outcome.json", reads)
        finalized[run_id] = _finalized(record) if record else {}
    runs = [_summary(e, finalized.get(e["name"])) for e in executions]
    _add_busy_folders(runs, deadline, reads)
    return runs


def _add_busy_folders(runs: list, deadline: float, reads: dict) -> None:
    """
    Finalize records nothing for a busy run, so its folder is from its output, Prepare's run
    context, which only DescribeExecution returns.
    """
    for run in [run for run in runs if run["state"] == "BUSY"][:MAX_RECORDS]:
        if time.monotonic() > deadline:
            break
        found = _execution(run["runId"], reads)
        if found:
            run.update(_folder(found))


def _folder(execution: dict) -> dict:
    """
    The bucket, folder and batchId of an execution's sidecar, from its output (Prepare's run
    context, the state a busy run ends with). The batchId is the folder's last segment, as a
    batch's folder is <sourceId>/<batchId>/.
    """
    context = _output(execution)
    prefix = context.get("prefix") or ""
    return {
        "bucket": context.get("bucket"),
        "prefix": prefix,
        "batchId": prefix.rstrip("/").rpartition("/")[2] or None,
    }


def _output(execution: dict) -> dict:
    """An execution's output as a dict: {} while it runs, or when it failed."""
    output = json.loads(execution.get("output") or "{}")
    return output if isinstance(output, dict) else {}


def _sidecar_key(run_id: str, execution: dict, reads: dict) -> str:
    """
    Where the run's sidecar would be in its folder (sidecarKey): from the execution's output, or
    while it runs, from the receipt Prepare wrote. "" before Prepare finished.
    """
    key = _output(execution).get("sidecarKey")
    if key is None:
        receipt = _read_json(f"runs/{run_id}/receipt.json", reads) or {}
        key = (receipt.get("runContext") or {}).get("sidecarKey")
    return key or ""


def _finalized(record: dict) -> dict:
    """
    What a run's run_finalized line says (finalize.run_metrics), from its outcome.json: the data
    files' counts, and the sidecar's own row's status.
    """
    # Without sidecarKey, no row is the sidecar's
    own = (record.get("sidecarKey") or "")[len(record["prefix"]) :]
    files = [row for row in record["rows"] if row["relativePath"] != own]
    return {
        "Outcome": record["outcome"],
        **{key: record[key] for key in ("bucket", "prefix", "batchId", "rejected", "submitter")},
        "sidecarStatus": next(
            (row["status"] for row in record["rows"] if row["relativePath"] == own), None
        ),
        "Files": len(files),
        **Counter(row["status"] for row in files if row["status"]),
    }


def _summary(execution: dict, line: dict | None) -> dict:
    """
    One row of level 1: the execution, and what its run_finalized line says; line {} when
    Finalize recorded nothing, None when that is not known. A run's details are pending while it
    runs, and until its line or outcome.json is read.
    """
    stopped = execution.get("stopDate")
    summary = {
        "runId": execution["name"],
        "started": execution["startDate"],
        "seconds": (stopped - execution["startDate"]).total_seconds() if stopped else None,
        "state": _state(execution["status"], line),
        "pending": line is None and execution["status"] in ("RUNNING", "SUCCEEDED", "FAILED"),
        "rejected": None,
        "bucket": None,
        "prefix": None,
        "batchId": None,
        "registered": None,
        "findings": None,
        "errors": None,
        "submitter": None,
        "sidecarStatus": None,
    }
    if line:
        summary.update(
            rejected=line.get("rejected"),
            bucket=line.get("bucket"),
            prefix=line.get("prefix"),
            batchId=line.get("batchId"),
            submitter=line.get("submitter"),
            sidecarStatus=line.get("sidecarStatus"),
        )
    if line and "Files" in line:
        files, registered, errors = (_number(line.get(k)) for k in ("Files", "REGISTERED", "ERROR"))
        summary.update(registered=registered, findings=files - registered - errors, errors=errors)
    return summary


# An execution that ended without succeeding: Cleanup completes its run FAILED in Synapse, whatever
# Finalize recorded
_ENDED_UNSUCCEEDED = ("FAILED", "TIMED_OUT", "ABORTED")


def _state(status: str, line: dict | None) -> str | None:
    """
    A run's outcome, when Finalize recorded one and its execution did not end unsucceeded. Else
    its execution's status, except for one that succeeded: BUSY when Finalize recorded nothing
    (line {}: only BatchBusy ends an execution that way), and None while the line is not known
    (line None).
    """
    if line and line.get("Outcome") in render.OUTCOMES and status not in _ENDED_UNSUCCEEDED:
        return line["Outcome"]
    if status == "SUCCEEDED":
        return None if line is None else "BUSY"
    return status if status in render.STATES else "FAILED"


# The states of a run whose execution succeeded
_SUCCEEDED = ("SUCCEEDED", "SUCCEEDED_WITH_FINDINGS", "BUSY")


def matches(run: dict, filters: dict) -> bool | None:
    """
    Whether a level 1 row passes the filters: folder and batch as case-insensitive substrings,
    outcome as the state. None when the row fails no filter but a filter needs details that are
    pending: the row may pass once they arrive.
    """
    folder, batch, wanted = (filters.get(k, "").strip() for k in render.FILTERS)
    pending = run["pending"]
    checks = []
    if folder:
        where = f"{run['bucket'] or ''}/{run['prefix'] or ''}".lower()
        checks.append(None if pending else folder.lower() in where)
    if batch:
        checks.append(None if pending else batch.lower() in (run["batchId"] or "").lower())
    if wanted == "REJECTED":
        checks.append(None if pending else bool(run["rejected"]))
    elif wanted:
        # A state not known yet is that of an execution that succeeded
        unknown = run["state"] is None and wanted in _SUCCEEDED
        checks.append(None if unknown else run["state"] == wanted)
    if False in checks:
        return False
    return None if None in checks else True


# ---------------------------------------------------------------- level 2


def run_view(run_id: str, deadline: float, reads: dict) -> dict:
    """One run: its execution, history, outcome.json, and its lines, calls and trace."""
    execution = _execution(run_id, reads)
    if execution is None:
        return {"runId": run_id, "missing": True}
    history = _history(execution["executionArn"], reads)
    record = _read_json(f"runs/{run_id}/outcome.json", reads)
    items = None if record else _read_json(f"runs/{run_id}/items.json", reads)
    sidecar = "" if record else _sidecar_key(run_id, execution, reads)
    start, stop = _window(execution)
    label = next((m[1] for e in history if (m := _MAP_LABEL.search(_map_run(e)))), None)
    batches = None
    if label:
        machine = STATE_MACHINE_ARN.rpartition(":")[2]
        batches = f"execution:{machine}/{label}:"
    specs = {
        "lines": ([*RUN_LOGS, STATE_MACHINE_LOGS], start, stop, run_lines(run_id, batches)),
        "calls": (RUN_LOGS, start, stop, run_calls(run_id)),
    }
    if SPANS:
        specs["trace"] = ([SPANS], start, stop, trace(run_id))
    results = _queries(specs, deadline, reads)
    return summarize(execution, history, record, items, results, batches, sidecar)


def summarize(execution, history, record, items, results, batches, sidecar) -> dict:
    """
    Level 2's run, everything render.Page.run shows, from what run_view read; sidecar is its
    sidecarKey when it has no outcome record.
    """
    lines = [_line(row) for row in results["lines"]["rows"]]
    events = [line for line in lines if "event" in line]
    first = {}
    for line in events:
        first.setdefault(line["event"], line)
    calls = _calls(results["calls"]["rows"])
    sidecar_row = None
    if record:
        # The batch's files only: not the sidecar's own row
        own = record["sidecarKey"][len(record["prefix"]) :]
        rows = [row for row in record["rows"] if row["relativePath"] != own]
        sidecar_row = next((row for row in record["rows"] if row["relativePath"] == own), None)
        annotations = {row["relativePath"]: row.get("annotations") or {} for row in rows}
        counts = Counter(row["status"] for row in rows if row["status"])
        submitter, submitted_by = record["submitter"], record["submittedBy"]
        published = record["published"]
    else:
        prefix = sidecar[: sidecar.rfind("/") + 1]
        rows = _logged_rows(events, prefix)
        annotations = {item["relativePath"]: item.get("annotations") or {} for item in items or []}
        # The run_finalized line counts the data files by status and has the sidecar row's
        # status; without that line, only Sync's lines say what the run did
        finalized = first.get("run_finalized") or {}
        counts = {
            status: _number(finalized[status]) for status in render.STATUSES if status in finalized
        }
        if finalized.get("sidecarStatus"):
            sidecar_row = {
                "relativePath": unquote_plus(sidecar[len(prefix) :]),
                "status": finalized["sidecarStatus"],
            }
        if not finalized:
            counts = Counter(row["status"] for row in rows) + Counter(
                REGISTERED=calls["registered"]
            )
        submitter, submitted_by = _logged_submitter(first), None
        report, _, version = first.get("report_published", {}).get("recordSetId", "").partition(".")
        published = (
            {"recordSetId": report, "recordSetVersion": _number(version)} if report else None
        )
    stages, retries, timeouts = _stages(history, execution)
    # The Map batches' attempts that failed, and the batches that failed every one
    tries = [line for line in lines if batches and batches in line.get("execution_arn", "")]
    failed_tries = [line for line in tries if line["type"].startswith("LambdaFunction")]
    failed_batches = [
        line for line in tries if line["type"] in ("ExecutionFailed", "ExecutionTimedOut")
    ]
    timeouts += sum(
        line["type"] == "LambdaFunctionTimedOut"
        or (line.get("details") or {}).get("error") == "Sandbox.Timedout"
        for line in failed_tries
    )
    trace_id = (results.get("trace", {}).get("rows") or [{}])[0].get("traceId")
    finalized = first.get("run_finalized") or {}
    ended_unsucceeded = execution["status"] in _ENDED_UNSUCCEEDED
    if record and not ended_unsucceeded:
        state = record["outcome"]
    else:
        state = _state(execution["status"], finalized)
    run = {
        "runId": execution["name"],
        "arn": execution["executionArn"],
        "status": execution["status"],
        "state": state,
        "started": execution["startDate"],
        "stopped": execution.get("stopDate"),
        "arriving": datetime.now(timezone.utc) - _window(execution)[1] < LOG_DELAY,
        "record": record,
        "rows": rows,
        "sidecarRow": sidecar_row,
        "counts": dict(counts),
        "annotations": annotations,
        "published": published,
        "submitter": submitter,
        "submittedBy": submitted_by,
        "events": events,
        "stages": stages,
        "failures": _failures(history, events, failed_tries),
        "retries": retries + len(failed_tries) - len(failed_batches),
        "batchesFailed": len(failed_batches),
        "timeouts": timeouts,
        "calls": calls,
        "traceId": trace_id if trace_id and TRACE_ID.fullmatch(trace_id) else None,
        "incomplete": [name for name, result in results.items() if not result["complete"]],
        "telemetry": bool(SPANS),
    }
    run.update(_reason(run, execution, first))
    return run


def _reason(run: dict, execution: dict, first: dict) -> dict:
    """
    The run's one-line reason (its cause, its rejection's first issue, or its findings), whether
    it was rejected and its issues, and a note when it has no outcome record. first: the first
    line of each of the run's events.
    """
    record, state, counts = run["record"], run["state"], run["counts"]
    found = {"rejected": False, "issues": [], "note": ""}
    if state in ("RUNNING", "BUSY"):
        holder = first.get("batch_busy", {}).get("holder")
        held = "another run held the batch's lock" + (f": {holder}" if holder else "")
        return {**found, "reason": "running" if state == "RUNNING" else held}
    if record:
        cause, rejected = record["cause"], record["rejected"]
        # A rejected batch's sidecar row has every issue; each of its files' rows has REJECTED_FILE
        sidecar = next(
            (
                r
                for r in record["rows"]
                if r["status"] == "ERROR" and r["message"] != render.REJECTED_FILE
            ),
            None,
        )
        issues = (sidecar["message"] or "").split("; ") if rejected and sidecar else []
    else:
        prepared = first.get("batch_prepared", {})
        # batch_prepared has the first 5 issues
        issues = prepared.get("issueText") or []
        rejected = bool(prepared.get("rejected"))
        cause = execution.get("cause")
        stopped = (
            "Finalize wrote none" if "run_finalized" in first else "the run stopped before Finalize"
        )
        found["note"] = f"no outcome record: {stopped}"
    found.update(rejected=rejected, issues=issues)
    if rejected:
        return {**found, "reason": f"rejected: {issues[0]}" if issues else "rejected"}
    if state == "FAILED" or execution["status"] != "SUCCEEDED":
        return {**found, "reason": cause or execution.get("error") or state.lower()}
    findings = {s: n for s, n in counts.items() if s != "REGISTERED" and n}
    listed = [f"{n} {s}" for s, n in sorted(findings.items(), key=lambda c: -c[1])]
    own = run["sidecarRow"]
    if own and own["status"] in render.SIDECAR_STEP:
        listed.append(f"the sidecar's {own['status']}")
    if listed:
        return {**found, "reason": f"with findings: {', '.join(listed)}"}
    return {**found, "reason": f"every file registered: {counts.get('REGISTERED', 0):,}"}


def _logged_submitter(first: dict) -> str | None:
    """How the uploader was decided, from the run's lines; None when they do not say."""
    if "batch_prepared" in first:
        return "SYNAPSE_SUBMISSION"
    return None


def _logged_rows(events: list, prefix: str) -> list:
    """A run without outcome.json: rows of its unregistered files, from their file_sync lines."""
    rows = {}
    for line in events:
        if line["event"] == "file_sync" and line.get("key", "").startswith(prefix):
            path = line["key"][len(prefix) :]
            rows[path] = {
                "relativePath": path,
                "status": line.get("status"),
                "message": line.get("error") or line.get("message"),
                "entityId": line.get("entityId"),
            }
    return list(rows.values())


def _calls(rows: list) -> dict:
    """The run's Lambda requests (a request with any line that names it), and their sums."""
    found = {"invocations": 0, "throttled": 0, "failed": 0, "registered": 0}
    for row in rows:
        # A printed line (Finalize's run_finalized) has no request ID
        if row.get("@requestId") and _number(row.get("mine")):
            found["invocations"] += 1
            for key in ("throttled", "failed", "registered"):
                found[key] += _number(row.get(key))
    return found


def _stages(history: list, execution: dict) -> tuple[list, int, int]:
    """
    (each state but the Choice states: its name, when it was entered, its seconds, attempts and
    how it ended; the retried attempts; the Lambda timeouts), from the execution's history. A
    state the execution stopped in ended as the execution did (ABORTED, TIMED_OUT).
    """
    stages, retries, timeouts, current = [], 0, 0, None
    for event in history:
        kind, at = event["type"], event["timestamp"]
        if kind.endswith("StateEntered") and not kind.startswith("Choice"):
            state = kind.removesuffix("StateEntered")
            final = state in ("Succeed", "Fail")
            current = {
                "name": event["stateEnteredEventDetails"]["name"],
                "entered": at,
                "exited": at if final else None,
                "attempts": 0,
                "ended": state.upper() if final else None,
            }
            stages.append(current)
        elif current is None:
            continue
        elif kind == "LambdaFunctionScheduled":
            current["attempts"] += 1
        elif kind in ("LambdaFunctionFailed", "LambdaFunctionTimedOut"):
            details = event.get("lambdaFunctionFailedEventDetails") or {}
            timeouts += kind.endswith("TimedOut") or details.get("error") == "Sandbox.Timedout"
        elif kind in ("MapRunFailed", "TaskStateAborted", "MapStateAborted"):
            current["ended"] = "FAILED" if kind == "MapRunFailed" else "ABORTED"
        elif kind.endswith("StateExited") and current["exited"] is None:
            current["exited"], current["ended"] = at, current["ended"] or "DONE"
    for stage in stages:
        retries += max(stage["attempts"] - 1, 0)
        if stage["exited"] is None and execution.get("stopDate"):
            stage["exited"], stage["ended"] = execution["stopDate"], execution["status"]
        if stage["exited"]:
            stage["seconds"] = (stage["exited"] - stage["entered"]).total_seconds()
        else:
            stage["seconds"] = None
    return stages, retries, timeouts


# Errors of the Lambda platform or Step Functions; the pipeline's own exceptions have their
# stage_failed line
_PLATFORM = ("Sandbox.", "Runtime.", "Lambda.", "States.")


def _failures(history: list, events: list, tries: list) -> list:
    """
    (time, what, error) of each failure: the execution's history events (a failed Lambda attempt
    only when the Lambda platform failed it, since its stage_failed line has the rest), its
    failure lines, and its Map batches' attempts that the Lambda platform failed (a timeout, out
    of memory).
    """
    found = []
    for event in history:
        kind = event["type"]
        details = next((v for k, v in event.items() if k.endswith("EventDetails")), {}) or {}
        error = details.get("error") or ""
        if not kind.endswith(("Failed", "TimedOut", "Aborted")) or kind == "MapStateFailed":
            continue
        if kind.startswith("LambdaFunction") and not error.startswith(_PLATFORM):
            continue
        cause = render.error_message(details.get("cause"))
        found.append((event["timestamp"], kind, ": ".join(filter(None, (error, cause))) or kind))
    for line in events:
        failed_file = line["event"] == "file_sync" and line.get("status") == "ERROR"
        if line["event"] in render.FAILURE_EVENTS or failed_file:
            found.append((line["time"], line["event"], render.event_text(line)))
    for line in tries:
        details = line.get("details") or {}
        error = details.get("error") or ""
        if error.startswith(_PLATFORM) or line["type"] == "LambdaFunctionTimedOut":
            cause = render.error_message(details.get("cause"))
            what = f"Map batch {line['type']}"
            found.append((line["time"], what, ": ".join(filter(None, (error, cause)))))
    return sorted(found, key=lambda f: f[0])


# ---------------------------------------------------------------- level 3


def file_view(run_id: str, path: str, trace_id: str | None, deadline: float, reads: dict) -> dict:
    """One file of a run: its row (or its item and lines), its annotations, its error."""
    execution = _execution(run_id, reads)
    if execution is None:
        return {"runId": run_id, "path": path, "missing": True}
    record = _read_json(f"runs/{run_id}/outcome.json", reads)
    sidecar = _sidecar_key(run_id, execution, reads)
    prefix = record["prefix"] if record else sidecar[: sidecar.rfind("/") + 1]
    row = next((r for r in record["rows"] if r["relativePath"] == path), None) if record else None
    item = None
    if record is None:
        items = _read_json(f"runs/{run_id}/items.json", reads) or []
        item = next((i for i in items if i["relativePath"] == path), None)
    lines, complete = [], True
    if row is None or row["status"] == "ERROR":
        start, stop = _window(execution)
        text = file_lines(run_id, registered=row is None)
        result = _queries({"file": ([SYNC_LOGS], start, stop, text)}, deadline, reads)["file"]
        complete = result["complete"]
        lines = [line for line in map(_line, result["rows"]) if line.get("key") == prefix + path]
    return {
        "runId": run_id,
        "path": path,
        "key": prefix + path,
        "bucket": record["bucket"] if record else None,
        "record": record,
        "row": row,
        "item": item,
        "lines": lines,
        "complete": complete,
        "traceId": trace_id,
        "telemetry": bool(SPANS),
    }


# ---------------------------------------------------------------- AWS reads


def _execution(run_id: str, reads: dict) -> dict | None:
    arn = f"{STATE_MACHINE_ARN.replace(':stateMachine:', ':execution:')}:{run_id}"
    reads["aws"] += 1
    try:
        return sfn.describe_execution(executionArn=arn)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ExecutionDoesNotExist":
            raise
        return None


def _history(arn: str, reads: dict) -> list:
    events = []
    for page in sfn.get_paginator("get_execution_history").paginate(
        executionArn=arn, includeExecutionData=False, PaginationConfig={"PageSize": 1000}
    ):
        reads["aws"] += 1
        events += page["events"]
    return events


def _map_run(event: dict) -> str:
    return (event.get("mapRunStartedEventDetails") or {}).get("mapRunArn", "")


def _window(execution: dict) -> tuple[datetime, datetime]:
    """The run's start to its stop (now, while it runs)."""
    return execution["startDate"], execution.get("stopDate") or datetime.now(timezone.utc)


def _read_json(key: str, reads: dict):
    """An object of the results bucket as JSON; None if there is none."""
    reads["s3"] += 1
    try:
        return json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchKey":
            raise
        return None


def _queries(specs: dict, deadline: float, reads: dict) -> dict:
    """
    {name: {"rows", "complete"}} of each Logs Insights query, (log groups, start, end, text), all
    run at once; any still running at the deadline is stopped and marked incomplete.
    """
    started = {
        name: logs.start_query(
            logGroupNames=groups,
            startTime=int(start.timestamp()) - 1,
            endTime=int(end.timestamp()) + 1,
            queryString=text,
            limit=10000,
        )["queryId"]
        for name, (groups, start, end, text) in specs.items()
    }
    reads["queries"] += len(started)
    results = {}
    while started:
        for name, query_id in list(started.items()):
            response = logs.get_query_results(queryId=query_id)
            if response["status"] not in ("Scheduled", "Running"):
                reads["scanned"] += response.get("statistics", {}).get("bytesScanned", 0)
                results[name] = {
                    "rows": [{f["field"]: f["value"] for f in row} for row in response["results"]],
                    "complete": response["status"] == "Complete",
                }
                del started[name]
        if started and time.monotonic() > deadline:
            for name, query_id in started.items():
                logs.stop_query(queryId=query_id)
                results[name] = {"rows": [], "complete": False}
            break
        if started:
            time.sleep(0.4)
    return results


def _line(row: dict) -> dict:
    """A Logs Insights row's line: its JSON object, with its time and its level, if it has one."""
    level, found = _json(row.get("@message", ""))
    return {**(found or {}), "time": _timestamp(row.get("@timestamp")), "level": level}


def _json(message: str) -> tuple[str | None, dict | None]:
    """
    (the level, the JSON object) of a log line: a Lambda's "[LEVEL]\\t<time>\\t<request>\\t{...}",
    maybe a traceback after it; a printed {...}; or a Step Functions event.
    """
    level = re.match(r"\[([A-Z]+)\]", message)
    begin = message.find("{")
    if begin < 0:
        return level and level[1], None
    try:
        found, _ = json.JSONDecoder().raw_decode(message, begin)
    except ValueError:
        return level and level[1], None
    return level and level[1], found if isinstance(found, dict) else None


def _timestamp(value: str | None) -> datetime | None:
    """A Logs Insights @timestamp, "2026-12-10 00:12:48.320", in UTC."""
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def _number(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0
