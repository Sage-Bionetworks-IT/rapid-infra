"""
Last step of every sync run that Prepare did not find busy: the run's outcome.

Input:  the run's state: Prepare's run context, and "error" ({"Error", "Cause"}) when a later
        step failed and was caught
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
    receipt = json.loads(
        s3.get_object(Bucket=RESULTS_BUCKET, Key=event["receipt_key"])["Body"].read()
    )
    result = {
        "outcome": outcome(receipt["rows"], rejected=event["rejected"], failed="error" in event)
    }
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
