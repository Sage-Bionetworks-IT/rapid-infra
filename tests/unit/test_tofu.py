"""
The OpenTofu root modules under infra/, through the plans their tofu tests make: every resource
is kept when config drops it, the bucket policies, the order AWS and Synapse need, the Synapse
ACLs, and the pins of the Synapse provider and of the state's encryption.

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


def _test_plans(cwd, test_file: str) -> dict:
    """By run, the plans of a root's test file's plan runs, each as tofu show -json gives it."""
    init = _tofu("init", "-backend=false", "-input=false", "-lockfile=readonly", cwd=cwd)
    assert init.returncode == 0, init.stdout + init.stderr
    run = _tofu("test", "-json", "-verbose", f"-filter={test_file}", cwd=cwd)
    assert run.returncode == 0, run.stdout + run.stderr
    messages = [json.loads(line) for line in run.stdout.splitlines()]
    return {m["@testrun"]: m["test_plan"] for m in messages if m.get("type") == "test_plan"}


@pytest.fixture(scope="module")
def plans() -> dict:
    """The plans of infra/aws/tests/retention.tftest.hcl's plan runs."""
    return _test_plans(AWS, "tests/retention.tftest.hcl")


def _actions(plan: dict) -> dict:
    return {rc["address"]: rc["change"]["actions"] for rc in plan["resource_changes"]}


def test_a_dropped_bucket_is_forgotten_never_destroyed(plans):
    actions = _actions(plans["bucket_b_dropped"])
    dropped = {address for address in actions if '"rapid-test-b"' in address}
    # The bucket, its hardening, its CORS, its owner.txt and its EventBridge notification
    assert {a.split(".")[-2] for a in dropped} == {
        "aws_s3_bucket",
        "aws_s3_bucket_public_access_block",
        "aws_s3_bucket_ownership_controls",
        "aws_s3_bucket_server_side_encryption_configuration",
        "aws_s3_bucket_versioning",
        "aws_s3_bucket_policy",
        "aws_s3_bucket_cors_configuration",
        "aws_s3_object",
        "aws_s3_bucket_notification",
    }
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
    for name, call in root["module_calls"].items():
        depends[f"module.{name}"] = call.get("depends_on")
        for r in call["module"]["resources"]:
            depends[f"module.{name}.{r['address']}"] = r.get("depends_on")
    # S3 refuses a public statement until Block Public Access is on
    assert depends["module.provider_bucket.aws_s3_bucket_policy.this"] == [
        "aws_s3_bucket_public_access_block.this"
    ]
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
    assert depends["module.sync_pipeline"] == ["module.provider_bucket"]
    # A function starts with its log permissions, and the run with its functions and policy
    assert depends["module.sync_pipeline.aws_lambda_function.function"] == [
        "aws_iam_role_policy_attachment.function_logs",
        "aws_iam_role_policy.function",
    ]
    assert depends["module.sync_pipeline.aws_sfn_state_machine.sync"] == [
        "aws_iam_role_policy.state_machine",
        "aws_lambda_function.function",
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


A = "arn:aws:s3:::rapid-test-a"
SYNAPSE_ACCOUNTS = ["325565585839"]
STS_SESSIONS = {
    "StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS},
    "StringLike": {"aws:userid": "*:sts-*"},
}


def test_the_provider_bucket_policy_is_exactly_these_statements(plans):
    policy = _planned(
        plans["bucket_b_dropped"],
        'module.provider_bucket["rapid-test-a"].aws_s3_bucket_policy.this',
    )
    synapse = {"AWS": ["arn:aws:iam::325565585839:root"]}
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
    assert buckets == ["infra/aws/modules/hardened-bucket/main.tf"]


@pytest.mark.parametrize("root", ["aws", "synapse"])
def test_every_state_and_plan_is_encrypted_with_the_bootstraps_key(root):
    versions = (ROOT / "infra" / root / "versions.tf").read_text()
    alias = (ROOT / "infra" / "state.yaml").read_text()
    assert "alias/rapid-${Environment}-tofu-state" in alias
    assert 'kms_key_id = "alias/rapid-${var.env}-tofu-state"' in versions
    assert len(re.findall(r"^\s*enforced\s*=\s*true$", versions, re.M)) == 2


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
    # linux_amd64 for CI, linux_arm64 for an arm64 dev container, darwin_arm64 for Apple silicon
    assert len(re.findall(r'"h1:', lock)) == 3


@pytest.fixture(scope="module")
def synapse_plan() -> dict:
    """
    A plan of the Synapse root's tests (tests/project.tftest.hcl), with the provider from
    infra/synapse-provider.sh's mirror, which TF_CLI_CONFIG_FILE names.
    """
    plans = _test_plans(SYNAPSE, "tests/project.tftest.hcl")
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
    acls = [r for r in resources if r["type"] == "synapse_acl"]
    assert {a["address"] for a in acls} == {"synapse_acl.project", "synapse_acl.sts_folder"}
    for acl in acls:
        access = {a["principal_id"]: a["access_type"] for a in acl["values"]["resource_access"]}
        assert sorted(access["3000001"]) == sorted(PERMISSIONS["admin"]), acl["address"]
