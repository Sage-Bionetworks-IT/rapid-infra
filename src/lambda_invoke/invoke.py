"""
The executors' front door, which Synapse invokes with each task run, and their runs' end. One
bundle: handler and cleanup here, and cirro_stub.py, which shares accept().

handler: Synapse's invocation of a task run, POSTed to the function URL (auth NONE: the subject
    token authenticates the call).
    Body:   {"taskId": <int>, "runId": <int>, "subjectToken": "<T1>"}
    Answer: 202 {"runId": <execution name>, "executionArn"}; or, without writing or starting
            anything, 400 for a malformed body, and 401 for a subject token that is not valid
            for the run or that Synapse refuses to exchange

    1. accept(): T1 must be a subject token (token_type) that Synapse signed (a key of its JWKS,
       RS256) as its issuer, for one of EXECUTORS (aud, and may_act's client_id), and that has
       not expired. The run is T1's (synapse_task_id, synapse_run_id), which must be the body's
       taskId and runId. Leg 2 exchanges it, with that executor's client secret, for the run's
       access token (T2), and a refresh token (R) only when the client's exchange policy allows
       refresh, which no executor's does: nothing refreshes T2.
    2. The run context (GET /curation/task/{taskId}/run/{runId}, with T2) names the executor of
       the run's task, whose state machine runs it: the task decides, never the body.
    3. T2, and R or None, go to a new secret, SECRET_PREFIX/<executorId>/<execution name>,
       under TOKEN_KEY_ARN: only that executor's functions, and Cleanup, can read it.
    4. The state machine starts, its execution named <runId>-<8 hex digits>, with {taskId,
       taskRunId, tokenRef, traceparent}: the secret's ARN, never a token, so no token is in
       the execution's history, its events or the failure email. If it does not start, the
       secret is deleted.
    A run whose steps 2 to 4 fail is completed FAILED, so it does not stay RUNNING.

    Invoke's span is the child of the span in Synapse's traceparent header (a new trace's root
    without a valid one), Prepare's span a child of Invoke's, and every later state's span a child
    of Prepare's. With tracing off, Synapse's traceparent goes on unchanged, to the execution's
    input. The exchange and every call through task_run carry the current span's traceparent;
    the fetch of Synapse's signing keys (PyJWKClient's own request) carries none.

cleanup: an executor execution stopped (EventBridge, any status) → its run completed FAILED, which
    Synapse answers with 401 when the run was completed already (that revoked its tokens), then
    its secret deleted at once, without recovery, so the name is never reserved and no token
    outlives its run. The secret is the one Invoke names for the executor of the execution's
    state machine (EXECUTORS). A secret already gone is fine. Logs secret_deleted. Its span is a
    child of Invoke's, whose traceparent is in the execution's input, so the completion is in the
    run's trace.

No function here logs or records a token, and no error it raises carries one.
"""

import base64
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

import boto3
import jwt
from opentelemetry import trace

import task_run
import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("invoke")

secrets = boto3.client("secretsmanager")
sfn = boto3.client("stepfunctions")

AUTH = f"{task_run.SYNAPSE}/auth/v1"
# The iss Synapse signs every run token with, its public /auth/v1 (infra/executor.py's issuer()):
# not AUTH on a local stack, whose functions call it at another address (SYNAPSE.api_url)
ISSUER = os.environ.get("SYNAPSE_ISSUER") or AUTH
# {executorId: {"clientId", "clientSecret": its secret's name, "stateMachine"?}}
EXECUTORS = json.loads(os.environ.get("EXECUTORS") or "{}")
TASK_RUN_SUBJECT_TOKEN_TYPE = "TASK_RUN_SUBJECT_TOKEN"
# A Synapse ID in a token's claims: the decimal digits of a positive integer
SYNAPSE_ID = re.compile(r"[1-9][0-9]*")
TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
JWT_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:jwt"
# Synapse's signing keys, cached by the container and fetched again for a key it has not seen
_jwks = jwt.PyJWKClient(f"{AUTH}/oauth2/jwks", lifespan=3600, timeout=task_run.TIMEOUT)


class Refused(Exception):
    """An invocation answered without any work: its HTTP status and why."""

    def __init__(self, status: int, error: str):
        super().__init__(error)
        self.status = status


@telemetry.traced("invoke")
def handler(event, _context):
    return accept(event, _start)


