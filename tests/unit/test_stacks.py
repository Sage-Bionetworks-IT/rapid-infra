import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Match, Template

from src import rddc_sidecar
from src.alarms import LambdaErrorAlarms
from src.synapse_template import load_template, project_settings
from src.synapse_bucket_stack import SynapseBucketStack
from src.sync_pipeline_stack import SyncPipelineStack, _explorer_bundle, _stage
from src.utils import load_context_config

BUCKET = {
    "bucket_name": "rapid-test-a",
    "service_account_id": "1234567",
    "source_id": "src-01",
    "contributor_id": "org-01",
    "synapse_owners": {"team_ids": [3333333]},
}
SYNC = {
    "files_per_batch": 3,
    "max_concurrency": 7,
    "tolerated_failure_percentage": 0,
    "prepare_memory_mb": 3008,
    "sync_memory_mb": 1536,
    "finalize_memory_mb": 2560,
    "run_timeout_hours": 6,
    "runs_retention_days": 30,
    "submitter_wait_seconds": 120,
    "trail_retention_days": 60,
}


@pytest.fixture
def bucket_template(app):
    stack = SynapseBucketStack(
        app,
        "test-bucket-a",
        bucket_config=BUCKET,
        synapse_aws_account_id="325565585839",
        data_store_tags={"DataClass": "internal"},
    )
    # Same as app.py: Lambda alarms are added app-wide and email a topic in another stack
    topic = sns.Topic(cdk.Stack(app, "test-topic"), "AlarmTopic")
    cdk.Aspects.of(app).add(LambdaErrorAlarms(alarm_topic=topic))
    return Template.from_stack(stack)


NOTIFY = {"contributors": ["7000001"], "failure": ["3412395"], "success": ["3412396"]}
NO_ONE = {"contributors": [], "failure": [], "success": []}


@pytest.fixture
def pipeline_template(app):
    stack = SyncPipelineStack(
        app,
        "test-pipeline",
        # a and b share a service account; c has its own
        buckets=[
            BUCKET,
            {**BUCKET, "bucket_name": "rapid-test-b"},
            {
                **BUCKET,
                "bucket_name": "rapid-test-c",
                "service_account_id": "7654321",
                "source_id": "src-03",
            },
        ],
        # As synapse_template.project_settings() gives them
        projects={
            "rapid-test-a": {"project_name": "RAPID A", "notify": NOTIFY},
            "rapid-test-b": {"project_name": "RAPID B", "notify": NO_ONE},
            "rapid-test-c": {"project_name": "RAPID C", "notify": NO_ONE},
        },
        sync_config=SYNC,
        synapse_aws_account_id="325565585839",
        alarm_email="alerts@example.org",
        project_name="rapid",
        env_name="dev",
    )
    cdk.Aspects.of(app).add(LambdaErrorAlarms(alarm_topic=stack.alarm_topic))
    return Template.from_stack(stack)


def _definition(template):
    """
    The state machine's definition. A resource's Ref in it becomes that logical ID, and any
    other token (the partition, an ARN attribute) "aws".
    """
    (sm,) = template.find_resources("AWS::StepFunctions::StateMachine").values()

    def render(part):
        if isinstance(part, str):
            return part
        return "aws" if part.get("Ref", "AWS::Partition") == "AWS::Partition" else part["Ref"]

    return json.loads("".join(map(render, sm["Properties"]["DefinitionString"]["Fn::Join"][1])))


def _pat_secrets(template):
    """{service account ID: its PAT secret's logical ID}"""
    return {
        secret["Properties"]["Name"].rpartition("/")[2]: logical_id
        for logical_id, secret in template.find_resources("AWS::SecretsManager::Secret").items()
    }


def _render(value):
    """A template value as a string: a Ref or Fn::GetAtt is its logical ID, the partition "aws"."""
    if isinstance(value, str):
        return value
    if "Fn::Join" in value:
        return "".join(map(_render, value["Fn::Join"][1]))
    if "Fn::GetAtt" in value:
        return value["Fn::GetAtt"][0]
    return "aws" if value["Ref"] == "AWS::Partition" else value["Ref"]


def _function(template, handler):
    (function,) = template.find_resources(
        "AWS::Lambda::Function", {"Properties": {"Handler": handler}}
    ).values()
    return function["Properties"]


def _function_id(template, handler):
    (logical_id,) = template.find_resources(
        "AWS::Lambda::Function", {"Properties": {"Handler": handler}}
    )
    return logical_id


def _role(template, handler):
    return _function(template, handler)["Role"]["Fn::GetAtt"][0]


def _policies(template, role):
    """The policy documents attached to the role (its logical ID)."""
    return [
        policy["Properties"]["PolicyDocument"]
        for policy in template.find_resources("AWS::IAM::Policy").values()
        if {"Ref": role} in policy["Properties"]["Roles"]
    ]


def _grants(template, handler, service="s3"):
    """(action, resource) pairs of the service that the handler's role is allowed, in any policy."""
    return _role_grants(template, _role(template, handler), service)


def _role_grants(template, role, service="s3"):
    """(action, resource) pairs of the service that the role (its logical ID) is allowed."""
    grants = set()
    for document in _policies(template, role):
        for statement in document["Statement"]:
            assert statement["Effect"] == "Allow"
            actions, resources = statement["Action"], statement["Resource"]
            grants |= {
                (action, _render(resource))
                for action in (actions if isinstance(actions, list) else [actions])
                for resource in (resources if isinstance(resources, list) else [resources])
                if action.startswith(f"{service}:")
            }
    return grants


def _results(template):
    """The results bucket's logical ID (the other bucket is the trail's)."""
    (logical_id,) = [k for k in template.find_resources("AWS::S3::Bucket") if "Results" in k]
    return logical_id


def _logical_id(template, resource_type):
    (logical_id,) = template.find_resources(resource_type)
    return logical_id


def _statements(template, resource_type):
    (policy,) = template.find_resources(resource_type).values()
    return {s.get("Sid"): s for s in policy["Properties"]["PolicyDocument"]["Statement"]}


def test_bucket_is_private_retained_and_sends_events(bucket_template):
    bucket_template.has_resource(
        "AWS::S3::Bucket",
        {
            "DeletionPolicy": "Retain",
            "Properties": Match.object_like(
                {
                    "BucketName": "rapid-test-a",
                    "NotificationConfiguration": {
                        "EventBridgeConfiguration": {"EventBridgeEnabled": True}
                    },
                    "PublicAccessBlockConfiguration": {
                        "BlockPublicAcls": True,
                        "BlockPublicPolicy": True,
                        "IgnorePublicAcls": True,
                        "RestrictPublicBuckets": True,
                    },
                    "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
                }
            ),
        },
    )


def test_bucket_keeps_every_object_version_by_default(bucket_template):
    (bucket,) = bucket_template.find_resources("AWS::S3::Bucket").values()
    assert bucket["Properties"]["VersioningConfiguration"] == {"Status": "Enabled"}


def test_bucket_policy_grants_synapse(bucket_template):
    statements = _statements(bucket_template, "AWS::S3::BucketPolicy")
    principals = statements["WriteAccess"]["Principal"]["AWS"]
    rendered = json.dumps(principals)
    assert "325565585839" in rendered
    assert sorted(statements["WriteAccess"]["Action"]) == ["s3:*MultipartUpload*", "s3:*Object*"]


