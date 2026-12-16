"""
The OpenTofu root modules under infra/: every resource is kept in AWS when config drops it, and
the plans that tofu test makes show it.

Needs tofu (the version in infra/aws/versions.tf) on PATH: the tests run `tofu test` with mock
providers, which needs no credentials.
"""

import fnmatch
import json
import re
import subprocess

import pytest

from tests.conftest import ROOT

AWS = ROOT / "infra" / "aws"
RESOURCE = re.compile(r'^resource\s+"([^"]+)"\s+"([^"]+)"\s*\{', re.MULTILINE)


def _block(text: str, start: int) -> str:
    """The text of the block whose opening brace is the last character before start."""
    depth = 1
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    raise ValueError("unclosed block")


def test_every_resource_is_kept_when_config_drops_it():
    # tofu test cannot read a resource's lifecycle, so this reads the .tf files themselves
    blocks = {
        f"{path.relative_to(ROOT)}: {m[1]}.{m[2]}": _block(path.read_text(), m.end())
        for path in sorted((ROOT / "infra").rglob("*.tf"))
        if ".terraform" not in path.parts
        for m in RESOURCE.finditer(path.read_text())
    }
    assert blocks
    for where, block in blocks.items():
        lifecycle = re.search(r"\blifecycle\s*\{", block)
        assert lifecycle, f"{where} has no lifecycle block"
        assert re.search(
            r"^\s*destroy\s*=\s*false\s*$", _block(block, lifecycle.end()), re.M
        ), f"{where}'s lifecycle must set destroy = false"


def _tofu(*args: str, cwd=AWS) -> subprocess.CompletedProcess:
    return subprocess.run(["tofu", *args], cwd=cwd, capture_output=True, text=True, check=False)


@pytest.fixture(scope="module")
def retention_plan() -> dict:
    """The plan of tests/retention.tftest.hcl's run bucket_b_dropped, as tofu show -json gives it."""
    init = _tofu("init", "-backend=false", "-input=false", "-lockfile=readonly")
    assert init.returncode == 0, init.stdout + init.stderr
    run = _tofu("test", "-json", "-verbose", "-filter=tests/retention.tftest.hcl")
    assert run.returncode == 0, run.stdout + run.stderr
    plans = [json.loads(line) for line in run.stdout.splitlines() if '"test_plan"' in line]
    (plan,) = [m["test_plan"] for m in plans if m.get("type") == "test_plan"]
    return plan


def test_a_dropped_bucket_is_forgotten_never_destroyed(retention_plan):
    actions = {rc["address"]: rc["change"]["actions"] for rc in retention_plan["resource_changes"]}
    dropped = {address for address in actions if '"rapid-test-b"' in address}
    # The bucket, its hardening, its CORS and its owner.txt
    assert len(dropped) == 8
    assert {address: actions[address] for address in dropped} == {a: ["forget"] for a in dropped}
    assert not [a for a, act in actions.items() if "delete" in act]


def _planned(plan: dict, address: str) -> dict:
    modules = [plan["planned_values"]["root_module"]]
    while modules:
        module = modules.pop()
        modules += module.get("child_modules", [])
        for resource in module.get("resources", []):
            if resource["address"] == address:
                return resource["values"]
    raise KeyError(address)


def test_the_owner_file_deny_covers_exactly_the_keys_synapse_reads_owners_from(retention_plan):
    policy = _planned(
        retention_plan, 'module.provider_bucket["rapid-test-a"].aws_s3_bucket_policy.this'
    )
    (deny,) = [
        s
        for s in json.loads(policy["policy"])["Statement"]
        if s["Sid"] == "DenySynapseOwnerFileWrite"
    ]

    def denied(key):
        # IAM's * matches any characters, / included, as fnmatch's does
        arn = f"arn:aws:s3:::rapid-test-a/{key}"
        return any(fnmatch.fnmatchcase(arn, r) for r in deny["Resource"])

    assert denied("owner.txt") and denied("study/owner.txt") and denied("a/b/owner.txt")
    assert not denied("study_owner.txt") and not denied("study/owner.txt.bak")