def accept(event: dict, work, *, ids_in_body: bool = True) -> dict:
    """
    The function URL's answer to Synapse's invocation of a run: 400 or 401 (Refused) without
    any work, else 202 with what work(request, executorId, tokens) returns, tokens being
    the run's {access_token, refresh_token}. The run is the subject token's: the request work
    gets carries the token's taskId and runId, which with ids_in_body (Synapse's https
    invocation) must also be the body's; a Cirro launch's body has no Synapse ID. The run is
    RUNNING once its subject token is exchanged, so a run whose work raises is completed FAILED
    before the error is raised.
    """
    try:
        request = _request(event, ids_in_body)
        executor_id, task_id, run_id = verify(request["subjectToken"])
        if ids_in_body and (request["taskId"], request["runId"]) != (task_id, run_id):
            raise Refused(401, "the subject token is not for this run")
        request = {**request, "taskId": task_id, "runId": run_id}
        tokens = exchange(executor_id, request["subjectToken"])
    except Refused as e:
        logger.warning(json.dumps({"event": "invoke_refused", "status": e.status, "error": str(e)}))
        trace.get_current_span().set_attribute("rapid.refused", e.status)
        return _answer(e.status, {"error": str(e)})
    try:
        result = work(request, executor_id, tokens)
    except Exception:
        task_run.complete(tokens["access_token"], request["taskId"], request["runId"], "FAILED")
        raise
    return _answer(202, result)


def _request(event: dict, ids_in_body: bool) -> dict:
    """
    The invocation's JSON body: Refused(400) unless there is a subjectToken and, with
    ids_in_body, taskId and runId are IDs.
    """
    try:
        body = event.get("body") or ""
        request = json.loads(base64.b64decode(body) if event.get("isBase64Encoded") else body)
    except ValueError:
        raise Refused(400, "the body must be JSON") from None
    ids = ("taskId", "runId") if ids_in_body else ()
    if not (
        isinstance(request, dict)
        and all(type(request.get(k)) is int and request[k] > 0 for k in ids)
        and isinstance(request.get("subjectToken"), str)
        and request["subjectToken"]
    ):
        shape = "{taskId, runId, subjectToken}" if ids_in_body else "{subjectToken, input}"
        raise Refused(400, f"the body must be {shape}")
    return request


