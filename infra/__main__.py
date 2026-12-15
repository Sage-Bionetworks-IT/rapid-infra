"""
rapid-infra's AWS resources: one Pulumi stack per environment, named after it, configured by
config/aws/{env}.yaml, and run with an AWS role, never with a Synapse credential.
infra/deploy.sh runs it with its state in s3://rapid-{env}-pulumi-state-{account}/aws
(infra/state.yaml), then applies each service account's Synapse projects (infra/projects.py).

Every environment gets each provider's bucket and its owner.txt, the replica every bucket
replicates to, and the audit trail of the buckets' objects. An environment whose
SYNAPSE.executors registers an executor also gets the executor design (executor.py): the results
bucket, the intake and apply state machines, their functions and front doors, the alarm topic and
the dashboard. Production Synapse cannot invoke an executor, so dev, prod and sandbox register
none.

Every bucket is hardened and replicated (storage.py), except the audit bucket, which is locked
instead; every function has its 365-day log group and Errors alarm (functions.py), and the one
queue its age alarm, as Vanta's AWS tests require.
"""

import sys

import pulumi
import pulumi_aws as aws

import dashboard
import executor
from functions import RDDC_TARGET, ROOT, Context, alarm_topic
from storage import Replication, audit_trail, provider_bucket, secure_bucket

sys.path.insert(0, str(ROOT))

from src import rddc_sidecar  # noqa: E402
from src.synapse_template import compile_projects, ids, load_template  # noqa: E402
from src.utils import load_context_config, run_as  # noqa: E402

REPLICA_REGION = "us-west-2"

env = pulumi.get_stack()
stack_config = pulumi.Config("rapid")
# A stack on LocalStack 4.14 (rapid:localstack in infra/Pulumi.local.yaml)
localstack = stack_config.get_bool("localstack") or False
config = load_context_config(env, config_dir=str(ROOT / "config/aws"))
account = aws.get_caller_identity().account_id
region = aws.get_region().region
if config.get("AWS_ACCOUNT") and account != config["AWS_ACCOUNT"]:
    raise ValueError(f"{env} deploys to account {config['AWS_ACCOUNT']}, not {account}")
# What every resource name but a provider bucket's starts with, as in infra/state.yaml
prefix = f"rapid-{env}"
tags = {**(config.get("TAGS") or {}), "Environment": env, "ManagedBy": "pulumi:rapid-infra"}
# Every bucket can hold a contributor's data or what describes it (receipts list file paths)
data_tags = {**tags, **(config.get("DATA_STORE_TAGS") or {})}
buckets = config.get("BUCKETS") or []
registered = config["SYNAPSE"].get("executors")

# -------------------
# Every environment: the replica, the state bucket's replication, one bucket per provider, and
# the audit trail of the buckets that hold contributed data
# -------------------
replica = f"{prefix}-replica-{account}"
replication = Replication(prefix, replica, REPLICA_REGION, data_tags)
state_bucket = f"{prefix}-pulumi-state-{account}"
replication.add("state", state_bucket, f"arn:aws:s3:::{state_bucket}", depends_on=[])
providers = {}
for b in buckets:
    owners = [str(o) for o in ids(b.get("synapse_owners") or {})]
    # The storage location's creator must be in owner.txt, and only the creator may register
    # file handles in it
    if run_as(b) not in owners:
        owners.append(run_as(b))
    providers[b["bucket_name"]] = provider_bucket(
        f"bucket-{b['bucket_name']}",
        b["bucket_name"],
        synapse_accounts=config["SYNAPSE"]["aws_account_ids"],
        owners=owners,
        replication=replication,
        tags=data_tags,
    )
# The replica holds a copy of every provider bucket's objects
audited = [*providers, replica]

