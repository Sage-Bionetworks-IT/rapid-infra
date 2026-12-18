"""
WaitForSubmitter, for a batch that is not rejected: who uploaded the run's sidecar, the Synapse
user whose upload credentials wrote it, from the audit trail's CloudTrail record of the write.

Input:  the run context (prepare.py): {"sidecar_request_id", ...}
Output: {"submitted_by": the Synapse user ID, or None, "recorded": whether CloudTrail's event
         of the upload came}

Each bucket's uploaded rule (infra/modules/sync-pipeline) puts the CloudTrail event of each
sidecar write in the log group UPLOADS_LOG_GROUP. This looks there for the event of the upload
that started the run, by the upload's S3 request ID, every POLL_SECONDS for up to WAIT_SECONDS:
CloudTrail usually delivers within 5 minutes. With no event by then, or with one of an upload
that no Synapse upload session made, the uploader is unknown, and the run goes on without one.
"""

import json
import logging
import os
import re
import time

import boto3

import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup()

logs = boto3.client("logs")

POLL_SECONDS = 15
# A run starts at most a day after its upload (the sidecar rule's retries), so the upload's
# event is in the last two days
LOOK_BACK_MS = 2 * 24 * 3600 * 1000
# Synapse names each upload session sts-<user ID>-<sts folder's entity ID>
SESSION = re.compile(r"sts-([0-9]+)-(?:syn)?[0-9]+")


@telemetry.traced("wait for submitter")
def handler(event, _context):
    request_id = event["sidecar_request_id"]
    started = time.monotonic()
    deadline = started + int(os.environ["WAIT_SECONDS"])
    while True:
        found = _upload_event(request_id)
        line = {"run_id": event["run_id"], "waited_seconds": round(time.monotonic() - started)}
        if found is not None:
            submitted = submitted_by(found["detail"].get("userIdentity") or {})
            logger.info(json.dumps({"event": "uploader_found", **line, "known": bool(submitted)}))
            return {"submitted_by": submitted, "recorded": True}
        if time.monotonic() >= deadline:
            logger.warning(
                json.dumps({"event": "uploader_unknown", **line, "request_id": request_id})
            )
            return {"submitted_by": None, "recorded": False}
        time.sleep(POLL_SECONDS)


def _upload_event(request_id: str):
    """The CloudTrail event of the write with the S3 request ID, or None while it has not come."""
    pages = logs.get_paginator("filter_log_events").paginate(
        logGroupName=os.environ["UPLOADS_LOG_GROUP"],
        filterPattern=f'{{ $.detail.requestID = "{request_id}" }}',
        startTime=int(time.time() * 1000) - LOOK_BACK_MS,
    )
    for page in pages:
        for found in page["events"]:
            return json.loads(found["message"])
    return None


def submitted_by(identity: dict):
    """
    The Synapse user ID in a Synapse upload session's name, else None. Only a role session in
    one of Synapse's AWS accounts counts: anyone can name a session of their own role sts-<id>-<entity>.
    The identity is an AssumedRole, or an AWSAccount, the bucket owner's view of another
    account's role session.
    """
    if identity.get("type") not in ("AssumedRole", "AWSAccount"):
        return None
    arn = identity.get("arn") or ""
    account = identity.get("accountId") or (arn.split(":")[4] if arn.count(":") >= 5 else None)
    if account not in os.environ["SYNAPSE_AWS_ACCOUNT_IDS"].split(","):
        return None
    # principalId is "<role ID>:<session name>", and the arn ".../assumed-role/<role>/<session name>"
    for name in ((identity.get("principalId") or "").partition(":")[2], arn.rpartition("/")[2]):
        if m := SESSION.fullmatch(name):
            return m[1]
    return None