def _answer(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


@telemetry.tracer.start_as_current_span("verify subject token")
def verify(subject_token: str) -> tuple[str, int, int]:
    """
    (executorId, taskId, runId) of the subject token: the executor in EXECUTORS whose client it
    is for (aud, and may_act's client_id), and its run (synapse_task_id, synapse_run_id).
    Refused(401) unless Synapse signed it as its issuer, as a subject token (token_type), and it
    has not expired.
    """
    clients = {e["clientId"]: executor_id for executor_id, e in EXECUTORS.items()}
    try:
        key = _jwks.get_signing_key_from_jwt(subject_token)
        claims = jwt.decode(
            subject_token,
            key.key,
            algorithms=["RS256"],
            audience=list(clients),
            issuer=ISSUER,
            options={"require": ["exp", "iss", "aud"]},
            # Synapse's clock and Lambda's may differ a little: iat or nbf a second ahead is valid
            leeway=10,
        )
    except jwt.PyJWKClientConnectionError:
        # Synapse's keys are out of reach: an error Synapse retries, not a refused token
        raise
    except jwt.PyJWTError:
        raise Refused(401, "the subject token is not valid") from None
    executor_id = clients.get(claims["aud"]) if isinstance(claims["aud"], str) else None
    may_act = claims.get("may_act")
    ids = [claims.get(k) for k in ("synapse_task_id", "synapse_run_id")]
    if (
        claims.get("token_type") != TASK_RUN_SUBJECT_TOKEN_TYPE
        or executor_id is None
        or not isinstance(may_act, dict)
        or may_act.get("client_id") != EXECUTORS[executor_id]["clientId"]
        or not all(isinstance(i, str) and SYNAPSE_ID.fullmatch(i) for i in ids)
    ):
        raise Refused(401, "the subject token is not valid")
    return executor_id, int(ids[0]), int(ids[1])


@telemetry.tracer.start_as_current_span("token exchange")
def exchange(executor_id: str, subject_token: str) -> dict:
    """
    Leg 2 (RFC 8693): the run's {access_token, refresh_token} for its subject token, with the
    executor's client secret (client_secret_basic); refresh_token is None when the client's
    exchange policy does not allow refresh. Refused(401) when Synapse answers
    invalid_grant, which it does for every refusal: a replay, or a run it will not start
    (consent revoked, a disabled user, a run not startable).
    """
    executor = EXECUTORS[executor_id]
    secret = secrets.get_secret_value(SecretId=executor["clientSecret"])["SecretString"]
    basic = base64.b64encode(f"{executor['clientId']}:{secret}".encode()).decode()
    request = urllib.request.Request(
        f"{AUTH}/oauth2/token",
        data=urllib.parse.urlencode(
            {
                "grant_type": TOKEN_EXCHANGE,
                "subject_token": subject_token,
                "subject_token_type": JWT_TOKEN_TYPE,
            }
        ).encode(),
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    telemetry.add_traceparent(request.headers)
    try:
        with urllib.request.urlopen(request, timeout=task_run.TIMEOUT) as response:
            tokens = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 400 and _oauth_error(e) == "invalid_grant":
            # Synapse records a 409 as accepted, so a refused run would stay RUNNING with no
            # executor. A 401 moves a run to NEEDS_ATTENTION only while it is PENDING, and a
            # replay's run is RUNNING already, so a replay changes nothing
            raise Refused(401, "Synapse refused the subject token") from None
        raise task_run.SynapseError("POST", "/oauth2/token", e.code) from None
    return {"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token")}


def _oauth_error(error: urllib.error.HTTPError) -> str | None:
    """The OAuth error code of an error answer, or None if its body is not an OAuth error."""
    try:
        body = json.load(error)
    except ValueError:
        return None
    return body.get("error") if isinstance(body, dict) else None


def _start(request: dict, executor_id: str, tokens: dict) -> dict:
    task_id, run_id = request["taskId"], request["runId"]
    context = task_run.synapse(tokens["access_token"], "GET", task_run.path(task_id, run_id))
    properties = context["task"]["taskProperties"]
    if properties.get("executorId") != executor_id:
        raise ValueError(f"task {task_id} is not {executor_id}'s")
    name = f"{run_id}-{uuid.uuid4().hex[:8]}"
    trace.get_current_span().set_attributes(
        {
            "rapid.task.id": task_id,
            "rapid.task_run.id": run_id,
            "rapid.run.id": name,
            "rapid.executor.id": executor_id,
        }
    )
    secret = secrets.create_secret(
        Name=f"{os.environ['SECRET_PREFIX']}/{executor_id}/{name}",
        KmsKeyId=os.environ["TOKEN_KEY_ARN"],
        SecretString=json.dumps(tokens),
        Description=f"The tokens of run {name} of task {task_id}; deleted when the run stops",
        Tags=[
            {"Key": "taskId", "Value": str(task_id)},
            {"Key": "taskRunId", "Value": str(run_id)},
            {"Key": "runId", "Value": name},
        ],
    )
    try:
        execution = sfn.start_execution(
            stateMachineArn=EXECUTORS[executor_id]["stateMachine"],
            name=name,
            input=json.dumps(
                {
                    "taskId": task_id,
                    "taskRunId": run_id,
                    "tokenRef": secret["ARN"],
                    "traceparent": telemetry.traceparent(),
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
                "executorId": executor_id,
            }
        )
    )
    return {"runId": name, "executionArn": execution["executionArn"]}


@telemetry.traced("cleanup")
def cleanup(event, _context):
    detail = event["detail"]
    name, run = detail["name"], json.loads(detail["input"])
    executor_id = {e["stateMachine"]: i for i, e in EXECUTORS.items()}[detail["stateMachineArn"]]
    secret_id = f"{os.environ['SECRET_PREFIX']}/{executor_id}/{name}"
    try:
        tokens = task_run.tokens(secret_id)
    except task_run.secrets.exceptions.ResourceNotFoundException:
        tokens = None
    if tokens:
        task_run.complete(tokens["access_token"], run["taskId"], run["taskRunId"], "FAILED")
    _delete(secret_id)
    logger.info(json.dumps({"event": "secret_deleted", "runId": name, "status": detail["status"]}))
    return {"runId": name}


def _delete(secret_id: str) -> None:
    try:
        secrets.delete_secret(SecretId=secret_id, ForceDeleteWithoutRecovery=True)
    except secrets.exceptions.ResourceNotFoundException:
        pass
