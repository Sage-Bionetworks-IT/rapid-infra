import json
import logging
import os
import sys
import urllib.request
from types import ModuleType, SimpleNamespace

import pytest
from pulumi import automation as auto

import apply
import task_run
from tests.unit.fakes import ACCESS_TOKEN, SynapseServer

TOKEN_REF = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-dev/run/run-1-0a1b2c3d"
RUN_AS = "2000001"
TASK_ID, RUN_ID = 5, 9
RUN = f"/curation/task/{TASK_ID}/run/{RUN_ID}"
TEMPLATE = {"version": 1, "name": "RAPID A", "resources": {"project": {"type": "project"}}}
PROJECTS = {"rapid-test-a": {"dataManagerId": RUN_AS, "template": TEMPLATE}}
BACKEND = "s3://rapid-poc-pulumi-state-111111111111/synapse"
SECRETS_PROVIDER = "awskms://alias/rapid-poc-pulumi?region=us-east-1"
# What synapseformation's providers read from the environment: the run's token and Synapse
RUN_ENV = ("SYNAPSE_AUTH_TOKEN", "SYNAPSEFORMATION_ENDPOINT")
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
    """Records each operation, with the synapseformation environment it ran with."""

    def __init__(self, pulumi):
        self.pulumi = pulumi

    def _record(self, operation, **kwargs):
        self.pulumi.calls.append((operation, kwargs, {k: os.environ.get(k) for k in RUN_ENV}))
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
def synapse(monkeypatch):
    """Synapse, which the run's token reads: the run's task, the token's user, its completion."""
    server = SynapseServer({})
    server.contexts = {
        RUN: {
            "run": {"runId": RUN_ID},
            "task": {"taskId": TASK_ID, "dataType": "config:rapid-test-a"},
        },
        "/userProfile": {"ownerId": RUN_AS},
    }
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


@pytest.fixture
def pulumi(monkeypatch, synapse):
    fake = SimpleNamespace(
        calls=[],
        stacks=[],
        built=[],
        fail=None,
        secret_reads=[],
        deployment={"resources": [{"urn": "urn:project", "outputs": {}}]},
    )

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            fake.secret_reads.append(SecretId)
            return {
                "SecretString": json.dumps({"access_token": ACCESS_TOKEN, "refresh_token": "r"})
            }

    def create_or_select_stack(**kwargs):
        fake.stacks.append(kwargs)
        return FakeStack(fake)

    # The apply image's synapseformation, which _apply imports as it runs
    engine = ModuleType("synapseformation.engine")
    engine.build_program = lambda template, environment: (
        fake.built.append((template, environment)) or "the program"
    )
    monkeypatch.setitem(sys.modules, "synapseformation.engine", engine)
    monkeypatch.setattr(task_run, "secrets", FakeSecrets())
    monkeypatch.setattr(apply.auto, "create_or_select_stack", create_or_select_stack)
    monkeypatch.setenv("ENVIRONMENT", "poc")
    monkeypatch.setenv("PULUMI_BACKEND_URL", BACKEND)
    monkeypatch.setenv("PULUMI_SECRETS_PROVIDER", SECRETS_PROVIDER)
    for name in RUN_ENV:
        monkeypatch.delenv(name, raising=False)
    return fake


def _event():
    return {
        "invocation": {
            "taskId": TASK_ID,
            "taskRunId": RUN_ID,
            "tokenRef": TOKEN_REF,
            "traceparent": "",
        },
        "runId": f"{RUN_ID}-0a1b2c3d",
        "executionArn": "arn:execution",
        "startTime": "now",
        "projects": PROJECTS,
    }


def test_handler_with_a_user_who_is_not_the_buckets_data_manager_is_refused(pulumi, synapse):
    synapse.contexts["/userProfile"]["ownerId"] = "999"
    with pytest.raises(apply.ApplyError, match="not rapid-test-a's data manager"):
        # call under test
        apply.handler(_event(), None)
    # The run's task and user are read with the token in the run's secret, which SynapseServer
    # requires
    assert pulumi.secret_reads == [TOKEN_REF]
    assert [r.full_url.rpartition("/v1")[2] for r in synapse.requests] == [
        f"{RUN}/status",
        RUN,
        "/userProfile",
    ]
    assert pulumi.stacks == [] and pulumi.built == [] and synapse.completions == []
    assert "SYNAPSE_AUTH_TOKEN" not in os.environ


@pytest.mark.parametrize("data_type", ["upload:src-01", "config:rapid-test-z", "rapid-test-a"])
def test_handler_applies_only_the_config_task_of_a_bucket(pulumi, synapse, data_type):
    synapse.contexts[RUN]["task"]["dataType"] = data_type
    with pytest.raises(apply.ApplyError, match="is not the config task of a bucket"):
        # call under test
        apply.handler(_event(), None)
    assert pulumi.stacks == [] and synapse.completions == []


