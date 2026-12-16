"""
Plans, then applies, each provider bucket's Synapse project (infra/synapse) as the bucket's
service account, with one OpenTofu state per bucket. infra/deploy.sh runs it after the AWS root:

    SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}' \\
        python -m src.projects plan|apply <env> <build dir>

plan writes each bucket's variables and plan to <build dir>/synapse/, shows each plan with a
change, and lists those buckets in <build dir>/synapse/changes.json. apply applies exactly those
plans, then checks that a new plan of each is empty and that its state holds no token, and
writes each project's IDs to the job summary.

Each bucket's tofu runs with its service account's token only, as TF_VAR_synapse_token: an
ephemeral variable, which no state or plan file holds, and never with the other accounts'
tokens. Every bucket is planned or applied even when another fails; the run then fails, naming
each. A state that holds its token stops the run at once.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from src import tokens as service_account_tokens
from src.synapse_template import load_template
from src.tfvars import synapse_vars
from src.utils import load_context_config

ROOT = Path(__file__).parents[1]
# Synapse lets one user make 3 requests at once
PARALLELISM = 3
# Synapse credentials that no tofu run gets but its own token
CREDENTIALS = ("SYNAPSE_SERVICE_ACCOUNT_TOKENS", "SYNAPSE_AUTH_TOKEN")


class StateHoldsToken(Exception):
    """A bucket's state holds the token it was applied with."""


def state_key(env: str, endpoint: str, bucket: str) -> str:
    """One state per bucket and Synapse stack, so a state never mixes two Synapses."""
    return f"synapse/{urlparse(endpoint).hostname}/{env}-{bucket}.tfstate"


def run_each(buckets: list, step) -> list:
    """
    step(bucket) for every bucket, even after one fails; the buckets whose step failed. A
    failure is a tofu command's (CalledProcessError); any other error, StateHoldsToken among
    them, stops at once.
    """
    failed = []
    for bucket in buckets:
        try:
            step(bucket)
        except subprocess.CalledProcessError as e:
            print(
                f"{bucket}: {' '.join(e.cmd[:3])} failed (exit code {e.returncode})",
                file=sys.stderr,
            )
            failed.append(bucket)
    return failed


def holds_token(state: str, token: str) -> bool:
    """Whether a state (tofu state pull's JSON) holds the token anywhere."""
    return bool(token) and token in state


