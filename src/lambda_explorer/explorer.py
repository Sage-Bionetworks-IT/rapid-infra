"""
The run explorer: the Lambda of a CloudWatch dashboard's custom widget, which returns HTML
(render.py). A link from level 1 to level 2 is a cwdb-action call to this same function:

    {"view": "runs", "folder"?, "batch"?, "outcome"?}   every run in the widget's time range
    {"view": "run", "run_id"}                            one run

Input:  those params, and widgetContext: the widget's time range, time zone and form (forms.all)
Output: the widget's HTML

It reads Step Functions (ListExecutions, DescribeExecution, and GetExecutionHistory without any
state's input or output), runs/<run_id>/outcome.json (finalize.write_outcome), and Logs Insights:
for level 1, one query of Finalize's run_finalized lines; for level 2, over the run's start to
its stop only, the run's own lines (run_lines) and its Synapse 429s and 5xx (run_calls). Level 2
links the run's trace, whose ID its outcome.json gives. It never reads Synapse and caches nothing.
Each query is stopped after QUERY_SECONDS, and a stopped one is shown as incomplete. A run ID goes
into a query only if it has an execution name's form (RUN_ID), and a path never does.
"""

import json
import os
import posixpath
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

import render

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]
FINALIZE_LOGS = os.environ["FINALIZE_LOG_GROUP"]
# The log groups of the five Lambdas whose lines name a run
RUN_LOGS = os.environ["RUN_LOG_GROUPS"].split(",")
REGION = STATE_MACHINE_ARN.split(":")[3]

sfn = boto3.client("stepfunctions")
logs = boto3.client("logs")
s3 = boto3.client("s3")

# An execution name's form: only a run ID of this form goes in a query
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
# A W3C trace ID, which X-Ray writes 1-<its first 8 digits>-<the other 24>
TRACE_ID = re.compile(r"[0-9a-f]{32}")
QUERY_SECONDS = 40
# Level 1 lists at most this many executions, newest first
MAX_EXECUTIONS = 2000
# Level 1 reads at most this many outcome.json objects, and describes at most this many busy runs
MAX_RECORDS = 50
# A run's lines may still be reaching Logs Insights while it runs, and this long after it stops
LOG_DELAY = timedelta(minutes=5)
FINALIZED = 'filter event = "run_finalized"\n| fields @message\n| limit 10000'


def run_lines(run_id: str) -> str:
    """The run's own lines, its warnings and errors, but its registered files'."""
    return (
        f'filter run_id = "{run_id}" and (@message like /\\[(ERROR|WARNING)\\]/'
        ' or (ispresent(event) and (event != "file_sync" or status != "REGISTERED")))'
        "\n| fields @timestamp, @message\n| sort @timestamp asc\n| limit 10000"
    )


def run_calls(run_id: str) -> str:
    """Per Lambda request: its lines that name the run, and its Synapse calls' 429s and 5xx."""
    return (
        f'filter run_id = "{run_id}"'
        ' or @message like /HTTP Request: .*"HTTP\\/[0-9.]+ (429|5[0-9]{2}) /\n'
        '| parse @message /"HTTP\\/[0-9.]+ (?<code>[0-9]{3}) /\n'
        f'| stats sum(run_id = "{run_id}") as mine, sum(code = "429") as throttled,'
        " sum(code like /^5/) as failed by @requestId\n| limit 10000"
    )


def handler(event, context):
    widget = event.get("widgetContext") or {}
    form = (widget.get("forms") or {}).get("all") or {}
    # The form's filters once applied, else the params', which each link carries
    source = form if any(key in form for key in render.FILTERS) else event
    filters = {key: str(source.get(key) or "")[:200] for key in render.FILTERS}
    offset = timedelta(minutes=(widget.get("timezone") or {}).get("offsetInMinutes") or 0)
    page = render.Page(context.invoked_function_arn, timezone(offset), filters)
    seconds = min(QUERY_SECONDS, context.get_remaining_time_in_millis() / 1000 - 10)
    deadline = time.monotonic() + seconds
    run_id = event.get("run_id")
    if event.get("view") == "run" and not (isinstance(run_id, str) and RUN_ID.fullmatch(run_id)):
        return page.html(page.message("Not a run ID", "A run ID is its execution's name."))
    if event.get("view") == "run":
        return page.html(page.run(run_view(run_id, deadline)))
    # The widget's time range, zoomed in if it is, else the last day
    window = widget.get("timeRange") or {}
    window = window.get("zoom") or window
    end = window.get("end") or time.time() * 1000
    start, end = (
        datetime.fromtimestamp(ms / 1000, timezone.utc)
        for ms in (window.get("start") or end - 864e5, end)
    )
    runs = runs_view(start, end, deadline)
    passed = [(run, matches(run, filters)) for run in runs]
    shown = [run for run, passes in passed if passes]
    pending = [run for run, passes in passed if passes is None]
    return page.html(page.runs(shown, len(runs), start, end, pending))


