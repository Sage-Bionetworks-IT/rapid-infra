"""
The Pulumi program (infra/__main__.py) run with the dev stack's config against mocks: what it
would create, checked against what Vanta's AWS tests and the provider buckets' guarantees require.
"""

import asyncio
import json
import runpy
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace

import pulumi
import pytest
import yaml

import storage
from src.utils import VALID_ENVS, load_context_config

ROOT = Path(__file__).parents[2]
ACCOUNT, REGION = "111111111111", "us-east-1"
# config/aws/base.yaml's Synapse accounts, which dev keeps
SYNAPSE_ACCOUNTS = yaml.safe_load((ROOT / "config/aws/base.yaml").read_text())["SYNAPSE"][
    "aws_account_ids"
]
PREFIX = "rapid-dev"
# config/aws/dev.yaml's bucket
PROVIDER = "rapid-dev-provider-example"
AUDIT = f"{PREFIX}-audit-{ACCOUNT}"
STATE = f"{PREFIX}-pulumi-state-{ACCOUNT}"
AUDIT_TRAIL = f"arn:aws:cloudtrail:{REGION}:{ACCOUNT}:trail/{PREFIX}-audit"


class Mocks(pulumi.runtime.Mocks):
    def __init__(self):
        self.resources = []

    def new_resource(self, args):
        inputs = args.inputs
        name = inputs.get("name") or args.name
        service, kind = args.typ.split(":")[1].split("/")[0], args.typ.rsplit(":", 1)[-1]
        state = {
            **inputs,
            "name": name,
            "arn": f"arn:aws:{service}:{REGION}:{ACCOUNT}:{kind.lower()}:{name}",
        }
        if args.typ == "aws:s3/bucket:Bucket":
            name = inputs["bucket"]
            state.update(bucket=name, arn=f"arn:aws:s3:::{name}")
        elif args.typ == "aws:iam/role:Role":
            state["arn"] = f"arn:aws:iam::{ACCOUNT}:role/{name}"
        self.resources.append(SimpleNamespace(type=args.typ, name=args.name, inputs=inputs))
        return name, state

    def call(self, args):
        return {
            "aws:index/getCallerIdentity:getCallerIdentity": {
                "accountId": ACCOUNT,
                "arn": f"arn:aws:iam::{ACCOUNT}:user/ci",
                "userId": "CI",
            },
            "aws:index/getRegion:getRegion": {"name": REGION, "region": REGION},
        }.get(args.token, {})


def _test(mocks, stack, program):
    # Pulumi's runtime needs a current event loop, which an earlier asyncio.run() unsets
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        pulumi.runtime.set_mocks(mocks, project="rapid-infra", stack=stack, preview=False)
        pulumi.runtime.test(program)()
    finally:
        asyncio.set_event_loop(None)
        loop.close()


@pytest.fixture(scope="module")
def resources():
    """{type: [resource]} of everything the dev stack's program creates."""
    mocks = Mocks()
    _test(mocks, "dev", lambda: runpy.run_path(str(ROOT / "infra/__main__.py")))
    by_type = defaultdict(list)
    for r in mocks.resources:
        by_type[r.type].append(r)
    return by_type


def _statements(policy: str) -> list:
    return json.loads(policy)["Statement"]


def _listed(value) -> list:
    return value if isinstance(value, list) else [value]


@pytest.fixture(scope="module")
def roles(resources):
    """{role name: every statement of its inline policies}."""
    # Inline policies only: a managed policy would be outside what these tests read
    assert not resources["aws:iam/rolePolicyAttachment:RolePolicyAttachment"]
    assert not resources["aws:iam/policy:Policy"]
    statements = defaultdict(list)
    for policy in resources["aws:iam/rolePolicy:RolePolicy"]:
        for statement in _statements(policy.inputs["policy"]):
            assert not {"NotAction", "NotResource"} & set(statement)
            statements[policy.inputs["role"]].append(statement)
    return statements


def _allows(statements: list, action: str, resource: str) -> bool:
    return any(
        s["Effect"] == "Allow"
        and any(fnmatchcase(action.lower(), a.lower()) for a in _listed(s["Action"]))
        and any(fnmatchcase(resource, r) for r in _listed(s["Resource"]))
        for s in statements
    )


def _allowed_roles(roles, action, resource) -> set:
    return {role for role, statements in roles.items() if _allows(statements, action, resource)}


def _for_bucket(resources, type_, bucket):
    return [r for r in resources[type_] if r.inputs.get("bucket") == bucket]