STS_SESSIONS = {
    "StringEquals": {"aws:PrincipalAccount": "325565585839"},
    "StringLike": {"aws:userid": "*:sts-*"},
}


# Synapse's account only, not this one: the stack's custom resource still writes the root owner.txt
SYNAPSE_ACCOUNT = {"StringEquals": {"aws:PrincipalAccount": "325565585839"}}


@pytest.mark.parametrize(
    "sid, actions, objects, condition",
    [
        # Upload credentials never read data
        ("DenyStsRead", ["s3:GetObject*"], "*", STS_SESSIONS),
        # Synapse never needs to write or delete an owner.txt, at the root or under any prefix
        (
            "DenySynapseOwnerFileWrite",
            ["s3:DeleteObject*", "s3:PutObject*"],
            "*owner.txt",
            SYNAPSE_ACCOUNT,
        ),
    ],
)
def test_bucket_policy_narrows_synapse(bucket_template, sid, actions, objects, condition):
    statement = _statements(bucket_template, "AWS::S3::BucketPolicy")[sid]
    bucket = _logical_id(bucket_template, "AWS::S3::Bucket")
    assert statement["Effect"] == "Deny"
    assert statement["Principal"] == {"AWS": "*"}
    action = statement["Action"]
    assert sorted(action if isinstance(action, list) else [action]) == actions
    assert _render(statement["Resource"]) == f"{bucket}/{objects}"
    assert statement["Condition"] == condition


def _as_list(value):
    return value if isinstance(value, list) else [value]


def _holds(operator, key, value, request):
    """One IAM condition, for the operators the bucket policy uses."""
    actual = request.get(key)
    if operator == "Null":
        return (actual is None) == (value == "true")
    if operator in ("StringEquals", "Bool"):
        return actual == value
    if operator == "StringLike":
        return actual is not None and fnmatchcase(actual, value)
    raise AssertionError(f"no model of the {operator} operator")


def _denied(template, action, key, **request):
    """
    Whether a Deny statement for every principal ("*") matches the request: a Deny wins over any
    Allow. A Synapse STS session unless the request says otherwise.
    """
    bucket = _logical_id(template, "AWS::S3::Bucket")
    request = {"aws:PrincipalAccount": "325565585839", "aws:userid": STS_USERID, **request}
    resource = f"{bucket}/{key}"
    for statement in _statements(template, "AWS::S3::BucketPolicy").values():
        if statement["Effect"] != "Deny" or statement["Principal"] != {"AWS": "*"}:
            continue
        if not any(fnmatchcase(action, a) for a in _as_list(statement["Action"])):
            continue
        if "Resource" in statement and not any(
            fnmatchcase(resource, _render(r)) for r in _as_list(statement["Resource"])
        ):
            continue
        if "NotResource" in statement and any(
            fnmatchcase(resource, _render(r)) for r in _as_list(statement["NotResource"])
        ):
            continue
        if all(
            _holds(operator, k, v, request)
            for operator, conditions in statement.get("Condition", {}).items()
            for k, v in conditions.items()
        ):
            return True
    return False


# A Synapse STS session's aws:userid: <role ID>:sts-<user ID>-<STS folder ID>
STS_USERID = "AROAEXAMPLEROLEID:sts-3489192-syn78979950"
# PutObject and CompleteMultipartUpload create the object; CreateMultipartUpload and UploadPart,
# which take no conditional header, do not
CREATE_IF_ABSENT = {"s3:if-none-match": "*", "s3:ObjectCreationOperation": "true"}
CREATE = {"s3:ObjectCreationOperation": "true"}
PART = {"s3:ObjectCreationOperation": "false"}


@pytest.mark.parametrize(
    "action, key, request_, denied",
    [
        # A file is uploaded only where none is (S3 answers 412 where one is)
        ("s3:PutObject", "src-01/b1/person.csv", CREATE_IF_ABSENT, False),
        # and never replaces one: a write without If-None-Match is refused
        ("s3:PutObject", "src-01/b1/person.csv", CREATE, True),
        # A large file's parts go up without the header; its completion carries it
        ("s3:PutObject", "src-01/b1/scan.dcm", PART, False),
        # The same sidecar sent again resumes its batch (Prepare rejects a changed one)
        ("s3:PutObject", "src-01/b1/_sidecar.json", CREATE, False),
        # Nothing is deleted, the sidecar included, and no version is removed
        ("s3:DeleteObject", "src-01/b1/person.csv", {}, True),
        ("s3:DeleteObject", "src-01/b1/_sidecar.json", {}, True),
        ("s3:DeleteObjectVersion", "src-01/b1/person.csv", {}, True),
        # A failed multipart upload is still abandoned, which deletes no object
        ("s3:AbortMultipartUpload", "src-01/b1/scan.dcm", {}, False),
        # Upload credentials never read data
        ("s3:GetObject", "src-01/b1/person.csv", {}, True),
        # No owner.txt is written, at the root or under a prefix
        ("s3:PutObject", "owner.txt", CREATE_IF_ABSENT, True),
        ("s3:PutObject", "src-01/owner.txt", CREATE_IF_ABSENT, True),
    ],
)
def test_what_upload_credentials_can_do(bucket_template, action, key, request_, denied):
    assert _denied(bucket_template, action, key, **request_) == denied


def test_synapses_own_sessions_are_not_narrowed_like_upload_credentials(bucket_template):
    # Synapse's servers write and read through its own roles, not STS sessions
    server = {"aws:userid": "AROAEXAMPLEROLEID:i-0123456789abcdef0"}
    assert not _denied(bucket_template, "s3:PutObject", "src-01/b1/person.csv", **CREATE, **server)
    assert not _denied(bucket_template, "s3:GetObject", "src-01/b1/person.csv", **server)


def test_owner_file_includes_service_account(bucket_template):
    (owner,) = bucket_template.find_resources("Custom::AWS").values()
    create = json.dumps(owner["Properties"]["Create"])
    assert "owner.txt" in create and "3333333,1234567" in create


def test_outputs_feed_the_synapse_setup(bucket_template):
    # tools/setup_synapse_projects.py reads these from cdk deploy --outputs-file
    outputs = bucket_template.find_outputs("*")
    assert {"BucketName", "SynapseServiceAccountId"} <= set(outputs)
    assert outputs["SynapseServiceAccountId"]["Value"] == "1234567"


def test_sidecar_rule_matches_configured_buckets(pipeline_template):
    pipeline_template.has_resource_properties(
        "AWS::Events::Rule",
        {
            "EventPattern": {
                "source": ["aws.s3"],
                "detail-type": ["Object Created"],
                "detail": {
                    "bucket": {"name": ["rapid-test-a", "rapid-test-b", "rapid-test-c"]},
                    "object": {"key": [{"suffix": "_sidecar.json"}]},
                },
            },
            "Targets": [
                Match.object_like({"InputPath": "$.detail", "DeadLetterConfig": Match.any_value()})
            ],
        },
    )


def test_one_pat_secret_per_service_account(pipeline_template):
    secrets = pipeline_template.find_resources("AWS::SecretsManager::Secret")
    assert sorted(s["Properties"]["Name"] for s in secrets.values()) == [
        "test-pipeline/synapse-pat/1234567",
        "test-pipeline/synapse-pat/7654321",
    ]
    # The deploy workflow sets each secret from SYNAPSE_AUTH_TOKEN_<id>
    outputs = pipeline_template.find_outputs("*")
    assert {k: v["Value"] for k, v in outputs.items() if k.startswith("SynapsePat")} == {
        f"SynapsePatSecretArn{account}": {"Ref": logical_id}
        for account, logical_id in _pat_secrets(pipeline_template).items()
    }


