"""
Last step of a sync execution: the run's outcome.

Input:  the execution's state: Prepare's run context, plus "error" ({"Error", "Cause"}) when a
        later step failed and was caught.
Output: {"outcome": "SUCCEEDED" | "SUCCEEDED_WITH_FINDINGS" | "FAILED"}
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
    receipt = s3.get_object(Bucket=RESULTS_BUCKET, Key=event["receiptKey"])["Body"].read()
    rows = json.loads(receipt)["rows"]
    result = {"outcome": outcome(rows, rejected=event["rejected"], failed="error" in event)}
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