def test_the_stack_has_the_provider_bucket_and_the_audit_bucket(resources):
    buckets = {b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]}
    assert buckets == {PROVIDER, AUDIT}


def test_owner_txt_lists_the_owners_then_the_buckets_service_account(resources):
    [owner] = _for_bucket(resources, "aws:s3/bucketObjectv2:BucketObjectv2", PROVIDER)
    assert owner.inputs["key"] == "owner.txt"
    # config/aws/dev.yaml's synapse_owners team, then its service account
    assert owner.inputs["content"] == "3627882,3631461"


def test_every_bucket_is_hardened(resources):
    for bucket in {b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]}:
        [versioning] = _for_bucket(resources, "aws:s3/bucketVersioning:BucketVersioning", bucket)
        assert versioning.inputs["versioningConfiguration"]["status"] == "Enabled"
        [sse] = _for_bucket(
            resources,
            "aws:s3/bucketServerSideEncryptionConfiguration:"
            "BucketServerSideEncryptionConfiguration",
            bucket,
        )
        assert sse.inputs["rules"] == [
            {"applyServerSideEncryptionByDefault": {"sseAlgorithm": "AES256"}}
        ]
        [block] = _for_bucket(
            resources, "aws:s3/bucketPublicAccessBlock:BucketPublicAccessBlock", bucket
        )
        flags = (
            "blockPublicAcls",
            "blockPublicPolicy",
            "ignorePublicAcls",
            "restrictPublicBuckets",
        )
        assert all(block.inputs[k] is True for k in flags), bucket
        [ownership] = _for_bucket(
            resources, "aws:s3/bucketOwnershipControls:BucketOwnershipControls", bucket
        )
        assert ownership.inputs["rule"] == {"objectOwnership": "BucketOwnerEnforced"}
        [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", bucket)
        arn = f"arn:aws:s3:::{bucket}"
        assert {
            "Sid": "DenyInsecureTransport",
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Action": "s3:*",
            "Resource": [arn, f"{arn}/*"],
            "Condition": {"Bool": {"aws:SecureTransport": "false"}},
        } in _statements(policy.inputs["policy"])


def test_no_version_of_a_providers_objects_expires(resources):
    lifecycle = "aws:s3/bucketLifecycleConfiguration:BucketLifecycleConfiguration"
    assert not _for_bucket(resources, lifecycle, PROVIDER)


def test_the_audit_bucket_locks_each_log_file_for_the_configs_retention_then_expires_it(
    resources,
):
    [bucket] = [b for b in resources["aws:s3/bucket:Bucket"] if b.inputs["bucket"] == AUDIT]
    assert bucket.inputs["objectLockEnabled"] is True
    [lock] = _for_bucket(
        resources, "aws:s3/bucketObjectLockConfiguration:BucketObjectLockConfiguration", AUDIT
    )
    # config/aws/base.yaml's AUDIT, which dev keeps
    assert lock.inputs["rule"] == {"defaultRetention": {"mode": "GOVERNANCE", "days": 365}}
    [lifecycle] = _for_bucket(
        resources, "aws:s3/bucketLifecycleConfiguration:BucketLifecycleConfiguration", AUDIT
    )
    assert lifecycle.inputs["rules"] == [
        {
            "id": "retention",
            "status": "Enabled",
            "filter": {},
            "expiration": {"days": 365},
            "noncurrentVersionExpiration": {"noncurrentDays": 1},
        }
    ]


def test_the_audit_trail_records_every_read_and_write_of_the_provider_buckets_objects(
    resources,
):
    [trail] = resources["aws:cloudtrail/trail:Trail"]
    assert (trail.inputs["name"], trail.inputs["s3BucketName"]) == (f"{PREFIX}-audit", AUDIT)
    assert trail.inputs["enableLogFileValidation"] is True
    # Data events only, reads and writes, of the objects of the provider bucket
    [selector] = trail.inputs["advancedEventSelectors"]
    assert selector["fieldSelectors"] == [
        {"field": "eventCategory", "equals": ["Data"]},
        {"field": "resources.type", "equals": ["AWS::S3::Object"]},
        {
            "field": "resources.ARN",
            "startsWiths": [f"arn:aws:s3:::{PROVIDER}/"],
        },
    ]


def test_the_audit_trail_records_the_objects_of_every_bucket_it_is_given():
    mocks = Mocks()

    # call under test
    _test(
        mocks,
        "dev",
        lambda: storage.audit_trail(
            PREFIX,
            ACCOUNT,
            REGION,
            ["provider-a", "provider-b"],
            object_lock_mode="GOVERNANCE",
            retention_days=365,
            tags={},
        ),
    )

    [trail] = [r for r in mocks.resources if r.type == "aws:cloudtrail/trail:Trail"]
    [selector] = trail.inputs["advancedEventSelectors"]
    assert selector["fieldSelectors"][-1] == {
        "field": "resources.ARN",
        "startsWiths": ["arn:aws:s3:::provider-a/", "arn:aws:s3:::provider-b/"],
    }


def test_the_audit_bucket_denies_every_writer_but_its_trail_and_every_retention_bypass(
    resources, roles
):
    [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", AUDIT)
    cloudtrail = {"Service": "cloudtrail.amazonaws.com"}
    objects = f"arn:aws:s3:::{AUDIT}/*"
    assert _statements(policy.inputs["policy"])[1:] == [
        {
            "Sid": "CloudTrailAclCheck",
            "Effect": "Allow",
            "Principal": cloudtrail,
            "Action": "s3:GetBucketAcl",
            "Resource": f"arn:aws:s3:::{AUDIT}",
            "Condition": {"StringEquals": {"aws:SourceArn": AUDIT_TRAIL}},
        },
        {
            "Sid": "CloudTrailWrite",
            "Effect": "Allow",
            "Principal": cloudtrail,
            "Action": "s3:PutObject",
            "Resource": f"arn:aws:s3:::{AUDIT}/AWSLogs/{ACCOUNT}/*",
            "Condition": {
                "StringEquals": {
                    "aws:SourceArn": AUDIT_TRAIL,
                    "s3:x-amz-acl": "bucket-owner-full-control",
                }
            },
        },
        # Whatever any identity policy of the account allows
        {
            "Sid": "DenyNonTrailWrite",
            "Effect": "Deny",
            "Principal": "*",
            "Action": "s3:PutObject",
            "Resource": objects,
            "Condition": {"ArnNotEquals": {"aws:SourceArn": AUDIT_TRAIL}},
        },
        {
            "Sid": "DenyRetentionBypass",
            "Effect": "Deny",
            "Principal": "*",
            "Action": ["s3:BypassGovernanceRetention", "s3:PutObjectRetention"],
            "Resource": objects,
        },
    ]
    # And no role of the stack is allowed to write or delete there
    log_file = f"arn:aws:s3:::{AUDIT}/AWSLogs/{ACCOUNT}/CloudTrail/us-east-1/2026/12/13/x.json.gz"
    for action in ("s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"):
        assert _allowed_roles(roles, action, log_file) == set(), action


def test_provider_bucket_policy(resources):
    [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", PROVIDER)
    arn, objects = f"arn:aws:s3:::{PROVIDER}", f"arn:aws:s3:::{PROVIDER}/*"
    synapse = {"AWS": [f"arn:aws:iam::{account}:root" for account in SYNAPSE_ACCOUNTS]}
    anyone = {"AWS": "*"}
    sts = {
        "StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS},
        "StringLike": {"aws:userid": "*:sts-*"},
    }
    assert _statements(policy.inputs["policy"])[1:] == [
        {
            "Sid": "ReadAccess",
            "Effect": "Allow",
            "Principal": synapse,
            "Action": ["s3:ListBucket*", "s3:GetBucketLocation"],
            "Resource": arn,
        },
        {
            "Sid": "WriteAccess",
            "Effect": "Allow",
            "Principal": synapse,
            "Action": ["s3:*Object*", "s3:*MultipartUpload*"],
            "Resource": objects,
        },
        {
            "Sid": "DenyStsRead",
            "Effect": "Deny",
            "Principal": anyone,
            "Action": "s3:GetObject*",
            "Resource": objects,
            "Condition": sts,
        },
        {
            "Sid": "DenyStsDelete",
            "Effect": "Deny",
            "Principal": anyone,
            "Action": "s3:DeleteObject*",
            "Resource": objects,
            "Condition": sts,
        },
        {
            "Sid": "DenyStsOverwrite",
            "Effect": "Deny",
            "Principal": anyone,
            "Action": "s3:PutObject",
            "Resource": objects,
            "Condition": {
                **sts,
                "Null": {"s3:if-none-match": "true"},
                "Bool": {"s3:ObjectCreationOperation": "true"},
            },
        },
        {
            "Sid": "DenySynapseOwnerFileWrite",
            "Effect": "Deny",
            "Principal": anyone,
            "Action": ["s3:PutObject*", "s3:DeleteObject*"],
            "Resource": [f"{arn}/owner.txt", f"{arn}/*/owner.txt"],
            "Condition": {"StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS}},
        },
    ]


@pytest.mark.parametrize(
    "key, denied",
    [
        ("owner.txt", True),
        ("src-1/owner.txt", True),
        ("src-1/batch1/owner.txt", True),
        ("src-1/batch1/study_owner.txt", False),
        ("owner.txt.bak", False),
    ],
)
def test_the_owner_file_deny_covers_exactly_the_keys_synapse_reads_owners_from(
    resources, key, denied
):
    # Synapse reads a storage location's owners from <baseKey>/owner.txt, or owner.txt at the root
    [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", PROVIDER)
    [deny] = [
        s for s in _statements(policy.inputs["policy"]) if s["Sid"] == "DenySynapseOwnerFileWrite"
    ]
    object_arn = f"arn:aws:s3:::{PROVIDER}/{key}"
    assert any(fnmatchcase(object_arn, r) for r in _listed(deny["Resource"])) == denied


def test_every_resource_is_kept_in_aws_when_config_drops_it(monkeypatch):
    # A retired provider's bucket still holds its data: its hardening and the audit bucket's stay
    kept = {}
    init = pulumi.CustomResource.__init__

    def record(self, t, name, props=None, opts=None, *args, **kwargs):
        kept[t, name] = bool(opts and opts.retain_on_delete)
        init(self, t, name, props, opts, *args, **kwargs)

    monkeypatch.setattr(pulumi.CustomResource, "__init__", record)
    _test(Mocks(), "dev", lambda: runpy.run_path(str(ROOT / "infra/__main__.py")))
    assert kept
    assert [resource for resource, retained in kept.items() if not retained] == []


def test_no_role_may_read_a_provider_bucket_object(roles):
    readers = _allowed_roles(roles, "s3:GetObject", f"arn:aws:s3:::{PROVIDER}/a/b.csv")
    assert readers == set()


def test_state_yaml_keeps_the_state_bucket_and_its_key():
    template = yaml.safe_load((ROOT / "infra/state.yaml").read_text())["Resources"]
    bucket = template["StateBucket"]["Properties"]["BucketName"]["Fn::Sub"]
    assert bucket.replace("${Environment}", "dev").replace("${AWS::AccountId}", ACCOUNT) == STATE
    # A new key could not read the stacks' secrets
    for kept in ("StateBucket", "SecretsKey"):
        assert template[kept]["DeletionPolicy"] == template[kept]["UpdateReplacePolicy"] == "Retain"


# What AWS cannot tag on its own: a bucket's settings and policies. owner.txt is an object, which
# cost allocation does not count
UNTAGGED = {
    "aws:s3/bucketCorsConfiguration:BucketCorsConfiguration",
    "aws:s3/bucketLifecycleConfiguration:BucketLifecycleConfiguration",
    "aws:s3/bucketObjectLockConfiguration:BucketObjectLockConfiguration",
    "aws:s3/bucketObjectv2:BucketObjectv2",
    "aws:s3/bucketOwnershipControls:BucketOwnershipControls",
    "aws:s3/bucketPolicy:BucketPolicy",
    "aws:s3/bucketPublicAccessBlock:BucketPublicAccessBlock",
    "aws:s3/bucketServerSideEncryptionConfiguration:BucketServerSideEncryptionConfiguration",
    "aws:s3/bucketVersioning:BucketVersioning",
}


def test_every_taggable_resource_carries_the_configs_tags(resources):
    tags = load_context_config("dev")["TAGS"]
    assert "CostCenter" in tags
    for type_, made in resources.items():
        if type_ in UNTAGGED:
            continue
        for r in made:
            assert tags.items() <= (r.inputs.get("tags") or {}).items(), (type_, r.name)


@pytest.mark.parametrize("env", sorted(VALID_ENVS))
def test_the_state_bucket_and_key_carry_the_environments_cost_center(env):
    template = yaml.safe_load((ROOT / "infra/state.yaml").read_text())["Resources"]
    cost_center = load_context_config(env)["TAGS"]["CostCenter"]
    for kept in ("StateBucket", "SecretsKey"):
        tags = {t["Key"]: t["Value"] for t in template[kept]["Properties"]["Tags"]}
        assert tags["CostCenter"] == cost_center, (env, kept)
