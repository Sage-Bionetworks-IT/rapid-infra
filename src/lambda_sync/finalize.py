"""
Last step of every sync execution that Prepare did not turn away as busy: the run's outcome,
and the batch's lock released.

Input:  the execution's state: Prepare's run context, plus "error" ({"Error", "Cause"}) when a
        later step failed and was caught.
Output: {"outcome": "SUCCEEDED" | "SUCCEEDED_WITH_FINDINGS" | "FAILED"}

The lock is deleted only if it still names this execution. Reading it, then deleting it, cannot
race another run: Prepare takes a lock over only when DescribeExecution says its holder is not
running, and this execution is running until Finalize returns.
"""

import json
import logging
import os

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]


def handler(event, _context):
    try:
        receipt = s3.get_object(Bucket=RESULTS_BUCKET, Key=event["receiptKey"])["Body"].read()
        rows = json.loads(receipt)["rows"]
        result = {"outcome": outcome(rows, rejected=event["rejected"], failed="error" in event)}
    finally:
        release_lock(event["bucket"], event["prefix"], event["executionArn"])
    logger.info(json.dumps({"event": "run_finalized", "runId": event["runId"], **result}))
    return result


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


def release_lock(bucket: str, prefix: str, execution_arn: str) -> None:
    # The lock's key, as prepare.lock_key() builds it
    key = f"locks/{bucket}/{prefix}lock.json"
    try:
        held = json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchKey":
            raise
        return
    if held["executionArn"] == execution_arn:
        s3.delete_object(Bucket=RESULTS_BUCKET, Key=key)
