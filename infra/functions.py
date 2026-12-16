"""
Lambda functions the way every one in this program is made: an ARM64 Python 3.13 function with
its own role, a log group kept 365 days, an Errors alarm, and OpenTelemetry's settings when
TELEMETRY is on. Vanta checks the log retention ("Server logs retained for 365 days") and the
alarm ("Serverless function error rate monitored"); function() is the only way this program makes
a Lambda, so no function misses either, and tests/unit/test_infra.py checks it.

bundle() builds a zip bundle's directory once per content hash: the Lambda's requirements,
installed for the Lambda's platform with uv (no Docker), then its files.
"""

import hashlib
import json
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pulumi
import pulumi_aws as aws

ROOT = Path(__file__).resolve().parents[1]
BUILD = Path(__file__).resolve().parent / ".build"
RUNTIME = "python3.13"
# arm64, but for a stack whose functions run on an x86_64 host's Docker, where arm64 is emulated
# and starts too slowly for LocalStack (rapid:architecture in infra/Pulumi.local.yaml)
ARCHITECTURE = pulumi.Config("rapid").get("architecture") or "arm64"
_CPU = {"arm64": "aarch64", "x86_64": "x86_64"}[ARCHITECTURE]
# uv's name for the platform of RUNTIME on ARCHITECTURE
_PLATFORM = f"{_CPU}-manylinux2014"
# The Rust target of ARCHITECTURE, for the Prepare bundle's rddc-sidecar validator
RDDC_TARGET = f"{_CPU}-unknown-linux-musl"
LOG_RETENTION_DAYS = 365
FIVE_MINUTES = 300


def bundle(name: str, requirements: Path | None, files: list[Path]) -> pulumi.Archive:
    """
    A directory with requirements (if any) installed for the Lambda platform, then files and
    directories copied to its root. Rebuilt only when the platform, the requirements or a file
    changes.
    """
    digest = hashlib.sha256(
        _PLATFORM.encode() + (requirements.read_bytes() if requirements else b"")
    )
    for path in sorted(files):
        for item in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if item.is_file() and "__pycache__" not in item.parts:
                # The mode too: a Lambda runs as a user other than the files' owner, so a file
                # that becomes world-readable makes a new bundle
                mode = oct(item.stat().st_mode & 0o777).encode()
                digest.update(
                    str(item.relative_to(path.parent)).encode() + mode + item.read_bytes()
                )
    out = BUILD / f"{name}-{digest.hexdigest()[:16]}"
    if not out.exists():
        staging = out.with_suffix(".tmp")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        if requirements:
            subprocess.run(
                [
                    "uv",
                    "pip",
                    "install",
                    "--quiet",
                    "--target",
                    str(staging),
                    "--python-platform",
                    _PLATFORM,
                    "--python-version",
                    "3.13",
                    "-r",
                    str(requirements),
                ],
                check=True,
            )
        for path in files:
            if path.is_dir():
                shutil.copytree(
                    path, staging / path.name, ignore=shutil.ignore_patterns("__pycache__")
                )
            else:
                shutil.copy(path, staging / path.name)
        # synapseclient's wheel installs a sample home/runner/.synapseConfig data file: a Lambda
        # must never find a credential that is not its run's
        shutil.rmtree(staging / "home", ignore_errors=True)
        staging.rename(out)
    return pulumi.FileArchive(str(out))


@dataclass
class Context:
    """What every function shares: names, tags, telemetry and where alarms go."""

    prefix: str
    environment: str
    region: str
    account: str
    tags: dict
    telemetry: dict
    alarm_topic: aws.sns.Topic
    errors_per_5_minutes: int = 1
    # A stack on a synapse-in-a-box sandbox (rapid:localstack in infra/Pulumi.local.yaml)
    localstack: bool = False
    functions: dict = field(default_factory=dict)
    alarms: list = field(default_factory=list)


