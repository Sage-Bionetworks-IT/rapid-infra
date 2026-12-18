"""
The OpenTofu root module, infra/, through the plans its tofu tests make: every resource is kept
when config drops it, the order AWS needs, the audit bucket's lock, and the state's encryption.

Needs tofu (the version in infra/versions.tf) on PATH: the tests run `tofu test` with mock
providers, which needs no credentials.
"""

import json
import os
import re
import subprocess

import pytest

from tests.conftest import ROOT

INFRA = ROOT / "infra"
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
    for where, block in blocks.items():
        lifecycle = re.search(r"\blifecycle\s*\{", block)
        assert lifecycle, f"{where} has no lifecycle block"
        assert re.search(
            r"^\s*destroy\s*=\s*false\s*$", _block(block, lifecycle.end()), re.M
        ), f"{where}'s lifecycle must set destroy = false"


def _tofu(*args: str) -> subprocess.CompletedProcess:
    # The tests' environment, which the backend reads before any run
    env = {**os.environ, "TF_VAR_env": "test", "TF_VAR_config_dir": "tests/config"}
    return subprocess.run(
        ["tofu", *args], cwd=INFRA, env=env, capture_output=True, text=True, check=False
    )


def _test_plans(test_file: str) -> dict:
    """By run, the plans of a test file's plan runs, each as tofu show -json gives it."""
    init = _tofu("init", "-backend=false", "-input=false", "-lockfile=readonly")
    assert init.returncode == 0, init.stdout + init.stderr
    run = _tofu("test", "-json", "-verbose", f"-filter={test_file}")
    assert run.returncode == 0, run.stdout + run.stderr
    messages = [json.loads(line) for line in run.stdout.splitlines()]
    return {m["@testrun"]: m["test_plan"] for m in messages if m.get("type") == "test_plan"}


@pytest.fixture(scope="module")
def plans() -> dict:
    """The plans of infra/tests/root.tftest.hcl's plan runs."""
    return _test_plans("tests/root.tftest.hcl")


def _actions(plan: dict) -> dict:
    return {rc["address"]: rc["change"]["actions"] for rc in plan["resource_changes"]}


def test_with_every_bucket_dropped_the_audit_trail_is_forgotten(plans):
    actions = _actions(plans["every_bucket_dropped"])
    assert [a for a in actions if a.startswith(("aws_cloudtrail.audit", "module.audit_bucket"))]
    assert actions == {a: ["forget"] for a in actions}


def _depends(plan: dict) -> dict:
    """By address, each resource's and module call's depends_on in a plan's configuration."""
    root = plan["configuration"]["root_module"]
    depends = {r["address"]: r.get("depends_on") for r in root["resources"]}
    for name, call in root.get("module_calls", {}).items():
        depends[f"module.{name}"] = call.get("depends_on")
        for r in call["module"].get("resources", []):
            depends[f"module.{name}.{r['address']}"] = r.get("depends_on")
    return depends


def test_each_resource_waits_for_what_aws_needs_first(plans):
    depends = _depends(plans["bucket_b_dropped"])
    # Object Lock needs versioning; the trail needs the policy, and its first log file the lock
    assert depends["aws_s3_bucket_object_lock_configuration.audit"] == ["module.audit_bucket"]
    assert depends["aws_s3_bucket_lifecycle_configuration.audit"] == ["module.audit_bucket"]
    assert depends["aws_cloudtrail.audit"] == [
        "module.audit_bucket",
        "aws_s3_bucket_object_lock_configuration.audit",
    ]


def _planned(plan: dict, address: str) -> dict:
    modules = [plan["planned_values"]["root_module"]]
    while modules:
        module = modules.pop()
        modules += module.get("child_modules", [])
        for resource in module.get("resources", []):
            if resource["address"] == address:
                return resource["values"]
    raise KeyError(address)


def test_the_audit_bucket_locks_objects(plans):
    bucket = _planned(plans["bucket_b_dropped"], "module.audit_bucket[0].aws_s3_bucket.this")
    assert bucket["object_lock_enabled"] is True


def test_every_bucket_is_a_hardened_bucket():
    # Every aws_s3_bucket is modules/hardened-bucket's, so every bucket gets its hardening
    buckets = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "infra").rglob("*.tf")
        if ".terraform" not in path.parts
        for m in RESOURCE.finditer(path.read_text())
        if m[1] == "aws_s3_bucket"
    ]
    assert buckets == ["infra/modules/hardened-bucket/main.tf"]


def test_every_state_and_plan_is_encrypted_with_the_bootstraps_key():
    versions = (ROOT / "infra" / "versions.tf").read_text()
    alias = (ROOT / "infra" / "state.yaml").read_text()
    assert "alias/rapid-${Environment}-tofu-state" in alias
    assert 'kms_key_id = "alias/rapid-${var.env}-tofu-state"' in versions
    assert len(re.findall(r"^\s*enforced\s*=\s*true$", versions, re.M)) == 2
