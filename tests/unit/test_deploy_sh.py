"""
infra/deploy.sh, run with stand-ins for aws, tofu, curl and python3 that log each call: the order
of its steps, where the tokens go, and what stops it.
"""

import os
import shutil
import subprocess

import pytest

from tests.conftest import ROOT

# Each stand-in logs its call, and logs to $LOG.env when its environment holds a token
LOG_CALL = 'echo "$(basename "$0") $*" >> "$LOG"\nenv | grep -q token- && echo "$0" >> "$LOG.env"\n'
STUBS = {
    "aws": """
case "$1 $2" in
  # The secret's value, or none yet
  "secretsmanager get-secret-value") [ -n "${SECRET_VALUE:-}" ] && echo "$SECRET_VALUE" || exit 254 ;;
  "secretsmanager put-secret-value") cat > "$LOG.put" ;;
esac
""",
    "tofu": """
# The state's secrets, and the plan's unless PLANNED_SECRETS is set
secrets='{"3000001": "rapid-dev-synapse-pat-3000001"}'
for arg; do case $arg in -var-file=*) cat "${arg#-var-file=}" > "$LOG.var-file" ;; esac; done
case "$*" in
  *" plan "*) exit "${PLAN_RC:-0}" ;;
  *"output -json synapse_pat_secrets"*) [ -z "${OUTPUT_RC:-}" ] || exit "$OUTPUT_RC"; echo "$secrets" ;;
  *" show -json "*) printf '{"planned_values": {"outputs": {"synapse_pat_secrets": {"value": %s}}}}' \
    "${PLANNED_SECRETS:-$secrets}" ;;
  *"output -raw synapse_endpoint"*) echo https://repo-prod.prod.sagebase.org ;;
  *"output -json projects"*) echo '{"rapid-dev-a": {"project_id": "syn1", "sts_folder_id": "syn2"}}' ;;
  *" state pull"*) echo "{\\"state\\": \\"${STATE_HOLDS:-}\\"}" ;;
  *" show "*) echo "the plan" ;;
esac
""",
    "curl": """
cat > "$LOG.curl"
echo "{\\"ownerId\\": \\"${TOKEN_USER:-3000001}\\"}"
""",
    # pip, which makes the bundle with a console script and its wheel's metadata
    "python3": """
while [ $# -gt 0 ]; do
  if [ "$1" = --target ]; then
    mkdir -p "$2/bin" "$2/tqdm-1.dist-info"
    touch "$2/bin/tqdm" "$2/tqdm-1.dist-info/RECORD" "$2/tqdm-1.dist-info/METADATA"
  fi
  shift
done
""",
}


@pytest.fixture
def repo(tmp_path):
    """A copy of infra/deploy.sh with dev's config, and the stand-ins first on PATH."""
    (tmp_path / "infra").mkdir()
    shutil.copy(ROOT / "infra" / "deploy.sh", tmp_path / "infra")
    # The Synapse provider's build, which the deploy runs first
    build = tmp_path / "infra" / "synapse-provider.sh"
    build.write_text(
        f"#!/usr/bin/env bash\n{LOG_CALL}"
        '[ -z "${PROVIDER_RC:-}" ] || exit "$PROVIDER_RC"\necho "true"\n'
    )
    build.chmod(0o755)
    # The validator's download, which puts a stand-in binary in its folder
    validator = tmp_path / "infra" / "rddc-sidecar.sh"
    validator.write_text(
        f'#!/usr/bin/env bash\n{LOG_CALL}mkdir -p "$1" && touch "$1/rddc-sidecar"\n'
    )
    validator.chmod(0o755)
    (tmp_path / "config" / "aws").mkdir(parents=True)
    (tmp_path / "config" / "aws" / "dev.yaml").write_text("")
    (tmp_path / "src" / "lambda_sync").mkdir(parents=True)
    (tmp_path / "src" / "lambda_sync" / "sync.py").write_text("")
    (tmp_path / "src" / "lambda_prepare").mkdir(parents=True)
    (tmp_path / "src" / "lambda_prepare" / "prepare.py").write_text("")
    (tmp_path / "src" / "telemetry.py").write_text("")
    (tmp_path / "src" / "lambda_explorer").mkdir(parents=True)
    (tmp_path / "src" / "lambda_explorer" / "explorer.py").write_text("")
    (tmp_path / "src" / "web").mkdir(parents=True)
    (tmp_path / "src" / "web" / "NOTICE").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        stub = bin_dir / name
        stub.write_text(f"#!/usr/bin/env bash\n{LOG_CALL}{body}\n")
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


