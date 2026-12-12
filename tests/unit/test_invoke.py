import io
import json
import logging
import re
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

# By its directory: tools/invoke.py, the CLI, is also `invoke` once a test puts tools/ on sys.path
from lambda_invoke import invoke

TOKEN = "eyJhbGciOi.the-run-token.c2lnbmF0dXJl"
RUN_AS = "2000001"
TASKS = {
    "intake-rapid-test-a": {"kind": "intake", "run_as": RUN_AS},
    "apply-rapid-test-a": {"kind": "apply", "run_as": RUN_AS},
}
STATE_MACHINES = {
    "intake": "arn:aws:states:us-east-1:111111111111:stateMachine:rapid-dev-intake",
    "apply": "arn:aws:states:us-east-1:111111111111:stateMachine:rapid-dev-apply",
}
SUBMISSION = {"sidecarEntityId": "syn123", "versionNumber": 2}
SECRET_ARN = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-dev/run/x-AbCdEf"
EXECUTION_ARN = "arn:aws:states:us-east-1:111111111111:execution:rapid-dev-intake:x"
# The real client's exception classes, which _delete() catches through the module's client
NOT_FOUND = invoke.secrets.exceptions.ResourceNotFoundException


def _error(cls, code, operation):
    return cls({"Error": {"Code": code, "Message": code}}, operation)


class FakeSecrets:
    exceptions = invoke.secrets.exceptions

    def __init__(self, calls):
        self.calls = calls
        self.delete_error = None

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
    monkeypatch.setattr(invoke, "sfn", fakes.sfn)
    monkeypatch.setenv("TASKS", json.dumps(TASKS))
    monkeypatch.setenv("STATE_MACHINES", json.dumps(STATE_MACHINES))
    return fakes