def alarm_topic(prefix: str, account: str, region: str, tags: dict, email) -> aws.sns.Topic:
    """
    {prefix}-alarms, the topic every alarm and every failed run emails, and its email
    subscription when there is an address.
    """
    topic = aws.sns.Topic("alarms", name=f"{prefix}-alarms", tags=tags)
    aws.sns.TopicPolicy(
        "alarms-policy",
        arn=topic.arn,
        policy=policy_document(
            [
                {
                    "Sid": "CloudWatchAlarms",
                    "Effect": "Allow",
                    "Principal": {"Service": "cloudwatch.amazonaws.com"},
                    "Action": "sns:Publish",
                    "Resource": topic.arn,
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account},
                        "ArnLike": {
                            "aws:SourceArn": f"arn:aws:cloudwatch:{region}:{account}:alarm:*"
                        },
                    },
                },
                {
                    "Sid": "FailedRunEmails",
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sns:Publish",
                    "Resource": topic.arn,
                    "Condition": {"StringEquals": {"aws:SourceAccount": account}},
                },
                {
                    "Sid": "DenyInsecureTransport",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "sns:Publish",
                    "Resource": topic.arn,
                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                },
            ]
        ),
    )
    if email:
        aws.sns.TopicSubscription("alarms-email", topic=topic.arn, protocol="email", endpoint=email)
    return topic


def assume_role_policy(service: str) -> str:
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}
            ],
        }
    )


def policy_document(statements: list) -> pulumi.Output:
    """A policy document from statements whose values may be Outputs."""
    return pulumi.Output.json_dumps({"Version": "2012-10-17", "Statement": statements})


def function(
    ctx: Context,
    label: str,
    *,
    handler: str | None = None,
    code: pulumi.Archive | None = None,
    image_uri: pulumi.Input[str] | None = None,
    architecture: str = ARCHITECTURE,
    timeout: int,
    memory: int,
    statements: list,
    environment: dict | None = None,
    stage: str | None = None,
    name: str | None = None,
    reserved: int | None = None,
    ephemeral_storage: int | None = None,
) -> aws.lambda_.Function:
    """
    A function named {prefix}-{label} (or name), allowed only statements beyond writing its own
    log group, with its Errors alarm. stage names its OpenTelemetry service,
    {prefix}-{stage}; None turns tracing off for it. reserved is its reserved concurrency: at
    most that many invocations at once, taken from the account's; None reserves none.
    ephemeral_storage is its /tmp (MB); None: Lambda's 512.
    """
    name = name or f"{ctx.prefix}-{label}"
    log_group = aws.cloudwatch.LogGroup(
        f"{label}-logs",
        name=f"/aws/lambda/{name}",
        retention_in_days=LOG_RETENTION_DAYS,
        tags=ctx.tags,
    )
    env = dict(environment or {})
    if ctx.localstack:
        # synapse-in-a-box runs the function on LocalStack, and every other AWS service on its
        # AWS emulator, which this name reaches on the sandbox's Docker network
        env["AWS_ENDPOINT_URL"] = "http://localhost.localstack.cloud:4566"
    if stage and ctx.telemetry.get("enabled"):
        env.update(
            OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=f"https://xray.{ctx.region}.amazonaws.com/v1/traces",
            OTEL_SERVICE_NAME=f"{ctx.prefix}-{stage}",
            OTEL_RESOURCE_ATTRIBUTES=f"deployment.environment={ctx.environment}",
            TELEMETRY_REDACT=",".join(ctx.telemetry.get("redact_attributes") or []),
            # Every span, whatever Synapse's traceparent says: the default sampler follows the
            # parent, and drops every span of a run whose traceparent's flags are 00
            OTEL_TRACES_SAMPLER="always_on",
        )
        # The OTLP traces endpoint authorizes each request as PutTraceSegments, which has no
        # resource type
        statements = [
            *statements,
            {"Effect": "Allow", "Action": "xray:PutTraceSegments", "Resource": "*"},
        ]
    role = aws.iam.Role(
        f"{label}-role",
        name=f"{name}-role"[:64],
        assume_role_policy=assume_role_policy("lambda.amazonaws.com"),
        tags=ctx.tags,
    )
    aws.iam.RolePolicy(
        f"{label}-policy",
        role=role.id,
        policy=policy_document(
            [
                {
                    "Effect": "Allow",
                    "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                    "Resource": log_group.arn.apply(lambda arn: f"{arn}:*"),
                },
                *statements,
            ]
        ),
    )
    image = image_uri is not None
    fn = aws.lambda_.Function(
        label,
        name=name,
        role=role.arn,
        architectures=[architecture],
        package_type="Image" if image else "Zip",
        image_uri=image_uri,
        runtime=None if image else RUNTIME,
        handler=None if image else handler,
        code=None if image else code,
        timeout=timeout,
        memory_size=memory,
        reserved_concurrent_executions=reserved,
        ephemeral_storage={"size": ephemeral_storage} if ephemeral_storage else None,
        environment={"variables": env} if env else None,
        logging_config={"log_format": "Text", "log_group": log_group.name},
        tags=ctx.tags,
        opts=pulumi.ResourceOptions(depends_on=[log_group]),
    )
    # Lambda counts an invocation's error at its start, so a slow failure (a timeout) lands up to
    # the function's timeout late: watch enough periods to still see it. No `label` on the metric:
    # Vanta reads only an alarm's top-level MetricName and dimensions
    alarm = aws.cloudwatch.MetricAlarm(
        f"{label}-errors",
        name=f"{name}-errors",
        namespace="AWS/Lambda",
        metric_name="Errors",
        dimensions={"FunctionName": fn.name},
        statistic="Sum",
        period=FIVE_MINUTES,
        threshold=ctx.errors_per_5_minutes,
        evaluation_periods=math.ceil(timeout / FIVE_MINUTES) + 1,
        datapoints_to_alarm=1,
        comparison_operator="GreaterThanOrEqualToThreshold",
        treat_missing_data="notBreaching",
        alarm_description=(
            f"Lambda {name} had {ctx.errors_per_5_minutes}+ errors in 5 minutes. Check its log "
            f"group /aws/lambda/{name}."
        ),
        alarm_actions=[ctx.alarm_topic.arn],
        ok_actions=[ctx.alarm_topic.arn],
        tags=ctx.tags,
    )
    ctx.functions[label] = (fn, log_group, alarm)
    return fn