def runs_view(start: datetime, end: datetime, deadline: float) -> list:
    """Each execution started in the range, newest first, with its run_finalized line's details."""
    executions = []
    pages = sfn.get_paginator("list_executions").paginate(
        stateMachineArn=STATE_MACHINE_ARN, PaginationConfig={"PageSize": 1000}
    )
    for listing in pages:
        found = listing["executions"]
        executions += [e for e in found if start <= e["startDate"] <= end]
        if not found or found[-1]["startDate"] < start or len(executions) >= MAX_EXECUTIONS:
            break
    executions, finalized = executions[:MAX_EXECUTIONS], {}
    if executions:
        # A run's line is logged when it stops, which may be after the range ends
        last = max(e.get("stopDate") or datetime.now(timezone.utc) for e in executions)
        query = ([FINALIZE_LOGS], start, max(end, last), FINALIZED)
        for row in _queries({"runs": query}, deadline)["runs"]["rows"]:
            line = _json(row.get("@message", "")) or {}
            finalized[line.get("run_id")] = line
    # Finalize writes outcome.json before its line, and a run that succeeded or failed stops
    # after Finalize, so such a run without a line gets its outcome.json's details, or {} when it
    # has none. Any other run's details are not known (None).
    done = ("SUCCEEDED", "FAILED")
    unread = [e["name"] for e in executions if e["name"] not in finalized and e["status"] in done]
    for run_id in unread[:MAX_RECORDS]:
        if time.monotonic() > deadline:
            break
        record = _read_json(f"runs/{run_id}/outcome.json")
        finalized[run_id] = _finalized(record) if record else {}
    runs = [_summary(e, finalized.get(e["name"])) for e in executions]
    # Finalize records nothing for a busy run, so its folder is from its input, the sidecar's S3
    # event, which only DescribeExecution returns
    for run in [run for run in runs if run["state"] == "BUSY"][:MAX_RECORDS]:
        if time.monotonic() > deadline:
            break
        detail = json.loads((_execution(run["run_id"]) or {}).get("input") or "{}")
        key = (detail.get("object") or {}).get("key", "")
        run.update(
            bucket=(detail.get("bucket") or {}).get("name"), prefix=key[: key.rfind("/") + 1]
        )
        # A batch's folder is <source_id>/<batchId>/
        run["batch_id"] = run["prefix"].rstrip("/").rpartition("/")[2] or None
    return runs


def _split(record: dict) -> tuple[dict | None, list]:
    """(the sidecar's own row, else None; the data files' rows) of an outcome.json."""
    own = posixpath.basename(record["sidecar_key"])
    sidecar = next((row for row in record["rows"] if row["relativePath"] == own), None)
    return sidecar, [row for row in record["rows"] if row["relativePath"] != own]


def _finalized(record: dict) -> dict:
    """What a run's run_finalized line says (finalize.run_metrics), from its outcome.json."""
    sidecar, files = _split(record)
    return {
        **{k: record[k] for k in ("bucket", "prefix", "batch_id", "rejected", "uploader")},
        "Outcome": record["outcome"],
        "sidecar_status": sidecar and sidecar["status"],
        "Files": len(files),
        **Counter(row["status"] for row in files),
    }