def test_only_the_synapse_lambdas_read_the_pats(pipeline_template):
    functions = pipeline_template.find_resources("AWS::Lambda::Function")
    role_handlers = {
        f["Properties"]["Role"]["Fn::GetAtt"][0]: f["Properties"]["Handler"]
        for f in functions.values()
    }
    readers = {}
    for policy in pipeline_template.find_resources("AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            if "secretsmanager:GetSecretValue" not in statement["Action"]:
                continue
            resources = statement["Resource"]
            for role in policy["Properties"]["Roles"]:
                readers.setdefault(role_handlers[role["Ref"]], set()).update(
                    r["Ref"] for r in (resources if isinstance(resources, list) else [resources])
                )
    secrets = set(_pat_secrets(pipeline_template).values())
    # Finalize publishes the report as the bucket's service account
    assert readers == {
        "sync.handler": secrets,
        "sync.resolve_storage": secrets,
        "finalize.handler": secrets,
    }
    for f in functions.values():
        if f["Properties"]["Handler"] in readers:
            env = f["Properties"]["Environment"]["Variables"]
            assert env["PYTHONWARNINGS"] == "default::DeprecationWarning"


def test_prepare_gets_each_buckets_settings_in_its_payload(pipeline_template):
    # Bucket settings go in the state machine definition, not the Lambda environment (4 KB max)
    environment = _function(pipeline_template, "prepare.handler")["Environment"]["Variables"]
    assert list(environment) == ["RESULTS_BUCKET"]
    secrets = _pat_secrets(pipeline_template)
    assert _definition(pipeline_template)["States"]["Prepare"]["Parameters"] == {
        "detail.$": "$",
        "runId.$": "$$.Execution.Name",
        "executionArn.$": "$$.Execution.Id",
        # For Finalize's run duration
        "startTime.$": "$$.Execution.StartTime",
        "sources": {
            "rapid-test-a": {
                "project_name": "RAPID A",
                # Who is messaged after each run
                "notify": NOTIFY,
                "source_id": "src-01",
                "contributor_id": "org-01",
                "service_account_id": "1234567",
                "pat_secret_arn": secrets["1234567"],
            },
            "rapid-test-b": {
                "project_name": "RAPID B",
                "notify": NO_ONE,
                "source_id": "src-01",
                "contributor_id": "org-01",
                "service_account_id": "1234567",
                "pat_secret_arn": secrets["1234567"],
            },
            "rapid-test-c": {
                "project_name": "RAPID C",
                "notify": NO_ONE,
                "source_id": "src-03",
                "contributor_id": "org-01",
                "service_account_id": "7654321",
                "pat_secret_arn": secrets["7654321"],
            },
        },
    }


def test_prepare_function(pipeline_template):
    prepare_fn = _function(pipeline_template, "prepare.handler")
    # SYNC.prepare_memory_mb: the sidecar is parsed whole
    assert prepare_fn["MemorySize"] == 3008
    assert prepare_fn["Timeout"] == 900
    results = _results(pipeline_template)
    assert prepare_fn["Environment"]["Variables"] == {"RESULTS_BUCKET": {"Ref": results}}


def test_prepare_reads_only_sidecars_and_writes_only_locks_and_runs(pipeline_template):
    results = _results(pipeline_template)
    buckets = [f"arn:aws:s3:::rapid-test-{b}" for b in "abc"]
    assert _grants(pipeline_template, "prepare.handler") == {
        # The only object Prepare reads in a provider bucket is a sidecar, and its first version
        *{
            (action, f"{arn}/*_sidecar.json")
            for action in ("s3:GetObject", "s3:GetObjectVersion")
            for arn in buckets
        },
        *{
            (action, arn)
            for action in ("s3:ListBucket", "s3:ListBucketVersions")
            for arn in buckets
        },
        ("s3:GetObject", f"{results}/locks/*"),
        ("s3:PutObject", f"{results}/locks/*"),
        # A lock just released is 404 NoSuchKey, not 403
        ("s3:ListBucket", results),
        ("s3:PutObject", f"{results}/runs/*"),
    }


def test_prepare_can_describe_executions_through_its_own_policy(pipeline_template):
    state_machine = _logical_id(pipeline_template, "AWS::StepFunctions::StateMachine")
    role = _function(pipeline_template, "prepare.handler")["Role"]["Fn::GetAtt"][0]
    ((logical_id, policy),) = [
        (logical_id, p["Properties"])
        for logical_id, p in pipeline_template.find_resources("AWS::IAM::Policy").items()
        if {"Ref": role} in p["Properties"]["Roles"]
        and "states:DescribeExecution" in json.dumps(p["Properties"]["PolicyDocument"])
    ]
    # Not the role's default policy, which the function depends on: the state machine depends
    # on the function
    assert logical_id.startswith("PrepareDescribeExecution")
    assert policy["Roles"] == [{"Ref": role}]
    (statement,) = policy["PolicyDocument"]["Statement"]
    assert statement["Action"] == "states:DescribeExecution"
    assert _render(statement["Resource"]) == (
        f"arn:aws:states:AWS::Region:AWS::AccountId:execution:{state_machine}:*"
    )


def test_finalize_reads_runs_writes_their_outcome_and_releases_locks(pipeline_template):
    results = _results(pipeline_template)
    assert _grants(pipeline_template, "finalize.handler") == {
        ("s3:GetObject", f"{results}/locks/*"),
        ("s3:DeleteObject", f"{results}/locks/*"),
        ("s3:GetObject", f"{results}/runs/*"),
        # runs/<runId>/outcome.json
        ("s3:PutObject", f"{results}/runs/*"),
        # To find the Map Run's manifest
        ("s3:ListBucket", results),
    }
    finalize_fn = _function(pipeline_template, "finalize.handler")
    assert finalize_fn["Environment"]["Variables"] == {
        "RESULTS_BUCKET": {"Ref": results},
        "PYTHONWARNINGS": "default::DeprecationWarning",
        # The run metrics' namespace and dimension (finalize.run_metrics)
        "METRICS_NAMESPACE": "rapid/Intake",
        "ENVIRONMENT": "dev",
    }
    # SYNC.finalize_memory_mb: Finalize builds a large batch's report and walks its Synapse folder
    assert finalize_fn["MemorySize"] == 2560
    assert finalize_fn["Timeout"] == 900


def test_the_sync_lambda_and_the_run_take_their_size_from_sync(pipeline_template):
    assert _function(pipeline_template, "sync.handler")["MemorySize"] == 1536
    # SYNC.run_timeout_hours
    assert _definition(pipeline_template)["TimeoutSeconds"] == 6 * 3600


@pytest.mark.parametrize("handler", ["sync.handler", "sync.resolve_storage"])
def test_synapse_lambdas_have_no_access_to_provider_buckets(pipeline_template, handler):
    # The sync Lambda reads no data file; the MD5 is the sidecar's, the size the listing's
    assert _grants(pipeline_template, handler) == set()
    policies = json.dumps(_policies(pipeline_template, _role(pipeline_template, handler)))
    assert "rapid-test-" not in policies


def test_state_machine_maps_over_the_items_in_batches(pipeline_template):
    results = _results(pipeline_template)
    definition = _definition(pipeline_template)
    states = definition["States"]
    assert states["ResolveStorage"]["ResultPath"] == "$.storage"
    # Setup errors fail at once: the first matching retrier wins, so the no-retry rule must come
    # before the catch-all
    retriers = [r["ErrorEquals"] for r in states["ResolveStorage"]["Retry"]]
    assert retriers.index(["IndexingError"]) < retriers.index(["States.TaskFailed"])
    assert states["ResolveStorage"]["Retry"][retriers.index(["IndexingError"])]["MaxAttempts"] == 0
    sync_files = states["SyncFiles"]
    assert sync_files["Type"] == "Map"
    # Prepare's items.json, in the results bucket
    assert sync_files["ItemReader"] == {
        "Resource": "arn:aws:states:::s3:getObject",
        "ReaderConfig": {"InputType": "JSON"},
        "Parameters": {"Bucket": results, "Key.$": "$.itemsKey"},
    }
    assert "ItemSelector" not in sync_files
    assert sync_files["ItemBatcher"] == {
        "MaxItemsPerBatch": 3,
        "BatchInput": {
            # Logged on each file's line and recorded on the batch's span
            "runId.$": "$.runId",
            "bucket.$": "$.bucket",
            "prefix.$": "$.prefix",
            "batchId.$": "$.batchId",
            "projectId.$": "$.storage.projectId",
            "dataStorageLocationId.$": "$.storage.dataStorageLocationId",
            "patSecretArn.$": "$.patSecretArn",
            "activityId.$": "$.storage.activityId",
            "sourceId.$": "$.sourceId",
            "contributorId.$": "$.contributorId",
            "sidecarId.$": "$.sidecarId",
            "sidecarVersion.$": "$.sidecarVersion",
            "submittedBy.$": "$.submitter.submittedBy",
            "annotationKeys.$": "$.annotationKeys",
            # Each batch's span is a child of Prepare's
            "traceparent.$": "$.traceparent",
        },
    }
    assert sync_files["MaxConcurrency"] == 7
    assert sync_files["ResultWriter"] == {
        "Resource": "arn:aws:states:::s3:putObject",
        "Parameters": {"Bucket": results, "Prefix.$": "$.mapResultsPrefix"},
    }
    # A batch fails only as a whole (its login or its Lambda), and runs again
    (sync_file,) = sync_files["ItemProcessor"]["States"].values()
    assert ["States.TaskFailed"] in [r["ErrorEquals"] for r in sync_file["Retry"]]


def test_state_machine_flow(pipeline_template):
    definition = _definition(pipeline_template)
    states = definition["States"]
    assert definition["StartAt"] == "Prepare"
    # A failed Prepare fails the execution: a later run's Prepare frees the lock it may hold once
    # that execution has stopped
    assert "Catch" not in states["Prepare"]
    assert states["Prepare"]["Next"] == "CheckBusy"
    assert states["CheckBusy"] == {
        "Type": "Choice",
        "Choices": [{"Variable": "$.busy", "BooleanEquals": True, "Next": "BatchBusy"}],
        "Default": "ResolveStorage",
    }
    assert states["BatchBusy"] == {"Type": "Succeed"}
    assert states["ResolveStorage"]["Next"] == "CheckRejected"
    # A rejected batch still gets its storage: Finalize writes its report there
    assert states["CheckRejected"] == {
        "Type": "Choice",
        "Choices": [
            {"Variable": "$.rejected", "BooleanEquals": True, "Next": "Finalize"},
        ],
        "Default": "WaitForSubmitter",
    }
    assert states["WaitForSubmitter"]["ResultPath"] == "$.submitter"
    assert states["WaitForSubmitter"]["Next"] == "SyncFiles"
    assert states["SyncFiles"]["Next"] == "Finalize"
    for name in ("ResolveStorage", "WaitForSubmitter", "SyncFiles"):
        assert states[name]["Catch"] == [
            {"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "Finalize"}
        ]
    assert states["Finalize"]["ResultPath"] == "$.finalize"
    assert states["Finalize"]["Next"] == "CheckOutcome"
    # Finalize is not retried: a failed Finalize fails the execution (its lock released) and
    # never publishes twice
    retried = {e for r in states["Finalize"].get("Retry", []) for e in r["ErrorEquals"]}
    assert not retried & {"States.TaskFailed", "States.ALL"}
    assert states["CheckOutcome"] == {
        "Type": "Choice",
        "Choices": [{"Variable": "$.finalize.outcome", "StringEquals": "FAILED", "Next": "Failed"}],
        "Default": "Synced",
    }
    # The execution's cause is Finalize's
    assert states["Failed"] == {
        "Type": "Fail",
        "Error": "SyncFailed",
        "CausePath": "$.finalize.cause",
    }
    assert states["Synced"] == {"Type": "Succeed"}


def test_state_machine_touches_only_the_results_bucket(pipeline_template):
    # The state machine reads items.json and writes the Map's results; it lists no provider bucket
    results = _results(pipeline_template)
    (sm,) = pipeline_template.find_resources("AWS::StepFunctions::StateMachine").values()
    role = sm["Properties"]["RoleArn"]["Fn::GetAtt"][0]
    grants = _role_grants(pipeline_template, role)
    assert {"s3:GetObject", "s3:PutObject"} <= {action for action, _ in grants}
    assert all(results in resource for _, resource in grants)
    assert "rapid-test-" not in json.dumps(_policies(pipeline_template, role))


def test_results_bucket_expires_only_run_files(pipeline_template):
    bucket = pipeline_template.find_resources("AWS::S3::Bucket")[_results(pipeline_template)]
    (rule,) = bucket["Properties"]["LifecycleConfiguration"]["Rules"]
    assert (rule["Prefix"], rule["ExpirationInDays"]) == ("runs/", 30)


def test_sidecar_trail_records_only_sidecar_writes(pipeline_template):
    (trail,) = pipeline_template.find_resources("AWS::CloudTrail::Trail").values()
    props = trail["Properties"]
    # One selector, every condition on its own field; the rule picks the buckets
    assert props["AdvancedEventSelectors"] == [
        {
            "Name": "Sidecar writes",
            "FieldSelectors": [
                {"Field": "eventCategory", "Equals": ["Data"]},
                {"Field": "resources.type", "Equals": ["AWS::S3::Object"]},
                {"Field": "resources.ARN", "EndsWith": ["_sidecar.json"]},
                {"Field": "eventSource", "Equals": ["s3.amazonaws.com"]},
                {"Field": "eventName", "Equals": ["PutObject", "CompleteMultipartUpload"]},
                {"Field": "readOnly", "Equals": ["false"]},
            ],
        }
    ]
    # No basic selectors, so no management events
    assert "EventSelectors" not in props
    assert props["IsMultiRegionTrail"] is False
    assert props["IncludeGlobalServiceEvents"] is False
    assert props["EnableLogFileValidation"] is True
    assert "KMSKeyId" not in props
    assert not pipeline_template.find_resources("AWS::KMS::Key")


def test_sidecar_trail_logs_to_a_private_retained_bucket(pipeline_template):
    (trail,) = pipeline_template.find_resources("AWS::CloudTrail::Trail").values()
    log_bucket = trail["Properties"]["S3BucketName"]["Ref"]
    bucket = pipeline_template.find_resources("AWS::S3::Bucket")[log_bucket]
    assert bucket["DeletionPolicy"] == "Retain"
    props = bucket["Properties"]
    assert props["BucketEncryption"] == {
        "ServerSideEncryptionConfiguration": [
            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
        ]
    }
    assert props["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }
    assert props["OwnershipControls"] == {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}
    assert props["LifecycleConfiguration"]["Rules"][0]["ExpirationInDays"] == 60
    (policy,) = [
        p["Properties"]["PolicyDocument"]["Statement"]
        for p in pipeline_template.find_resources("AWS::S3::BucketPolicy").values()
        if p["Properties"]["Bucket"] == {"Ref": log_bucket}
    ]
    principals = json.dumps([s["Principal"] for s in policy])
    assert "cloudtrail.amazonaws.com" in principals
    assert any(s["Effect"] == "Deny" and "aws:SecureTransport" in json.dumps(s) for s in policy)
    outputs = pipeline_template.find_outputs("SidecarTrailBucketName")
    assert outputs["SidecarTrailBucketName"]["Value"] == {"Ref": log_bucket}


def test_submitter_rule_sends_configured_buckets_sidecar_writes_to_the_recorder(
    pipeline_template,
):
    recorder = _function_id(pipeline_template, "submitter.record")
    rules = pipeline_template.find_resources(
        "AWS::Events::Rule",
        {"Properties": {"EventPattern": {"detail-type": ["AWS API Call via CloudTrail"]}}},
    )
    (rule,) = rules.values()
    assert rule["Properties"]["EventPattern"] == {
        "source": ["aws.s3"],
        "detail-type": ["AWS API Call via CloudTrail"],
        "detail": {
            "eventSource": ["s3.amazonaws.com"],
            "eventName": ["PutObject", "CompleteMultipartUpload"],
            "errorCode": [{"exists": False}],
            "requestParameters": {
                "bucketName": ["rapid-test-a", "rapid-test-b", "rapid-test-c"],
                "key": [{"suffix": "_sidecar.json"}],
            },
        },
    }
    (target,) = rule["Properties"]["Targets"]
    assert target["Arn"] == {"Fn::GetAtt": [recorder, "Arn"]}
    assert "SubmitterRuleDLQ" in json.dumps(target["DeadLetterConfig"])
    assert target["RetryPolicy"]["MaximumRetryAttempts"] == 3


def test_the_recorder_writes_and_the_waiter_reads_only_submitters(pipeline_template):
    results = _results(pipeline_template)
    assert _grants(pipeline_template, "submitter.record") == {
        ("s3:PutObject", f"{results}/submitters/*")
    }
    assert _grants(pipeline_template, "submitter.wait") == {
        ("s3:GetObject", f"{results}/submitters/*"),
        # So that a record not there yet is 404, not 403
        ("s3:ListBucket", results),
    }
    for handler in ("submitter.record", "submitter.wait"):
        assert "rapid-test-" not in json.dumps(
            _policies(pipeline_template, _role(pipeline_template, handler))
        )


def test_the_waiter_waits_submitter_wait_seconds(pipeline_template):
    waiter = _function(pipeline_template, "submitter.wait")
    assert waiter["Environment"]["Variables"]["SUBMITTER_WAIT_SECONDS"] == "120"
    assert waiter["Timeout"] == 180
    # The state machine invokes it
    (sm,) = pipeline_template.find_resources("AWS::StepFunctions::StateMachine").values()
    waiter_arn = {"Fn::GetAtt": [_function_id(pipeline_template, "submitter.wait"), "Arn"]}
    assert waiter_arn in sm["Properties"]["DefinitionString"]["Fn::Join"][1]


def test_cloudwatch_alarms_may_publish_to_the_alarm_topic(pipeline_template):
    # The topic's policy replaces SNS's default one: without its own statement for CloudWatch, no
    # alarm can publish ("CloudWatch Alarms is not authorized to perform: SNS:Publish")
    (policy,) = pipeline_template.find_resources("AWS::SNS::TopicPolicy").values()
    statements = policy["Properties"]["PolicyDocument"]["Statement"]
    (alarms,) = [
        s for s in statements if s.get("Principal") == {"Service": "cloudwatch.amazonaws.com"}
    ]
    assert (alarms["Effect"], alarms["Action"]) == ("Allow", "sns:Publish")
    assert set(alarms["Condition"]) == {"StringEquals", "ArnLike"}


def test_failure_email(pipeline_template):
    pipeline_template.has_resource_properties(
        "AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "alerts@example.org"}
    )
    pipeline_template.has_resource_properties(
        "AWS::Events::Rule",
        {"EventPattern": Match.object_like({"source": ["aws.states"]})},
    )


def test_failure_email_is_valid_json_with_the_executions_json_in_it(pipeline_template):
    # EventBridge puts a value inside a quoted string unescaped. The input and the cause are
    # JSON text, so quoting them makes every message invalid JSON.
    (rule,) = [
        r
        for r in pipeline_template.find_resources("AWS::Events::Rule").values()
        if r["Properties"]["EventPattern"]["source"] == ["aws.states"]
    ]
    template = rule["Properties"]["Targets"][0]["InputTransformer"]["InputTemplate"]
    if isinstance(template, dict):
        template = "".join(
            p if isinstance(p, str) else "us-east-1" for p in template["Fn::Join"][1]
        )
    arn = "arn:aws:states:us-east-1:111111111111:execution:sync:run-1"
    sent = re.sub(
        r"<detail-[a-z]+>|<time>",
        lambda _: json.dumps('{"errorMessage": "x"}'),
        template.replace("<detail-executionArn>", arn),
    )
    message = json.loads(sent)
    assert message["input"] == message["cause"] == '{"errorMessage": "x"}'
    assert message["console"].endswith(f"/executions/details/{arn}")
    # The run ID (the execution's name) and the time, each its own field
    paths = rule["Properties"]["Targets"][0]["InputTransformer"]["InputPathsMap"]
    assert (
        re.search(r'"runId": ?<detail-name>', template) and paths["detail-name"] == "$.detail.name"
    )
    assert re.search(r'"time": ?<time>', template) and paths["time"] == "$.time"


TELEMETRY = {"enabled": True, "redact_attributes": ["rapid.file.path", "exception.message"]}
# Each Lambda's stage, in its service name
STAGES = {
    "prepare.handler": "prepare",
    "sync.resolve_storage": "resolve-storage",
    "submitter.wait": "wait-for-submitter",
    "sync.handler": "sync",
    "finalize.handler": "finalize",
    "submitter.record": "recorder",
}


def _telemetry_template(app, telemetry):
    stack = SyncPipelineStack(
        app,
        "test-pipeline",
        buckets=[BUCKET],
        projects={"rapid-test-a": {"project_name": "RAPID A", "notify": NO_ONE}},
        sync_config=SYNC,
        synapse_aws_account_id="325565585839",
        telemetry=telemetry,
        project_name="rapid",
        env_name="dev",
    )
    return Template.from_stack(stack)


def _telemetry_env(function):
    env = function["Environment"]["Variables"]
    return {k: v for k, v in env.items() if k.startswith(("OTEL_", "TELEMETRY_"))}


def test_telemetry_gives_every_lambda_the_xray_endpoint_and_the_right_to_send_to_it(app):
    template = _telemetry_template(app, TELEMETRY)
    functions = template.find_resources("AWS::Lambda::Function").values()
    assert sorted(f["Properties"]["Handler"] for f in functions) == sorted(
        [*STAGES, "explorer.handler"]
    )
    # The run explorer is no stage of a run: it sends no spans
    assert _telemetry_env(_function(template, "explorer.handler")) == {}
    assert _grants(template, "explorer.handler", "xray") == set()
    for handler, stage in STAGES.items():
        env = _telemetry_env(_function(template, handler))
        assert {**env, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": None} == {
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": None,
            "OTEL_SERVICE_NAME": f"rapid-dev-{stage}",
            "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=dev",
            "TELEMETRY_REDACT": "rapid.file.path,exception.message",
        }
        # The stack's region
        assert _render(env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"]) == (
            "https://xray.AWS::Region.amazonaws.com/v1/traces"
        )
        assert _grants(template, handler, "xray") == {("xray:PutTraceSegments", "*")}


def test_telemetry_turns_on_transaction_search_once_xray_may_write_aws_spans(app):
    template = _telemetry_template(app, TELEMETRY)
    (policy_id,) = template.find_resources("AWS::Logs::ResourcePolicy")
    (search,) = template.find_resources("AWS::XRay::TransactionSearchConfig").values()
    assert search["Properties"] == {"IndexingPercentage": 1}
    assert search["DependsOn"] == [policy_id]
    (policy,) = template.find_resources("AWS::Logs::ResourcePolicy").values()
    assert policy["Properties"]["PolicyName"] == "test-pipeline-transaction-search"
    (statement,) = json.loads(_render(policy["Properties"]["PolicyDocument"]))["Statement"]
    arn = "arn:aws:{}:AWS::Region:AWS::AccountId:"
    assert statement == {
        "Effect": "Allow",
        "Principal": {"Service": "xray.amazonaws.com"},
        "Action": "logs:PutLogEvents",
        "Resource": [
            arn.format("logs") + "log-group:aws/spans:*",
            arn.format("logs") + "log-group:/aws/application-signals/data:*",
        ],
        "Condition": {
            "ArnLike": {"aws:SourceArn": arn.format("xray") + "*"},
            "StringEquals": {"aws:SourceAccount": "AWS::AccountId"},
        },
    }


@pytest.mark.parametrize("telemetry", [None, {**TELEMETRY, "enabled": False}])
def test_no_telemetry_settings_grant_or_transaction_search_unless_enabled(app, telemetry):
    template = _telemetry_template(app, telemetry)
    for function in template.find_resources("AWS::Lambda::Function").values():
        assert _telemetry_env(function["Properties"]) == {}
    for handler in STAGES:
        assert _grants(template, handler, "xray") == set()
    assert template.find_resources("AWS::XRay::TransactionSearchConfig") == {}
    assert template.find_resources("AWS::Logs::ResourcePolicy") == {}


def _alarms(template, metric_name):
    return {
        k: a["Properties"]
        for k, a in template.find_resources("AWS::CloudWatch::Alarm").items()
        if a["Properties"].get("MetricName") == metric_name
    }


def _assert_plain_lambda_errors_alarm(props, function_logical_id):
    # Vanta only recognizes plain alarms (top-level MetricName + FunctionName), not math alarms
    assert "Metrics" not in props
    assert props["Namespace"] == "AWS/Lambda"
    assert props["Statistic"] == "Sum"
    assert props["Period"] == 300
    assert props["Threshold"] == 1
    assert props["Dimensions"] == [{"Name": "FunctionName", "Value": {"Ref": function_logical_id}}]
    assert len(props["AlarmActions"]) == 1
    assert props["OKActions"] == props["AlarmActions"]


def test_bucket_has_data_store_tags(bucket_template):
    bucket_template.has_resource_properties(
        "AWS::S3::Bucket",
        {"Tags": Match.array_with([{"Key": "DataClass", "Value": "internal"}])},
    )


def test_data_store_tags_only_on_the_bucket(bucket_template):
    for resource_type in ("AWS::Lambda::Function", "AWS::IAM::Role"):
        for resource in bucket_template.find_resources(resource_type).values():
            tags = resource["Properties"].get("Tags", [])
            assert {"Key": "DataClass", "Value": "internal"} not in tags


def test_bucket_lambda_has_errors_alarm_on_the_pipeline_topic(bucket_template):
    # The only Lambda here is CDK's, behind the custom resource that writes owner.txt
    (function_id,) = bucket_template.find_resources("AWS::Lambda::Function")
    (props,) = _alarms(bucket_template, "Errors").values()
    _assert_plain_lambda_errors_alarm(props, function_id)
    assert props["AlarmName"] == "test-bucket-a-AwsCustomResource-errors"
    assert props["AlarmDescription"].startswith("Lambda test-bucket-a-AwsCustomResource had ")
    assert "Fn::ImportValue" in props["AlarmActions"][0]


def test_every_pipeline_lambda_has_errors_alarm(pipeline_template):
    functions = pipeline_template.find_resources("AWS::Lambda::Function")
    alarms = _alarms(pipeline_template, "Errors").values()
    assert {a["Dimensions"][0]["Value"]["Ref"] for a in alarms} == set(functions)
    assert len(alarms) == len(functions) == 7
    for props in alarms:
        function_id = props["Dimensions"][0]["Value"]["Ref"]
        _assert_plain_lambda_errors_alarm(props, function_id)
        assert props["AlarmActions"][0]["Ref"].startswith("AlarmTopic")
        # Lambda counts an error at its invocation's start, so a timeout's error lands up to the
        # function's timeout late
        timeout = functions[function_id]["Properties"].get("Timeout", 3)
        assert (props["EvaluationPeriods"] - 1) * 300 >= timeout
        assert props["DatapointsToAlarm"] == 1
    assert {a["AlarmName"] for a in alarms} == {
        "test-pipeline-PrepareFunction-errors",
        "test-pipeline-SyncFunction-errors",
        "test-pipeline-ResolveStorageFunction-errors",
        "test-pipeline-FinalizeFunction-errors",
        "test-pipeline-WaitForSubmitterFunction-errors",
        "test-pipeline-SubmitterRecorderFunction-errors",
        "test-pipeline-ExplorerFunction-errors",
    }


def test_rule_dlq_age_alarms(pipeline_template):
    # Vanta requires an age alarm on every queue, at 5000 s or less
    alarms = _alarms(pipeline_template, "ApproximateAgeOfOldestMessage").values()
    queues = pipeline_template.find_resources("AWS::SQS::Queue")
    assert len(alarms) == len(queues) == 2
    for props in alarms:
        assert props["Dimensions"][0]["Name"] == "QueueName"
        assert props["Statistic"] == "Maximum"
        assert props["Threshold"] == 3600
        assert props["AlarmActions"][0]["Ref"].startswith("AlarmTopic")
    dimensions = json.dumps([a["Dimensions"] for a in alarms])
    assert "SidecarRuleDLQ" in dimensions and "SubmitterRuleDLQ" in dimensions


def test_a_failure_email_eventbridge_could_not_send_alarms(pipeline_template):
    (props,) = _alarms(pipeline_template, "FailedInvocations").values()
    # A plain alarm, as Vanta's checks read them: no metric math
    assert "Metrics" not in props
    (rule,) = [
        logical_id
        for logical_id, r in pipeline_template.find_resources("AWS::Events::Rule").items()
        if r["Properties"]["EventPattern"]["source"] == ["aws.states"]
    ]
    assert (props["Namespace"], props["Statistic"], props["Threshold"]) == ("AWS/Events", "Sum", 1)
    assert props["Dimensions"] == [{"Name": "RuleName", "Value": {"Ref": rule}}]
    assert props["AlarmActions"][0]["Ref"].startswith("AlarmTopic")


def test_the_dlq_widget_shows_each_rules_failed_invocations(pipeline_template):
    _, body = _dashboard(pipeline_template)
    (widget,) = [w for w in body["widgets"] if "DLQ" in w["properties"].get("title", "")]
    failed = [m[3] for m in widget["properties"]["metrics"] if m[1] == "FailedInvocations"]
    assert failed == list(pipeline_template.find_resources("AWS::Events::Rule"))


def _dashboard(template):
    """The dashboard's name and body, with each Ref and Fn::GetAtt as its logical ID (_render)."""
    (dashboard,) = template.find_resources("AWS::CloudWatch::Dashboard").values()
    props = dashboard["Properties"]
    return props["DashboardName"], json.loads(_render(props["DashboardBody"]))


def _queries(body):
    """{title: ([its log groups], its query)} of the body's Logs Insights widgets."""
    found = {}
    for widget in body["widgets"]:
        if widget["type"] == "log":
            query = widget["properties"]["query"]
            found[widget["properties"]["title"]] = (
                re.findall(r"SOURCE '([^']+)' \| ", query),
                re.sub(r"SOURCE '[^']+' \| ", "", query),
            )
    return found


def _log_group(template, handler):
    return _function(template, handler)["LoggingConfig"]["LogGroup"]["Ref"]


def test_dashboard_queries_read_every_log_group_of_the_stack_and_no_other(pipeline_template):
    name, body = _dashboard(pipeline_template)
    assert name == "test-pipeline"
    groups = {group for sources, _ in _queries(body).values() for group in sources}
    assert groups == set(pipeline_template.find_resources("AWS::Logs::LogGroup"))
    assert len(body["widgets"]) == 21


def test_step_functions_logs_every_event_but_no_states_data(pipeline_template):
    # The dashboard's stage timings come from each state's Entered and Exited events
    (sm,) = pipeline_template.find_resources("AWS::StepFunctions::StateMachine").values()
    config = sm["Properties"]["LoggingConfiguration"]
    assert (config["Level"], config["IncludeExecutionData"]) == ("ALL", False)


def test_dashboard_queries_filter_on_the_pipelines_log_lines(pipeline_template):
    _, body = _dashboard(pipeline_template)
    queries = _queries(body)
    finalize, sync = (
        _log_group(pipeline_template, h) for h in ("finalize.handler", "sync.handler")
    )
    # Every log group: each Lambda's and the state machine's
    every = set(pipeline_template.find_resources("AWS::Logs::LogGroup"))

    sources, query = queries["Recent runs: how each ended, its files by status and seconds"]
    assert sources == [finalize]
    # The run_finalized line of finalize.run_metrics
    assert query.startswith('filter event = "run_finalized"\n')
    assert all(
        f'if(ispresent({status}), concat({status}, " {status} "), "")' in query
        for status in ("REGISTERED", "ORPHANED", "ERROR")
    )
    # The data files' counts, then the sidecar's own row's status: the sidecar is no data file
    assert 'if(ispresent(sidecarStatus), concat("+ sidecar ", sidecarStatus), "")' in query
    assert "| display time, batch, outcome, files, seconds, `run ID`\n" in query

    (machine_logs,) = every - {
        _log_group(pipeline_template, handler) for handler in [*STAGES, "explorer.handler"]
    }
    sources, query = queries["Failed, aborted and timed-out runs: why each stopped"]
    assert sources == [machine_logs]
    # The executions themselves, not a Map batch's child execution
    assert query.startswith(
        'filter type in ["ExecutionFailed", "ExecutionAborted", "ExecutionTimedOut"]'
        " and execution_arn like /execution:[^\\/:]+:[^:\\/]+$/\n"
    )
    assert "| display time, outcome, error, `run ID`, cause\n" in query

    sources, query = queries["Stage durations, all runs: which stage is slow"]
    assert sources == [machine_logs]
    assert query.startswith("filter type like /^(Task|Map)State(Entered|Exited)$/\n")
    assert "by state, execution_arn\n| stats count(*) as times" in query

    sources, query = queries["Files indexed per minute"]
    assert sources == [sync]
    assert query == 'filter event = "file_sync"\n| stats count(*) as files by bin(1m)'

    sources, query = queries["Synapse HTTP status codes"]
    storage = _log_group(pipeline_template, "sync.resolve_storage")
    assert sources == [storage, sync, finalize]
    assert query.startswith('filter @message like "HTTP Request:"\n| parse @message /')
    assert "(?<code>\\d{3})/" in query
    assert 'sum(strcontains(code, "429")) as throttled' in query
    assert 'sum(startsWith(code, "5")) as server_errors by bin(5m)' in query


def test_no_log_widget_shows_whole_log_lines(pipeline_template):
    _, body = _dashboard(pipeline_template)
    queries = _queries(body)
    assert len(queries) == 6
    for title, (_, query) in queries.items():
        commands = query.split("\n| ")
        # Without a display, fields or stats command, Logs Insights shows each line's @timestamp
        # and @message
        columns = [c for c in commands if c.startswith(("display ", "fields "))]
        columns += [c.rpartition(" by ")[2] for c in commands if c.startswith("stats ")]
        assert columns, title
        assert all("@message" not in c for c in columns), title


@pytest.mark.parametrize("telemetry", [None, TELEMETRY])
def test_the_one_run_area_is_the_run_explorer(app, telemetry):
    template = _telemetry_template(app, telemetry)
    _, body = _dashboard(template)
    assert {title for title in _queries(body)} == {
        "Recent runs: how each ended, its files by status and seconds",
        "Failed, aborted and timed-out runs: why each stopped",
        "Files indexed per minute",
        "Stage durations, all runs: which stage is slow",
        "Cold starts, memory and timeouts: each Lambda's health",
        "Synapse HTTP status codes",
    }
    (header,) = [w for w in body["widgets"] if "## One run" in w["properties"].get("markdown", "")]
    (widget,) = [w for w in body["widgets"] if w["type"] == "custom"]
    # Below the header, full width and tall
    assert (widget["y"], widget["x"], widget["width"]) == (header["y"] + header["height"], 0, 24)
    assert widget["height"] >= 15
    assert widget["properties"]["endpoint"] == _function_id(template, "explorer.handler")
    assert widget["properties"]["updateOn"] == {
        "refresh": True,
        "resize": False,
        "timeRange": True,
    }
    assert widget == body["widgets"][-1]


def test_the_alarm_widget_lists_every_alarm_of_the_stack(pipeline_template):
    _, body = _dashboard(pipeline_template)
    (widget,) = [w for w in body["widgets"] if w["type"] == "alarm"]
    # LambdaErrorAlarms' alarms by name (added at synth, after the stack), the others by ARN
    listed = {arn.rpartition(":alarm:")[2] or arn for arn in widget["properties"]["alarms"]}
    alarms = pipeline_template.find_resources("AWS::CloudWatch::Alarm")
    assert listed == {a["Properties"].get("AlarmName", id_) for id_, a in alarms.items()}
    assert len(listed) == 11


def test_the_run_metrics_are_graphed_for_this_environment(pipeline_template):
    _, body = _dashboard(pipeline_template)
    metrics = [
        metric
        for widget in body["widgets"]
        if widget["type"] == "metric"
        for metric in widget["properties"]["metrics"]
        if metric[0] == "rapid/Intake"
    ]
    assert {metric[1] for metric in metrics} == {
        "Runs",
        "DurationSeconds",
        *("REGISTERED", "MISSING", "SIZE_MISMATCH", "CHECKSUM_MISSING", "UNEXPECTED"),
        *("METADATA_MISSING", "ERROR", "ORPHANED"),
    }
    assert all(metric[2:4] == ["Environment", "dev"] for metric in metrics)


def test_the_dashboard_shows_each_lambdas_cold_starts_memory_and_the_maps_concurrency(
    pipeline_template,
):
    _, body = _dashboard(pipeline_template)
    sources, query = _queries(body)["Cold starts, memory and timeouts: each Lambda's health"]
    assert set(sources) == {
        _log_group(pipeline_template, handler) for handler in [*STAGES, "explorer.handler"]
    }
    assert query.startswith(
        'filter @type = "REPORT"\n| parse @log /-(?<lambda>[A-Za-z]+)FunctionLogs/\n'
        "| stats count(*) as invocations, "
    )
    assert " by lambda" in query
    # CloudFormation names each log group for its logical ID, <Label>FunctionLogs<hash>
    assert all(re.fullmatch("[A-Za-z]+FunctionLogs[0-9A-F]{8}", id_) for id_ in sources)
    (widget,) = [w for w in body["widgets"] if w["properties"].get("title") == "Sync concurrency"]
    sync = _function_id(pipeline_template, "sync.handler")
    assert [metric[:4] for metric in widget["properties"]["metrics"]] == [
        ["AWS/Lambda", "ConcurrentExecutions", "FunctionName", sync]
    ] * 2
    # SYNC.max_concurrency
    (annotation,) = widget["properties"]["annotations"]["horizontal"]
    assert annotation["value"] == 7


@pytest.mark.parametrize("telemetry", [TELEMETRY, None])
def test_the_run_explorer_reads_only_the_runs_and_the_pipelines_logs(app, telemetry):
    template = _telemetry_template(app, telemetry)
    explorer = _function(template, "explorer.handler")
    # The prefix CloudWatch recommends for a custom widget's function
    assert explorer["FunctionName"] == "customWidget-test-pipeline-explorer"
    assert (explorer["Runtime"], explorer["Architectures"]) == ("python3.13", ["arm64"])
    assert (explorer["MemorySize"], explorer["Timeout"]) == (512, 60)
    results, machine = _results(template), _logical_id(template, "AWS::StepFunctions::StateMachine")
    # The log groups with run lines: every Lambda's but the recorder's and the explorer's own
    run_logs = [
        _log_group(template, handler)
        for handler in STAGES
        if handler not in ("submitter.record", "finalize.handler")
    ] + [_log_group(template, "finalize.handler")]
    (machine_logs,) = set(template.find_resources("AWS::Logs::LogGroup")) - {
        _log_group(template, handler) for handler in [*STAGES, "explorer.handler"]
    }
    spans = ["aws/spans"] if telemetry else []
    assert {k: _render(v) for k, v in explorer["Environment"]["Variables"].items()} == {
        "STATE_MACHINE_ARN": machine,
        "RESULTS_BUCKET": results,
        "FINALIZE_LOG_GROUP": _log_group(template, "finalize.handler"),
        "SYNC_LOG_GROUP": _log_group(template, "sync.handler"),
        "RUN_LOG_GROUPS": ",".join(run_logs),
        "STATE_MACHINE_LOG_GROUP": machine_logs,
        "SPANS_LOG_GROUP": "".join(spans),
    }
    role = _role(template, "explorer.handler")
    assert _role_grants(template, role, "s3") == {
        ("s3:GetObject", f"{results}/runs/*"),
        ("s3:ListBucket", results),
    }
    assert _role_grants(template, role, "states") == {
        ("states:ListExecutions", machine),
        *(
            (action, f"arn:aws:states:AWS::Region:AWS::AccountId:execution:{machine}:*")
            for action in ("states:DescribeExecution", "states:GetExecutionHistory")
        ),
    }
    log_group = "arn:aws:logs:AWS::Region:AWS::AccountId:log-group:"
    assert _role_grants(template, role, "logs") == {
        ("logs:StopQuery", "*"),
        *(
            (action, f"{log_group}{group}{end}")
            for action in ("logs:StartQuery", "logs:GetQueryResults")
            for group in [*run_logs, machine_logs, *spans]
            for end in ("", ":*")
        ),
    }
    # The role allows no other service
    actions = {
        action
        for document in _policies(template, role)
        for statement in document["Statement"]
        for action in (
            statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        )
    }
    assert {action.partition(":")[0] for action in actions} == {"s3", "states", "logs"}


def test_the_explorers_code_is_its_modules_the_schema_and_the_theme():
    bundle = Path(_explorer_bundle())
    assert {str(p.relative_to(bundle)) for p in bundle.rglob("*") if p.is_file()} == {
        "explorer.py",
        "render.py",
        # The source of the explorer's help
        "rapid-config.schema.json",
        "web/NOTICE",
        "web/synapse-theme.css",
        "web/icons/synapse-logo.svg",
    }
    assert (bundle / "rapid-config.schema.json").read_text() == (
        Path("schema/rapid-config.schema.json").read_text()
    )


@pytest.mark.parametrize("env", ["dev", "prod", "sandbox"])
def test_repo_configs_synthesize(app, env):
    config = load_context_config(env)
    for bucket in config["BUCKETS"]:
        SynapseBucketStack(
            app,
            f"bucket-{bucket['bucket_name']}",
            bucket_config=bucket,
            synapse_aws_account_id=config["SYNAPSE"]["aws_account_id"],
            data_store_tags=config.get("DATA_STORE_TAGS"),
        )
    if config["BUCKETS"]:
        SyncPipelineStack(
            app,
            "pipeline",
            buckets=config["BUCKETS"],
            projects=project_settings(
                load_template(f"config/synapse/{env}.yaml"), config["BUCKETS"]
            ),
            sync_config=config["SYNC"],
            synapse_aws_account_id=config["SYNAPSE"]["aws_account_id"],
            telemetry=config.get("TELEMETRY"),
            project_name=config["PROJECT_NAME"],
            env_name=env,
        )
    app.synth()


RDDC_FILES = {"rddc-sidecar", "rddc_sidecar.schema.json", "rddc_classes.json"}


@pytest.mark.parametrize("directory", ["lambda_prepare", "lambda_sync"])
def test_a_lambda_bundle_is_built_from_its_own_files_only(directory, tmp_path):
    for name in RDDC_FILES:
        (tmp_path / name).write_text(name)
    rddc_files = tmp_path if directory == "lambda_prepare" else None
    staged = {p.name for p in Path(_stage(directory, rddc_files)).iterdir()}
    own = {p.name for p in Path("src", directory).iterdir() if p.suffix in (".py", ".json")}
    assert staged == {*own, "requirements.txt", "telemetry.py", *(RDDC_FILES if rddc_files else ())}


def test_a_stack_that_is_not_bundled_builds_no_validator(monkeypatch, request):
    monkeypatch.setattr(
        rddc_sidecar, "prepare_files", lambda target: pytest.fail(f"built {target}")
    )
    request.getfixturevalue("pipeline_template")
