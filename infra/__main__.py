"""
rapid-infra's AWS resources: one Pulumi stack per environment (the stack's name is the
environment's: config/aws/{env}.yaml and config/synapse/{env}.yaml), run with an AWS role, never
with a Synapse credential. Its state is in s3://{prefix}-pulumi-state-{account}/aws
(infra/bootstrap.sh). The Synapse half is not here: the apply executor this stack deploys
creates each project, acting as its data manager (docs/design/executor-model.md).

Every bucket is hardened and replicated (storage.py), every function has its 365-day log group
and Errors alarm (functions.py), and the one queue its age alarm, as Vanta's AWS tests require.
"""

import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pulumi  # noqa: E402
import pulumi_aws as aws  # noqa: E402
import pulumi_docker_build as docker_build  # noqa: E402

from src import rddc_sidecar  # noqa: E402
from src.synapse_template import compile_projects, load_template  # noqa: E402
from src.utils import load_context_config  # noqa: E402

from dashboard import dashboard  # noqa: E402
from executor import Executors  # noqa: E402
from functions import BUILD, RDDC_TARGET, Context, policy_document  # noqa: E402
from storage import Replication, provider_bucket, secure_bucket  # noqa: E402

REPLICA_REGION = "us-west-2"

env = pulumi.get_stack()
stack_config = pulumi.Config("rapid")
config = load_context_config(env, config_dir=str(ROOT / "config/aws"))
template = load_template(ROOT / f"config/synapse/{env}.yaml")
account = aws.get_caller_identity().account_id
region = aws.get_region().region
if config.get("AWS_ACCOUNT") and account != config["AWS_ACCOUNT"]:
    raise ValueError(f"{env} deploys to account {config['AWS_ACCOUNT']}, not {account}")
prefix = f"{config['PROJECT_NAME']}-{env}"
tags = {**(config.get("TAGS") or {}), "Environment": env, "ManagedBy": "pulumi:rapid-infra"}
# Every bucket can hold a contributor's data or what describes it (receipts list file paths)
data_tags = {**tags, **(config.get("DATA_STORE_TAGS") or {})}
buckets = config.get("BUCKETS") or []

# -------------------
# Alarms: every alarm and every failed run emails this topic
# -------------------
alarm_topic = aws.sns.Topic("alarms", name=f"{prefix}-alarms", tags=tags)
aws.sns.TopicPolicy(
    "alarms-policy",
    arn=alarm_topic.arn,
    policy=policy_document(
        [
            {
                "Sid": "CloudWatchAlarms",
                "Effect": "Allow",
                "Principal": {"Service": "cloudwatch.amazonaws.com"},
                "Action": "sns:Publish",
                "Resource": alarm_topic.arn,
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:cloudwatch:{region}:{account}:alarm:*"},
                },
            },
            {
                "Sid": "FailedRunEmails",
                "Effect": "Allow",
                "Principal": {"Service": "events.amazonaws.com"},
                "Action": "sns:Publish",
                "Resource": alarm_topic.arn,
                "Condition": {"StringEquals": {"aws:SourceAccount": account}},
            },
            {
                "Sid": "DenyInsecureTransport",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "sns:Publish",
                "Resource": alarm_topic.arn,
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            },
        ]
    ),
)
# A stack secret, not the committed config: an address is personal data in a public repo
alarm_email = stack_config.get_secret("alarmEmail") or config.get("ALARM_EMAIL") or None
if alarm_email:
    aws.sns.TopicSubscription(
        "alarms-email", topic=alarm_topic.arn, protocol="email", endpoint=alarm_email
    )

ctx = Context(
    prefix=prefix,
    environment=env,
    region=region,
    account=account,
    tags=tags,
    telemetry=config.get("TELEMETRY") or {},
    alarm_topic=alarm_topic,
    errors_per_5_minutes=(config.get("LAMBDA_ERROR_ALARMS") or {}).get("errors_per_5_minutes", 1),
)

# -------------------
# Buckets: the replica, the state bucket's replication, results, and one per provider
# -------------------
replication = Replication(prefix, f"{prefix}-replica-{account}", REPLICA_REGION, data_tags)
state_bucket = f"{prefix}-pulumi-state-{account}"
replication.add("state", state_bucket, f"arn:aws:s3:::{state_bucket}", depends_on=[])
sync = config["SYNC"]
results_bucket, _ = secure_bucket(
    "results",
    f"{prefix}-results-{account}",
    replication=replication,
    tags=data_tags,
    lifecycle_rules=[
        {
            "id": "runs",
            "status": "Enabled",
            "filter": {"prefix": "runs/"},
            "expiration": {"days": sync["runs_retention_days"]},
            "noncurrent_version_expiration": {"noncurrent_days": 30},
        },
    ],
)
providers = {}
for b in buckets:
    owners = [
        str(o)
        for o in (b.get("synapse_owners") or {}).get("team_ids", [])
        + (b.get("synapse_owners") or {}).get("user_ids", [])
    ]
    if b["data_manager_id"] not in owners:
        # The storage location's creator must be in owner.txt, and only the creator may register
        # file handles in it
        owners.append(b["data_manager_id"])
    providers[b["bucket_name"]] = provider_bucket(
        f"bucket-{b['bucket_name']}",
        b,
        synapse_accounts=config["SYNAPSE"]["aws_account_ids"],
        owners=owners,
        replication=replication,
        tags=data_tags,
    )

