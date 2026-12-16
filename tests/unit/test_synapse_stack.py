"""src/synapse_stack.py: a bucket's project applied as one Synapse user, with no Pulumi."""

import os
import sys
from types import ModuleType, SimpleNamespace

import pytest
from pulumi import automation as auto

from src import synapse_stack

TOKEN = "service-account-token"
ENDPOINT = "https://repo-prod.prod.sagebase.org"
TEMPLATE = {"version": 1, "name": "RAPID A", "resources": {"project": {"type": "project"}}}
BACKEND = "s3://rapid-dev-pulumi-state-111111111111/synapse"
SECRETS_PROVIDER = "awskms://alias/rapid-dev-pulumi?region=us-east-1"


class FakeStack:
    """Records each operation, with the synapseformation environment it ran with."""

    def __init__(self, deployment, fail=None):
        self.calls, self.deployment, self.fail = [], deployment, fail

    def _record(self, operation, **kwargs):
        env = {name: os.environ.get(name) for name in synapse_stack.TOKEN_ENV}
        self.calls.append((operation, kwargs, env))
        if self.fail == operation:
            raise auto.CommandError(SimpleNamespace(stdout="", stderr="failed", code=1))

    def up(self, refresh, on_output):
        self._record("up", refresh=refresh)
        return SimpleNamespace(outputs={"project": auto.OutputValue("syn123", False)})

    def refresh(self, expect_no_changes, on_output):
        self._record("refresh", expect_no_changes=expect_no_changes)

    def preview(self, expect_no_changes, on_output):
        self._record("preview", expect_no_changes=expect_no_changes)

    def export_stack(self):
        self._record("export_stack")
        return SimpleNamespace(deployment=self.deployment)


@pytest.fixture
def stack(monkeypatch):
    for name in synapse_stack.TOKEN_ENV:
        monkeypatch.delenv(name, raising=False)
    return FakeStack({"resources": [{"urn": "urn:project", "outputs": {}}]})


def test_up_refreshes_then_synapse_is_checked_against_the_template(stack):
    synapse_stack.apply(stack, TOKEN, ENDPOINT)
    assert [(op, kwargs) for op, kwargs, _ in stack.calls] == [
        ("up", {"refresh": True}),
        ("refresh", {"expect_no_changes": True}),
        ("preview", {"expect_no_changes": True}),
        ("export_stack", {}),
    ]


def test_the_token_is_in_the_environment_only_while_pulumi_runs(stack):
    synapse_stack.apply(stack, TOKEN, ENDPOINT)
    applying = {
        "SYNAPSE_AUTH_TOKEN": TOKEN,
        "SYNAPSEFORMATION_ENDPOINT": ENDPOINT,
        "SYNAPSEFORMATION_REQUIRE_TOKEN": "1",
    }
    # Not for the export, which reads only the state
    assert [env for _, _, env in stack.calls] == [applying] * 3 + [
        dict.fromkeys(synapse_stack.TOKEN_ENV)
    ]
    assert not set(synapse_stack.TOKEN_ENV) & set(os.environ)


@pytest.mark.parametrize("operation", ["up", "refresh", "preview"])
def test_the_token_leaves_the_environment_when_pulumi_fails(stack, operation):
    stack.fail = operation
    with pytest.raises(auto.CommandError):
        synapse_stack.apply(stack, TOKEN, ENDPOINT)
    assert not set(synapse_stack.TOKEN_ENV) & set(os.environ)


def test_state_holding_the_token_fails_the_apply(stack):
    stack.deployment = {"resources": [{"outputs": {"headers": [f"Bearer {TOKEN}"]}}]}
    with pytest.raises(synapse_stack.StateHoldsToken) as raised:
        synapse_stack.apply(stack, TOKEN, ENDPOINT)
    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize("operation", ["up", "refresh", "preview"])
def test_state_holding_the_token_fails_the_apply_even_when_pulumi_fails(stack, operation):
    stack.fail = operation
    stack.deployment = {"resources": [{"outputs": {"headers": [f"Bearer {TOKEN}"]}}]}
    with pytest.raises(synapse_stack.StateHoldsToken):
        synapse_stack.apply(stack, TOKEN, ENDPOINT)


def test_the_stack_is_the_environment_and_bucket_with_the_kms_secrets_provider(monkeypatch):
    built, opened = [], []
    # synapseformation's engine, which stack() imports as it runs
    engine = ModuleType("synapseformation.engine")
    engine.build_program = lambda template, environment: (
        built.append((template, environment)) or "the program"
    )
    monkeypatch.setitem(sys.modules, "synapseformation.engine", engine)
    monkeypatch.setattr(auto, "create_or_select_stack", lambda **kwargs: opened.append(kwargs))

    # call under test
    synapse_stack.stack(
        "dev",
        "rapid-test-a",
        TEMPLATE,
        endpoint=ENDPOINT,
        backend_url=BACKEND,
        secrets_provider=SECRETS_PROVIDER,
    )

    [opts] = [kwargs.pop("opts") for kwargs in opened]
    assert opened == [
        {
            "stack_name": "dev-rapid-test-a",
            "project_name": "rapid-synapse",
            "program": "the program",
        }
    ]
    # The stack records its Synapse
    assert built == [(TEMPLATE, ENDPOINT)]
    assert opts.secrets_provider == SECRETS_PROVIDER
    assert opts.stack_settings["dev-rapid-test-a"].secrets_provider == SECRETS_PROVIDER
    assert opts.project_settings.name == "rapid-synapse"
    assert opts.project_settings.backend.url == BACKEND
