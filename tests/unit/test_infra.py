"""
The Pulumi program (infra/__main__.py) run with the poc stack's config against mocks: what it
would create, checked against what Vanta's AWS tests and the executor model require.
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

import executor
import functions
from src import rddc_sidecar

ROOT = Path(__file__).parents[2]
ACCOUNT, REGION = "111111111111", "us-east-1"
# config/aws/poc.yaml's placeholders: prod Synapse's account, then the developer stack's
SYNAPSE_ACCOUNTS = ["222222222222", "333333333333"]
PREFIX = "rapid-poc"
PROVIDER = f"{PREFIX}-provider-{ACCOUNT}"
REPLICA = f"{PREFIX}-replica-{ACCOUNT}"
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
    """The program's bundles, {name: files}, and the targets it prepares rddc-sidecar for."""
    return SimpleNamespace(bundles={}, rddc_targets=[])


@pytest.fixture(scope="module")
def resources(tmp_path_factory, built):
    """{type: [resource]} of everything the poc stack's program creates."""
    mocks = Mocks()
    build, rddc = tmp_path_factory.mktemp("build"), tmp_path_factory.mktemp("rddc")
    for name in RDDC_FILES:
        (rddc / name).write_text(name)
    # infra/wheels is git-ignored: a stand-in wheel gives every checkout the apply executor
    wheel = tmp_path_factory.mktemp("wheels") / "synapseformation-1.1.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    glob = Path.glob

    def wheels_glob(path, pattern, **kwargs):
        if path == ROOT / "infra/wheels":
            return iter([wheel])
        return glob(path, pattern, **kwargs)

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
        mp.setattr(functions, "BUILD", build)
        mp.setattr(executor, "bundle", fake_bundle)
        mp.setattr(rddc_sidecar, "prepare_files", fake_prepare_files)
        mp.setattr(Path, "glob", wheels_glob)
        # Pulumi's runtime needs a current event loop, which an earlier asyncio.run() unsets
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            pulumi.runtime.set_config("rapid:pulumiKeyArn", f"arn:aws:kms:{REGION}:{ACCOUNT}:key/k")
            pulumi.runtime.set_mocks(mocks, project="rapid-infra", stack="poc", preview=False)
            pulumi.runtime.test(run_program)()
        finally:
            asyncio.set_event_loop(None)
            loop.close()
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


def _for_bucket(resources, type_, bucket):
    return [r for r in resources[type_] if r.inputs.get("bucket") == bucket]


def test_every_bucket_is_hardened(resources):
    buckets = [b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]]
    assert sorted(buckets) == sorted([REPLICA, f"{PREFIX}-results-{ACCOUNT}", PROVIDER])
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


def test_every_bucket_but_the_replica_replicates_to_it(resources):
    replicated = {
        r.inputs["bucket"]: r.inputs["rules"]
        for r in resources["aws:s3/bucketReplicationConfig:BucketReplicationConfig"]
    }
    sources = {b.inputs["bucket"] for b in resources["aws:s3/bucket:Bucket"]} - {REPLICA}
    # And the state bucket, which bootstrap.sh creates
    assert set(replicated) == sources | {f"{PREFIX}-pulumi-state-{ACCOUNT}"}
    for bucket, rules in replicated.items():
        [rule] = rules
        assert rule["status"] == "Enabled" and rule["filter"] == {}, bucket
        assert rule["destination"]["bucket"] == f"arn:aws:s3:::{REPLICA}", bucket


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


def test_invoke_may_create_secrets_only_under_the_run_prefix(roles, function_roles):
    invoke = roles[function_roles[f"{PREFIX}-invoke"]]
    creates = [s for s in invoke if _allows([s], "secretsmanager:CreateSecret", A_RUN_SECRET)]
    assert creates and all(_listed(s["Resource"]) == [RUN_SECRETS] for s in creates)
    assert not _allows(
        invoke,
        "secretsmanager:CreateSecret",
        f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{PREFIX}/other-x",
    )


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
    # A run secret holds T2 and R, which act as the data manager for 72 hours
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


def test_only_the_front_doors_have_a_small_reserved_concurrency(resources):
    reserved = {
        fn.inputs["name"]: fn.inputs["reservedConcurrentExecutions"]
        for fn in resources["aws:lambda/function:Function"]
        if "reservedConcurrentExecutions" in fn.inputs
    }
    assert reserved == {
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


def test_the_prepare_bundle_has_the_validator_for_its_functions_architecture(resources, built):
    [prepare] = [fn for fn in resources["aws:lambda/function:Function"] if fn.name == "prepare"]
    assert prepare.inputs["architectures"] == [functions.ARCHITECTURE] == ["arm64"]
    assert built.rddc_targets == [functions.RDDC_TARGET] == ["aarch64-unknown-linux-musl"]
    assert RDDC_FILES <= {path.name for path in built.bundles["prepare"]}
