"""
Who uploaded each sidecar: the Synapse user whose STS credentials wrote it, from the
sidecar trail's CloudTrail data event. Two handlers in the Prepare bundle:

record  the target of the EventBridge rule on that event (PutObject or CompleteMultipartUpload
        of a configured bucket's *_sidecar.json):
    Input:  the event: {"detail": {"userIdentity", "eventTime",
                                   "requestParameters": {"bucketName", "key"},
                                   "responseElements": {"x-amz-version-id"}, ...}}
    Writes submitters/<bucket>/<key>/<versionId>.json to the results bucket:
    {"submittedBy": the Synapse user ID in the STS session name, or None (written some other
    way), "eventTime", "principalType"}. EventBridge delivers at least once; a repeat writes
    the same object.

wait    the WaitForSubmitter state, for a batch that is not rejected:
    Input:  the run context (prepare.py): {"bucket", "sidecarKey", "sidecarVersionId", ...}
    Output: {"submittedBy": the user ID, or None; "recorded": whether the record arrived}
    Polls for that sidecar version's record for up to SUBMITTER_WAIT_SECONDS (CloudTrail
    usually delivers within 5 minutes). A record without a user is an upload with other
    credentials than Synapse STS ones. Not there by then: recorded is false, the run goes on
    without it, and Finalize warns.
"""

import json
import logging
import os
import re
import time
from datetime import datetime

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]

POLL_SECONDS = 10

# Synapse names each STS session sts-<user ID>-<STS folder's entity ID>, e.g. sts-7000001-syn7000002
_SESSION = re.compile(r"sts-([0-9]+)-(?:syn)?[0-9]+")


def submitter_key(bucket: str, key: str, version_id) -> str:
    # ponytail: on an unversioned bucket every upload of a key is version "null", so a record of
    # an earlier upload can be taken for this one; S7 makes buckets versioned by default
    return f"submitters/{bucket}/{key}/{version_id or 'null'}.json"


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
        (identity.get("arn") or "").rpartition("/")[2],
    ):
        if m := _SESSION.fullmatch(name):
            return m[1]
    return None


def record(event, _context):
    detail = event["detail"]
    request, identity = detail["requestParameters"], detail.get("userIdentity") or {}
    version_id = (detail.get("responseElements") or {}).get("x-amz-version-id")
    key = submitter_key(request["bucketName"], request["key"], version_id)
    found = {
        "submittedBy": submitted_by(identity),
        "eventTime": detail.get("eventTime"),
        "principalType": identity.get("type"),
    }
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


def wait(event, _context):
    key = submitter_key(event["bucket"], event["sidecarKey"], event["sidecarVersionId"])
    deadline = time.monotonic() + int(os.environ["SUBMITTER_WAIT_SECONDS"])
    while True:
        try:
            found = json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
            return {"submittedBy": found["submittedBy"], "recorded": True}
        except ClientError as e:
            if e.response["Error"]["Code"] != "NoSuchKey":
                raise
        if time.monotonic() >= deadline:
            logger.warning(json.dumps({"event": "submitter_unknown", "key": key}))
            return {"submittedBy": None, "recorded": False}
        time.sleep(POLL_SECONDS)
