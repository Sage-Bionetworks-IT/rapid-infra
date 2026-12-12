import json
import logging
import os
import sys
from types import ModuleType, SimpleNamespace

import pytest
from pulumi import automation as auto

import apply

TOKEN = "eyJhbGciOi.the-run-token.c2lnbmF0dXJl"
TOKEN_REF = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-dev/run/run-1-0a1b2c3d"
RUN_AS = "2000001"
TEMPLATE = {"version": 1, "name": "RAPID A", "resources": {"project": {"type": "project"}}}
TASKS = {
    "apply-rapid-test-a": {
        "kind": "apply",
        "bucket": "rapid-test-a",
        "project_name": "RAPID A",
        "run_as": RUN_AS,
        "template": TEMPLATE,
    },
    "intake-rapid-test-a": {
        "kind": "intake",
        "bucket": "rapid-test-a",
        "project_name": "RAPID A",
        "run_as": RUN_AS,
    },
}
BACKEND = "s3://rapid-poc-pulumi-state-111111111111/synapse"
SECRETS_PROVIDER = "awskms://alias/rapid-poc-pulumi?region=us-east-1"
# Pulumi's resource operations during up: same and read are not changes
OPS = ["create", "create", "update", "same", "read"]


def _engine_event(op):
    metadata = SimpleNamespace(
        op=SimpleNamespace(value=op),
        type="synapse:index:Folder",
        urn=f"urn:pulumi:poc-rapid-test-a::rapid-synapse::x::{op}",
    )
    return SimpleNamespace(resource_pre_event=SimpleNamespace(metadata=metadata))


class FakeStack:
    """Records each operation, with the SYNAPSE_AUTH_TOKEN it ran with."""

    def __init__(self, pulumi):
        self.pulumi = pulumi

    def _record(self, operation, **kwargs):
        self.pulumi.calls.append((operation, kwargs, os.environ.get("SYNAPSE_AUTH_TOKEN")))
        if self.pulumi.fail == operation:
            raise auto.CommandError(SimpleNamespace(stdout="", stderr="failed", code=1))

    def up(self, refresh, on_event, on_output):
        self._record("up", refresh=refresh)
        on_event(SimpleNamespace(resource_pre_event=None))
        for op in OPS:
            on_event(_engine_event(op))
        on_output("Updating (poc-rapid-test-a)")
        return SimpleNamespace(outputs={"project": auto.OutputValue("syn123", False)})

    def refresh(self, expect_no_changes, on_output):
        self._record("refresh", expect_no_changes=expect_no_changes)

    def preview(self, expect_no_changes, on_output):
        self._record("preview", expect_no_changes=expect_no_changes)

    def export_stack(self):
        self._record("export_stack")
        return SimpleNamespace(deployment=self.pulumi.deployment)


@pytest.fixture
def pulumi(monkeypatch):
    fake = SimpleNamespace(
        calls=[],
        stacks=[],
        built=[],
        fail=None,
        secret_reads=[],
        users={TOKEN: RUN_AS},
        checked=[],
        deployment={"resources": [{"urn": "urn:project", "outputs": {}}]},
    )

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            fake.secret_reads.append(SecretId)
            return {"SecretString": TOKEN}

    def token_user(token):
        fake.checked.append(token)
        return fake.users.get(token)

    def create_or_select_stack(**kwargs):
        fake.stacks.append(kwargs)
        return FakeStack(fake)

    # The apply image's synapseformation, which _apply imports as it runs
    engine = ModuleType("synapseformation.engine")
    engine.build_program = lambda template: fake.built.append(template) or "the program"
    monkeypatch.setitem(sys.modules, "synapseformation.engine", engine)
    monkeypatch.setattr(apply, "secrets", FakeSecrets())
    monkeypatch.setattr(apply, "_token_user", token_user)
    monkeypatch.setattr(apply.auto, "create_or_select_stack", create_or_select_stack)
    monkeypatch.setenv("ENVIRONMENT", "poc")
    monkeypatch.setenv("PULUMI_BACKEND_URL", BACKEND)
    monkeypatch.setenv("PULUMI_SECRETS_PROVIDER", SECRETS_PROVIDER)
    monkeypatch.delenv("SYNAPSE_AUTH_TOKEN", raising=False)
    return fake


