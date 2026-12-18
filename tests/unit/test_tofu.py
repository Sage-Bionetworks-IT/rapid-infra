"""
The OpenTofu root module, infra/, through the plans its tofu tests make: every resource is kept
when config drops it, the bucket policies, the order AWS needs, and the state's encryption.

Needs tofu (the version in infra/versions.tf) on PATH: the tests run `tofu test` with mock
providers, which needs no credentials.
"""

import fnmatch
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


@pytest.fixture(scope="module")
def bucket_plan() -> dict:
    """A plan of modules/provider-bucket's tests (tests/provider_bucket.tftest.hcl)."""
    return _test_plans("tests/provider_bucket.tftest.hcl")[
        "owner_txt_lists_the_owners_then_the_service_account"
    ]


def _actions(plan: dict) -> dict:
    return {rc["address"]: rc["change"]["actions"] for rc in plan["resource_changes"]}


def test_a_dropped_bucket_is_forgotten(plans):
    actions = _actions(plans["bucket_b_dropped"])
    assert not [address for address, act in actions.items() if "delete" in act]
    # Its bucket, policy and owner.txt are kept in AWS
    module = [a for a in actions if a.startswith('module.provider_bucket["rapid-test-b"]')]
    assert module and {a: actions[a] for a in module} == {a: ["forget"] for a in module}


def test_with_every_bucket_dropped_the_audit_trail_is_forgotten_too(plans):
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


def test_owner_txt_is_written_only_once_the_bucket_policy_is(bucket_plan):
    depends = _depends(bucket_plan)
    # S3 refuses a public statement until Block Public Access is on
    assert depends["module.provider_bucket.aws_s3_bucket_policy.this"] == [
        "aws_s3_bucket_public_access_block.this"
    ]
    # The policy keeps Synapse's accounts from writing owner.txt
    assert depends["aws_s3_object.owner_txt"] == ["module.provider_bucket"]


def test_each_resource_waits_for_what_aws_needs_first(plans):
    depends = _depends(plans["bucket_b_dropped"])
    # Object Lock needs versioning; the trail needs the policy, and its first log file the lock
    assert depends["aws_s3_bucket_object_lock_configuration.audit"] == ["module.audit_bucket"]
    assert depends["aws_s3_bucket_lifecycle_configuration.audit"] == ["module.audit_bucket"]
    assert depends["aws_cloudtrail.audit"] == [
        "module.audit_bucket",
        "aws_s3_bucket_object_lock_configuration.audit",
    ]
    # The trail records a bucket's objects before anything can reach them
    assert depends["module.provider_bucket"] == ["aws_cloudtrail.audit"]


def _planned(plan: dict, address: str) -> dict:
    modules = [plan["planned_values"]["root_module"]]
    while modules:
        module = modules.pop()
        modules += module.get("child_modules", [])
        for resource in module.get("resources", []):
            if resource["address"] == address:
                return resource["values"]
    raise KeyError(address)


A = "arn:aws:s3:::rapid-test-a"
SYNAPSE_ACCOUNTS = ["325565585839", "222222222222"]
STS_SESSIONS = {
    "StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS},
    "StringLike": {"aws:userid": "*:sts-*"},
}


def test_the_provider_bucket_policy_is_exactly_these_statements(bucket_plan):
    policy = _planned(bucket_plan, "module.provider_bucket.aws_s3_bucket_policy.this")
    synapse = {"AWS": [f"arn:aws:iam::{account}:root" for account in SYNAPSE_ACCOUNTS]}
    assert json.loads(policy["policy"])["Statement"] == [
        {
            "Sid": "DenyInsecureTransport",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": "s3:*",
            "Resource": [A, f"{A}/*"],
            "Condition": {"Bool": {"aws:SecureTransport": "false"}},
        },
        {
            "Sid": "ReadAccess",
            "Effect": "Allow",
            "Principal": synapse,
            "Action": ["s3:ListBucket*", "s3:GetBucketLocation"],
            "Resource": A,
        },
        {
            "Sid": "WriteAccess",
            "Effect": "Allow",
            "Principal": synapse,
            "Action": ["s3:*Object*", "s3:*MultipartUpload*"],
            "Resource": f"{A}/*",
        },
        # An upload session reads no object (HeadObject included)
        {
            "Sid": "DenyStsRead",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": "s3:GetObject*",
            "Resource": f"{A}/*",
            "Condition": STS_SESSIONS,
        },
        # ... deletes none, and adds no delete marker
        {
            "Sid": "DenyStsDelete",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": "s3:DeleteObject*",
            "Resource": f"{A}/*",
            "Condition": STS_SESSIONS,
        },
        # ... and creates an object only where none is
        {
            "Sid": "DenyStsOverwrite",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": "s3:PutObject",
            "Resource": f"{A}/*",
            "Condition": {
                **STS_SESSIONS,
                "Null": {"s3:if-none-match": "true"},
                "Bool": {"s3:ObjectCreationOperation": "true"},
            },
        },
        {
            "Sid": "DenySynapseOwnerFileWrite",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": ["s3:PutObject*", "s3:DeleteObject*"],
            "Resource": [f"{A}/owner.txt", f"{A}/*/owner.txt"],
            "Condition": {"StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS}},
        },
    ]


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


def test_the_owner_file_deny_covers_exactly_the_keys_synapse_reads_owners_from(bucket_plan):
    policy = _planned(bucket_plan, "module.provider_bucket.aws_s3_bucket_policy.this")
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
