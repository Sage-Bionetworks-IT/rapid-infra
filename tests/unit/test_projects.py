"""src/projects.py: each bucket and its Synapse project, planned and applied with its service account's token."""

import json
import subprocess

import pytest

from src import projects

CONFIG = {
    "AWS_ACCOUNT": "111111111111",
    "SYNAPSE": {
        "endpoint": "https://repo-prod.prod.sagebase.org",
        "aws_account_ids": ["325565585839"],
    },
    "SYNC": {"sidecar_filename": "sidecar.json"},
    "BUCKETS": [
        {"bucket_name": "rapid-test-a", "service_account_id": "3000001"},
        {"bucket_name": "rapid-test-b", "service_account_id": "3000002"},
    ],
}
TEMPLATE = {
    "projects": [
        {"name": "RAPID A", "bucket": "$ref.BucketName.rapid-test-a"},
        {"name": "RAPID B", "bucket": "$ref.BucketName.rapid-test-b"},
    ]
}
TOKENS = {"3000001": "token-1", "3000002": "token-2"}
# Each bucket's service account's token
TOKEN_OF = {"rapid-test-a": "token-1", "rapid-test-b": "token-2"}


class FakeTofu:
    """
    subprocess.run for tofu: records each call, and answers by the bucket whose token the call
    carries.
    """

    def __init__(self):
        self.calls = []
        self.plan_rc = {}  # bucket → exit code of its plan -out
        self.recheck_rc = {}  # bucket → exit code of its plan after the apply
        self.fails = set()  # (bucket, command) pairs that exit 1
        self.state = {}  # bucket → what state pull prints

    def __call__(self, args, env, check, **kwargs):
        bucket = {v: k for k, v in TOKEN_OF.items()}[env["TF_VAR_synapse_token"]]
        command = args[2]
        self.calls.append((bucket, command, args, env))
        rc = 0
        if command == "plan":
            saved = any(a.startswith("-out=") for a in args)
            rc = (self.plan_rc if saved else self.recheck_rc).get(bucket, 2 if saved else 0)
        if (bucket, command) in self.fails:
            rc = 1
        if check and rc:
            raise subprocess.CalledProcessError(rc, args)
        stdout = ""
        if command == "state":
            stdout = self.state.get(bucket, "{}")
        if command == "output":
            ids = {"project_id": {"value": "syn1"}, "sts_folder_id": {"value": "syn2"}}
            stdout = json.dumps(ids)
        return subprocess.CompletedProcess(args, rc, stdout=stdout)

    def commands(self, bucket):
        return [c for b, c, _, _ in self.calls if b == bucket]


@pytest.fixture
def gha(tmp_path, monkeypatch):
    """GITHUB_OUTPUT and GITHUB_STEP_SUMMARY, as files the test reads."""
    files = {"output": tmp_path / "output", "summary": tmp_path / "summary.md"}
    monkeypatch.setenv("GITHUB_OUTPUT", str(files["output"]))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(files["summary"]))
    return files


@pytest.fixture
def deploy(tmp_path):
    tofu = FakeTofu()
    return projects.Deploy("dev", tmp_path, CONFIG, TEMPLATE, TOKENS, run=tofu), tofu


def test_each_bucket_is_planned_in_its_own_state_with_its_own_variables(deploy, tmp_path, gha):
    d, tofu = deploy
    assert d.plan() == ["rapid-test-a", "rapid-test-b"]
    for bucket in ("rapid-test-a", "rapid-test-b"):
        assert tofu.commands(bucket) == ["init", "plan", "show"]
        init = [args for b, c, args, _ in tofu.calls if (b, c) == (bucket, "init")][0]
        assert "-backend-config=bucket=rapid-dev-tofu-state-111111111111" in init
        key = f"-backend-config=key=bucket/dev-{bucket}.tfstate"
        assert key in init
    variables = json.loads((tmp_path / "buckets" / "rapid-test-b.tfvars.json").read_text())
    assert variables["project_name"] == "RAPID B"
    assert variables["service_account_id"] == "3000002"
    assert variables["repo_endpoint"] == "https://repo-prod.prod.sagebase.org/repo/v1"
    assert json.loads((tmp_path / "buckets" / "changes.json").read_text()) == [
        "rapid-test-a",
        "rapid-test-b",
    ]
    assert gha["output"].read_text() == "bucket_changes=true\n"
    assert "### Bucket plan (dev, rapid-test-b)" in gha["summary"].read_text()