def _summary(execution: dict, line: dict | None) -> dict:
    """A level 1 row: line is its run_finalized line, {} when there is none, None if not known."""
    found, started, stopped = line or {}, execution["startDate"], execution.get("stopDate")
    files, registered, errors = (_number(found.get(k)) for k in ("Files", "REGISTERED", "ERROR"))
    counts = (registered, files - registered - errors, errors) if "Files" in found else [None] * 3
    known = ("rejected", "bucket", "prefix", "batch_id", "uploader", "sidecar_status")
    return {
        "run_id": execution["name"],
        "started": started,
        "seconds": stopped and (stopped - started).total_seconds(),
        "state": _state(execution["status"], line),
        # A run's details are pending while it runs, and until its line or outcome.json is read
        "pending": line is None and execution["status"] in ("RUNNING", "SUCCEEDED", "FAILED"),
        **{key: found.get(key) for key in known},
        **dict(zip(("registered", "findings", "errors"), counts)),
    }


def _state(status: str, line: dict | None) -> str | None:
    """
    A run's outcome, else its execution's status. A run that succeeded without one is BUSY (line
    {}: only BatchBusy ends a run so), or not known yet (line None).
    """
    if line and line.get("Outcome") in render.OUTCOMES:
        return line["Outcome"]
    if status == "SUCCEEDED":
        return None if line is None else "BUSY"
    return status if status in render.STATES else "FAILED"


def matches(run: dict, filters: dict) -> bool | None:
    """
    Whether a level 1 row passes the filters: folder and batch as case-insensitive substrings,
    outcome as the state. None when it may pass once its pending details arrive.
    """
    folder, batch, wanted = (filters[key].strip() for key in render.FILTERS)
    checks = []
    if folder:
        checks.append(folder.lower() in f"{run['bucket'] or ''}/{run['prefix'] or ''}".lower())
    if batch:
        checks.append(batch.lower() in (run["batch_id"] or "").lower())
    if wanted == "REJECTED":
        checks.append(bool(run["rejected"]))
    checks = [None if run["pending"] else check for check in checks]
    if wanted and wanted != "REJECTED":
        # A state that is not known yet is that of an execution that succeeded
        succeeded = ("SUCCEEDED", "SUCCEEDED_WITH_FINDINGS", "BUSY")
        unknown = run["state"] is None and wanted in succeeded
        checks.append(None if unknown else run["state"] == wanted)
    return False if False in checks else None if None in checks else True


def run_view(run_id: str, deadline: float) -> dict:
    """Level 2's run: its execution, its history, its outcome.json, and its lines."""
    execution = _execution(run_id)
    if execution is None:
        return {"run_id": run_id, "missing": True}
    pages = sfn.get_paginator("get_execution_history").paginate(
        executionArn=execution["executionArn"], includeExecutionData=False
    )
    history = [event for page in pages for event in page["events"]]
    record = _read_json(f"runs/{run_id}/outcome.json") or {}
    start = execution["startDate"]
    stop = execution.get("stopDate") or datetime.now(timezone.utc)
    specs = {"lines": (RUN_LOGS, start, stop, run_lines(run_id))}
    specs["calls"] = (RUN_LOGS, start, stop, run_calls(run_id))
    results = _queries(specs, deadline)
    events = [line for line in map(_line, results["lines"]["rows"]) if "event" in line]
    sidecar, rows = _split(record) if record else (None, [])
    stages, retries, timeouts = _stages(history, execution)
    trace_id = record.get("trace_id") or ""
    console = f"https://{REGION}.console.aws.amazon.com/cloudwatch/home?region={REGION}"
    # The run's requests: each with a line that names the run; a printed line has no request
    calls = [r for r in results["calls"]["rows"] if r.get("@requestId") and _number(r.get("mine"))]
    return {
        **{key: execution.get(key) for key in ("status", "error", "cause")},
        "run_id": run_id,
        "state": record.get("outcome") or _state(execution["status"], {}),
        "arriving": datetime.now(timezone.utc) - stop < LOG_DELAY,
        "record": record,
        "rows": rows,
        "sidecar": sidecar,
        # A rejected batch's sidecar row has every issue
        "issues": sidecar["message"].split("; ") if record.get("rejected") and sidecar else [],
        "counts": Counter(row["status"] for row in rows),
        "events": events,
        "stages": stages,
        "failures": _failures(history, events),
        "retries": retries,
        # Finalize logs each Map batch that failed every attempt
        "batches_failed": sum(line["event"] == "batch_failed" for line in events),
        "timeouts": timeouts,
        "throttled": sum(_number(row.get("throttled")) for row in calls),
        "server_errors": sum(_number(row.get("failed")) for row in calls),
        "incomplete": [name for name, result in results.items() if not result["complete"]],
        # The run's trace (src/telemetry.py) in CloudWatch's console
        "trace_url": TRACE_ID.fullmatch(trace_id)
        and f"{console}#xray:traces/1-{trace_id[:8]}-{trace_id[8:]}",
    }


