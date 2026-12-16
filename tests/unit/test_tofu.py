"""
The OpenTofu root modules under infra/: every resource is kept in AWS when config drops it, and
the plans that tofu test makes show it.

Needs tofu (the version in infra/aws/versions.tf) on PATH, and TF_CLI_CONFIG_FILE from
infra/synapse-provider.sh: the tests run `tofu test` with mock providers, which needs no
credentials.
"""

import fnmatch
import json
import re
import subprocess

import pytest

from src.synapse_template import PERMISSIONS
from tests.conftest import ROOT

AWS = ROOT / "infra" / "aws"
SYNAPSE = ROOT / "infra" / "synapse"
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
def plans() -> dict:
    """
    By run, the plans of tests/retention.tftest.hcl's plan runs, each as tofu show -json gives
    it.
    """
    init = _tofu("init", "-backend=false", "-input=false", "-lockfile=readonly")
    assert init.returncode == 0, init.stdout + init.stderr
    run = _tofu("test", "-json", "-verbose", "-filter=tests/retention.tftest.hcl")
    assert run.returncode == 0, run.stdout + run.stderr
    messages = [json.loads(line) for line in run.stdout.splitlines()]
    return {m["@testrun"]: m["test_plan"] for m in messages if m.get("type") == "test_plan"}


def _actions(plan: dict) -> dict:
    return {rc["address"]: rc["change"]["actions"] for rc in plan["resource_changes"]}


def test_a_dropped_bucket_is_forgotten_never_destroyed(plans):
    actions = _actions(plans["bucket_b_dropped"])
    dropped = {address for address in actions if '"rapid-test-b"' in address}
    # The bucket, its hardening, its CORS, its owner.txt and its EventBridge notification
    assert len(dropped) == 9
    assert {address: actions[address] for address in dropped} == {a: ["forget"] for a in dropped}
    assert not [a for a, act in actions.items() if "delete" in act]


def test_with_every_bucket_dropped_the_audit_trail_and_sync_pipeline_are_forgotten_too(plans):
    actions = _actions(plans["every_bucket_dropped"])
    assert [a for a in actions if a.startswith(("aws_cloudtrail.audit", "module.audit_bucket"))]
    assert [a for a in actions if a.startswith("module.sync_pipeline[0].aws_sfn_state_machine")]
    assert set(map(tuple, actions.values())) == {("forget",)}


def test_each_resource_waits_for_what_aws_needs_first(plans):
    root = plans["bucket_b_dropped"]["configuration"]["root_module"]
    depends = {r["address"]: r.get("depends_on") for r in root["resources"]}
    for module in root["module_calls"].values():
        for r in module["module"]["resources"]:
            depends[f"module.{r['address']}"] = r.get("depends_on")
    # S3 refuses a public statement until Block Public Access is on
    assert depends["module.aws_s3_bucket_policy.this"] == ["aws_s3_bucket_public_access_block.this"]
    # The policy keeps Synapse's accounts from writing owner.txt
    assert depends["aws_s3_object.owner_txt"] == ["module.provider_bucket"]
    # Object Lock needs versioning; the trail needs the policy, and its first log file the lock
    assert depends["aws_s3_bucket_object_lock_configuration.audit"] == ["module.audit_bucket"]
    assert depends["aws_s3_bucket_lifecycle_configuration.audit"] == ["module.audit_bucket"]
    assert depends["aws_cloudtrail.audit"] == [
        "module.audit_bucket",
        "aws_s3_bucket_object_lock_configuration.audit",
    ]
    # A bucket's EventBridge notification needs the bucket
    assert root["module_calls"]["sync_pipeline"]["depends_on"] == ["module.provider_bucket"]


def _planned(plan: dict, address: str) -> dict:
    modules = [plan["planned_values"]["root_module"]]
    while modules:
        module = modules.pop()
        modules += module.get("child_modules", [])
        for resource in module.get("resources", []):
            if resource["address"] == address:
                return resource["values"]
    raise KeyError(address)


def test_the_owner_file_deny_covers_exactly_the_keys_synapse_reads_owners_from(plans):
    policy = _planned(
        plans["bucket_b_dropped"],
        'module.provider_bucket["rapid-test-a"].aws_s3_bucket_policy.this',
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


def test_the_synapse_provider_build_is_the_version_the_root_requires_and_locks():
    build = (ROOT / "infra" / "synapse-provider.sh").read_text()
    (version,) = re.findall(r"^version=(\S+)$", build, re.M)
    assert re.search(r"^commit=[0-9a-f]{40}$", build, re.M)
    versions = (ROOT / "infra" / "synapse" / "versions.tf").read_text()
    assert f'version = "= {version}"' in versions
    lock = (ROOT / "infra" / "synapse" / ".terraform.lock.hcl").read_text()
    assert f'version     = "{version}"' in lock
    # linux_amd64 for CI and darwin_arm64 for Apple-silicon laptops
    assert len(re.findall(r'"h1:', lock)) == 2


@pytest.fixture(scope="module")
def synapse_plan() -> dict:
    """
    A plan of the Synapse root's tests (tests/project.tftest.hcl), with the provider from
    infra/synapse-provider.sh's mirror, which TF_CLI_CONFIG_FILE names.
    """
    init = _tofu("init", "-backend=false", "-input=false", "-lockfile=readonly", cwd=SYNAPSE)
    assert init.returncode == 0, init.stdout + init.stderr
    run = _tofu("test", "-json", "-verbose", "-filter=tests/project.tftest.hcl", cwd=SYNAPSE)
    assert run.returncode == 0, run.stdout + run.stderr
    messages = [json.loads(line) for line in run.stdout.splitlines()]
    plans = {m["@testrun"]: m["test_plan"] for m in messages if m.get("type") == "test_plan"}
    return plans["each_sharing_setting_is_its_configs_plus_the_service_account_as_administrator"]


def test_each_sharing_setting_waits_for_the_bucket_to_be_the_upload_destination(synapse_plan):
    depends = {
        r["address"]: r.get("depends_on")
        for r in synapse_plan["configuration"]["root_module"]["resources"]
    }
    # No upload through Synapse lands outside the bucket once anyone else has access
    assert depends["synapse_acl.sts_folder"] == ["synapse_upload_destination.project"]
    # project_acl's principals never inherit access to the sts folder
    assert depends["synapse_acl.project"] == [
        "synapse_upload_destination.project",
        "synapse_acl.sts_folder",
    ]
    # Only sts_acl's principals ever get upload credentials
    assert depends["synapse_upload_destination.sts"] == ["synapse_acl.sts_folder"]


def test_the_service_account_is_each_acls_administrator(synapse_plan):
    resources = synapse_plan["planned_values"]["root_module"]["resources"]
    for acl in [r for r in resources if r["type"] == "synapse_acl"]:
        access = {a["principal_id"]: a["access_type"] for a in acl["values"]["resource_access"]}
        assert sorted(access["3000001"]) == sorted(PERMISSIONS["admin"]), acl["address"]
