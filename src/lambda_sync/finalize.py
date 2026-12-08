"""
Last step of every sync execution that Prepare did not turn away as busy: the report rows, the
report published to Synapse (report.py), the run's outcome, recorded in outcome.json, and the
batch's lock released.

Input:  the execution's state: Prepare's run context, "storage" (ResolveStorage's result)
        unless that failed, "submitter" (WaitForSubmitter's: {"submittedBy", "recorded"}) if
        that ran, and "error" ({"Error", "Cause"}) when a later step failed and was caught.
        A run that ResolveStorage rejected ("rejection" in its storage: another folder has
        its batchId) is rejected as Prepare would have, and its report, tasks and message are
        named after its folder (folderBatchId), so that other folder's report is untouched.
Output: {"outcome": "SUCCEEDED" | "SUCCEEDED_WITH_FINDINGS" | "FAILED"}

Every run that has storage publishes its report, logged in as the bucket's service account (the
PAT in patSecretArn), rejected and failed runs too, and deletes its provenance activity, and any
its in-place updates left, if no file is linked to it. A run without storage (ResolveStorage
failed) has no project to report to: it is FAILED. An error while publishing is logged and
fails the run, and the lock is still released.

Every run writes runs/<runId>/outcome.json to the results bucket (write_outcome): its outcome,
its rows, what it published, and how its uploader was decided.

The lock is deleted only if it still names this execution. Reading it, then deleting it, cannot
race another run: Prepare takes a lock over only when DescribeExecution says its holder is not
running, and this execution is running until Finalize returns.
"""

import json
import logging
import os

import boto3
from botocore.exceptions import ClientError
from opentelemetry import trace

import report
import telemetry
from sync import _clients, _synapse

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("finalize")

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]

NOT_PROCESSED = {"status": "ERROR", "message": "not processed"}
# A file of a rejected batch, as prepare.REJECTED marks it
REJECTED = {"status": "ERROR", "message": "not registered: the sidecar was rejected"}
# Why no submittedBy is known, by whether WaitForSubmitter found the upload's CloudTrail record
NO_SUBMITTER = {
    True: "`submittedBy` is unknown: the sidecar was not uploaded with Synapse STS credentials",
    False: "`submittedBy` is unknown: CloudTrail's record of the upload did not arrive in time",
}
# An outcome.json row's keys: the report's columns, then the row's annotations
ROW_KEYS = [*report.COLUMNS, "annotations"]


@telemetry.traced("finalize")
def handler(event, _context):
    if "rejection" in event.get("storage", {}):
        event = {**event, "rejected": True, "batchId": event["folderBatchId"]}
    try:
        rows = report_rows(event)
        failed = "error" in event
        published = _publish(event, rows, failed=failed) if "storage" in event else None
        failed = failed or ("storage" in event and published is None)
        result = {"outcome": outcome(rows, rejected=event["rejected"], failed=failed)}
        write_outcome(event, rows, result, published)
    finally:
        release_lock(event["bucket"], event["prefix"], event["executionArn"])
    trace.get_current_span().set_attributes(
        {
            "rapid.outcome": result["outcome"],
            "rapid.row_count": len(rows),
            **telemetry.status_counts(rows),
        }
    )
    logger.info(json.dumps({"event": "run_finalized", "runId": event["runId"], **result}))
    return result


@telemetry.tracer.start_as_current_span("merge results")
def report_rows(event: dict) -> list:
    """
    The receipt's rows, each that qualified (status None) completed with its file's Map
    result: REGISTERED, METADATA_MISSING or ERROR, its message, fileHandleId and entityId,
    and a METADATA_MISSING file's missingMetadata. A file without a result (its batch never
    ran, or the Map did not) is ERROR "not processed". When WaitForSubmitter found no uploader,
    the sidecar's row comes first, METADATA_MISSING, missing submittedBy, its message the cause
    (NO_SUBMITTER): a batch that WaitForSubmitter ran for was not rejected, so Prepare wrote no
    row for it.
    A batch that ResolveStorage rejected registers nothing: each row that qualified is ERROR
    not registered, as Prepare marks a batch it rejects (_reject).
    """
    saved = json.loads(_read(event["receiptKey"]))
    rows = saved["rows"]
    results = map_results(event["mapResultsPrefix"])
    rejection = event.get("storage", {}).get("rejection")
    for row in rows:
        if row["status"] is None:
            row.update(REJECTED if rejection else results.get(row["relativePath"], NOT_PROCESSED))
    if rejection:
        _reject(event, rows, saved["sidecarRow"], rejection)
    if "submitter" in event and event["submitter"]["submittedBy"] is None:
        rows.insert(
            0,
            {
                **saved["sidecarRow"],
                "status": "METADATA_MISSING",
                "missingMetadata": ["submittedBy"],
                "message": NO_SUBMITTER[event["submitter"]["recorded"]],
            },
        )
    return rows


def _reject(event: dict, rows: list, sidecar_row: dict, rejection: str) -> None:
    """
    ResolveStorage's rejection: its issue on the sidecar's row, after Prepare's issues if
    Prepare rejected the batch too, and every row with the batchId the report is named after.
    """
    sidecar = next((r for r in rows if r["relativePath"] == sidecar_row["relativePath"]), None)
    if sidecar is None:
        sidecar = {**sidecar_row, "status": "ERROR"}
        rows.insert(0, sidecar)
    sidecar["message"] = "; ".join(filter(None, (sidecar["message"], rejection)))
    for row in rows:
        row["batchId"] = event["batchId"]


