"""
Last step of every sync run that Prepare did not find busy: the run's outcome, and the batch's
lock released.

Input:  the run's state: Prepare's run context, and "error" ({"Error", "Cause"}) when a later
        step failed and was caught
Output: {"outcome": "SUCCEEDED" | "SUCCEEDED_WITH_FINDINGS" | "FAILED"}

The lock is deleted only while it names this run. Reading it, then deleting it, races no other
run: Prepare takes a lock over only once its holder is not running, and this run is running
until Finalize returns.
"""

import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]


def handler(event, _context):
    try:
        receipt = json.loads(
            s3.get_object(Bucket=RESULTS_BUCKET, Key=event["receipt_key"])["Body"].read()
        )
        result = {
            "outcome": outcome(receipt["rows"], rejected=event["rejected"], failed="error" in event)
        }
    finally:
        release_lock(event["bucket"], event["prefix"], event["execution_arn"])
    logger.info(json.dumps({"event": "run_finalized", "run_id": event["run_id"], **result}))
    return result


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