BUILD = ["synapse-provider.sh", "python3 -m pip", "python3 -m pip", "rddc-sidecar.sh", "tofu init"]


def test_plan_builds_the_bundles_then_plans_once(repo):
    done, calls = _run(repo, "plan", "dev", PLAN_RC="2")
    assert done.returncode == 0, done.stderr
    assert [c.split(" /")[0] for c in _commands(calls)] == [
        *BUILD,
        "tofu plan",
        "tofu show",
        "tofu show",
        "aws secretsmanager get-secret-value",
    ]
    assert (
        f"--target {repo}/build/lambda/dev/sync " in calls[1]
        and "manylinux_2_28_aarch64" in calls[1]
    )
    bundle = repo / "build" / "lambda" / "dev" / "sync"
    assert (bundle / "sync.py").exists() and (bundle / "tqdm-1.dist-info" / "METADATA").exists()
    assert (bundle / "telemetry.py").exists()
    # Each names the Python that ran pip, so another machine's bundle would differ
    assert not (bundle / "bin").exists() and not (bundle / "tqdm-1.dist-info" / "RECORD").exists()
    explorer = repo / "build" / "lambda" / "dev" / "explorer"
    assert (explorer / "explorer.py").exists() and (explorer / "web" / "NOTICE").exists()
    # Prepare's bundle holds its wheels, its modules and the validator's arm64 Linux build
    prepare = repo / "build" / "lambda" / "dev" / "prepare"
    assert f"--target {prepare} " in calls[2] and "lambda_prepare/requirements.txt" in calls[2]
    assert calls[3].endswith(f"rddc-sidecar.sh {prepare} aarch64-unknown-linux-musl")
    assert (prepare / "prepare.py").exists() and (prepare / "rddc-sidecar").exists()
    assert (prepare / "telemetry.py").exists() and not (prepare / "bin").exists()
    assert f"-out={repo}/build/dev/infra.tfplan" in calls[5] and "-detailed-exitcode" in calls[5]
    # The secret has no value yet, so it differs from the token
    assert (repo / "github_output").read_text() == "changes=true\nsecret_changes=true\n"
    assert "the plan" in (repo / "summary.md").read_text()


def test_a_plan_with_no_change_says_so(repo):
    done, _ = _run(repo, "plan", "dev", PLAN_RC="0", SECRET_VALUE="token-1")
    assert done.returncode == 0, done.stderr
    assert (repo / "github_output").read_text() == "changes=false\nsecret_changes=false\n"


def test_a_rotated_token_is_a_change_though_no_plan_shows_one(repo):
    done, _ = _run(repo, "plan", "dev", PLAN_RC="0", SECRET_VALUE="the token before")
    assert done.returncode == 0, done.stderr
    assert "secret_changes=true" in (repo / "github_output").read_text()


def test_a_plan_checks_the_secrets_it_leaves_not_the_states(repo):
    # A retired service account's token can go once the plan drops its last bucket
    done, calls = _run(
        repo, "plan", "dev", PLANNED_SECRETS="{}", SYNAPSE_SERVICE_ACCOUNT_TOKENS="{}"
    )
    assert done.returncode == 0, done.stderr
    assert "tofu output" not in _commands(calls)
    assert "secret_changes=false" in (repo / "github_output").read_text()


def test_tofu_gets_the_tokens_on_a_pipe_and_no_process_in_its_environment(repo):
    done, calls = _run(repo, "plan", "dev", PLAN_RC="2", SYNAPSE_AUTH_TOKEN="token-2")
    assert done.returncode == 0, done.stderr
    assert (repo / "calls.log.var-file").read_text() == 'synapse_tokens = {"3000001":"token-1"}\n'
    assert not [c for c in calls if "token-" in c]
    assert not (repo / "calls.log.env").exists()