def test_each_buckets_tofu_gets_its_own_service_accounts_token_only(deploy, monkeypatch):
    monkeypatch.setenv("SYNAPSE_SERVICE_ACCOUNT_TOKENS", json.dumps(TOKENS))
    monkeypatch.setenv("SYNAPSE_AUTH_TOKEN", "a contributor's token")
    d, tofu = deploy
    d.plan()
    for bucket, _, args, env in tofu.calls:
        assert env["TF_VAR_synapse_token"] == TOKEN_OF[bucket]
        assert "SYNAPSE_SERVICE_ACCOUNT_TOKENS" not in env and "SYNAPSE_AUTH_TOKEN" not in env
        assert env["TF_VAR_env"] == "dev"
        # The token is never in a command's arguments
        assert not [a for a in args if a in TOKENS.values()]
    assert {b for b, *_ in tofu.calls} == {"rapid-test-a", "rapid-test-b"}


def test_a_plan_with_no_change_lists_no_bucket(deploy, tmp_path, gha):
    d, tofu = deploy
    tofu.plan_rc = {"rapid-test-a": 0, "rapid-test-b": 0}
    assert d.plan() == []
    assert json.loads((tmp_path / "buckets" / "changes.json").read_text()) == []
    assert gha["output"].read_text() == "bucket_changes=false\n"


def test_a_failed_plan_still_plans_every_other_bucket_then_fails(deploy, tmp_path):
    d, tofu = deploy
    tofu.plan_rc = {"rapid-test-a": 1}
    with pytest.raises(SystemExit, match="failed to plan: rapid-test-a$"):
        d.plan()
    assert tofu.commands("rapid-test-b") == ["init", "plan", "show"]
    assert json.loads((tmp_path / "buckets" / "changes.json").read_text()) == ["rapid-test-b"]


def test_an_environment_without_buckets_plans_nothing(tmp_path):
    tofu = FakeTofu()
    d = projects.Deploy("prod", tmp_path, {**CONFIG, "BUCKETS": []}, {"projects": []}, {}, run=tofu)
    assert d.plan() == [] and tofu.calls == []


def test_apply_applies_each_saved_plan_then_checks_a_new_plan_is_empty(deploy, gha):
    d, tofu = deploy
    d.plan()
    tofu.calls.clear()
    d.apply()
    for bucket in ("rapid-test-a", "rapid-test-b"):
        assert tofu.commands(bucket) == ["init", "apply", "plan", "output", "state"]
        (apply,) = [args for b, c, args, _ in tofu.calls if (b, c) == (bucket, "apply")]
        assert apply[-1].endswith(f"buckets/{bucket}.tfplan") and "-parallelism=3" in apply
    assert "| `rapid-test-a` | syn1 | syn2 |" in gha["summary"].read_text()


def test_a_change_left_after_the_apply_fails_the_bucket(deploy):
    d, tofu = deploy
    d.plan()
    tofu.recheck_rc = {"rapid-test-a": 2}
    with pytest.raises(SystemExit, match="failed to apply: rapid-test-a$"):
        d.apply()
    assert "apply" in tofu.commands("rapid-test-b")


def test_a_failed_apply_still_checks_its_state_and_applies_every_other_bucket(deploy):
    d, tofu = deploy
    d.plan()
    tofu.calls.clear()
    tofu.fails = {("rapid-test-a", "apply")}
    with pytest.raises(SystemExit, match="failed to apply: rapid-test-a$"):
        d.apply()
    assert tofu.commands("rapid-test-a")[-1] == "state"
    assert tofu.commands("rapid-test-b") == ["init", "apply", "plan", "output", "state"]


def test_a_state_that_holds_its_token_stops_the_run_before_the_next_bucket(deploy):
    d, tofu = deploy
    d.plan()
    tofu.calls.clear()
    tofu.state = {"rapid-test-a": '{"resources": [{"auth_token": "token-1"}]}'}
    with pytest.raises(projects.StateHoldsToken):
        d.apply()
    assert tofu.commands("rapid-test-b") == []


def test_run_each_runs_every_bucket_and_names_the_failed():
    def step(bucket):
        if bucket == "b":
            raise subprocess.CalledProcessError(1, ["tofu", "-chdir=x", "apply"])

    assert projects.run_each(["a", "b", "c"], step) == ["b"]


def test_a_state_key_names_the_environment_and_the_bucket():
    assert projects.state_key("dev", "rapid-test-a") == "bucket/dev-rapid-test-a.tfstate"