# -------------------
# The apply executor's image: Pulumi, synapseformation and src/lambda_apply/
# -------------------
apply_image_uri = None
wheels = sorted((ROOT / "infra/wheels").glob("synapseformation-*.whl"))
if wheels:
    context_dir = BUILD / "apply-context"
    shutil.rmtree(context_dir, ignore_errors=True)
    shutil.copytree(
        ROOT / "src/lambda_apply", context_dir, ignore=shutil.ignore_patterns("__pycache__")
    )
    for shared in ("task_run.py", "telemetry.py"):
        shutil.copy(ROOT / "src" / shared, context_dir)
    shutil.copy(wheels[-1], context_dir)
    repository = aws.ecr.Repository(
        "apply-repository",
        name=f"{prefix}-apply",
        image_tag_mutability="IMMUTABLE",
        image_scanning_configuration={"scan_on_push": True},
        force_delete=True,
        tags=tags,
    )
    aws.ecr.LifecyclePolicy(
        "apply-repository-lifecycle",
        repository=repository.name,
        policy='{"rules": [{"rulePriority": 1, "description": "Keep the last 5 images",'
        ' "selection": {"tagStatus": "any", "countType": "imageCountMoreThan",'
        ' "countNumber": 5}, "action": {"type": "expire"}}]}',
    )
    token = aws.ecr.get_authorization_token_output(registry_id=repository.registry_id)
    # Tags are immutable: each build's is its context's hash
    digest = hashlib.sha256()
    for path in sorted(context_dir.iterdir()):
        digest.update(path.name.encode() + path.read_bytes())
    image = docker_build.Image(
        "apply-image",
        # Relative to infra/, where Pulumi runs the program: the same on every machine
        context={
            "location": str(context_dir.relative_to(Path(__file__).resolve().parent, walk_up=True))
        },
        platforms=["linux/amd64"],
        push=True,
        tags=[repository.repository_url.apply(lambda url: f"{url}:{digest.hexdigest()[:16]}")],
        registries=[
            {
                "address": repository.repository_url,
                "username": token.user_name,
                "password": token.password,
            }
        ],
    )
    # Lambda takes <repository>@<digest>, not a tag and a digest together
    apply_image_uri = pulumi.Output.concat(repository.repository_url, "@", image.digest)

if apply_image_uri is None:
    pulumi.log.warn(
        "No synapseformation wheel in infra/wheels/: this stack gets no apply executor "
        "(docs/develop/deploy.md)"
    )

executors = Executors(
    ctx,
    sync=sync,
    synapse=config["SYNAPSE"],
    projects=compile_projects(template, buckets),
    provider_buckets=providers,
    results_bucket=results_bucket,
    state_bucket=state_bucket,
    pulumi_key_arn=stack_config.require("pulumiKeyArn"),
    apply_image_uri=apply_image_uri,
    rddc_files=rddc_sidecar.prepare_files(RDDC_TARGET),
)

dashboard(
    name=prefix,
    region=region,
    functions=ctx.functions,
    state_machines=executors.state_machines,
    state_machine_logs={
        kind: executors.state_machine_logs[f"{prefix}-{kind}"] for kind in executors.state_machines
    },
    queues={"Cleanup DLQ": executors.cleanup_dlq},
    alarms=ctx.alarms,
    metrics_namespace=f"{prefix}/Intake",
    environment=env,
    max_concurrency=sync["max_concurrency"],
    explorer=executors.explorer,
    spans=bool(ctx.telemetry.get("enabled")),
)

pulumi.export("invokeFunction", executors.invoke.name)
# The endpointUrl of the rapid-intake and rapid-infra-apply registrations, and the cirro-qc-stub's
# launchUrl
pulumi.export("invokeUrl", executors.invoke_url.function_url)
if executors.cirro_stub_url:
    pulumi.export("cirroStubUrl", executors.cirro_stub_url.function_url)
pulumi.export("stateMachines", {k: sm.arn for k, sm in executors.state_machines.items()})
pulumi.export("resultsBucket", results_bucket.bucket)
pulumi.export("providerBuckets", list(providers))
pulumi.export("replicaBucket", replication.bucket.bucket)
pulumi.export(
    "dashboard",
    f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}"
    f"#dashboards/dashboard/{prefix}",
)