def test_handler_completes_the_run_after_the_checks(pulumi, synapse):
    # call under test
    apply.handler(_event(), None)

    assert synapse.completions == [(RUN, {"outcome": "SUCCEEDED"})]


def test_handler_reports_the_run_applying_then_completes_it(pulumi, synapse):
    # call under test
    apply.handler(_event(), None)

    # Every task_run.HEARTBEAT_SECONDS too while Pulumi works (test_task_run.py)
    assert synapse.statuses == [
        (RUN, {"progress": 50, "message": "applying the project's template"})
    ]
    assert [r.full_url.rpartition("/v1")[2] for r in synapse.requests] == [
        f"{RUN}/status",
        RUN,
        "/userProfile",
        f"{RUN}/complete",
    ]


@pytest.mark.parametrize("status", [401, 409])
def test_handler_of_a_run_synapse_will_not_complete_is_done(pulumi, synapse, status):
    synapse.complete_status = status

    # call under test
    assert apply.handler(_event(), None)["outcome"] == "SUCCEEDED"


@pytest.mark.parametrize("operation", ["up", "refresh", "preview"])
def test_handler_whose_pulumi_fails_does_not_complete_the_run(pulumi, synapse, operation):
    # Cleanup completes it FAILED
    pulumi.fail = operation
    with pytest.raises(auto.CommandError):
        # call under test
        apply.handler(_event(), None)
    assert synapse.completions == []


def test_up_refreshes_then_synapse_is_checked_against_the_template(pulumi):
    apply.handler(_event(), None)
    assert [(op, kwargs) for op, kwargs, _ in pulumi.calls] == [
        ("up", {"refresh": True}),
        ("refresh", {"expect_no_changes": True}),
        ("preview", {"expect_no_changes": True}),
        ("export_stack", {}),
    ]


def test_token_and_endpoint_are_in_the_environment_only_while_pulumi_runs(pulumi):
    apply.handler(_event(), None)
    # The run's Synapse, as SYNAPSE_ENDPOINT names it (tests/conftest.py), for up, refresh and
    # preview; not for the export, which reads only the state
    assert [env for _, _, env in pulumi.calls] == [
        {
            "SYNAPSE_AUTH_TOKEN": ACCESS_TOKEN,
            "SYNAPSEFORMATION_ENDPOINT": "https://repo-prod.dev.sagebase.org",
        }
    ] * 3 + [{"SYNAPSE_AUTH_TOKEN": None, "SYNAPSEFORMATION_ENDPOINT": None}]
    assert not set(RUN_ENV) & set(os.environ)


@pytest.mark.parametrize("operation", ["up", "refresh", "preview"])
def test_token_and_endpoint_leave_the_environment_when_pulumi_fails(pulumi, operation):
    pulumi.fail = operation
    with pytest.raises(auto.CommandError):
        apply.handler(_event(), None)
    assert not set(RUN_ENV) & set(os.environ)


def test_state_holding_the_token_fails_the_apply(pulumi):
    pulumi.deployment = {"resources": [{"outputs": {"headers": [f"Bearer {ACCESS_TOKEN}"]}}]}
    with pytest.raises(apply.ApplyError, match="state holds the run's token") as raised:
        apply.handler(_event(), None)
    assert ACCESS_TOKEN not in str(raised.value)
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
    assert line["projectId"] == "syn123" and line["taskId"] == TASK_ID
    assert ACCESS_TOKEN not in caplog.text


def test_stack_is_the_environment_and_bucket_with_the_kms_secrets_provider(pulumi):
    apply.handler(_event(), None)
    [stack] = pulumi.stacks
    assert stack["stack_name"] == "poc-rapid-test-a"
    assert stack["project_name"] == "rapid-synapse"
    # The stack records the run's Synapse
    assert pulumi.built == [(TEMPLATE, "https://repo-prod.dev.sagebase.org")]
    assert stack["program"] == "the program"
    opts = stack["opts"]
    assert opts.work_dir == "/tmp/apply/poc-rapid-test-a"
    assert opts.secrets_provider == SECRETS_PROVIDER
    assert list(opts.stack_settings) == ["poc-rapid-test-a"]
    assert opts.stack_settings["poc-rapid-test-a"].secrets_provider == SECRETS_PROVIDER
    assert opts.project_settings.name == "rapid-synapse"
    assert opts.project_settings.backend.url == BACKEND
    # The token is never Pulumi config, an input or a setting
    assert ACCESS_TOKEN not in repr(vars(opts))
