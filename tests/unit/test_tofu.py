"""
The OpenTofu root module, infra/, through the plans its tofu tests make: every resource but a
bucket's sidecar rules, targets and parameter, and the alarm email's subscription, is kept when config
drops it, the bucket policies,
the order AWS and Synapse need, the Synapse ACLs and providers, and the pins of the Synapse
provider and of the state's encryption.

Needs tofu (the version in infra/versions.tf) on PATH, and TF_CLI_CONFIG_FILE from
infra/synapse-provider.sh: the tests run `tofu test` with mock providers, which needs no
credentials.
"""

import fnmatch
import json
import os
import re
import subprocess

import pytest

from tests.conftest import ROOT

INFRA = ROOT / "infra"
# Each bucket's sidecar rules, their targets and its parameter: a bucket that config drops starts
# no run, and adding it back makes them again
DESTROYED_WITH_THEIR_BUCKET = {
    f"infra/modules/sync-pipeline/main.tf: {r}"
    for r in (
        "aws_cloudwatch_event_rule.sidecar_created",
        "aws_cloudwatch_event_target.sidecar_created",
        "aws_cloudwatch_event_rule.sidecar_uploaded",
        "aws_cloudwatch_event_target.sidecar_uploaded",
        "aws_ssm_parameter.bucket",
    )
}
# Destroyed when config drops them: the sidecar rules, targets and parameter above, and the alarm email's subscription,
# so an address that ALARM_EMAIL no longer names gets no alarm
DESTROYED_WHEN_CONFIG_DROPS = DESTROYED_WITH_THEIR_BUCKET | {
    "infra/modules/sync-pipeline/main.tf: aws_sns_topic_subscription.alarm_email"
}
# The admin level's access types
ADMIN = [
    "READ",
    "DOWNLOAD",
    "CREATE",
    "UPDATE",
    "DELETE",
    "CHANGE_PERMISSIONS",
    "CHANGE_SETTINGS",
    "MODERATE",
]
RESOURCE = re.compile(r'^resource\s+"([^"]+)"\s+"([^"]+)"\s*\{', re.MULTILINE)


def _block(text: str, start: int) -> str:
    """The text of the block whose opening brace is the last character before start."""
    depth = 1
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    raise ValueError("unclosed block")


def test_every_resource_but_the_sidecar_wiring_and_alarm_email_is_kept_when_config_drops_it():
    # tofu test cannot read a resource's lifecycle, so this reads the .tf files themselves
    blocks = {
        f"{path.relative_to(ROOT)}: {m[1]}.{m[2]}": _block(path.read_text(), m.end())
        for path in sorted((ROOT / "infra").rglob("*.tf"))
        if ".terraform" not in path.parts
        for m in RESOURCE.finditer(path.read_text())
    }
    assert DESTROYED_WHEN_CONFIG_DROPS <= set(blocks)
    for where, block in blocks.items():
        if where in DESTROYED_WHEN_CONFIG_DROPS:
            assert not re.search(
                r"\bdestroy\s*=", block
            ), f"{where} must be destroyed when config drops it"
            continue
        lifecycle = re.search(r"\blifecycle\s*\{", block)
        assert lifecycle, f"{where} has no lifecycle block"
        assert re.search(
            r"^\s*destroy\s*=\s*false\s*$", _block(block, lifecycle.end()), re.M
        ), f"{where}'s lifecycle must set destroy = false"


def _tofu(*args: str) -> subprocess.CompletedProcess:
    # The tests' environment, which the backend and the Synapse providers read before any run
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
    """
    A plan of modules/provider-bucket's tests (tests/provider_bucket.tftest.hcl), with the Synapse
    provider from infra/synapse-provider.sh's mirror, which TF_CLI_CONFIG_FILE names.
    """
    return _test_plans("tests/provider_bucket.tftest.hcl")[
        "owner_txt_lists_the_owners_then_the_service_account"
    ]


