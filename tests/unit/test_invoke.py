import json
import logging
import re
import time
import urllib.request
from types import SimpleNamespace

import jwt
import pytest
from botocore.exceptions import ClientError
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import invoke
import task_run
import telemetry
from tests.unit.fakes import (
    ACCESS_TOKEN,
    ISSUER,
    REFRESH_TOKEN,
    Signer,
    SynapseServer,
    traceparents,
)

INTAKE_CLIENT, APPLY_CLIENT, CLIENT_SECRET = "100001", "100002", "the-client-secret"
STATE_MACHINES = {
    "intake": "arn:aws:states:us-east-1:111111111111:stateMachine:rapid-dev-intake",
    "apply": "arn:aws:states:us-east-1:111111111111:stateMachine:rapid-dev-apply",
}
EXECUTORS = {
    "rapid-intake": {
        "clientId": INTAKE_CLIENT,
        "clientSecret": "rapid-dev/executor/rapid-intake",
        "stateMachine": STATE_MACHINES["intake"],
    },
    "rapid-infra-apply": {
        "clientId": APPLY_CLIENT,
        "clientSecret": "rapid-dev/executor/rapid-infra-apply",
        "stateMachine": STATE_MACHINES["apply"],
    },
}
TASK_ID, RUN_ID = 42, 7
RUN = f"/curation/task/{TASK_ID}/run/{RUN_ID}"
SECRET_ARN = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-dev/run/x-AbCdEf"
EXECUTION_ARN = "arn:aws:states:us-east-1:111111111111:execution:rapid-dev-intake:x"
# The real client's exception classes, which the handlers catch through the module's client
NOT_FOUND = invoke.secrets.exceptions.ResourceNotFoundException
SIGNER = Signer()


def _error(cls, code, operation):
    return cls({"Error": {"Code": code, "Message": code}}, operation)


class FakeSecrets:
    """The executors' client secrets, and each run secret written."""

    exceptions = invoke.secrets.exceptions

    def __init__(self, calls):
        self.calls = calls
        self.values = {e["clientSecret"]: CLIENT_SECRET for e in EXECUTORS.values()}
        self.delete_error = None

    def get_secret_value(self, SecretId):
        if SecretId not in self.values:
            raise _error(NOT_FOUND, "ResourceNotFoundException", "GetSecretValue")
        return {"SecretString": self.values[SecretId]}

    def create_secret(self, **kwargs):
        self.calls.append(("create_secret", kwargs))
        return {"ARN": SECRET_ARN, "Name": kwargs["Name"]}

    def delete_secret(self, **kwargs):
        self.calls.append(("delete_secret", kwargs))
        if self.delete_error:
            raise self.delete_error


class FakeSfn:
    def __init__(self, calls):
        self.calls = calls
        self.error = None

    def start_execution(self, **kwargs):
        self.calls.append(("start_execution", kwargs))
        if self.error:
            raise self.error
        return {"executionArn": EXECUTION_ARN}


@pytest.fixture
def aws(monkeypatch):
    calls = []
    fakes = SimpleNamespace(calls=calls, secrets=FakeSecrets(calls), sfn=FakeSfn(calls))
    monkeypatch.setattr(invoke, "secrets", fakes.secrets)
    monkeypatch.setattr(task_run, "secrets", fakes.secrets)
    monkeypatch.setattr(invoke, "sfn", fakes.sfn)
    monkeypatch.setattr(invoke, "EXECUTORS", EXECUTORS)
    return fakes


def jwks_client(monkeypatch, signer=SIGNER):
    """Invoke's JWKS client, a new container's, fetching the signer's keys: the fetches made."""
    fetches = []
    client = jwt.PyJWKClient(f"{ISSUER}/oauth2/jwks", lifespan=3600)

    def fetch_data():
        fetches.append(time.time())
        return signer.jwks

    monkeypatch.setattr(client, "fetch_data", fetch_data)
    monkeypatch.setattr(invoke, "_jwks", client)
    return fetches


@pytest.fixture
def synapse(monkeypatch):
    server = SynapseServer({INTAKE_CLIENT: CLIENT_SECRET, APPLY_CLIENT: CLIENT_SECRET})
    server.contexts[RUN] = {
        "run": {"runId": RUN_ID, "taskId": TASK_ID, "state": "RUNNING"},
        "task": {"taskId": TASK_ID, "taskProperties": {"executorId": "rapid-intake"}},
    }
    server.jwks_fetches = jwks_client(monkeypatch)
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