class Deploy:
    """One environment's Synapse projects, each bucket's planned or applied in <build>/synapse/."""

    def __init__(
        self, env: str, build: Path, config: dict, template: dict, tokens: dict, run=subprocess.run
    ):
        self.env, self.config, self.tokens, self.run = env, config, tokens, run
        self.vars = synapse_vars(env, config, template)
        self.dir = build / "synapse"

    def _token(self, bucket: str) -> str:
        return self.tokens[self.vars[bucket]["service_account_id"]]

    def tofu(self, bucket: str, *args: str, check=True, **kwargs) -> subprocess.CompletedProcess:
        """tofu in infra/synapse, with the bucket's service account's token only."""
        env = {k: v for k, v in os.environ.items() if k not in CREDENTIALS}
        env["TF_VAR_env"] = self.env
        env["TF_VAR_synapse_token"] = self._token(bucket)
        return self.run(
            ["tofu", f"-chdir={ROOT / 'infra' / 'synapse'}", *args], env=env, check=check, **kwargs
        )

    def build_file(self, bucket: str, suffix: str) -> Path:
        return self.dir / f"{bucket}.{suffix}"

    def init(self, bucket: str) -> None:
        key = state_key(self.env, self.config["SYNAPSE"]["endpoint"], bucket)
        self.tofu(
            bucket,
            "init",
            "-input=false",
            "-reconfigure",
            "-lockfile=readonly",
            f"-backend-config=bucket=rapid-{self.env}-tofu-state-{self.config['AWS_ACCOUNT']}",
            f"-backend-config=key={key}",
            stdout=subprocess.DEVNULL,
        )

    def _plan(self, bucket: str, *args: str) -> int:
        """tofu plan -detailed-exitcode of the bucket's variables: 0 no change, 2 changes."""
        done = self.tofu(
            bucket,
            "plan",
            "-input=false",
            "-detailed-exitcode",
            f"-parallelism={PARALLELISM}",
            f"-var-file={self.build_file(bucket, 'tfvars.json')}",
            *args,
            check=False,
        )
        if done.returncode not in (0, 2):
            raise subprocess.CalledProcessError(done.returncode, done.args)
        return done.returncode

    def plan(self) -> list:
        """Plan every bucket; the buckets whose plan changes something."""
        self.dir.mkdir(parents=True, exist_ok=True)
        changes = []

        def step(bucket):
            self.build_file(bucket, "tfvars.json").write_text(
                json.dumps(self.vars[bucket], indent=2)
            )
            self.init(bucket)
            if self._plan(bucket, f"-out={self.build_file(bucket, 'tfplan')}") == 2:
                changes.append(bucket)
                shown = self.tofu(
                    bucket,
                    "show",
                    "-no-color",
                    str(self.build_file(bucket, "tfplan")),
                    capture_output=True,
                    text=True,
                )
                _summary(f"### Synapse plan ({self.env}, {bucket})\n```\n{shown.stdout}```\n")

        failed = run_each(sorted(self.vars), step)
        (self.dir / "changes.json").write_text(json.dumps(changes))
        _output("synapse_changes", "true" if changes else "false")
        if failed:
            sys.exit(f"These buckets' projects failed to plan: {', '.join(failed)}")
        return changes

    def apply(self) -> None:
        """Apply each plan that changes something, and check what it leaves."""
        rows = []

        def step(bucket):
            self.init(bucket)
            try:
                self.tofu(
                    bucket,
                    "apply",
                    "-input=false",
                    f"-parallelism={PARALLELISM}",
                    str(self.build_file(bucket, "tfplan")),
                )
                rc = self._plan(bucket)
                if rc:
                    print(f"{bucket}: the plan after the apply is not empty", file=sys.stderr)
                    raise subprocess.CalledProcessError(rc, ["tofu", "plan"])
                out = self.tofu(bucket, "output", "-json", capture_output=True, text=True).stdout
                ids = {name: o["value"] for name, o in json.loads(out).items()}
                rows.append(f"| `{bucket}` | {ids['project_id']} | {ids['sts_folder_id']} |")
            finally:
                state = self.tofu(bucket, "state", "pull", capture_output=True, text=True).stdout
                if holds_token(state, self._token(bucket)):
                    raise StateHoldsToken(
                        f"{bucket}: its state holds the token it was applied with"
                    )

        changes = json.loads((self.dir / "changes.json").read_text())
        failed = run_each(changes, step)
        if rows:
            table = ["| Bucket | Project | sts folder |", "|---|---|---|", *rows]
            _summary(f"### Synapse projects ({self.env})\n" + "\n".join(table) + "\n")
        if failed:
            sys.exit(f"These buckets' projects failed to apply: {', '.join(failed)}")


def _summary(text: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text)


def _output(name: str, value: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            f.write(f"{name}={value}\n")


def main(command: str, env: str, build_dir: str) -> None:
    deploy = Deploy(
        env,
        Path(build_dir).resolve(),
        load_context_config(env, str(ROOT / "config" / "aws")),
        load_template(ROOT / "config" / "synapse" / f"{env}.yaml"),
        service_account_tokens.load(),
    )
    if command == "plan":
        deploy.plan()
    elif command == "apply":
        deploy.apply()
    else:
        sys.exit(f"usage: python -m src.projects plan|apply <env> <build dir>, not {command}")


if __name__ == "__main__":
    main(*sys.argv[1:])