def _stages(history: list, execution: dict) -> tuple[list, int, int]:
    """
    (each state but the Choice states, with when it was entered, its seconds, attempts and how it
    ended; the retries; the Lambda timeouts). A state the run stopped in ended as the run did.
    """
    stages, timeouts, current = [], 0, None
    for event in history:
        kind, at = event["type"], event["timestamp"]
        if kind.endswith("StateEntered") and not kind.startswith("Choice"):
            name = event["stateEnteredEventDetails"]["name"]
            current = {"name": name, "entered": at, "exited": None, "attempts": 0, "ended": None}
            if kind in ("SucceedStateEntered", "FailStateEntered"):
                current.update(exited=at, ended=kind.removesuffix("StateEntered").upper())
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
        if stage["exited"] is None and execution.get("stopDate"):
            stage["exited"], stage["ended"] = execution["stopDate"], execution["status"]
        stage["seconds"] = stage["exited"] and (stage["exited"] - stage["entered"]).total_seconds()
    return stages, sum(max(stage["attempts"] - 1, 0) for stage in stages), timeouts


def _failures(history: list, events: list) -> list:
    """(time, what, error) of each failed event of the run's history, and its failure lines."""
    found = []
    for event in history:
        kind = event["type"]
        if kind.endswith(("Failed", "TimedOut", "Aborted")) and kind != "MapStateFailed":
            details = next((v for k, v in event.items() if k.endswith("EventDetails")), {}) or {}
            found.append((event["timestamp"], kind, render.error_text(details) or kind))
    for line in events:
        failed_file = line["event"] == "file_sync" and line.get("status") == "ERROR"
        if line["event"] in render.FAILURE_EVENTS or failed_file:
            found.append((line["time"], line["event"], render.event_text(line)))
    return sorted(found, key=lambda failure: failure[0])


def _execution(run_id: str) -> dict | None:
    arn = f"{STATE_MACHINE_ARN.replace(':stateMachine:', ':execution:')}:{run_id}"
    try:
        return sfn.describe_execution(executionArn=arn)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ExecutionDoesNotExist":
            raise
        return None


def _read_json(key: str):
    """An object of the results bucket as JSON; None if there is none."""
    try:
        return json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchKey":
            raise
        return None


def _queries(specs: dict, deadline: float) -> dict:
    """
    {name: {"rows", "complete"}} of each Logs Insights query, (log groups, start, end, text), all
    run at once; any still running at the deadline is stopped, incomplete.
    """
    started = {}
    for name, (groups, start, end, text) in specs.items():
        window = {"startTime": int(start.timestamp()) - 1, "endTime": int(end.timestamp()) + 1}
        query = logs.start_query(logGroupNames=groups, queryString=text, limit=10000, **window)
        started[name] = query["queryId"]
    results = {}
    while started:
        for name, query_id in list(started.items()):
            response = logs.get_query_results(queryId=query_id)
            if response["status"] not in ("Scheduled", "Running"):
                rows = [{f["field"]: f["value"] for f in row} for row in response["results"]]
                results[name] = {"rows": rows, "complete": response["status"] == "Complete"}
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
    """A Logs Insights row's line: its JSON object, with its time."""
    at = row.get("@timestamp")
    at = at and datetime.fromisoformat(at).replace(tzinfo=timezone.utc)
    return {**(_json(row.get("@message", "")) or {}), "time": at}


def _json(message: str) -> dict | None:
    """
    The JSON object of a log line: a Lambda's "[LEVEL]\\t<time>\\t<request>\\t{...}", maybe a
    traceback after it; a printed {...}; or a Step Functions event.
    """
    try:
        found = json.JSONDecoder().raw_decode(message, message.index("{"))[0]
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def _number(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0