def _invocation(token=None, **fields):
    """The function URL's event for Synapse's POST of {taskId, runId, subjectToken}."""
    body = {
        "taskId": TASK_ID,
        "runId": RUN_ID,
        "subjectToken": token or SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT),
        **fields,
    }
    return {"body": json.dumps(body), "isBase64Encoded": False, "requestContext": {}}


def _answer(result):
    return result["statusCode"], json.loads(result["body"])


def test_handler_with_a_valid_subject_token_writes_the_runs_tokens_then_starts_its_execution(
    aws, synapse, caplog
):
    caplog.set_level(logging.DEBUG)
    subject_token = SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT)

    # call under test
    status, body = _answer(invoke.handler(_invocation(subject_token), None))

    (create, secret), (start, execution) = aws.calls
    assert (create, start) == ("create_secret", "start_execution")
    name = body["runId"]
    assert re.fullmatch(rf"{RUN_ID}-[0-9a-f]{{8}}", name)
    assert (status, body) == (202, {"runId": name, "executionArn": EXECUTION_ARN})
    # Under its executor's prefix, which only that executor's functions (and Cleanup) can read
    assert secret["Name"] == f"rapid-dev/run/rapid-intake/{name}"
    assert secret["KmsKeyId"] == "arn:aws:kms:us-east-1:111111111111:key/token"
    assert json.loads(secret["SecretString"]) == {
        "access_token": ACCESS_TOKEN,
        "refresh_token": REFRESH_TOKEN,
    }
    assert secret["Tags"] == [
        {"Key": "taskId", "Value": str(TASK_ID)},
        {"Key": "taskRunId", "Value": str(RUN_ID)},
        {"Key": "runId", "Value": name},
    ]
    assert (execution["stateMachineArn"], execution["name"]) == (STATE_MACHINES["intake"], name)
    payload = json.loads(execution["input"])
    assert isinstance(payload.pop("traceparent"), str)
    assert payload == {"taskId": TASK_ID, "taskRunId": RUN_ID, "tokenRef": SECRET_ARN}
    # No token in the execution, the answer or a log line: only in the secret
    for token in (subject_token, ACCESS_TOKEN, REFRESH_TOKEN):
        assert token not in json.dumps(execution) + json.dumps(body) + caplog.text
    assert '"event": "run_invoked"' in caplog.text


def test_handler_exchanges_the_subject_token_with_the_executors_client_secret(aws, synapse):
    subject_token = SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT)

    # call under test
    invoke.handler(_invocation(subject_token), None)

    exchange, context = synapse.requests
    assert exchange.full_url == f"{ISSUER}/oauth2/token"
    assert exchange.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert subject_token in exchange.data.decode()
    # The run context is read with the run's access token, never the subject token
    assert (context.get_method(), context.get_header("Authorization")) == (
        "GET",
        f"Bearer {ACCESS_TOKEN}",
    )
    assert synapse.exchanged == {subject_token}


def test_handler_with_a_subject_token_synapse_refuses_is_401_without_starting_anything(
    aws, synapse
):
    # Synapse answers invalid_grant for a replay and for a run it will not start alike. A 401
    # moves a PENDING run to NEEDS_ATTENTION, and leaves a replay's RUNNING run as it is
    subject_token = SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT)
    synapse.exchanged.add(subject_token)

    # call under test
    status, body = _answer(invoke.handler(_invocation(subject_token), None))

    assert (status, body) == (401, {"error": "Synapse refused the subject token"})
    assert aws.calls == [] and synapse.completions == []


def test_handler_with_an_issuer_apart_from_the_address_checks_iss_against_the_issuer(
    aws, synapse, monkeypatch
):
    # A local stack's functions reach Synapse at its Docker network address (SYNAPSE_ENDPOINT),
    # while it signs run tokens with its public URL's /auth/v1 (SYNAPSE_ISSUER)
    issuer = "http://localhost:8080/services-repository-develop-SNAPSHOT/auth/v1"
    monkeypatch.setattr(invoke, "ISSUER", issuer)

    # call under test
    accepted, _ = _answer(
        invoke.handler(
            _invocation(SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, iss=issuer)), None
        )
    )
    refused, _ = _answer(
        invoke.handler(_invocation(SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT)), None)
    )

    assert (accepted, refused) == (202, 401)