# -------------------
# The executor design: only where SYNAPSE.executors registers an executor
# -------------------
if registered:
    ctx = Context(
        prefix=prefix,
        environment=env,
        region=region,
        account=account,
        tags=tags,
        telemetry=config.get("TELEMETRY") or {},
        # A stack secret, not the committed config: an address is personal data in a public repo
        alarm_topic=alarm_topic(
            prefix,
            account,
            region,
            tags,
            stack_config.get_secret("alarmEmail") or config.get("ALARM_EMAIL") or None,
        ),
        errors_per_5_minutes=(config.get("LAMBDA_ERROR_ALARMS") or {}).get(
            "errors_per_5_minutes", 1
        ),
        localstack=localstack,
    )
    sync, synapse = config["SYNC"], config["SYNAPSE"]
    projects = compile_projects(load_template(ROOT / f"config/synapse/{env}.yaml"), buckets)
    runs_lifecycle = {
        "id": "runs",
        "status": "Enabled",
        "filter": {"prefix": "runs/"},
        "expiration": {"days": sync["runs_retention_days"]},
        "noncurrent_version_expiration": {"noncurrent_days": 30},
    }
    results_bucket, _ = secure_bucket(
        "results",
        f"{prefix}-results-{account}",
        replication=replication,
        tags=data_tags,
        lifecycle_rules=[runs_lifecycle],
    )
    # S3 replicates no lifecycle expiration, so the replica expires its copies of runs/ by the
    # same rule
    aws.s3.BucketLifecycleConfiguration(
        "replica-lifecycle",
        bucket=replication.bucket.id,
        region=REPLICA_REGION,
        rules=[runs_lifecycle],
    )
    # Its receipts and items list every file
    audited.append(f"{prefix}-results-{account}")
    key = executor.token_key(ctx)
    intake = executor.intake_functions(
        ctx,
        key,
        sync=sync,
        synapse=synapse,
        provider_buckets=providers,
        results_bucket=results_bucket,
        rddc_files=rddc_sidecar.prepare_files(RDDC_TARGET),
    )
    # Built where config registers the apply executor's client: not on a stack without ECR
    # (local)
    apply = None
    if executor.EXECUTOR_IDS["apply"] in registered:
        apply = executor.apply_function(
            ctx,
            key,
            synapse=synapse,
            state_bucket=state_bucket,
            image_uri=executor.apply_image(ctx),
        )
    machines, machine_logs = executor.state_machines(
        ctx, intake=intake, apply=apply, sync=sync, projects=projects, results_bucket=results_bucket
    )
    doors = executor.front_doors(ctx, key, synapse=synapse, machines=machines)
    executor.failed_runs(ctx, machines)
    dashboard.dashboard(
        name=prefix,
        region=region,
        functions=ctx.functions,
        state_machines=machines,
        state_machine_logs=machine_logs,
        queues={"Cleanup DLQ": doors.cleanup_dlq},
        alarms=ctx.alarms,
        metrics_namespace=f"{prefix}/Intake",
        environment=env,
        max_concurrency=sync["max_concurrency"],
        explorer=dashboard.explorer(
            ctx,
            intake=machines["intake"],
            intake_logs=machine_logs["intake"],
            stages=executor.INTAKE_STAGES,
            results_bucket=results_bucket,
            synapse_web_url=synapse["web_url"],
        ),
        spans=bool(ctx.telemetry.get("enabled")),
    )
    pulumi.export("invokeFunction", doors.invoke.name)
    # The endpointUrl of the rapid-intake and rapid-infra-apply registrations, and the
    # cirro-qc-stub's launchUrl
    pulumi.export("invokeUrl", doors.invoke_url.function_url)
    if doors.cirro_stub_url:
        pulumi.export("cirroStubUrl", doors.cirro_stub_url.function_url)
    pulumi.export("stateMachines", {k: sm.arn for k, sm in machines.items()})
    pulumi.export("resultsBucket", results_bucket.bucket)
    pulumi.export(
        "dashboard",
        f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}"
        f"#dashboards/dashboard/{prefix}",
    )

# LocalStack's free edition has no CloudTrail
if providers and not localstack:
    audit = config["AUDIT"]
    audit_bucket = audit_trail(
        prefix,
        account,
        region,
        audited,
        object_lock_mode=audit["object_lock_mode"],
        retention_days=audit["retention_days"],
        tags=data_tags,
    )
    pulumi.export("auditBucket", audit_bucket.bucket)

pulumi.export("providerBuckets", list(providers))
pulumi.export("replicaBucket", replication.bucket.bucket)