@pytest.fixture
def synapse(monkeypatch):
    """GET /userProfile: owner's profile, or an HTTPError of status when status is set."""
    state = SimpleNamespace(owner=RUN_AS, status=None, requests=[])

    def urlopen(request, timeout):
        state.requests.append(request)
        if state.status:
            raise urllib.error.HTTPError(request.full_url, state.status, "refused", {}, None)
        return io.BytesIO(json.dumps({"ownerId": state.owner, "userName": "dm"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return state


def _event(task_id="intake-rapid-test-a", **fields):
    return {
        "taskId": task_id,
        "runId": "run-1",
        "subjectToken": TOKEN,
        "submission": SUBMISSION,
        **fields,
    }


def _refused(aws, event, status):
    result = invoke.handler(event, None)
    assert result["status"] == status and result["error"]
    assert aws.calls == []
    return result


def test_unknown_task_is_404_before_any_call(aws, synapse):
    _refused(aws, _event("intake-rapid-test-z"), 404)
    assert synapse.requests == []


@pytest.mark.parametrize("task_id", [None, ["intake-rapid-test-a"], {"id": 1}, 7])
def test_a_task_id_that_is_not_a_string_is_404_before_any_call(aws, synapse, task_id):
    _refused(aws, _event(task_id), 404)
    assert synapse.requests == []


@pytest.mark.parametrize(
    "run_id", [None, 7, "", "a" * 61, "run/1", "run 1", "run.1", "rün", "run-1\n"]
)
def test_malformed_run_id_is_400_before_any_call(aws, synapse, run_id):
    _refused(aws, _event(runId=run_id), 400)
    assert synapse.requests == []


@pytest.mark.parametrize("token", [None, "", 42])
def test_missing_token_is_400_before_any_call(aws, synapse, token):
    _refused(aws, _event(subjectToken=token), 400)
    assert synapse.requests == []


@pytest.mark.parametrize(
    "submission",
    [
        None,
        "syn123",
        {},
        {"sidecarEntityId": "syn123"},
        {"versionNumber": 2},
        {"sidecarEntityId": "123", "versionNumber": 2},
        {"sidecarEntityId": "syn123\n", "versionNumber": 2},
        {"sidecarEntityId": "syn123", "versionNumber": "2"},
        {"sidecarEntityId": "syn123", "versionNumber": True},
    ],
)
def test_intake_without_a_valid_submission_is_400_before_any_call(aws, synapse, submission):
    _refused(aws, _event(submission=submission), 400)
    assert synapse.requests == []


def test_token_of_another_user_is_403_before_any_aws_call(aws, synapse):
    synapse.owner = "999"
    _refused(aws, _event(), 403)
    [request] = synapse.requests
    assert request.full_url == f"{invoke.SYNAPSE}/userProfile"
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"


@pytest.mark.parametrize("status", [401, 403])
def test_token_synapse_refuses_is_403(aws, synapse, status):
    synapse.status = status
    _refused(aws, _event(), 403)


def test_synapse_error_raises_without_the_token_and_writes_no_secret(aws, synapse):
    synapse.status = 503
    with pytest.raises(RuntimeError, match="Synapse answered 503") as raised:
        invoke.handler(_event(), None)
    assert TOKEN not in str(raised.value)
    assert aws.calls == []


@pytest.mark.parametrize("run_id", ["run-1", "a" * 60])
def test_run_gets_its_own_secret_then_its_execution(aws, synapse, caplog, run_id):
    caplog.set_level(logging.DEBUG)
    extra = {**SUBMISSION, "uploadedBy": "someone"}
    result = invoke.handler(_event(runId=run_id, submission=extra), None)

    (create, secret), (start, execution) = aws.calls
    assert (create, start) == ("create_secret", "start_execution")
    name = result["runId"]
    assert re.fullmatch(rf"{run_id}-[0-9a-f]{{8}}", name)
    assert result == {"status": 202, "runId": name, "executionArn": EXECUTION_ARN}
    assert secret["Name"] == f"rapid-dev/run/{name}"
    assert secret["KmsKeyId"] == "arn:aws:kms:us-east-1:111111111111:key/token"
    assert secret["SecretString"] == TOKEN
    assert secret["Tags"] == [
        {"Key": "taskId", "Value": "intake-rapid-test-a"},
        {"Key": "taskRunId", "Value": run_id},
        {"Key": "runId", "Value": name},
    ]
    assert execution["stateMachineArn"] == STATE_MACHINES["intake"]
    assert execution["name"] == name
    payload = json.loads(execution["input"])
    assert isinstance(payload.pop("traceparent"), str)
    # Only the submission's two fields go on
    assert payload == {
        "taskId": "intake-rapid-test-a",
        "taskRunId": run_id,
        "tokenRef": SECRET_ARN,
        "submission": SUBMISSION,
    }
    # The token is in the secret and the Synapse check only
    assert TOKEN not in json.dumps(execution)
    assert TOKEN not in json.dumps(result)
    assert TOKEN not in caplog.text
    assert '"event": "run_invoked"' in caplog.text


def test_apply_run_has_no_submission(aws, synapse):
    invoke.handler(_event("apply-rapid-test-a"), None)
    _, execution = aws.calls[1]
    assert execution["stateMachineArn"] == STATE_MACHINES["apply"]
    assert json.loads(execution["input"])["submission"] is None


def test_apply_run_needs_no_submission(aws, synapse):
    event = _event("apply-rapid-test-a")
    del event["submission"]
    assert invoke.handler(event, None)["status"] == 202


def test_execution_that_does_not_start_deletes_its_secret(aws, synapse, caplog):
    caplog.set_level(logging.DEBUG)
    aws.sfn.error = _error(ClientError, "ExecutionLimitExceeded", "StartExecution")
    with pytest.raises(ClientError) as raised:
        invoke.handler(_event(), None)
    assert raised.value is aws.sfn.error
    assert aws.calls[-1] == (
        "delete_secret",
        {"SecretId": SECRET_ARN, "ForceDeleteWithoutRecovery": True},
    )
    assert TOKEN not in caplog.text


def _stopped(name="run-1-0a1b2c3d", status="SUCCEEDED"):
    return {"detail": {"name": name, "status": status}}


def test_cleanup_deletes_the_run_secret_without_recovery(aws, caplog):
    caplog.set_level(logging.INFO)
    assert invoke.cleanup(_stopped(status="FAILED"), None) == {"runId": "run-1-0a1b2c3d"}
    assert aws.calls == [
        (
            "delete_secret",
            {"SecretId": "rapid-dev/run/run-1-0a1b2c3d", "ForceDeleteWithoutRecovery": True},
        )
    ]
    assert '"event": "secret_deleted"' in caplog.text


def test_cleanup_of_a_secret_already_gone_is_done(aws):
    aws.secrets.delete_error = _error(NOT_FOUND, "ResourceNotFoundException", "DeleteSecret")
    assert invoke.cleanup(_stopped(), None) == {"runId": "run-1-0a1b2c3d"}


def test_cleanup_that_cannot_delete_raises_for_a_retry(aws):
    # EventBridge retries a failed invocation, then sends it to the DLQ
    aws.secrets.delete_error = _error(ClientError, "AccessDeniedException", "DeleteSecret")
    with pytest.raises(ClientError):
        invoke.cleanup(_stopped(), None)
