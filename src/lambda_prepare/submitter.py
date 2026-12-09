"""
Who uploaded each sidecar: the Synapse user whose STS credentials wrote it, from the
sidecar trail's CloudTrail data event. Two handlers in the Prepare bundle:

record  the target of the EventBridge rule on that event (PutObject or CompleteMultipartUpload
        of a configured bucket's *_sidecar.json):
    Input:  the event: {"detail": {"requestID", "userIdentity", "eventTime",
                                   "requestParameters": {"bucketName", "key"}, ...}}
    Writes submitters/<bucket>/<key>/<requestID>.json to the results bucket:
    {"submittedBy": the Synapse user ID in the STS session name, or None (written with other
    credentials), "eventTime", "principalType"}. EventBridge delivers at least once; a repeat writes
    the same object.

wait    the WaitForSubmitter state, for a batch that is not rejected:
    Input:  the run context (prepare.py): {"runId", "bucket", "sidecarKey",
            "sidecarRequestId", ...}
    Output: {"submittedBy": the user ID, or None; "recorded": whether the record arrived}
    Polls for the record of the upload that started the run, keyed by the upload's S3 request
    ID (which CloudTrail records too), for up to SUBMITTER_WAIT_SECONDS (CloudTrail usually
    delivers within 5 minutes). A record without a user is an upload with other credentials than
    Synapse STS ones. If no record arrives by then, recorded is false and the run goes on
    without one. In both cases the uploader is unknown: a METADATA_MISSING finding on the
    sidecar's report row.
"""

import json
import logging
import os
import re
import time
from datetime import datetime

import boto3
from botocore.exceptions import ClientError
from opentelemetry import trace

import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("submitter")

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]

POLL_SECONDS = 10

# Synapse names each STS session sts-<user ID>-<STS folder's entity ID>, e.g. sts-7000001-syn7000002
_SESSION = re.compile(r"sts-([0-9]+)-(?:syn)?[0-9]+")


def submitter_key(bucket: str, key: str, request_id: str) -> str:
    return f"submitters/{bucket}/{key}/{request_id}.json"


def submitted_by(identity: dict):
    """
    The Synapse user ID in a Synapse STS session name, else None. Only a role in Synapse's AWS
    account counts: anyone can name their own role session sts-<id>-<entity>. The identity is
    an AssumedRole, or an AWSAccount: the bucket owner's copy of another account's event.
    """
    if identity.get("type") not in ("AssumedRole", "AWSAccount"):
        return None
    arn = identity.get("arn") or ""
    account = identity.get("accountId") or (arn.split(":")[4] if arn.count(":") >= 5 else None)
    if account is None or account != os.environ.get("SYNAPSE_AWS_ACCOUNT_ID"):
        return None
    # principalId is "<role ID>:<session name>", arn ".../assumed-role/<role>/<session name>"
    for name in (
        (identity.get("principalId") or "").partition(":")[2],
        arn.rpartition("/")[2],
    ):
        if m := _SESSION.fullmatch(name):
            return m[1]
    return None


# record starts its own trace: CloudTrail's event has no traceparent
@telemetry.traced("record submitter")
def record(event, _context):
    detail = event["detail"]
    request, identity = detail["requestParameters"], detail.get("userIdentity") or {}
    key = submitter_key(request["bucketName"], request["key"], detail["requestID"])
    found = {
        "submittedBy": submitted_by(identity),
        "eventTime": detail.get("eventTime"),
        "principalType": identity.get("type"),
    }
    # The span says whether the uploader is known, never the user ID
    trace.get_current_span().set_attributes(
        {
            "rapid.bucket": request["bucketName"],
            "rapid.sidecar.key": request["key"],
            "rapid.submitter.known": found["submittedBy"] is not None,
        }
    )
    s3.put_object(
        Bucket=RESULTS_BUCKET,
        Key=key,
        Body=json.dumps(found).encode(),
        ContentType="application/json",
    )
    logger.info(
        json.dumps(
            {
                "event": "submitter_recorded",
                "key": key,
                "principalType": found["principalType"],
                "known": found["submittedBy"] is not None,
                # How long CloudTrail took to deliver the record
                "lagSeconds": round(
                    time.time() - datetime.fromisoformat(detail["eventTime"]).timestamp(), 1
                ),
            }
        )
    )


@telemetry.traced("wait for submitter")
def wait(event, _context):
    key = submitter_key(event["bucket"], event["sidecarKey"], event["sidecarRequestId"])
    started = time.monotonic()
    deadline = started + int(os.environ["SUBMITTER_WAIT_SECONDS"])
    span = trace.get_current_span()
    while True:
        try:
            found = json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
            known = found["submittedBy"] is not None
            span.set_attribute("rapid.submitter.known", known)
            # known is false when the sidecar was not uploaded with Synapse STS credentials
            logger.info(
                json.dumps(
                    {
                        "event": "submitter_found",
                        "runId": event["runId"],
                        "waitedSeconds": round(time.monotonic() - started, 1),
                        "known": known,
                    }
                )
            )
            return {"submittedBy": found["submittedBy"], "recorded": True}
        except ClientError as e:
            if e.response["Error"]["Code"] != "NoSuchKey":
                raise
        if time.monotonic() >= deadline:
            logger.warning(
                json.dumps({"event": "submitter_unknown", "runId": event["runId"], "key": key})
            )
            span.set_attribute("rapid.submitter.known", False)
            return {"submittedBy": None, "recorded": False}
        time.sleep(POLL_SECONDS)