def _actions(plan: dict) -> dict:
    return {rc["address"]: rc["change"]["actions"] for rc in plan["resource_changes"]}


def _destroyed_with_their_bucket(address: str) -> bool:
    return any(f".{r.split(': ')[1]}[" in address for r in DESTROYED_WITH_THEIR_BUCKET)


def test_a_dropped_bucket_destroys_only_its_sidecar_rules_targets_and_parameter(plans):
    actions = _actions(plans["bucket_b_dropped"])
    deleted = {address for address, act in actions.items() if "delete" in act}
    assert {a.rsplit("[", 1)[0] for a in deleted} == {
        f"module.sync_pipeline[0].{r.split(': ')[1]}" for r in DESTROYED_WITH_THEIR_BUCKET
    }
    assert all('"rapid-test-b"' in a and actions[a] == ["delete"] for a in deleted)
    # Its bucket, policy, owner.txt and project are kept in AWS and Synapse
    module = [a for a in actions if a.startswith('module.provider_bucket["rapid-test-b"]')]
    assert module and {a: actions[a] for a in module} == {a: ["forget"] for a in module}
    # The bucket's service account served no other bucket: its secret is forgotten
    secret = 'module.sync_pipeline[0].aws_secretsmanager_secret.synapse_pat["3000002"]'
    assert actions[secret] == ["forget"]


def test_with_every_bucket_dropped_the_audit_trail_and_sync_pipeline_are_forgotten_too(plans):
    actions = _actions(plans["every_bucket_dropped"])
    assert [a for a in actions if a.startswith(("aws_cloudtrail.audit", "module.audit_bucket"))]
    assert [a for a in actions if a.startswith("module.sync_pipeline[0].aws_sfn_state_machine")]
    assert {a: act for a, act in actions.items() if not _destroyed_with_their_bucket(a)} == {
        a: ["forget"] for a in actions if not _destroyed_with_their_bucket(a)
    }
    assert {tuple(act) for a, act in actions.items() if _destroyed_with_their_bucket(a)} == {
        ("delete",)
    }


def _depends(plan: dict) -> dict:
    """By address, each resource's and module call's depends_on in a plan's configuration."""
    root = plan["configuration"]["root_module"]
    depends = {r["address"]: r.get("depends_on") for r in root["resources"]}
    for name, call in root.get("module_calls", {}).items():
        depends[f"module.{name}"] = call.get("depends_on")
        for r in call["module"].get("resources", []):
            depends[f"module.{name}.{r['address']}"] = r.get("depends_on")
    return depends


def test_a_project_is_made_only_once_its_bucket_and_storage_locations_are(bucket_plan):
    depends = _depends(bucket_plan)
    # S3 refuses a public statement until Block Public Access is on
    assert depends["module.provider_bucket.aws_s3_bucket_policy.this"] == [
        "aws_s3_bucket_public_access_block.this"
    ]
    # The policy keeps Synapse's accounts from writing owner.txt
    assert depends["aws_s3_object.owner_txt"] == ["module.provider_bucket"]
    # Synapse reads owner.txt, through the policy's grant, when it makes a storage location
    for location in ("synapse_storage_location.bucket", "synapse_storage_location.sts"):
        assert depends[location] == ["module.provider_bucket", "aws_s3_object.owner_txt"]
    # No project without the S3 side and both its locations, so none without its upload
    # destination
    assert depends["synapse_project.this"] == [
        "module.provider_bucket",
        "aws_s3_object.owner_txt",
        "synapse_storage_location.bucket",
        "synapse_storage_location.sts",
    ]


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
SYNAPSE_ACCOUNTS = ["325565585839", "222222222222"]
PIPELINE_ROLE = "arn:aws:iam::111111111111:role/rapid-test-sync"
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
        # The sync pipeline: Prepare reads only sidecars in a folder and lists the bucket
        {
            "Sid": "SyncPipelineReadSidecars",
            "Effect": "Allow",
            "Principal": {"AWS": f"{PIPELINE_ROLE}-prepare"},
            "Action": "s3:GetObject",
            "Resource": f"{A}/*/_sidecar.json",
        },
        {
            "Sid": "SyncPipelineList",
            "Effect": "Allow",
            "Principal": {"AWS": f"{PIPELINE_ROLE}-prepare"},
            "Action": "s3:ListBucket",
            "Resource": A,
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


def test_every_synapse_resource_uses_its_service_accounts_provider():
    # Only modules/provider-bucket, which buckets.tf hands one service account's provider, makes
    # Synapse resources: none falls back to a provider without a token or allowed_user_ids
    synapse = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "infra").rglob("*.tf")
        if ".terraform" not in path.parts
        for m in RESOURCE.finditer(path.read_text())
        if m[1].startswith("synapse_")
    }
    assert synapse == {"infra/modules/provider-bucket/main.tf"}
    providers = (ROOT / "infra" / "providers.tf").read_text()
    assert "auth_token       = var.synapse_tokens[each.key]" in providers
    assert "allowed_user_ids = [each.key]" in providers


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


