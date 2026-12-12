"""
The executors' front door (INTAKE 10 §6) and their token cleanup. One bundle, two handlers.

handler: Synapse's invocation of a task run → the run's secret and its execution.
    Input:  {"taskId", "runId", "subjectToken", "submission"?: {"sidecarEntityId",
             "versionNumber"}} (submission: intake tasks only)
    Output: {"status": 202, "runId": <execution name>, "executionArn"}, or
            {"status": 400 | 403 | 404, "error"} without doing any work

    1. The task must be one of TASKS, and the token must be the task's run-as user's: Synapse's
       GET /userProfile with the token must answer that user. (Until Synapse mints T1, the
       tester's own token stands in for T2, and this check stands in for T1's.)
    2. The token goes to a new secret, SECRET_PREFIX/<execution name>, under TOKEN_KEY_ARN, one
       per invocation: Synapse retries a run with a new invocation, which never meets the
       previous one's secret.
    3. The task's state machine starts, its execution named <runId>-<8 hex digits>, with
       {taskId, taskRunId, tokenRef, traceparent, submission}: the secret's ARN, never the token,
       so no token is in the execution's history, its events or the failure email. If it does not
       start, the secret is deleted.

    Invoke starts the run's trace: every state's span is a child of its span.

cleanup: an executor execution stopped (EventBridge, any status) → its secret deleted at once,
    without recovery, so the name is never reserved and no token outlives its run. A secret
    already gone is fine. Logs secret_deleted.

Neither handler logs or records the token, and no error it raises carries it.
"""

import json
import logging
import os
import re
import urllib.error
import urllib.request
import uuid

import boto3
from opentelemetry import trace

import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("invoke")

secrets = boto3.client("secretsmanager")
sfn = boto3.client("stepfunctions")

SYNAPSE = os.environ.get("SYNAPSE_REPO_ENDPOINT", "https://repo-prod.prod.sagebase.org/repo/v1")
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_ENTITY_ID = re.compile(r"^syn[0-9]+$")


class Refused(Exception):
    def __init__(self, status: int, error: str):
        super().__init__(error)
        self.status = status


@telemetry.traced("invoke")
def handler(event, _context):
    span = trace.get_current_span()
    task_id, run_id = event.get("taskId"), event.get("runId")
    try:
        task, submission = _check(event)
    except Refused as e:
        logger.warning(
            json.dumps(
                {
                    "event": "invoke_refused",
                    "taskId": str(task_id)[:100],
                    "status": e.status,
                    "error": str(e),
                }
            )
        )
        span.set_attribute("rapid.refused", e.status)
        return {"status": e.status, "error": str(e)}

    name = f"{run_id}-{uuid.uuid4().hex[:8]}"
    span.set_attributes(
        {
            "rapid.task.id": task_id,
            "rapid.task_run.id": run_id,
            "rapid.run.id": name,
            "rapid.task.kind": task["kind"],
        }
    )
    secret = secrets.create_secret(
        Name=f"{os.environ['SECRET_PREFIX']}/{name}",
        KmsKeyId=os.environ["TOKEN_KEY_ARN"],
        SecretString=event["subjectToken"],
        Description=f"The token of run {name} of task {task_id}; deleted when the run stops",
        Tags=[
            {"Key": "taskId", "Value": task_id},
            {"Key": "taskRunId", "Value": run_id},
            {"Key": "runId", "Value": name},
        ],
    )
    try:
        execution = sfn.start_execution(
            stateMachineArn=json.loads(os.environ["STATE_MACHINES"])[task["kind"]],
            name=name,
            input=json.dumps(
                {
                    "taskId": task_id,
                    "taskRunId": run_id,
                    "tokenRef": secret["ARN"],
                    "traceparent": telemetry.traceparent(),
                    "submission": submission,
                }
            ),
        )
    except Exception:
        _delete(secret["ARN"])
        raise
    logger.info(
        json.dumps(
            {
                "event": "run_invoked",
                "taskId": task_id,
                "taskRunId": run_id,
                "runId": name,
                "kind": task["kind"],
            }
        )
    )
    return {"status": 202, "runId": name, "executionArn": execution["executionArn"]}


def _check(event: dict):
    """(the task, the submission), or Refused before any work."""
    tasks = json.loads(os.environ["TASKS"])
    task_id = event.get("taskId")
    task = tasks.get(task_id) if isinstance(task_id, str) else None
    if task is None:
        raise Refused(404, "no such task")
    if not isinstance(event.get("runId"), str) or not _RUN_ID.fullmatch(event["runId"]):
        raise Refused(400, "runId must be 1 to 60 letters, digits, - or _")
    token = event.get("subjectToken")
    if not isinstance(token, str) or not token:
        raise Refused(400, "no subjectToken")
    submission = event.get("submission")
    if task["kind"] == "intake":
        if not (
            isinstance(submission, dict)
            and _ENTITY_ID.fullmatch(str(submission.get("sidecarEntityId", "")))
            and type(submission.get("versionNumber")) is int
        ):
            raise Refused(400, "an intake run needs submission {sidecarEntityId, versionNumber}")
        submission = {k: submission[k] for k in ("sidecarEntityId", "versionNumber")}
    else:
        submission = None
    user = _token_user(token)
    if user != task["run_as"]:
        raise Refused(403, "the token is not the task's run-as user's")
    return task, submission


@telemetry.tracer.start_as_current_span("check token")
def _token_user(token: str) -> str | None:
    """The Synapse user the token is for, or None if Synapse refuses it."""
    request = urllib.request.Request(
        f"{SYNAPSE}/userProfile", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return str(json.load(response)["ownerId"])
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return None
        raise RuntimeError(f"Synapse answered {e.code} to GET /userProfile") from None


@telemetry.traced("cleanup")
def cleanup(event, _context):
    name = event["detail"]["name"]
    _delete(f"{os.environ['SECRET_PREFIX']}/{name}")
    logger.info(
        json.dumps({"event": "secret_deleted", "runId": name, "status": event["detail"]["status"]})
    )
    return {"runId": name}


def _delete(secret_id: str) -> None:
    try:
        secrets.delete_secret(SecretId=secret_id, ForceDeleteWithoutRecovery=True)
    except secrets.exceptions.ResourceNotFoundException:
        pass
