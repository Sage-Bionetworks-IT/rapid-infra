"""infra/projects.py: each service account's Synapse projects, applied after the AWS stack."""

import json
from types import SimpleNamespace

import pytest

import projects
from src import synapse_stack

ENDPOINT = "https://repo-prod.prod.sagebase.org"
TOKEN = "service-account-token"
BUCKETS = [
    {"bucket_name": "rapid-test-a", "service_account_id": "3000001"},
    {
        "bucket_name": "rapid-test-b",
        "data_manager_id": "2000001",
        "source_id": "source-b",
        "contributor_id": "contributor-b",
    },
]
TEMPLATE = {
    "projects": [
        {"name": "RAPID A", "bucket": "$ref.BucketName.rapid-test-a"},
        {"name": "RAPID B", "bucket": "$ref.BucketName.rapid-test-b"},
    ]
}


@pytest.fixture
def applied(monkeypatch):
    """Every stack opened and applied, with no Pulumi and no Synapse."""
    calls = SimpleNamespace(stacks=[], applies=[], users={TOKEN: "3000001"})
    config = {
        "SYNAPSE": {"endpoint": ENDPOINT, "executors": {"rapid-intake": {}}},
        "BUCKETS": BUCKETS,
    }
    monkeypatch.setattr(projects, "load_context_config", lambda env, config_dir: config)
    monkeypatch.setattr(projects, "load_template", lambda path: TEMPLATE)
    monkeypatch.setattr(projects, "token_user", lambda endpoint, token: calls.users[token])

    def stack(environment, bucket, template, **kwargs):
        calls.stacks.append((environment, bucket, template["name"], kwargs))
        return bucket

    def apply(project_stack, token, endpoint):
        calls.applies.append((project_stack, token, endpoint))
        outputs = {"project": SimpleNamespace(value="syn1")}
        return SimpleNamespace(outputs=outputs, summary=SimpleNamespace(resource_changes={}))

    monkeypatch.setattr(synapse_stack, "stack", stack)
    monkeypatch.setattr(synapse_stack, "apply", apply)
    monkeypatch.setenv("SYNAPSE_SERVICE_ACCOUNT_TOKENS", json.dumps({"3000001": TOKEN}))
    monkeypatch.setenv("PULUMI_BACKEND_URL", "s3://rapid-dev-pulumi-state-111111111111/synapse")
    monkeypatch.setenv(
        "PULUMI_SECRETS_PROVIDER", "awskms://alias/rapid-dev-pulumi?region=us-east-1"
    )
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    return calls


def test_only_a_service_accounts_bucket_is_applied_with_its_token(applied):
    projects.main("dev")
    # The data manager's bucket is the apply executor's
    assert applied.applies == [("rapid-test-a", TOKEN, ENDPOINT)]
    [(environment, bucket, name, kwargs)] = applied.stacks
    assert (environment, bucket, name) == ("dev", "rapid-test-a", "RAPID A")
    assert kwargs == {
        "endpoint": ENDPOINT,
        "backend_url": "s3://rapid-dev-pulumi-state-111111111111/synapse",
        "secrets_provider": "awskms://alias/rapid-dev-pulumi?region=us-east-1",
    }


def test_a_missing_token_stops_before_any_apply(applied, monkeypatch):
    monkeypatch.setenv("SYNAPSE_SERVICE_ACCOUNT_TOKENS", "{}")
    with pytest.raises(SystemExit, match="has no token of 3000001"):
        projects.main("dev")
    assert applied.applies == []


def test_another_users_token_stops_before_any_apply(applied):
    applied.users[TOKEN] = "9999999"
    with pytest.raises(SystemExit, match="token of 3000001 is another user's"):
        projects.main("dev")
    assert applied.applies == []


def test_in_github_actions_each_token_is_masked(applied, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    projects.main("dev")
    assert f"::add-mask::{TOKEN}\n" in capsys.readouterr().out


def test_an_environment_without_service_accounts_applies_nothing(applied, monkeypatch):
    monkeypatch.setattr(projects, "load_template", lambda path: {"projects": []})
    monkeypatch.setattr(
        projects,
        "load_context_config",
        lambda env, config_dir: {"SYNAPSE": {"endpoint": ENDPOINT}, "BUCKETS": []},
    )
    monkeypatch.delenv("SYNAPSE_SERVICE_ACCOUNT_TOKENS")
    projects.main("prod")
    assert applied.applies == []