def test_the_synapse_provider_build_is_the_version_the_root_requires_and_locks():
    build = (ROOT / "infra" / "synapse-provider.sh").read_text()
    (version,) = re.findall(r"^version=(\S+)$", build, re.M)
    assert re.search(r"^commit=[0-9a-f]{40}$", build, re.M)
    versions = (ROOT / "infra" / "versions.tf").read_text()
    assert f'version = "= {version}"' in versions
    lock = (ROOT / "infra" / ".terraform.lock.hcl").read_text()
    synapse = lock[lock.index('provider "registry.opentofu.org/sage-bionetworks/synapse"') :]
    assert f'version     = "{version}"' in synapse
    # linux_amd64 for CI, linux_arm64 for an arm64 dev container, darwin_arm64 and darwin_amd64
    # for Apple silicon and Intel Macs
    assert len(re.findall(r'"h1:', synapse)) == 4


@pytest.fixture(scope="module")
def synapse_plan() -> dict:
    """
    A plan of modules/provider-bucket's Synapse tests (tests/provider_bucket_project.tftest.hcl),
    with the provider from infra/synapse-provider.sh's mirror, which TF_CLI_CONFIG_FILE names.
    """
    plans = _test_plans("tests/provider_bucket_project.tftest.hcl")
    return plans["each_sharing_setting_is_its_configs_plus_the_service_account_as_administrator"]


def test_each_sharing_setting_waits_for_the_bucket_to_be_the_upload_destination(synapse_plan):
    depends = {
        r["address"]: r.get("depends_on")
        for r in synapse_plan["configuration"]["root_module"]["resources"]
    }
    # No upload through Synapse lands outside the bucket once anyone else has access
    assert depends["synapse_acl.sts_folder"] == ["synapse_upload_setting.project"]
    assert depends["synapse_acl.intake_reports"] == ["synapse_upload_setting.project"]
    # project_acl's principals never inherit access to the sts or intake-reports folder
    assert depends["synapse_acl.project"] == [
        "synapse_upload_setting.project",
        "synapse_acl.sts_folder",
        "synapse_acl.intake_reports",
    ]
    # Only sts_acl's principals ever get upload credentials
    assert depends["synapse_upload_setting.sts"] == ["synapse_acl.sts_folder"]


def test_the_service_account_is_each_acls_administrator(synapse_plan):
    resources = synapse_plan["planned_values"]["root_module"]["resources"]
    acls = [r for r in resources if r["type"] == "synapse_acl"]
    assert {a["address"] for a in acls} == {
        "synapse_acl.project",
        "synapse_acl.sts_folder",
        "synapse_acl.intake_reports",
    }
    for acl in acls:
        access = {a["principal_id"]: a["access_type"] for a in acl["values"]["resource_access"]}
        assert sorted(access["3000001"]) == sorted(ADMIN), acl["address"]
