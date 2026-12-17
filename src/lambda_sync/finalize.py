"""
Last step of every sync run that Prepare did not find busy: the receipt's rows completed with
each file's result, the run's provenance activity deleted when no file is linked to it, the
run's report published to Synapse with a message about it (report.py), its outcome in
runs/<run ID>/outcome.json, and the batch's lock released.

Input:  the run's state: Prepare's run context, "storage" from ResolveStorage, "uploader" from
        WaitForSubmitter, and "error" ({"Error", "Cause"}) when a later step failed and was
        caught
Output: {"outcome": "SUCCEEDED" | "SUCCEEDED_WITH_FINDINGS" | "FAILED"}, and a FAILED run's
        "cause" (failure_cause), which the Fail state gives

Every run with storage, rejected and failed ones included, publishes its report, signed in as the
bucket's service account. A run without storage (ResolveStorage failed) has no project to report
to, and an error while publishing is logged: either run is FAILED, and still writes outcome.json
and releases the lock. outcome.json is for the run explorer: no run reads an earlier run's.

The lock is deleted only while it names this run. Reading it, then deleting it, races no other
run: Prepare takes a lock over only once its holder is not running, and this run is running
until Finalize returns.

Last, the run's run_finalized line (run_metrics) gives CloudWatch the run's metrics, and the run
explorer its list of runs.
"""

import json
import logging
import os
import posixpath
import time
from collections import Counter
from datetime import datetime

import boto3
from synapseclient.core.async_utils import wrap_async_to_sync

import report
import telemetry
from sync import _reset, error_text, sign_in

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup()

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]
# rapid-<env>/intake
METRICS_NAMESPACE = os.environ["METRICS_NAMESPACE"]

NOT_PROCESSED = {"status": "ERROR", "message": "not processed"}


@telemetry.traced("finalize")
def handler(event, _context):
    try:
        rows, failed_batches = report_rows(event)
        failed = "error" in event
        published, report_error = None, "the run has no storage: ResolveStorage failed"
        if "storage" in event:
            published, report_error = _publish(event, rows, failed=failed)
        result = {
            "outcome": outcome(rows, rejected=event["rejected"], failed=failed or not published)
        }
        if result["outcome"] == "FAILED":
            result["cause"] = failure_cause(event, rows, failed_batches, report_error)
        write_outcome(event, rows, result, published)
    finally:
        release_lock(event["bucket"], event["prefix"], event["execution_arn"])
    # Printed, not logged: CloudWatch takes metrics only from a log event that is all JSON
    print(json.dumps(run_metrics(event, rows, result["outcome"], len(failed_batches))), flush=True)
    return result


def failure_cause(event: dict, rows: list, failed_batches: list, report_error: str | None) -> str:
    """
    Why the run FAILED, each part at most 300 characters: the caught step's error, the failed
    Map batches and the first one's error, the ERROR rows' 3 most common messages, the failed
    files' 3 most common errors, and why the report was not published.
    """
    parts = []
    if "error" in event:
        parts.append(f"{event['error']['Error']}: {_error_message(event['error'].get('Cause'))}")
    if failed_batches:
        parts.append(f"{len(failed_batches)} Map batches failed: {failed_batches[0]}")
    messages = Counter(row.get("message") for row in rows if row["status"] == "ERROR")
    if messages:
        top = "; ".join(str(message) for message, _ in messages.most_common(3))
        parts.append(f"{messages.total()} files ERROR: {top}")
    parts += [
        text for text, _ in Counter(r["error"] for r in rows if r.get("error")).most_common(3)
    ]
    if report_error:
        parts.append(f"report not published: {report_error}")
    return "; ".join(part[:300] for part in parts)


def _error_message(cause) -> str:
    """A Lambda error's errorMessage, from its Cause (JSON text); else the Cause itself."""
    try:
        return json.loads(cause)["errorMessage"]
    except (TypeError, ValueError, KeyError):
        return str(cause)


