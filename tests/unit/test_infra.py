"""
The Pulumi program (infra/__main__.py) run with the poc stack's config against mocks: what it
would create, checked against what Vanta's AWS tests and the executor model require.
"""

import asyncio
import json
import re
import runpy
import subprocess
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace

import pulumi
import pytest
import yaml

import dashboard
import executor
import functions
import storage
from src import rddc_sidecar

ROOT = Path(__file__).parents[2]
ACCOUNT, REGION = "111111111111", "us-east-1"
# config/aws/poc.yaml's placeholders: prod Synapse's account, then the developer stack's
SYNAPSE_ACCOUNTS = ["222222222222", "333333333333"]
PREFIX = "rapid-poc"
PROVIDER = f"{PREFIX}-provider-{ACCOUNT}"
REPLICA = f"{PREFIX}-replica-{ACCOUNT}"
AUDIT = f"{PREFIX}-audit-{ACCOUNT}"
AUDIT_TRAIL = f"arn:aws:cloudtrail:{REGION}:{ACCOUNT}:trail/{PREFIX}-audit"
RUN_SECRETS = f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{PREFIX}/run/*"
# An intake run's secret and an apply run's, as Invoke names them
A_RUN_SECRET = f"{RUN_SECRETS[:-1]}rapid-intake/7-0a1b2c3d-AbCdEf"
AN_APPLY_RUN_SECRET = f"{RUN_SECRETS[:-1]}rapid-infra-apply/8-0a1b2c3d-AbCdEf"
# The mocks' ARN of the run secrets' KMS key
TOKEN_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key:token-key"
# What rddc_sidecar.prepare_files() writes, and the Prepare bundle carries
RDDC_FILES = {"rddc-sidecar", "rddc_sidecar.schema.json", "rddc_classes.json"}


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
        elif args.typ == "aws:sqs/queue:Queue":
            state["url"] = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{name}"
        elif args.typ == "aws:ecr/repository:Repository":
            state.update(
                repositoryUrl=f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{name}", registryId=ACCOUNT
            )
        elif args.typ == "docker-build:index:Image":
            state["digest"] = "sha256:" + "0" * 64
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
            "aws:ecr/getAuthorizationToken:getAuthorizationToken": {
                "userName": "AWS",
                "password": "registry-password",
            },
        }.get(args.token, {})


@pytest.fixture(scope="module")
def built():
    """
    The program's bundles, {name: files}, the targets it prepares rddc-sidecar for, and the
    synapseformation it builds wheels of.
    """
    return SimpleNamespace(bundles={}, rddc_targets=[], wheels=[])


def _run(stack, tmp_path_factory, built):
    """{type: [resource]} of everything the stack's program creates."""
    mocks = Mocks()
    build, rddc = tmp_path_factory.mktemp("build"), tmp_path_factory.mktemp("rddc")
    for name in RDDC_FILES:
        (rddc / name).write_text(name)
    run = subprocess.run

    def pip_wheel(args, **kwargs):
        # The apply image's wheel, built from the pinned commit: a stand-in, without git or pip
        if args[1:4] == ["-m", "pip", "wheel"]:
            built.wheels.append(args[-1])
            out = Path(args[args.index("-w") + 1])
            (out / "synapseformation-1.1.0-py3-none-any.whl").write_bytes(b"wheel")
            return subprocess.CompletedProcess(args, 0)
        return run(args, **kwargs)

    def run_program():
        runpy.run_path(str(ROOT / "infra/__main__.py"))

    def fake_bundle(name, requirements, files):
        built.bundles[name] = files
        return pulumi.AssetArchive({})

    def fake_prepare_files(target):
        built.rddc_targets.append(target)
        return rddc

    with pytest.MonkeyPatch.context() as mp:
        # No uv install, Docker build or rddc-sidecar download: the image is a mocked resource
        mp.setattr(executor, "BUILD", build)
        mp.setattr(executor, "bundle", fake_bundle)
        mp.setattr(dashboard, "bundle", fake_bundle)
        mp.setattr(rddc_sidecar, "prepare_files", fake_prepare_files)
        mp.setattr(subprocess, "run", pip_wheel)
        # Pulumi's runtime needs a current event loop, which an earlier asyncio.run() unsets
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            pulumi.runtime.set_mocks(mocks, project="rapid-infra", stack=stack, preview=False)
            pulumi.runtime.test(run_program)()
        finally:
            asyncio.set_event_loop(None)
            loop.close()
    by_type = defaultdict(list)
    for r in mocks.resources:
        by_type[r.type].append(r)
    return by_type


@pytest.fixture(scope="module")
def resources(tmp_path_factory, built):
    """{type: [resource]} of everything the poc stack's program creates."""
    return _run("poc", tmp_path_factory, built)


@pytest.fixture(scope="module")
def dev(tmp_path_factory):
    """
    {type: [resource]} of everything the dev stack's program creates: a stack with no executor,
    whose bucket names a service account, as every stack against production Synapse.
    """
    return _run("dev", tmp_path_factory, SimpleNamespace(bundles={}, rddc_targets=[], wheels=[]))


# What the executor design adds, none of which a stack without executors has
EXECUTOR_TYPES = {
    "aws:lambda/function:Function",
    "aws:lambda/functionUrl:FunctionUrl",
    "aws:sfn/stateMachine:StateMachine",
    "aws:kms/key:Key",
    "aws:sns/topic:Topic",
    "aws:sqs/queue:Queue",
    "aws:cloudwatch/eventRule:EventRule",
    "aws:cloudwatch/dashboard:Dashboard",
    "aws:cloudwatch/metricAlarm:MetricAlarm",
    "aws:ecr/repository:Repository",
}


def test_a_stack_without_executors_has_only_the_buckets_the_replica_and_the_audit_trail(dev):
    assert not EXECUTOR_TYPES & set(dev)
    buckets = {b.inputs["bucket"] for b in dev["aws:s3/bucket:Bucket"]}
    assert buckets == {
        "rapid-dev-provider-example",
        f"rapid-dev-replica-{ACCOUNT}",
        f"rapid-dev-audit-{ACCOUNT}",
    }
    [trail] = dev["aws:cloudtrail/trail:Trail"]
    [selector] = trail.inputs["advancedEventSelectors"]
    audited = next(f for f in selector["fieldSelectors"] if f["field"] == "resources.ARN")
    assert {arn.split(":::")[1].rstrip("/") for arn in audited["startsWiths"]} == {
        "rapid-dev-provider-example",
        f"rapid-dev-replica-{ACCOUNT}",
    }


def test_owner_txt_lists_the_buckets_service_account(dev):
    [owner] = dev["aws:s3/bucketObjectv2:BucketObjectv2"]
    # config/aws/dev.yaml's synapse_owners team, then its service account
    assert owner.inputs["content"] == "3627882,3631461"


def test_a_stack_without_executors_hardens_and_replicates_every_bucket(dev):
    hardened = {
        r.inputs["bucket"] for r in dev["aws:s3/bucketPublicAccessBlock:BucketPublicAccessBlock"]
    }
    assert hardened == {b.inputs["bucket"] for b in dev["aws:s3/bucket:Bucket"]}
    replicated = {
        r.inputs["bucket"] for r in dev["aws:s3/bucketReplicationConfig:BucketReplicationConfig"]
    }
    assert replicated == {"rapid-dev-provider-example", f"rapid-dev-pulumi-state-{ACCOUNT}"}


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


@pytest.fixture(scope="module")
def function_roles(resources):
    """{function name: its role's name}."""
    return {
        fn.inputs["name"]: fn.inputs["role"].rsplit("/", 1)[-1]
        for fn in resources["aws:lambda/function:Function"]
    }


def _allows(statements: list, action: str, resource: str) -> bool:
    return any(
        s["Effect"] == "Allow"
        and any(fnmatchcase(action.lower(), a.lower()) for a in _listed(s["Action"]))
        and any(fnmatchcase(resource, r) for r in _listed(s["Resource"]))
        for s in statements
    )


def _allowed_roles(roles, action, resource) -> set:
    return {role for role, statements in roles.items() if _allows(statements, action, resource)}


def test_every_function_has_an_errors_alarm_vanta_reads(resources):
    alarms = resources["aws:cloudwatch/metricAlarm:MetricAlarm"]
    functions_ = resources["aws:lambda/function:Function"]
    assert {fn.name for fn in functions_} >= {"invoke", "cleanup", "apply", "prepare", "sync"}
    for fn in functions_:
        matching = [
            a for a in alarms if a.inputs.get("dimensions") == {"FunctionName": fn.inputs["name"]}
        ]
        assert matching, fn.name
        for alarm in matching:
            assert alarm.inputs["metricName"] == "Errors"
            assert alarm.inputs["namespace"] == "AWS/Lambda"
            # Vanta reads only the top-level metric: no metric math, no labelled queries
            assert not alarm.inputs.get("metricQueries")


def test_every_log_group_is_kept_365_days_and_every_function_logs_to_one(resources):
    groups = {
        g.inputs["name"]: g.inputs["retentionInDays"]
        for g in resources["aws:cloudwatch/logGroup:LogGroup"]
    }
    assert set(groups.values()) == {365}
    for fn in resources["aws:lambda/function:Function"]:
        assert fn.inputs["loggingConfig"]["logGroup"] in groups, fn.name


def test_every_traced_function_keeps_every_span_whatever_synapse_sampled(resources):
    traced = {
        fn.name: fn.inputs["environment"]["variables"]
        for fn in resources["aws:lambda/function:Function"]
        if "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
        in fn.inputs.get("environment", {}).get("variables", {})
    }
    # poc's TELEMETRY.enabled: every function but the run explorer
    assert set(traced) == {
        "prepare",
        "resolve-storage",
        "sync",
        "finalize",
        "apply",
        "invoke",
        "cleanup",
        "cirro-qc-stub",
    }
    assert {env["OTEL_TRACES_SAMPLER"] for env in traced.values()} == {"always_on"}


def _for_bucket(resources, type_, bucket):
    return [r for r in resources[type_] if r.inputs.get("bucket") == bucket]


def test_every_bucket_is_hardened(resources):
    buckets = [b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]]
    assert sorted(buckets) == sorted([REPLICA, f"{PREFIX}-results-{ACCOUNT}", PROVIDER, AUDIT])
    for bucket in buckets:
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


def test_every_bucket_but_the_replica_and_the_audit_bucket_replicates_to_the_replica(resources):
    replicated = {
        r.inputs["bucket"]: r.inputs["rules"]
        for r in resources["aws:s3/bucketReplicationConfig:BucketReplicationConfig"]
    }
    # An Object Lock bucket replicates only to another Object Lock bucket
    assert AUDIT not in replicated
    sources = {b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]} - {REPLICA, AUDIT}
    # And the state bucket, which infra/state.yaml makes
    assert set(replicated) == sources | {f"{PREFIX}-pulumi-state-{ACCOUNT}"}
    for bucket, rules in replicated.items():
        [rule] = rules
        assert rule["status"] == "Enabled" and rule["filter"] == {}, bucket
        assert rule["destination"]["bucket"] == f"arn:aws:s3:::{REPLICA}", bucket
        # A delete marker stays in its source: the replica keeps every version but runs/'s
        assert rule["deleteMarkerReplication"] == {"status": "Disabled"}, bucket
    # Nor does any version of a provider's objects expire
    lifecycle = "aws:s3/bucketLifecycleConfiguration:BucketLifecycleConfiguration"
    assert not _for_bucket(resources, lifecycle, PROVIDER)


def test_the_replica_expires_its_copies_of_runs_as_the_results_bucket_does(resources):
    lifecycle = "aws:s3/bucketLifecycleConfiguration:BucketLifecycleConfiguration"
    [results] = _for_bucket(resources, lifecycle, f"{PREFIX}-results-{ACCOUNT}")
    [replica] = [r for r in resources[lifecycle] if r.name == "replica-lifecycle"]
    assert replica.inputs["region"] == "us-west-2"
    assert replica.inputs["rules"] == results.inputs["rules"]
    assert [rule["filter"] for rule in replica.inputs["rules"]] == [{"prefix": "runs/"}]


def test_the_audit_bucket_locks_each_log_file_for_the_configs_retention_then_expires_it(
    resources,
):
    [bucket] = [b for b in resources["aws:s3/bucket:Bucket"] if b.inputs["bucket"] == AUDIT]
    assert bucket.inputs["objectLockEnabled"] is True
    [lock] = _for_bucket(
        resources, "aws:s3/bucketObjectLockConfiguration:BucketObjectLockConfiguration", AUDIT
    )
    # config/aws/base.yaml's AUDIT, which poc keeps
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


def test_the_audit_trail_records_every_read_and_write_of_the_controlled_buckets_objects(
    resources,
):
    [trail] = resources["aws:cloudtrail/trail:Trail"]
    assert (trail.inputs["name"], trail.inputs["s3BucketName"]) == (f"{PREFIX}-audit", AUDIT)
    assert trail.inputs["enableLogFileValidation"] is True
    # The replica is in another region
    assert trail.inputs["isMultiRegionTrail"] is True
    # Data events only, reads and writes, of the objects of the provider bucket, of the replica,
    # which holds a copy of them, and of the results bucket, whose receipts list every file
    [selector] = trail.inputs["advancedEventSelectors"]
    results = f"{PREFIX}-results-{ACCOUNT}"
    assert selector["fieldSelectors"] == [
        {"field": "eventCategory", "equals": ["Data"]},
        {"field": "resources.type", "equals": ["AWS::S3::Object"]},
        {
            "field": "resources.ARN",
            "startsWiths": [f"arn:aws:s3:::{b}/" for b in (PROVIDER, REPLICA, results)],
        },
    ]


def test_the_audit_trail_records_the_objects_of_every_bucket_it_is_given():
    mocks = Mocks()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        pulumi.runtime.set_mocks(mocks, project="rapid-infra", stack="poc", preview=False)
        # call under test
        pulumi.runtime.test(
            lambda: storage.audit_trail(
                PREFIX,
                ACCOUNT,
                REGION,
                ["provider-a", "provider-b"],
                object_lock_mode="GOVERNANCE",
                retention_days=365,
                tags={},
            )
        )()
    finally:
        asyncio.set_event_loop(None)
        loop.close()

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
    # No sidecar exception (NotResource) to any STS deny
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
            "Resource": f"{arn}/*owner.txt",
            "Condition": {"StringEquals": {"aws:PrincipalAccount": SYNAPSE_ACCOUNTS}},
        },
    ]


def test_provider_bucket_policy_grants_the_developer_stacks_account(resources):
    [policy] = _for_bucket(resources, "aws:s3/bucketPolicy:BucketPolicy", PROVIDER)
    granted = {
        s["Sid"]: s["Principal"]["AWS"]
        for s in _statements(policy.inputs["policy"])
        if s["Effect"] == "Allow"
    }
    developer_stack = "arn:aws:iam::333333333333:root"
    assert developer_stack in granted["ReadAccess"] and developer_stack in granted["WriteAccess"]


def test_owner_txt_names_the_data_manager(resources):
    [owner] = _for_bucket(resources, "aws:s3/bucketObjectv2:BucketObjectv2", PROVIDER)
    assert owner.inputs["key"] == "owner.txt"
    assert owner.inputs["content"] == "2000001"


def test_every_queue_has_an_age_alarm_vanta_accepts(resources):
    queues = resources["aws:sqs/queue:Queue"]
    assert queues
    for queue in queues:
        ages = [
            a
            for a in resources["aws:cloudwatch/metricAlarm:MetricAlarm"]
            if a.inputs["metricName"] == "ApproximateAgeOfOldestMessage"
            and a.inputs["dimensions"] == {"QueueName": queue.inputs["name"]}
        ]
        assert ages and all(a.inputs["threshold"] <= 5000 for a in ages), queue.name


def _definition(resources, kind):
    [machine] = [
        sm
        for sm in resources["aws:sfn/stateMachine:StateMachine"]
        if sm.inputs["name"] == f"{PREFIX}-{kind}"
    ]
    return json.loads(machine.inputs["definition"])


def test_an_intake_run_times_out_before_its_run_token_expires(resources):
    # The run's access token lasts 25 hours, and nothing refreshes it; poc's run_timeout_hours
    assert _definition(resources, "intake")["TimeoutSeconds"] == 24 * 3600 < 25 * 3600


def test_a_throttled_sync_batch_waits_for_a_slot(resources):
    sync_files = _definition(resources, "intake")["States"]["SyncFiles"]
    retry = sync_files["ItemProcessor"]["States"]["SyncFile"]["Retry"]
    assert retry[0] == executor.THROTTLE_RETRY
    assert retry[0]["MaxAttempts"] * retry[0]["MaxDelaySeconds"] >= 1800
    # Batches of files_per_batch, which Step Functions splits to fit one invocation's input
    assert sync_files["ItemBatcher"]["MaxInputBytesPerBatch"] <= 256 * 1024


def test_an_apply_run_fails_on_its_error_without_retrying_it(resources):
    # Cleanup then completes the run FAILED
    definition = _definition(resources, "apply")
    apply = definition["States"]["Apply"]
    assert apply["Retry"] == [executor.LAMBDA_RETRY]
    assert apply["Catch"] == [
        {"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "ApplyFailed"}
    ]
    assert definition["States"]["ApplyFailed"]["Type"] == "Fail"
    assert definition["TimeoutSeconds"] == executor.APPLY_TIMEOUT_SECONDS + 300


def test_state_machines_never_log_or_define_a_token(resources):
    machines = {sm.inputs["name"]: sm for sm in resources["aws:sfn/stateMachine:StateMachine"]}
    assert set(machines) == {f"{PREFIX}-intake", f"{PREFIX}-apply"}
    for name, sm in machines.items():
        assert sm.inputs["loggingConfiguration"]["includeExecutionData"] is False, name
        assert "subjectToken" not in sm.inputs["definition"], name


def test_failed_run_email_has_no_execution_input(resources):
    [target] = [
        t for t in resources["aws:cloudwatch/eventTarget:EventTarget"] if t.name == "failed-target"
    ]
    # Without a transformer, or with input or inputPath, EventBridge sends the whole event
    assert "input" not in target.inputs and "inputPath" not in target.inputs
    transformer = target.inputs["inputTransformer"]
    paths = transformer["inputPaths"].values()
    assert paths and not [
        p for p in paths if p in ("$", "$.detail") or p.startswith("$.detail.input")
    ]
    # Nor EventBridge's own placeholders for the whole event
    assert "<aws.events.event" not in transformer["inputTemplate"]
    # Only these fields, of a run that did not succeed
    assert transformer["inputPaths"] == {
        "run": "$.detail.name",
        "time": "$.time",
        "status": "$.detail.status",
        "error": "$.detail.error",
        "cause": "$.detail.cause",
        "machine": "$.detail.stateMachineArn",
        "arn": "$.detail.executionArn",
    }
    [rule] = [r for r in resources["aws:cloudwatch/eventRule:EventRule"] if r.name == "failed-rule"]
    detail = json.loads(rule.inputs["eventPattern"])["detail"]
    assert detail["status"] == ["FAILED", "TIMED_OUT", "ABORTED"]


def test_invoke_may_create_secrets_only_under_the_run_prefix(roles, function_roles):
    invoke = roles[function_roles[f"{PREFIX}-invoke"]]
    creates = [s for s in invoke if _allows([s], "secretsmanager:CreateSecret", A_RUN_SECRET)]
    assert creates and all(_listed(s["Resource"]) == [RUN_SECRETS] for s in creates)
    assert not _allows(
        invoke,
        "secretsmanager:CreateSecret",
        f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{PREFIX}/other-x",
    )


def test_every_stopped_run_reaches_cleanup_and_a_cleanup_failure_its_queue(
    resources, roles, function_roles
):
    [rule] = [
        r for r in resources["aws:cloudwatch/eventRule:EventRule"] if r.name == "stopped-rule"
    ]
    machines = {
        f"arn:aws:sfn:{REGION}:{ACCOUNT}:statemachine:{sm.inputs['name']}"
        for sm in resources["aws:sfn/stateMachine:StateMachine"]
    }
    # Every executor's runs, whatever their end: Cleanup is what deletes a run's secret
    detail = json.loads(rule.inputs["eventPattern"])["detail"]
    assert set(detail["stateMachineArn"]) == machines
    assert detail["status"] == ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"]
    dlq = f"arn:aws:sqs:{REGION}:{ACCOUNT}:queue:{PREFIX}-cleanup-dlq"
    [target] = [
        t for t in resources["aws:cloudwatch/eventTarget:EventTarget"] if t.name == "stopped-target"
    ]
    assert target.inputs["arn"] == f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{PREFIX}-cleanup"
    assert target.inputs["deadLetterConfig"] == {"arn": dlq}
    [invoke_config] = resources["aws:lambda/functionEventInvokeConfig:FunctionEventInvokeConfig"]
    assert invoke_config.inputs["functionName"] == f"{PREFIX}-cleanup"
    assert invoke_config.inputs["destinationConfig"] == {"onFailure": {"destination": dlq}}
    assert _allows(roles[function_roles[f"{PREFIX}-cleanup"]], "sqs:SendMessage", dlq)


def test_only_invoke_may_create_secrets(roles, function_roles):
    assert _allowed_roles(roles, "secretsmanager:CreateSecret", A_RUN_SECRET) == {
        function_roles[f"{PREFIX}-invoke"]
    }


@pytest.mark.parametrize(
    "secret, readers",
    [
        (A_RUN_SECRET, ["prepare", "resolve-storage", "sync", "finalize", "cleanup"]),
        (AN_APPLY_RUN_SECRET, ["apply", "cleanup"]),
    ],
    ids=["rapid-intake", "rapid-infra-apply"],
)
def test_only_an_executors_functions_and_cleanup_may_read_its_run_secrets(
    roles, function_roles, secret, readers
):
    # A run secret holds T2 and R, which act as the data manager for up to 25 hours
    assert _allowed_roles(roles, "secretsmanager:GetSecretValue", secret) == {
        function_roles[f"{PREFIX}-{f}"] for f in readers
    }


def test_only_the_run_functions_and_invoke_may_decrypt_with_the_token_key(roles, function_roles):
    # Invoke's Decrypt is CreateSecret's, which needs it with a customer managed key
    readers = ["prepare", "resolve-storage", "sync", "finalize", "apply", "cleanup", "invoke"]
    assert _allowed_roles(roles, "kms:Decrypt", TOKEN_KEY) == {
        function_roles[f"{PREFIX}-{f}"] for f in readers
    }


def test_apply_lets_synapseformation_log_in_with_the_runs_token_only(resources):
    [apply] = [fn for fn in resources["aws:lambda/function:Function"] if fn.name == "apply"]
    assert apply.inputs["environment"]["variables"]["SYNAPSEFORMATION_REQUIRE_TOKEN"] == "1"


def test_the_apply_image_installs_the_pinned_synapseformation_the_tests_use(resources, built):
    pinned = executor.SYNAPSEFORMATION
    # One commit, which git checks the fetched tree against
    assert re.fullmatch(r"git\+https://github\.com/[^@]+@[0-9a-f]{40}", pinned)
    assert built.wheels == [pinned]
    assert f"synapseformation @ {pinned}\n" in (ROOT / "requirements.txt").read_text()


def test_apply_may_write_only_the_synapse_stacks_state(roles, function_roles):
    state = f"arn:aws:s3:::{PREFIX}-pulumi-state-{ACCOUNT}"
    apply = function_roles[f"{PREFIX}-apply"]
    assert apply in _allowed_roles(roles, "s3:PutObject", f"{state}/synapse/.pulumi/stacks/p.json")
    # Not the AWS stack's, which CI's role writes
    aws_stack = f"{state}/aws/.pulumi/stacks/rapid-infra/poc.json"
    assert apply not in _allowed_roles(roles, "s3:PutObject", aws_stack)


def test_apply_uses_the_state_bucket_and_key_that_state_yaml_keeps(
    resources, roles, function_roles
):
    template = yaml.safe_load((ROOT / "infra/state.yaml").read_text())["Resources"]

    def name(resource, prop):
        sub = template[resource]["Properties"][prop]["Fn::Sub"]
        return sub.replace("${Environment}", "poc").replace("${AWS::AccountId}", ACCOUNT)

    bucket, alias = name("StateBucket", "BucketName"), name("SecretsKeyAlias", "AliasName")
    assert bucket == f"{PREFIX}-pulumi-state-{ACCOUNT}"
    [apply] = [fn for fn in resources["aws:lambda/function:Function"] if fn.name == "apply"]
    variables = apply.inputs["environment"]["variables"]
    assert variables["PULUMI_BACKEND_URL"] == f"s3://{bucket}/synapse"
    assert variables["PULUMI_SECRETS_PROVIDER"] == f"awskms://{alias}?region={REGION}"
    [grant] = [
        s
        for s in roles[function_roles[f"{PREFIX}-apply"]]
        if "kms:GenerateDataKey" in _listed(s["Action"])
    ]
    assert grant["Condition"] == {"ForAnyValue:StringEquals": {"kms:ResourceAliases": alias}}
    # A new key could not read the stacks' secrets
    for kept in ("StateBucket", "SecretsKey"):
        assert template[kept]["DeletionPolicy"] == template[kept]["UpdateReplacePolicy"] == "Retain"


def test_only_cleanup_and_invoke_may_delete_secrets(roles, function_roles):
    assert _allowed_roles(roles, "secretsmanager:DeleteSecret", A_RUN_SECRET) == {
        function_roles[f"{PREFIX}-invoke"],
        function_roles[f"{PREFIX}-cleanup"],
    }


def _client_secret(executor_id):
    return (
        f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{PREFIX}/executor/{executor_id}-AbCdEf"
    )


@pytest.mark.parametrize(
    "executor_id, function",
    [
        ("rapid-intake", "invoke"),
        ("rapid-infra-apply", "invoke"),
        ("cirro-qc-stub", "cirro-qc-stub"),
    ],
)
def test_only_an_executors_front_door_may_read_its_client_secret(
    roles, function_roles, executor_id, function
):
    readers = _allowed_roles(roles, "secretsmanager:GetSecretValue", _client_secret(executor_id))
    assert readers == {function_roles[f"{PREFIX}-{function}"]}


def test_the_front_doors_are_function_urls_the_subject_token_authenticates(resources):
    urls = {u.inputs["functionName"]: u for u in resources["aws:lambda/functionUrl:FunctionUrl"]}
    assert set(urls) == {f"{PREFIX}-invoke", f"{PREFIX}-cirro-qc-stub"}
    assert {u.inputs["authorizationType"] for u in urls.values()} == {"NONE"}
    permissions = [
        p.inputs
        for p in resources["aws:lambda/permission:Permission"]
        if p.inputs["function"] in urls
    ]
    for name in urls:
        # Through the URL only
        assert {
            (p["action"], p.get("functionUrlAuthType"), p.get("invokedViaFunctionUrl"))
            for p in permissions
            if p["function"] == name
        } == {("lambda:InvokeFunctionUrl", "NONE", None), ("lambda:InvokeFunction", None, True)}


def test_only_the_front_doors_and_sync_have_a_reserved_concurrency(resources):
    reserved = {
        fn.inputs["name"]: fn.inputs["reservedConcurrentExecutions"]
        for fn in resources["aws:lambda/function:Function"]
        if "reservedConcurrentExecutions" in fn.inputs
    }
    assert reserved == {
        # poc's SYNC.max_concurrency: every run's Map shares it
        f"{PREFIX}-sync": 20,
        f"{PREFIX}-invoke": executor.FRONT_DOOR_CONCURRENCY,
        f"{PREFIX}-cirro-qc-stub": executor.FRONT_DOOR_CONCURRENCY,
    }
    assert executor.FRONT_DOOR_CONCURRENCY <= 10


def test_no_role_may_read_a_provider_bucket_object(roles, function_roles):
    for action in ("s3:GetObject", "s3:GetObjectVersion"):
        assert _allowed_roles(roles, action, f"arn:aws:s3:::{PROVIDER}/source/data.csv") == set()
    # While the explorer reads the results bucket's runs/
    assert function_roles[f"customWidget-{PREFIX}-explorer"] in _allowed_roles(
        roles, "s3:GetObject", f"arn:aws:s3:::{PREFIX}-results-{ACCOUNT}/runs/r/report.json"
    )


@pytest.mark.parametrize("directory", ["lambda_prepare", "lambda_sync"])
def test_a_lambda_bundle_is_built_from_its_own_files_only(directory, tmp_path):
    rddc_files = [tmp_path / name for name in RDDC_FILES] if directory == "lambda_prepare" else []
    own = {p.name for p in (ROOT / "src" / directory).iterdir() if p.suffix in (".py", ".json")}
    assert {p.name for p in executor._files(directory, *rddc_files)} == {
        *own,
        "task_run.py",
        "telemetry.py",
        *(p.name for p in rddc_files),
    }


def test_prepare_and_finalize_have_the_memory_and_prepare_the_tmp_of_a_1_gib_sidecar(resources):
    functions_ = {fn.name: fn.inputs for fn in resources["aws:lambda/function:Function"]}
    # config/aws/base.yaml's SYNC, which poc keeps
    assert functions_["prepare"]["memorySize"] == functions_["finalize"]["memorySize"] == 10240
    # One copy of the sidecar, which the validator reads where Prepare downloaded it
    assert functions_["prepare"]["ephemeralStorage"] == {"size": executor.PREPARE_TMP_MB}
    assert executor.PREPARE_TMP_MB * 2**20 >= 2**30 + 512 * 2**20
    assert "ephemeralStorage" not in functions_["finalize"]


def test_the_prepare_bundle_has_the_validator_for_its_functions_architecture(resources, built):
    [prepare] = [fn for fn in resources["aws:lambda/function:Function"] if fn.name == "prepare"]
    assert prepare.inputs["architectures"] == [functions.ARCHITECTURE] == ["arm64"]
    assert built.rddc_targets == [functions.RDDC_TARGET] == ["aarch64-unknown-linux-musl"]
    assert RDDC_FILES <= {path.name for path in built.bundles["prepare"]}


def test_one_file_per_sync_invocation_is_an_item_selector_of_the_same_shape():
    batch_input = {"runId.$": "$.runId"}

    # call under test
    one, many = executor._batches(1, batch_input), executor._batches(25, batch_input)

    assert one == {
        "ItemSelector": {"BatchInput": batch_input, "Items.$": "States.Array($$.Map.Item.Value)"}
    }
    assert many == {
        "ItemBatcher": {
            "MaxItemsPerBatch": 25,
            "MaxInputBytesPerBatch": 200_000,
            "BatchInput": batch_input,
        }
    }


def test_localstack_leaves_no_tolerated_failures_to_the_maps_default():
    # call under test
    assert [executor._tolerated_failures(p, True) for p in (0, 5)] == [
        {},
        {"ToleratedFailurePercentage": 5},
    ]
    assert executor._tolerated_failures(0, False) == {"ToleratedFailurePercentage": 0}


def test_localstack_keeps_the_map_results_in_the_state():
    # call under test
    local, aws = executor._result_writer("results", True), executor._result_writer("results", False)

    assert local == {}
    assert aws["ResultWriter"]["Parameters"] == {
        "Bucket": "results",
        "Prefix.$": "$.mapResultsPrefix",
    }


def test_alarms_carry_the_stacks_tags_unless_the_stack_is_on_localstack(resources):
    local = functions.Context(
        "rapid-local",
        "local",
        REGION,
        ACCOUNT,
        {"Environment": "local"},
        {},
        None,
        localstack=True,
    )

    # call under test
    assert local.alarm_tags is None
    assert all(
        a.inputs["tags"]["Environment"] == "poc"
        for a in resources["aws:cloudwatch/metricAlarm:MetricAlarm"]
    )


@pytest.mark.parametrize(
    "endpoint, iss",
    [
        ("https://repo-prod.prod.sagebase.org", "https://repo-prod.prod.sagebase.org/auth/v1"),
        # A local stack's, whose functions call it at SYNAPSE.api_url instead
        (
            "http://localhost:8080/services-repository-develop-SNAPSHOT",
            "http://localhost:8080/services-repository-develop-SNAPSHOT/auth/v1",
        ),
    ],
)
def test_the_run_tokens_issuer_is_the_endpoints_oauth_server(endpoint, iss):
    # call under test
    assert executor.issuer(endpoint) == iss


def test_every_front_door_checks_iss_against_the_endpoints_issuer(resources):
    issuers = {
        fn.name: fn.inputs["environment"]["variables"]["SYNAPSE_ISSUER"]
        for fn in resources["aws:lambda/function:Function"]
        if "SYNAPSE_ISSUER" in fn.inputs["environment"]["variables"]
    }
    # config/aws/poc.yaml's endpoint
    assert issuers == dict.fromkeys(
        ["invoke", "cleanup", "cirro-qc-stub"], "https://repo-prod.dev.sagebase.org/auth/v1"
    )
