"""src/projects.py: each bucket's Synapse project, planned and applied as its service account."""

import json
import subprocess

import pytest

from src import projects

TOKENS = {"3631461": "token-of-3631461"}


class FakeTofu:
    """subprocess.run for tofu: records each call, and answers as the test sets."""

    def __init__(self, plan_rc=2, fails=(), state="{}"):
        self.calls, self.plan_rc, self.fails, self.state = [], plan_rc, set(fails), state

    def __call__(self, args, env, check, **kwargs):
        command = args[2]
        self.calls.append((command, args, env))
        rc = 0
        if command == "plan" and "-out" in " ".join(args):
            rc = self.plan_rc
        if command in self.fails:
            rc = 1
        if check and rc:
            raise subprocess.CalledProcessError(rc, args)
        return subprocess.CompletedProcess(
            args, rc, stdout=self.state if command == "state" else ""
        )


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_SERVICE_ACCOUNT_TOKENS", json.dumps(TOKENS))
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def make(**fake):
        tofu = FakeTofu(**fake)
        return projects.Deploy("dev", tmp_path, run=tofu), tofu

    return make


def test_each_bucket_is_planned_in_its_own_state_with_its_own_variables(deploy, tmp_path):
    d, tofu = deploy()
    assert d.plan() == ["rapid-dev-provider-example"]
    commands = [c for c, _, _ in tofu.calls]
    assert commands == ["init", "plan"]
    init = tofu.calls[0][1]
    assert "-backend-config=bucket=rapid-dev-tofu-state-576802370683" in init
    assert (
        "-backend-config=key=synapse/repo-prod.prod.sagebase.org/dev-rapid-dev-provider-example"
        ".tfstate" in init
    )
    variables = json.loads(
        (tmp_path / "synapse" / "rapid-dev-provider-example.tfvars.json").read_text()
    )
    assert variables["project_name"] == "RAPID dev provider examples"
    assert variables["repo_endpoint"] == "https://repo-prod.prod.sagebase.org/repo/v1"
    assert "-parallelism=3" in tofu.calls[1][1]
    assert json.loads((tmp_path / "synapse" / "changes.json").read_text()) == [
        "rapid-dev-provider-example"
    ]


def test_tofu_gets_its_service_accounts_token_only(deploy, monkeypatch):
    d, tofu = deploy()
    d.plan()
    for _, _, env in tofu.calls:
        assert env["TF_VAR_synapse_token"] == "token-of-3631461"
        assert "SYNAPSE_SERVICE_ACCOUNT_TOKENS" not in env
        assert env["TF_VAR_env"] == "dev"
    # The token is never in a command's arguments
    assert not [args for _, args, _ in tofu.calls if "token-of-3631461" in " ".join(args)]


def test_a_plan_with_no_change_lists_no_bucket(deploy, tmp_path):
    d, _ = deploy(plan_rc=0)
    assert d.plan() == []
    assert json.loads((tmp_path / "synapse" / "changes.json").read_text()) == []


def test_a_failed_plan_fails_the_run_after_every_plan(deploy, tmp_path):
    d, _ = deploy(plan_rc=1)
    with pytest.raises(SystemExit, match="failed to plan: rapid-dev-provider-example"):
        d.plan()
    assert (tmp_path / "synapse" / "changes.json").exists()


def test_apply_applies_the_saved_plan_then_checks_a_new_plan_is_empty(deploy):
    d, tofu = deploy()
    d.plan()
    tofu.calls.clear()
    d.apply()
    commands = [(c, "-detailed-exitcode" in args) for c, args, _ in tofu.calls]
    assert commands == [("init", False), ("apply", False), ("plan", True), ("state", False)]
    assert tofu.calls[1][1][-1].endswith("synapse/rapid-dev-provider-example.tfplan")


def test_a_state_that_holds_its_token_stops_the_run_at_once(deploy):
    d, tofu = deploy()
    d.plan()
    tofu.state = '{"resources": [{"auth_token": "token-of-3631461"}]}'
    with pytest.raises(projects.StateHoldsToken):
        d.apply()


def test_a_failed_apply_still_checks_the_state_and_fails_the_run(deploy):
    d, tofu = deploy()
    d.plan()
    tofu.calls.clear()
    tofu.fails = {"apply"}
    with pytest.raises(SystemExit, match="failed to apply: rapid-dev-provider-example"):
        d.apply()
    assert [c for c, _, _ in tofu.calls][-1] == "state"


def test_run_each_runs_every_bucket_and_names_the_failed():
    def step(bucket):
        if bucket == "b":
            raise subprocess.CalledProcessError(1, ["tofu", "-chdir=x", "apply"])

    assert projects.run_each(["a", "b", "c"], step) == ["b"]


def test_run_each_stops_at_any_other_error():
    seen = []

    def step(bucket):
        seen.append(bucket)
        raise projects.StateHoldsToken(bucket)

    with pytest.raises(projects.StateHoldsToken):
        projects.run_each(["a", "b"], step)
    assert seen == ["a"]


def test_a_state_key_names_the_synapse_stack():
    key = projects.state_key("dev", "https://repo-staging.prod.sagebase.org", "rapid-test-a")
    assert key == "synapse/repo-staging.prod.sagebase.org/dev-rapid-test-a.tfstate"