@pytest.mark.parametrize(
    "token",
    [
        Signer().subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT),
        SIGNER.subject_token(
            TASK_ID, RUN_ID, INTAKE_CLIENT, iss="https://repo-prod.prod.sagebase.org/auth/v1"
        ),
        SIGNER.subject_token(TASK_ID, RUN_ID, "999999"),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, exp=int(time.time()) - 60),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, token_type="OIDC_ACCESS_TOKEN"),
        SIGNER.subject_token(TASK_ID, RUN_ID + 1, INTAKE_CLIENT),
        SIGNER.subject_token(TASK_ID + 1, RUN_ID, INTAKE_CLIENT),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, exp=None),
        jwt.encode({"iss": ISSUER, "aud": INTAKE_CLIENT}, "a-shared-secret", algorithm="HS256"),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, may_act=None),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, may_act={"client_id": APPLY_CLIENT}),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, may_act=INTAKE_CLIENT),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, synapse_run_id=RUN_ID),
        SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT, synapse_task_id=None),
        # The claim it replaces
        SIGNER.subject_token(
            TASK_ID,
            RUN_ID,
            INTAKE_CLIENT,
            synapse_run_id=None,
            synapse_task_id=None,
            task_run_id=str(RUN_ID),
        ),
    ],
    ids=[
        "signature",
        "iss",
        "aud",
        "exp",
        "token_type",
        "another run",
        "another task",
        "no exp",
        "not RS256",
        "no may_act",
        "may_act another client",
        "may_act not an object",
        "run ID not a string",
        "no task ID",
        "task_run_id",
    ],
)
def test_handler_with_an_invalid_subject_token_is_401_without_any_call(aws, synapse, token):
    # call under test
    status, _ = _answer(invoke.handler(_invocation(token), None))

    assert status == 401
    assert aws.calls == [] and synapse.requests == []


@pytest.mark.parametrize(
    "event",
    [
        {"body": "not json"},
        {"body": "[1]"},
        {"body": json.dumps({"taskId": "42", "runId": RUN_ID, "subjectToken": "t"})},
        {"body": json.dumps({"taskId": TASK_ID, "runId": True, "subjectToken": "t"})},
        {"body": json.dumps({"taskId": TASK_ID, "runId": 0, "subjectToken": "t"})},
        {"body": json.dumps({"taskId": TASK_ID, "runId": RUN_ID, "subjectToken": ""})},
        {"body": json.dumps({"taskId": TASK_ID, "runId": RUN_ID})},
        {},
    ],
)
def test_handler_with_a_malformed_body_is_400_without_any_call(aws, synapse, event):
    # call under test
    status, _ = _answer(invoke.handler(event, None))

    assert status == 400
    assert aws.calls == [] and synapse.requests == []


def test_handler_sends_a_manual_run_of_a_config_task_to_the_apply_state_machine(aws, synapse):
    # The data manager started it (tools/data_manager.py): an External Execution task with no
    # input, in the control project
    synapse.contexts[RUN] = {
        "run": {"runId": RUN_ID, "taskId": TASK_ID, "trigger": "MANUAL", "state": "RUNNING"},
        "task": {
            "taskId": TASK_ID,
            "projectId": "syn100000",
            "dataType": "config:rapid-poc-provider-111111111111",
            "taskProperties": {
                "concreteType": "org.sagebionetworks.repo.model.curation.execution."
                "ExternalExecutionTaskProperties",
                "executorId": "rapid-infra-apply",
                "runAsPrincipalId": 2000001,
            },
        },
    }

    # call under test
    status, _ = _answer(
        invoke.handler(_invocation(SIGNER.subject_token(TASK_ID, RUN_ID, APPLY_CLIENT)), None)
    )

    _, execution = aws.calls[1]
    assert (status, execution["stateMachineArn"]) == (202, STATE_MACHINES["apply"])
    assert json.loads(execution["input"])["taskId"] == TASK_ID


def test_handler_with_a_task_of_another_executor_completes_the_run_failed(aws, synapse):
    synapse.contexts[RUN]["task"]["taskProperties"]["executorId"] = "rapid-infra-apply"

    with pytest.raises(ValueError, match="is not rapid-intake's"):
        # call under test
        invoke.handler(_invocation(), None)

    assert aws.calls == []
    assert synapse.completions == [(RUN, {"outcome": "FAILED"})]