def test_a_failed_provider_build_stops_the_deploy(repo):
    done, calls = _run(repo, "plan", "dev", PROVIDER_RC="1")
    assert done.returncode != 0
    assert "tofu init" not in _commands(calls)


def test_a_failed_plan_sets_no_output(repo):
    done, _ = _run(repo, "plan", "dev", PLAN_RC="1")
    assert done.returncode == 1
    assert not (repo / "github_output").exists()


@pytest.mark.parametrize("args", [("plan", "staging"), ("destroy", "dev")])
def test_an_environment_without_config_or_another_command_stops_before_any_call(repo, args):
    done, calls = _run(repo, *args)
    assert done.returncode == 1 and done.stderr
    assert calls == []


def test_apply_applies_the_saved_plan_puts_the_tokens_then_plans_again(repo):
    # The plan's directory, as plan left it or the plan job's artifact holds it
    build = repo / "build" / "dev"
    build.mkdir(parents=True)
    done, calls = _run(repo, "apply", "dev", PLAN_RC="0")
    assert done.returncode == 0, done.stderr
    assert [c.split(" /")[0] for c in _commands(calls)] == [
        *BUILD,
        "tofu apply",
        "tofu output",
        "aws secretsmanager get-secret-value",
        "tofu output",
        # Synapse says whose the token is before it goes into the secret
        "curl -fsS -H",
        "aws secretsmanager put-secret-value",
        "tofu plan",
        "tofu state",
        "tofu output",
    ]
    assert calls[5].endswith(f"{build}/infra.tfplan")
    assert "https://repo-prod.prod.sagebase.org/repo/v1/userProfile" in calls[9]
    # The token goes in on stdin, never in a process's arguments
    assert (repo / "calls.log.curl").read_text() == "Authorization: Bearer token-1\n"
    assert (repo / "calls.log.put").read_text() == "token-1"
    assert not [c for c in calls if "token-1" in c]
    assert "| `rapid-dev-a` | syn1 | syn2 |" in (repo / "summary.md").read_text()


def test_another_users_token_is_never_put_into_a_secret(repo):
    done, calls = _run(repo, "apply", "dev", TOKEN_USER="3000009")
    assert done.returncode == 1 and "is user 3000009's" in done.stderr
    assert "aws secretsmanager put-secret-value" not in _commands(calls)


def test_a_change_left_after_the_apply_fails_it(repo):
    done, calls = _run(repo, "apply", "dev", PLAN_RC="2", SECRET_VALUE="token-1")
    assert done.returncode == 1 and "not empty" in done.stderr
    assert "tofu state" not in _commands(calls)


def test_a_service_account_without_a_token_fails_the_apply(repo):
    done, calls = _run(repo, "apply", "dev", SYNAPSE_SERVICE_ACCOUNT_TOKENS="{}")
    assert done.returncode != 0
    assert "tofu plan" not in _commands(calls)


def test_an_unread_state_fails_the_apply_before_any_secret(repo):
    done, calls = _run(repo, "apply", "dev", OUTPUT_RC="1")
    assert done.returncode != 0
    assert not {"aws secretsmanager get-secret-value", "tofu plan"} & set(_commands(calls))


def test_a_secret_that_holds_its_token_is_left_as_it_is(repo):
    done, calls = _run(repo, "apply", "dev", PLAN_RC="0", SECRET_VALUE="token-1")
    assert done.returncode == 0, done.stderr
    assert not {"curl -fsS -H", "aws secretsmanager put-secret-value"} & set(_commands(calls))


def test_a_state_that_holds_a_token_fails_the_apply(repo):
    done, _ = _run(repo, "apply", "dev", PLAN_RC="0", SECRET_VALUE="token-1", STATE_HOLDS="token-1")
    assert done.returncode == 1 and "state holds a token" in done.stderr