def _event(task_id="apply-rapid-test-a"):
    return {
        "invocation": {
            "taskId": task_id,
            "taskRunId": "run-1",
            "tokenRef": TOKEN_REF,
            "traceparent": "",
        },
        "runId": "run-1-0a1b2c3d",
        "executionArn": "arn:execution",
        "startTime": "now",
        "tasks": TASKS,
    }


def test_token_of_another_user_is_refused_before_any_stack(pulumi):
    pulumi.users = {TOKEN: "999"}
    with pytest.raises(apply.ApplyError, match="not the task's run-as user's"):
        apply.handler(_event(), None)
    assert pulumi.secret_reads == [TOKEN_REF]
    assert pulumi.checked == [TOKEN]
    assert pulumi.stacks == [] and pulumi.built == []
    assert "SYNAPSE_AUTH_TOKEN" not in os.environ


@pytest.mark.parametrize("task_id", ["intake-rapid-test-a", "apply-rapid-test-z"])
def test_only_a_config_task_is_applied(pulumi, task_id):
    with pytest.raises(apply.ApplyError, match="is not a config task"):
        apply.handler(_event(task_id), None)
    assert pulumi.secret_reads == [] and pulumi.stacks == []


def test_up_refreshes_then_synapse_is_checked_against_the_template(pulumi):
    apply.handler(_event(), None)
    assert [(op, kwargs) for op, kwargs, _ in pulumi.calls] == [
        ("up", {"refresh": True}),
        ("refresh", {"expect_no_changes": True}),
        ("preview", {"expect_no_changes": True}),
        ("export_stack", {}),
    ]


def test_token_is_in_the_environment_only_while_pulumi_runs(pulumi):
    apply.handler(_event(), None)
    assert {token for _, _, token in pulumi.calls} == {TOKEN}
    assert "SYNAPSE_AUTH_TOKEN" not in os.environ


@pytest.mark.parametrize("operation", ["up", "refresh", "preview"])
def test_token_leaves_the_environment_when_pulumi_fails(pulumi, operation):
    pulumi.fail = operation
    with pytest.raises(auto.CommandError):
        apply.handler(_event(), None)
    assert "SYNAPSE_AUTH_TOKEN" not in os.environ


def test_state_holding_the_token_fails_the_apply(pulumi):
    pulumi.deployment = {"resources": [{"outputs": {"headers": [f"Bearer {TOKEN}"]}}]}
    with pytest.raises(apply.ApplyError, match="state holds the run's token") as raised:
        apply.handler(_event(), None)
    assert TOKEN not in str(raised.value)
    assert "SYNAPSE_AUTH_TOKEN" not in os.environ


def test_result_has_the_project_and_the_changes_by_operation(pulumi, caplog):
    caplog.set_level(logging.DEBUG)
    result = apply.handler(_event(), None)
    assert isinstance(result.pop("seconds"), float)
    assert result == {
        "outcome": "SUCCEEDED",
        "projectId": "syn123",
        "changes": {"create": 2, "update": 1},
    }
    [line] = [
        json.loads(r.getMessage()) for r in caplog.records if '"apply_finished"' in r.getMessage()
    ]
    assert line["projectId"] == "syn123" and line["taskId"] == "apply-rapid-test-a"
    assert TOKEN not in caplog.text


def test_stack_is_the_environment_and_bucket_with_the_kms_secrets_provider(pulumi):
    apply.handler(_event(), None)
    [stack] = pulumi.stacks
    assert stack["stack_name"] == "poc-rapid-test-a"
    assert stack["project_name"] == "rapid-synapse"
    assert pulumi.built == [TEMPLATE] and stack["program"] == "the program"
    opts = stack["opts"]
    assert opts.work_dir == "/tmp/apply/poc-rapid-test-a"
    assert opts.secrets_provider == SECRETS_PROVIDER
    assert list(opts.stack_settings) == ["poc-rapid-test-a"]
    assert opts.stack_settings["poc-rapid-test-a"].secrets_provider == SECRETS_PROVIDER
    assert opts.project_settings.name == "rapid-synapse"
    assert opts.project_settings.backend.url == BACKEND
    # The token is never Pulumi config, an input or a setting
    assert TOKEN not in repr(vars(opts))