def test_handler_whose_execution_does_not_start_deletes_its_secret_and_fails_the_run(
    aws, synapse, caplog
):
    caplog.set_level(logging.DEBUG)
    aws.sfn.error = _error(ClientError, "ExecutionLimitExceeded", "StartExecution")

    with pytest.raises(ClientError) as raised:
        # call under test
        invoke.handler(_invocation(), None)

    assert raised.value is aws.sfn.error
    assert aws.calls[-1] == (
        "delete_secret",
        {"SecretId": SECRET_ARN, "ForceDeleteWithoutRecovery": True},
    )
    assert synapse.completions == [(RUN, {"outcome": "FAILED"})]
    assert ACCESS_TOKEN not in caplog.text and REFRESH_TOKEN not in caplog.text


@pytest.mark.parametrize(
    "status, body",
    [
        (503, {"error": "server_error"}),
        # A wrong client secret, and answers that are not an OAuth error
        (400, {"error": "invalid_client"}),
        (400, b"<html>Bad Request</html>"),
        (400, b'"invalid_grant"'),
    ],
    ids=["503", "invalid_client", "html", "not an object"],
)
def test_handler_with_a_failed_exchange_raises_without_a_token_for_synapse_to_retry(
    aws, synapse, status, body
):
    synapse.exchange_status, synapse.exchange_body = status, body
    subject_token = SIGNER.subject_token(TASK_ID, RUN_ID, INTAKE_CLIENT)

    with pytest.raises(task_run.SynapseError, match=f"Synapse answered {status}") as raised:
        # call under test
        invoke.handler(_invocation(subject_token), None)

    assert subject_token not in str(raised.value) and CLIENT_SECRET not in str(raised.value)
    assert aws.calls == []


def test_handler_with_synapses_keys_out_of_reach_raises_for_synapse_to_retry(
    aws, synapse, monkeypatch
):
    def unreachable():
        raise jwt.PyJWKClientConnectionError("Fail to fetch data from the url")

    monkeypatch.setattr(invoke._jwks, "fetch_data", unreachable)

    with pytest.raises(jwt.PyJWKClientConnectionError):
        # call under test
        invoke.handler(_invocation(), None)

    assert aws.calls == [] and synapse.requests == []


def test_handler_fetches_synapses_keys_once_per_container(aws, synapse):
    for run_id in (RUN_ID, RUN_ID + 1):
        synapse.contexts[f"/curation/task/{TASK_ID}/run/{run_id}"] = synapse.contexts[RUN]
        token = SIGNER.subject_token(TASK_ID, run_id, INTAKE_CLIENT)
        # call under test
        invoke.handler(_invocation(token, runId=run_id), None)

    assert len(synapse.jwks_fetches) == 1


def test_handler_of_a_client_whose_policy_allows_no_refresh_keeps_only_the_access_token(
    aws, synapse
):
    # No executor's exchange policy allows refresh, so Synapse returns no refresh token
    synapse.refresh_token = None

    # call under test
    status, _ = _answer(invoke.handler(_invocation(), None))

    (_, secret), _ = aws.calls
    assert status == 202
    assert json.loads(secret["SecretString"]) == {
        "access_token": ACCESS_TOKEN,
        "refresh_token": None,
    }


def test_handler_continues_synapses_trace_in_the_execution_and_every_call_to_synapse(aws, synapse):
    traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    event = {**_invocation(), "headers": {"traceparent": traceparent}}

    # call under test
    status, _ = _answer(invoke.handler(event, None))

    _, execution = aws.calls[1]
    assert status == 202
    # Tracing is off: Synapse's traceparent goes on as it came
    assert json.loads(execution["input"])["traceparent"] == traceparent
    # The exchange and the run context's read
    assert [traceparents(r) for r in synapse.requests] == [[traceparent]] * 2


def test_handler_with_a_malformed_traceparent_header_starts_the_run_without_one(aws, synapse):
    event = {**_invocation(), "headers": {"traceparent": "00-garbage-01"}}

    # call under test
    status, _ = _answer(invoke.handler(event, None))

    _, execution = aws.calls[1]
    assert (status, json.loads(execution["input"])["traceparent"]) == (202, "")
    assert [traceparents(r) for r in synapse.requests] == [[]] * 2