def queue_age_alarm(ctx: Context, label: str, queue: aws.sqs.Queue, what: str):
    """
    Alarm when a dead-letter queue's oldest message is an hour old (nobody acted on it). Vanta
    requires an age alarm on every queue, at 5000 s or less ("Messaging queue message age
    monitored"); this program makes no queue without one.
    """
    alarm = aws.cloudwatch.MetricAlarm(
        f"{label}-age",
        name=f"{ctx.prefix}-{label}-age",
        namespace="AWS/SQS",
        metric_name="ApproximateAgeOfOldestMessage",
        dimensions={"QueueName": queue.name},
        statistic="Maximum",
        period=FIVE_MINUTES,
        threshold=3600,
        evaluation_periods=1,
        comparison_operator="GreaterThanOrEqualToThreshold",
        treat_missing_data="notBreaching",
        alarm_description=f"{what} has sat in the DLQ for an hour: read it, act on it, then purge",
        alarm_actions=[ctx.alarm_topic.arn],
        tags=ctx.tags,
    )
    depth = aws.cloudwatch.MetricAlarm(
        f"{label}-depth",
        name=f"{ctx.prefix}-{label}-depth",
        namespace="AWS/SQS",
        metric_name="ApproximateNumberOfMessagesVisible",
        dimensions={"QueueName": queue.name},
        statistic="Maximum",
        period=FIVE_MINUTES,
        threshold=1,
        evaluation_periods=1,
        comparison_operator="GreaterThanOrEqualToThreshold",
        treat_missing_data="notBreaching",
        alarm_description=f"{what} landed in the DLQ",
        alarm_actions=[ctx.alarm_topic.arn],
        tags=ctx.tags,
    )
    ctx.alarms += [alarm, depth]
