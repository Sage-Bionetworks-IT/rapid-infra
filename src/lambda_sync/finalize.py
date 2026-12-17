"""
Last step of every sync run that Prepare did not find busy: the receipt's rows completed with
each file's result, the run's provenance activity deleted when no file is linked to it, the
run's report published to Synapse with a message about it (report.py), its outcome in
runs/<run ID>/outcome.json, and the batch's lock released.

Input:  the run's state: Prepare's run context, "storage" from ResolveStorage, "uploader" from
        WaitForSubmitter, and "error" ({"Error", "Cause"}) when a later step failed and was
        caught
Output: {"outcome": "SUCCEEDED" | "SUCCEEDED_WITH_FINDINGS" | "FAILED"}

Every run with storage, rejected and failed ones included, publishes its report, signed in as the
bucket's service account. A run without storage (ResolveStorage failed) has no project to report
to, and an error while publishing is logged: either run is FAILED, and still writes outcome.json
and releases the lock. outcome.json is for the run explorer: no run reads an earlier run's.

The lock is deleted only while it names this run. Reading it, then deleting it, races no other
run: Prepare takes a lock over only once its holder is not running, and this run is running
until Finalize returns.
"""

import json
import logging
import os
import posixpath

import boto3
from synapseclient.core.async_utils import wrap_async_to_sync

import report
from sync import _reset, sign_in

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]


NOT_PROCESSED = {"status": "ERROR", "message": "not processed"}


def handler(event, _context):
    try:
        rows = report_rows(event)
        failed = "error" in event
        published = _publish(event, rows, failed=failed) if "storage" in event else None
        result = {
            "outcome": outcome(rows, rejected=event["rejected"], failed=failed or published is None)
        }
        write_outcome(event, rows, result["outcome"], published)
    finally:
        release_lock(event["bucket"], event["prefix"], event["execution_arn"])
    logger.info(json.dumps({"event": "run_finalized", "run_id": event["run_id"], **result}))
    return result


def report_rows(event: dict) -> list:
    """
    The receipt's rows, each file to register completed with its result from Sync: REGISTERED
    or ERROR, with its message and entityId. A file with no result, whose batch never ran, is
    ERROR "not processed".
    """
    rows = json.loads(_read(event["receipt_key"]))["rows"]
    results = map_results(event["results_prefix"])
    for row in rows:
        if row["status"] is None:
            row.update(results.get(event["prefix"] + row["relativePath"], NOT_PROCESSED))
    if "uploader" in event and event["uploader"]["submitted_by"] is None:
        sidecar = posixpath.basename(event["sidecar_key"])
        message = "CloudTrail names no Synapse user as the uploader of the sidecar"
        rows.insert(0, {"relativePath": sidecar, "status": "UPLOADER_UNKNOWN", "message": message})
    return rows


def _publish(event: dict, rows: list, *, failed: bool) -> dict | None:
    """
    Delete the run's activity if no file is linked to it, then publish the report and message
    its outcome: what was published, or None after an error, which is logged.
    """
    try:
        syn = sign_in(event["pat_secret"])
        if activity_id := event["storage"]["activity_id"]:
            delete_unused_activity(syn, activity_id)
        record_set = report.store_report(syn, event, rows)
        run_outcome = outcome(rows, rejected=event["rejected"], failed=failed)
        recipients = report.send_message(syn, event, run_outcome, record_set.id)
    except Exception:
        _reset()
        logger.exception(json.dumps({"event": "report_failed", "run_id": event["run_id"]}))
        return None
    published = {"record_set_id": record_set.id, "record_set_version": record_set.version_number}
    logger.info(json.dumps({"event": "report_published", **published, "recipients": recipients}))
    return published


def write_outcome(event: dict, rows: list, run_outcome: str, published: dict | None) -> None:
    """runs/<run ID>/outcome.json in the results bucket, which the run explorer reads."""
    record = {
        **{k: event[k] for k in ("run_id", "bucket", "prefix", "batch_id", "rejected")},
        "outcome": run_outcome,
        "submitted_by": event.get("uploader", {}).get("submitted_by"),
        "activity_id": event.get("storage", {}).get("activity_id"),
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


def map_results(prefix: str) -> dict:
    """
    {key: result} from the result files of the Map Run under prefix/: Sync's result of each file
    of a SUCCEEDED batch, and ERROR "indexing failed (<the batch's Error>)" for each file of a
    FAILED one (failed, timed out or aborted), whose Cause is logged, not reported. A Map Run that
    failed may have written no manifest, and then no file has a result.
    """
    listing = s3.list_objects_v2(Bucket=RESULTS_BUCKET, Prefix=f"{prefix}/")
    manifests = [
        o["Key"] for o in listing.get("Contents", []) if o["Key"].endswith("/manifest.json")
    ]
    results = {}
    for manifest in manifests:
        files = json.loads(_read(manifest))["ResultFiles"]
        # Each batch's Input and Output are JSON text
        for batch in _records(files.get("SUCCEEDED", [])):
            results |= {r["key"]: r for r in json.loads(batch["Output"])["results"]}
        for batch in _records(files.get("FAILED", [])):
            error = batch.get("Error")
            logger.warning(
                json.dumps({"event": "batch_failed", "error": error, "cause": batch.get("Cause")})
            )
            for item in json.loads(batch["Input"])["Items"]:
                results[item["key"]] = {"status": "ERROR", "message": f"indexing failed ({error})"}
    return results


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