def run_metrics(event: dict, rows: list, run_outcome: str, batches_failed: int) -> dict:
    """
    The run_finalized line, in CloudWatch's embedded metric format: in METRICS_NAMESPACE, Runs
    (1) by Outcome, and Files (every row but the sidecar's own), DurationSeconds (since the
    execution started), BatchesFailed (the Map's) and a count of those files per status. The
    run's bucket, prefix, batch_id, rejected, uploader and sidecar_status (the status of the
    sidecar's own row, if it has one) are properties of the line, not dimensions.
    """
    now = time.time()
    sidecar = posixpath.basename(event["sidecar_key"])
    files = [row for row in rows if row["relativePath"] != sidecar]
    metrics = {
        "Files": len(files),
        "DurationSeconds": round(now - datetime.fromisoformat(event["start_time"]).timestamp(), 3),
        "BatchesFailed": batches_failed,
        **Counter(row["status"] for row in files),
    }
    return {
        "_aws": {
            "Timestamp": int(now * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": METRICS_NAMESPACE,
                    "Dimensions": [["Outcome"]],
                    "Metrics": [{"Name": "Runs", "Unit": "Count"}],
                },
                {
                    "Namespace": METRICS_NAMESPACE,
                    "Dimensions": [[]],
                    "Metrics": [
                        {"Name": name, "Unit": "Seconds" if name == "DurationSeconds" else "Count"}
                        for name in metrics
                    ],
                },
            ],
        },
        "event": "run_finalized",
        **{k: event[k] for k in ("run_id", "bucket", "prefix", "batch_id", "rejected")},
        "uploader": uploader(event),
        "sidecar_status": next((r["status"] for r in rows if r["relativePath"] == sidecar), None),
        "Outcome": run_outcome,
        "Runs": 1,
        **metrics,
    }


def uploader(event: dict) -> str:
    """
    How the run's uploader was decided: NOT_CHECKED (WaitForSubmitter did not run), SYNAPSE_STS
    (a Synapse upload session), OTHER_CREDENTIALS (CloudTrail's record names no Synapse user) or
    NO_RECORD (CloudTrail's record did not come in time).
    """
    if "uploader" not in event:
        return "NOT_CHECKED"
    if event["uploader"]["submitted_by"]:
        return "SYNAPSE_STS"
    return "OTHER_CREDENTIALS" if event["uploader"]["recorded"] else "NO_RECORD"


def report_rows(event: dict) -> tuple[list, list]:
    """
    (rows, the failed Map batches' errors). The rows are the receipt's, each file to register
    completed with its result from Sync: REGISTERED or ERROR, with its message and entityId, and
    a failed file's error. A file with no result, whose batch never ran, is ERROR "not processed".
    """
    rows = json.loads(_read(event["receipt_key"]))["rows"]
    results, failed_batches = map_results(event["results_prefix"], event["run_id"])
    for row in rows:
        if row["status"] is None:
            row.update(results.get(event["prefix"] + row["relativePath"], NOT_PROCESSED))
    if "uploader" in event and event["uploader"]["submitted_by"] is None:
        sidecar = posixpath.basename(event["sidecar_key"])
        message = "CloudTrail names no Synapse user as the uploader of the sidecar"
        rows.insert(0, {"relativePath": sidecar, "status": "UPLOADER_UNKNOWN", "message": message})
    return rows, failed_batches


def _publish(event: dict, rows: list, *, failed: bool) -> tuple[dict | None, str | None]:
    """
    Delete the run's activity if no file is linked to it, then publish the report and message
    its outcome: (what was published, None), or (None, the error's text) after an error, which
    is logged.
    """
    try:
        syn = sign_in(event["pat_secret"])
        if activity_id := event["storage"]["activity_id"]:
            delete_unused_activity(syn, activity_id)
        record_set = report.store_report(syn, event, rows)
        run_outcome = outcome(rows, rejected=event["rejected"], failed=failed)
        recipients = report.send_message(syn, event, run_outcome, record_set.id)
    except Exception as e:
        _reset()
        logger.exception(json.dumps({"event": "report_failed", "run_id": event["run_id"]}))
        return None, error_text(e)
    published = {"record_set_id": record_set.id, "record_set_version": record_set.version_number}
    logger.info(
        json.dumps(
            {
                "event": "report_published",
                "run_id": event["run_id"],
                **published,
                "recipients": recipients,
            }
        )
    )
    return published, None


