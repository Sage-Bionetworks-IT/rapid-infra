"""
infra/deploy.sh, run with stand-ins for aws, tofu and python that log each call: the order of its
steps, and what stops it.
"""

import os
import shutil
import subprocess

import pytest

from tests.conftest import ROOT

ACCOUNT = "111111111111"
STUBS = {
    "aws": """
case "$1 $2" in
  "sts get-caller-identity") echo 111111111111 ;;
  "secretsmanager get-secret-value") exit 254 ;;  # the secret has no value yet
  "secretsmanager put-secret-value") cat > "$LOG.put" ;;
esac
""",
    "tofu": """
case "$*" in
  *" plan "*) exit "${PLAN_RC:-0}" ;;
  *"output -json synapse_pat_secrets"*) echo '{"3000001": "rapid-dev-synapse-pat-3000001"}' ;;
  *"output -json"*) echo '{"provider_buckets": {"value": {}}}' ;;
  *" show "*) echo "the plan" ;;
esac
""",
    "python": """
case "$*" in
  *src.tokens*) exit "${TOKENS_RC:-0}" ;;
  *src.projects*) exit "${PROJECTS_RC:-0}" ;;
esac
""",
}


@pytest.fixture
def repo(tmp_path):
    """A copy of infra/deploy.sh with dev's config, and the stand-ins first on PATH."""
    (tmp_path / "infra").mkdir()
    shutil.copy(ROOT / "infra" / "deploy.sh", tmp_path / "infra")
    # The Synapse provider's build, which the deploy runs first
    build = tmp_path / "infra" / "synapse-provider.sh"
    build.write_text('#!/usr/bin/env bash\necho "synapse-provider.sh $*" >> "$LOG"\necho "true"\n')
    build.chmod(0o755)
    (tmp_path / "config" / "aws").mkdir(parents=True)
    (tmp_path / "config" / "aws" / "dev.yaml").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        stub = bin_dir / name
        stub.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "$LOG"\n{body}\n')
        stub.chmod(0o755)
    return tmp_path


def _run(repo, *args, **env):
    log = repo / "calls.log"
    run_env = {
        **os.environ,
        "PATH": f"{repo / 'bin'}:{os.environ['PATH']}",
        "LOG": str(log),
        "GITHUB_OUTPUT": str(repo / "github_output"),
        "GITHUB_STEP_SUMMARY": str(repo / "summary.md"),
        "SYNAPSE_SERVICE_ACCOUNT_TOKENS": '{"3000001": "token-1"}',
        **env,
    }
    done = subprocess.run(
        ["bash", str(repo / "infra" / "deploy.sh"), *args],
        env=run_env,
        capture_output=True,
        text=True,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return done, calls


def _commands(calls):
    """Each call's program and subcommand, as `tofu plan`."""
    return [" ".join(w for w in c.split()[:3] if not w.startswith("-chdir")) for c in calls]


def test_plan_renders_the_config_checks_the_tokens_then_plans(repo):
    done, calls = _run(repo, "plan", "dev", PLAN_RC="2")
    assert done.returncode == 0, done.stderr
    build = repo / "build" / "dev"
    assert _commands(calls) == [
        "aws sts get-caller-identity",
        "synapse-provider.sh " + str(repo / "build" / "providers"),
        "tofu init",
        "python -m src.tfvars",
        "python -m src.tokens",
        "tofu plan",
        "tofu show",
        "python -m src.projects",
    ]
    assert f"-backend-config=bucket=rapid-dev-tofu-state-{ACCOUNT}" in calls[2]
    assert "-backend-config=key=aws/dev.tfstate" in calls[2] and "-lockfile=readonly" in calls[2]
    assert f"-out={build}/aws.tfplan" in calls[5] and "-detailed-exitcode" in calls[5]
    assert calls[7].endswith(f"src.projects plan dev {build}")
    assert (repo / "github_output").read_text() == "aws_changes=true\n"
    assert "the plan" in (repo / "summary.md").read_text()


def test_a_plan_with_no_change_says_so(repo):
    done, _ = _run(repo, "plan", "dev", PLAN_RC="0")
    assert done.returncode == 0, done.stderr
    assert (repo / "github_output").read_text() == "aws_changes=false\n"


def test_a_missing_token_stops_the_plan_before_it_plans(repo):
    done, calls = _run(repo, "plan", "dev", TOKENS_RC="1")
    assert done.returncode == 1
    assert "tofu plan" not in _commands(calls)


def test_a_failed_plan_fails_before_any_synapse_plan(repo):
    done, calls = _run(repo, "plan", "dev", PLAN_RC="1")
    assert done.returncode == 1
    assert "python -m src.projects" not in _commands(calls)


def test_a_failed_synapse_plan_fails_after_the_aws_plans_changes_are_out(repo):
    done, _ = _run(repo, "plan", "dev", PLAN_RC="2", PROJECTS_RC="1")
    assert done.returncode == 1
    assert (repo / "github_output").read_text() == "aws_changes=true\n"


def test_an_environment_without_config_stops_before_any_call(repo):
    done, calls = _run(repo, "plan", "staging")
    assert done.returncode == 1 and "no config/aws/staging.yaml" in done.stderr
    assert calls == []


def test_apply_applies_the_saved_plan_puts_the_tokens_then_plans_again(repo):
    # The plan's directory, as plan left it or the plan job's artifact holds it
    build = repo / "build" / "dev"
    build.mkdir(parents=True)
    done, calls = _run(repo, "apply", "dev", PLAN_RC="0")
    assert done.returncode == 0, done.stderr
    assert _commands(calls) == [
        "aws sts get-caller-identity",
        "synapse-provider.sh " + str(repo / "build" / "providers"),
        "tofu init",
        "tofu apply",
        "tofu output",
        "aws secretsmanager get-secret-value",
        "aws secretsmanager put-secret-value",
        "tofu plan",
        "python -m src.projects",
    ]
    assert calls[3].endswith(f"apply -input=false {build}/aws.tfplan")
    assert calls[8].endswith(f"src.projects apply dev {build}")
    # The token goes in on stdin, never in a process's arguments
    assert (repo / "calls.log.put").read_text() == "token-1"
    assert not [c for c in calls if "token-1" in c]


def test_a_change_left_after_the_apply_fails_it_before_any_synapse_apply(repo):
    done, calls = _run(repo, "apply", "dev", PLAN_RC="2")
    assert done.returncode == 1 and "not empty" in done.stderr
    assert "python -m src.projects" not in _commands(calls)


def test_a_service_account_without_a_token_fails_the_apply(repo):
    done, calls = _run(repo, "apply", "dev", SYNAPSE_SERVICE_ACCOUNT_TOKENS="{}")
    assert done.returncode != 0
    assert "tofu plan" not in _commands(calls)