def test_handler_with_tracing_on_names_invokes_span_under_synapses_trace(aws, synapse, monkeypatch):
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "tracer", provider.get_tracer("test"))
    synapse_trace, synapse_span = "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"
    event = {**_invocation(), "headers": {"traceparent": f"00-{synapse_trace}-{synapse_span}-01"}}

    # call under test
    invoke.handler(event, None)

    [span] = [s for s in exporter.get_finished_spans() if s.name == "invoke"]
    assert format(span.context.trace_id, "032x") == synapse_trace
    assert format(span.parent.span_id, "016x") == synapse_span
    # The execution's input names Invoke's span, the parent of Prepare's
    _, execution = aws.calls[1]
    invoke_span = format(span.context.span_id, "016x")
    assert json.loads(execution["input"])["traceparent"] == f"00-{synapse_trace}-{invoke_span}-01"
    # The exchange and the run context's read, in Synapse's trace
    assert [traceparents(r)[0].split("-")[1] for r in synapse.requests] == [synapse_trace] * 2


def _stopped(name=f"{RUN_ID}-0a1b2c3d", status="SUCCEEDED", machine="intake", traceparent=""):
    """EventBridge's event for a stopped execution of the state machine."""
    run = {
        "taskId": TASK_ID,
        "taskRunId": RUN_ID,
        "tokenRef": SECRET_ARN,
        "traceparent": traceparent,
    }
    return {
        "detail": {
            "name": name,
            "status": status,
            "stateMachineArn": STATE_MACHINES[machine],
            "input": json.dumps(run),
        }
    }


@pytest.fixture
def run_secret(aws):
    name = f"rapid-dev/run/rapid-intake/{RUN_ID}-0a1b2c3d"
    aws.secrets.values[name] = json.dumps(
        {"access_token": ACCESS_TOKEN, "refresh_token": REFRESH_TOKEN}
    )
    return name


def test_cleanup_completes_the_run_failed_then_deletes_its_secret(aws, synapse, run_secret, caplog):
    caplog.set_level(logging.INFO)

    # call under test
    assert invoke.cleanup(_stopped(status="ABORTED"), None) == {"runId": f"{RUN_ID}-0a1b2c3d"}

    assert synapse.completions == [(RUN, {"outcome": "FAILED"})]
    assert aws.calls == [
        ("delete_secret", {"SecretId": run_secret, "ForceDeleteWithoutRecovery": True})
    ]
    assert '"event": "secret_deleted"' in caplog.text


def test_cleanup_completes_the_run_in_its_trace(aws, synapse, run_secret):
    # Invoke's traceparent, in the execution's input
    traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"

    # call under test
    invoke.cleanup(_stopped(status="TIMED_OUT", traceparent=traceparent), None)

    # Tracing is off: the completion carries Invoke's traceparent as the execution had it
    [completion] = synapse.requests
    assert traceparents(completion) == [traceparent]


def test_cleanup_of_an_apply_run_deletes_the_secret_under_its_executor(aws, synapse):
    name = f"rapid-dev/run/rapid-infra-apply/{RUN_ID}-0a1b2c3d"
    aws.secrets.values[name] = json.dumps({"access_token": ACCESS_TOKEN})

    # call under test
    invoke.cleanup(_stopped(status="FAILED", machine="apply"), None)

    assert synapse.completions == [(RUN, {"outcome": "FAILED"})]
    assert aws.calls == [("delete_secret", {"SecretId": name, "ForceDeleteWithoutRecovery": True})]


def test_cleanup_of_a_run_completed_already_deletes_its_secret(aws, synapse, run_secret):
    # Finalize completed it, which revoked its tokens: Synapse answers 401
    synapse.completions.append((RUN, {"outcome": "SUCCEEDED"}))

    # call under test
    invoke.cleanup(_stopped(), None)

    assert synapse.completions == [(RUN, {"outcome": "SUCCEEDED"})]
    assert aws.calls[-1][0] == "delete_secret"


def test_cleanup_of_a_secret_already_gone_is_done(aws, synapse):
    aws.secrets.delete_error = _error(NOT_FOUND, "ResourceNotFoundException", "DeleteSecret")

    # call under test
    assert invoke.cleanup(_stopped(), None) == {"runId": f"{RUN_ID}-0a1b2c3d"}

    assert synapse.requests == []


def test_cleanup_that_cannot_delete_raises_for_a_retry(aws, synapse, run_secret):
    # EventBridge retries a failed invocation, then sends it to the DLQ
    aws.secrets.delete_error = _error(ClientError, "AccessDeniedException", "DeleteSecret")

    with pytest.raises(ClientError):
        # call under test
        invoke.cleanup(_stopped(), None)