def write_outcome(event: dict, rows: list, result: dict, published: dict | None) -> None:
    """
    runs/<run ID>/outcome.json in the results bucket, which the run explorer reads: the report's
    rows, each failed file's with its error, which the report leaves out.
    """
    record = {
        **{k: event[k] for k in ("run_id", "bucket", "prefix", "sidecar_key", "batch_id")},
        "rejected": event["rejected"],
        "outcome": result["outcome"],
        "cause": result.get("cause"),
        "uploader": uploader(event),
        "submitted_by": event.get("uploader", {}).get("submitted_by"),
        "activity_id": event.get("storage", {}).get("activity_id"),
        # A traceparent is 00-<trace ID>-<span ID>-<flags>
        "trace_id": event["traceparent"].split("-")[1] if event.get("traceparent") else None,
        "published": published,
        "rows": rows,
    }
    s3.put_object(
        Bucket=RESULTS_BUCKET,
        Key=f"runs/{event['run_id']}/outcome.json",
        Body=json.dumps(record).encode(),
        ContentType="application/json",
    )


def delete_unused_activity(syn, activity_id: str) -> None:
    """
    Delete the run's provenance activity when Synapse links no file to it: every file was
    unchanged, or none was written.
    """
    generated = wrap_async_to_sync(syn.rest_get_async(f"/activity/{activity_id}/generated?limit=1"))
    if not generated["results"]:
        wrap_async_to_sync(syn.rest_delete_async(f"/activity/{activity_id}"))


def map_results(prefix: str, run_id: str) -> tuple[dict, list]:
    """
    ({key: result}, ["<Error>: <errorMessage>" of each FAILED batch]) from the result files of
    the Map Run under prefix/: Sync's result of each file of a SUCCEEDED batch, and ERROR
    "indexing failed (<the batch's Error>)" for each file of a FAILED one (failed, timed out or
    aborted), whose Cause is logged, not reported. A Map Run that failed may have written no
    manifest, and then no file has a result.
    """
    listing = s3.list_objects_v2(Bucket=RESULTS_BUCKET, Prefix=f"{prefix}/")
    manifests = [
        o["Key"] for o in listing.get("Contents", []) if o["Key"].endswith("/manifest.json")
    ]
    results, failed = {}, []
    for manifest in manifests:
        files = json.loads(_read(manifest))["ResultFiles"]
        # Each batch's Input and Output are JSON text
        for batch in _records(files.get("SUCCEEDED", [])):
            results |= {r["key"]: r for r in json.loads(batch["Output"])["results"]}
        for batch in _records(files.get("FAILED", [])):
            error, cause = batch.get("Error"), batch.get("Cause")
            items = json.loads(batch["Input"])["Items"]
            logger.warning(
                json.dumps(
                    {
                        "event": "batch_failed",
                        "run_id": run_id,
                        "error": error,
                        "cause": cause,
                        "files": len(items),
                        "first_key": items[0]["key"],
                    }
                )
            )
            failed.append(f"{error}: {_error_message(cause)}")
            for item in items:
                results[item["key"]] = {"status": "ERROR", "message": f"indexing failed ({error})"}
    return results, failed


def _records(result_files: list):
    for result_file in result_files:
        yield from json.loads(_read(result_file["Key"]))


def _read(key: str) -> bytes:
    return s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read()


def outcome(rows: list, *, rejected: bool, failed: bool) -> str:
    """
    FAILED: a step failed, or a file failed in a batch that was not rejected.
    SUCCEEDED_WITH_FINDINGS: the sidecar was rejected, or a file has a finding.
    SUCCEEDED: every file qualified, and was registered.
    """
    statuses = {row["status"] for row in rows}
    if failed or ("ERROR" in statuses and not rejected):
        return "FAILED"
    if rejected or statuses - {None, "REGISTERED"}:
        return "SUCCEEDED_WITH_FINDINGS"
    return "SUCCEEDED"


def release_lock(bucket: str, prefix: str, execution_arn: str) -> None:
    # The lock's key, as prepare.lock_key() makes it
    key = f"locks/{bucket}/{prefix}lock.json"
    try:
        held = json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
    except s3.exceptions.NoSuchKey:
        return
    if held["execution_arn"] == execution_arn:
        s3.delete_object(Bucket=RESULTS_BUCKET, Key=key)