def _publish(event: dict, rows: list, *, failed: bool) -> dict | None:
    """
    Add the ORPHANED rows, then publish the report and message the run's outcome: what was
    published, and the batch's Synapse folder. None if either failed: the error is logged.
    """
    secret_arn = event["patSecretArn"]
    try:
        syn = _synapse(secret_arn)
        # The run's own activity, and each one its in-place updates moved a file's version off
        for activity_id in {event["storage"].get("activityId")} | {
            row.get("previousActivityId") for row in rows
        }:
            _drop_unused_activity(syn, activity_id)
        folder_id = report.batch_folder(syn, event["storage"]["projectId"], event["prefix"])
        rows.extend(report.orphaned_rows(syn, event, folder_id, rows))
        run_outcome = outcome(rows, rejected=event["rejected"], failed=failed)
        published = {
            **report.publish(syn, event, rows, folder_id, run_outcome),
            "batchFolderId": folder_id,
        }
    except Exception as e:
        _clients.pop(secret_arn, None)
        trace.get_current_span().record_exception(e)
        logger.exception(json.dumps({"event": "report_failed", "runId": event["runId"]}))
        return None
    return published


def _drop_unused_activity(syn, activity_id: str | None) -> None:
    """
    Delete a provenance activity if Synapse links no file to it: the run's own when it
    wrote nothing (e.g. every file was unchanged), or an earlier run's once this run's
    annotation or metadata updates moved its last file off it. A failure is logged and does not
    fail the run.
    """
    if activity_id is None:
        return
    try:
        if not syn.restGET(f"/activity/{activity_id}/generated?limit=1")["results"]:
            syn.restDELETE(f"/activity/{activity_id}")
    except Exception:
        logger.exception(json.dumps({"event": "activity_delete_failed", "activityId": activity_id}))


def map_results(prefix: str) -> dict:
    """
    {relativePath: result} from the Map Run's ResultWriter files under prefix/: the sync
    Lambda's results of each SUCCEEDED batch, and ERROR "indexing failed (<the batch's Error>)"
    for each file of a FAILED (failed, timed-out or aborted) one, whose Cause is logged, not
    reported. PENDING batches never ran. A Map Run that failed may have written no manifest: then
    there is no result.
    """
    listing = s3.list_objects_v2(Bucket=RESULTS_BUCKET, Prefix=f"{prefix}/")
    manifests = [
        o["Key"] for o in listing.get("Contents", []) if o["Key"].endswith("/manifest.json")
    ]
    results = {}
    for manifest in manifests:
        files = json.loads(_read(manifest))["ResultFiles"]
        # Each batch's Input and Output are JSON strings
        for batch in _records(files.get("SUCCEEDED", [])):
            for result in json.loads(batch["Output"])["results"]:
                results[result["relativePath"]] = result
        for batch in _records(files.get("FAILED", [])):
            error, cause = batch.get("Error"), batch.get("Cause")
            logger.warning(json.dumps({"event": "batch_failed", "error": error, "cause": cause}))
            message = f"indexing failed ({error})" if error else "indexing failed"
            for item in json.loads(batch["Input"])["Items"]:
                results[item["relativePath"]] = {"status": "ERROR", "message": message}
    return results


def _records(result_files: list):
    for result_file in result_files:
        yield from json.loads(_read(result_file["Key"]))


def _read(key: str) -> bytes:
    return s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read()


def submitter(event: dict) -> str:
    """How the run's submittedBy was decided: RunOutcome's submitter."""
    if "submitter" not in event:
        return "NOT_CHECKED"
    if event["submitter"]["submittedBy"]:
        return "SYNAPSE_STS"
    return "OTHER_CREDENTIALS" if event["submitter"]["recorded"] else "NO_RECORD"


def write_outcome(event: dict, rows: list, result: dict, published: dict | None) -> None:
    """runs/<runId>/outcome.json in the results bucket: the RunOutcome schema."""
    record = {
        "runId": event["runId"],
        "bucket": event["bucket"],
        "prefix": event["prefix"],
        "batchId": event["batchId"],
        "outcome": result["outcome"],
        "rejected": event["rejected"],
        "submittedBy": event.get("submitter", {}).get("submittedBy"),
        "submitter": submitter(event),
        "activityId": event.get("storage", {}).get("activityId"),
        "published": published,
        "rows": [{key: row.get(key) for key in ROW_KEYS} for row in rows],
    }
    s3.put_object(
        Bucket=RESULTS_BUCKET,
        Key=f"runs/{event['runId']}/outcome.json",
        Body=json.dumps(record).encode(),
        ContentType="application/json",
    )


def outcome(rows: list, *, rejected: bool, failed: bool) -> str:
    """
    FAILED: a step failed, or a file row is ERROR in a batch that was not rejected.
    SUCCEEDED_WITH_FINDINGS: the sidecar was rejected, or a row has another status.
    SUCCEEDED: every row qualified (status None) or is REGISTERED.
    """
    statuses = {row["status"] for row in rows}
    if failed or ("ERROR" in statuses and not rejected):
        return "FAILED"
    if rejected or statuses - {None, "REGISTERED"}:
        return "SUCCEEDED_WITH_FINDINGS"
    return "SUCCEEDED"


@telemetry.tracer.start_as_current_span("release lock")
def release_lock(bucket: str, prefix: str, execution_arn: str) -> None:
    # The key prepare.lock_key() takes
    key = f"locks/{bucket}/{prefix}lock.json"
    try:
        held = json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchKey":
            raise
        return
    if held["executionArn"] == execution_arn:
        s3.delete_object(Bucket=RESULTS_BUCKET, Key=key)
