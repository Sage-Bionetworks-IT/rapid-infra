"""
The executor design (docs/how-it-works/index.md), which an environment deploys only when
SYNAPSE.executors registers an executor: production Synapse cannot invoke one.

    Synapse → Invoke's function URL: {taskId, runId, subjectToken}
        verifies the subject token (T1), exchanges it for the run's tokens (T2, R) with the
        executor's client secret ({prefix}/executor/<executorId>), writes them to the run's own
        secret ({prefix}/run/<executorId>/<execution name>, the token key), and starts the state
        machine of the executor the run's task names with {taskId, taskRunId, tokenRef,
        traceparent}: never a token
      → rapid-infra-apply state machine: Apply (container; Pulumi + synapseformation)
      → rapid-intake state machine: Prepare → ResolveStorage → SyncFiles (Distributed Map) →
        Finalize, which completes the run in Synapse
    Execution stopped (any status) → EventBridge → Cleanup function: completes the run FAILED if
    nothing completed it, then deletes the run's secret without recovery. Failed, timed-out or
    aborted → the alarm topic, without the input
    Synapse → the cirro-qc-stub function URL, when configured: {subjectToken, input}, a QC run
        of the subject token's run, done in the invocation

An executor's functions read only its own runs' secrets ({prefix}/run/<executorId>/*), through
the token key, and Cleanup reads any run's; only Invoke creates them, and only Invoke and
Cleanup delete them. Only an executor's front door reads its client secret.

infra/__main__.py calls one function per part: token_key, intake_functions, apply_image and
apply_function, state_machines, front_doors and failed_runs. Each takes only what it uses.
"""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pulumi
import pulumi_aws as aws
import pulumi_docker_build as docker_build

from functions import (
    BUILD,
    LOG_RETENTION_DAYS,
    ROOT,
    Context,
    assume_role_policy,
    bundle,
    function,
    policy_document,
    queue_age_alarm,
)

SRC = ROOT / "src"
# The synapseformation the apply image installs, built into a wheel from one commit, as
# rddc-sidecar is pinned (src/rddc_sidecar.py). requirements.txt installs the same commit.
# ponytail: a commit of Sage-Bionetworks/synapseformation#79's branch (1.1.0, unreleased); repin to
# the 1.1.0 release once #79 merges
SYNAPSEFORMATION = (
    "git+https://github.com/BryanFauble/synapseformation@905260a7ac2753c0c64eeaf99fdd2965e4b05eb3"
)
# What every bundle and the apply image carry from src/ besides their own directory
SHARED = ("task_run.py", "telemetry.py")
LAMBDA_ERRORS = [
    "Lambda.ClientExecutionTimeoutException",
    "Lambda.ServiceException",
    "Lambda.AWSLambdaException",
    "Lambda.SdkClientException",
]
LAMBDA_RETRY = {
    "ErrorEquals": LAMBDA_ERRORS,
    "IntervalSeconds": 2,
    "MaxAttempts": 6,
    "BackoffRate": 2,
}
TASK_RETRY = {
    "ErrorEquals": ["States.TaskFailed"],
    "IntervalSeconds": 5,
    "MaxAttempts": 3,
    "BackoffRate": 2,
}
# A Sync batch that Lambda throttles waits for a slot: concurrent runs share Sync's reserved
# concurrency, so a busy fleet queues a run's batches rather than failing them. The waits add up
# to about 31 minutes, in which the run reports nothing, so the Upload Task's heartbeatSeconds
# (tools/data_manager.py) must outlast them, or Synapse revokes a queued run's tokens first
THROTTLE_RETRY = {
    "ErrorEquals": ["Lambda.TooManyRequestsException"],
    "IntervalSeconds": 10,
    "MaxAttempts": 20,
    "BackoffRate": 1.5,
    "MaxDelaySeconds": 120,
}
TERMINAL = ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"]
APPLY_TIMEOUT_SECONDS = 900
# The executors Invoke fronts, by their state machine's kind
EXECUTOR_IDS = {"intake": "rapid-intake", "apply": "rapid-infra-apply"}
CIRRO_STUB = "cirro-qc-stub"
# The intake functions, by label: each one's log group is also the run explorer's
INTAKE_STAGES = ("prepare", "resolve-storage", "sync", "finalize")
# Prepare's /tmp: a sidecar, up to Synapse's 1 GiB, with room to spare
PREPARE_TMP_MB = 2048
# A function URL anyone may call runs at most this many at once, so junk requests cannot take the
# account's concurrency; Synapse tries a throttled (429) invocation again later
FRONT_DOOR_CONCURRENCY = 5


def _files(directory: str, *extra: Path) -> list[Path]:
    folder = SRC / directory
    return [
        *sorted(folder.glob("*.py")),
        *sorted(folder.glob("*.json")),
        *(SRC / name for name in SHARED),
        *extra,
    ]


def _synapse_api(synapse: dict) -> str:
    """Where the functions call Synapse: api_url on a local stack (its Docker network address)."""
    return synapse.get("api_url") or synapse["endpoint"]


def _synapse_env(synapse: dict) -> dict:
    return {
        "PYTHONWARNINGS": "default::DeprecationWarning",
        "SYNAPSE_ENDPOINT": _synapse_api(synapse),
    }


def _run_secrets(ctx: Context) -> str:
    """The ARN prefix of every run's token secret, {prefix}/run/<executorId>/<execution name>."""
    return f"arn:aws:secretsmanager:{ctx.region}:{ctx.account}:secret:{ctx.prefix}/run"


def _via_secrets(ctx: Context) -> dict:
    return {"StringEquals": {"kms:ViaService": f"secretsmanager.{ctx.region}.amazonaws.com"}}


def _read_token(ctx: Context, key: aws.kms.Key, executor_id: str) -> list:
    """Reading the run secrets of one executor ("*": of any)."""
    return [
        {
            "Effect": "Allow",
            "Action": "secretsmanager:GetSecretValue",
            "Resource": f"{_run_secrets(ctx)}/{executor_id}/*",
        },
        {
            "Effect": "Allow",
            "Action": "kms:Decrypt",
            "Resource": key.arn,
            "Condition": _via_secrets(ctx),
        },
    ]


def token_key(ctx: Context) -> aws.kms.Key:
    """The key of every run's token secret, rotated yearly."""
    key = aws.kms.Key(
        "token-key",
        description=f"{ctx.prefix}: the run token secrets ({ctx.prefix}/run/*)",
        enable_key_rotation=True,
        deletion_window_in_days=30,
        tags=ctx.tags,
    )
    aws.kms.Alias("token-key-alias", name=f"alias/{ctx.prefix}-tokens", target_key_id=key.id)
    return key


def intake_functions(
    ctx: Context,
    key: aws.kms.Key,
    *,
    sync: dict,
    synapse: dict,
    provider_buckets: dict,
    results_bucket: aws.s3.Bucket,
    rddc_files: Path,
) -> dict:
    """
    The intake executor's functions, by label (INTAKE_STAGES): Prepare, ResolveStorage, Sync and
    Finalize. None reads an S3 object of a provider bucket.
    """
    p, region, account = ctx.prefix, ctx.region, ctx.account
    read_intake_token = _read_token(ctx, key, EXECUTOR_IDS["intake"])
    results_arn = results_bucket.arn
    runs = results_arn.apply(lambda a: f"{a}/runs/*")
    locks = results_arn.apply(lambda a: f"{a}/locks/*")
    results_env = {"RESULTS_BUCKET": results_bucket.bucket}
    synapse_env = _synapse_env(synapse)
    prepare_code = bundle(
        "prepare",
        SRC / "lambda_prepare/requirements.txt",
        _files("lambda_prepare", *sorted(rddc_files.iterdir())),
    )
    sync_code = bundle("sync", SRC / "lambda_sync/requirements.txt", _files("lambda_sync"))
    intake_executions = f"arn:aws:states:{region}:{account}:execution:{p}-intake:*"
    prepare = function(
        ctx,
        "prepare",
        handler="prepare.handler",
        code=prepare_code,
        stage="prepare",
        timeout=900,
        memory=sync["prepare_memory_mb"],
        # The downloaded sidecar, up to 1 GiB, which the validator reads where it is
        ephemeral_storage=PREPARE_TMP_MB,
        environment={**results_env, **synapse_env},
        statements=[
            *read_intake_token,
            # To list the batch folder's latest versions: no s3:GetObject on any provider
            # bucket. The sidecar is read through Synapse
            {
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:ListBucketVersions"],
                "Resource": [f"arn:aws:s3:::{name}" for name in provider_buckets],
            },
            # The batch locks' conditional writes: If-Match needs s3:GetObject as well as
            # s3:PutObject
            {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": locks},
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": results_arn},
            {"Effect": "Allow", "Action": "s3:PutObject", "Resource": runs},
            {
                "Effect": "Allow",
                "Action": "states:DescribeExecution",
                "Resource": intake_executions,
            },
        ],
    )
    resolve = function(
        ctx,
        "resolve-storage",
        handler="sync.resolve_storage",
        code=sync_code,
        stage="resolve-storage",
        timeout=120,
        memory=512,
        environment=synapse_env,
        statements=read_intake_token,
    )
    sync_files = function(
        ctx,
        "sync",
        handler="sync.handler",
        code=sync_code,
        stage="sync",
        timeout=900,
        memory=sync["sync_memory_mb"],
        # Every run's Map shares these: runs at once do not add up past max_concurrency
        reserved=sync["max_concurrency"],
        environment=synapse_env,
        statements=read_intake_token,
    )
    finalize = function(
        ctx,
        "finalize",
        handler="finalize.handler",
        code=sync_code,
        stage="finalize",
        timeout=900,
        memory=sync["finalize_memory_mb"],
        environment={
            **synapse_env,
            **results_env,
            "METRICS_NAMESPACE": f"{p}/Intake",
            "ENVIRONMENT": ctx.environment,
            "SYNAPSE_WEB_URL": synapse["web_url"],
        },
        statements=[
            *read_intake_token,
            {"Effect": "Allow", "Action": ["s3:GetObject", "s3:DeleteObject"], "Resource": locks},
            {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": runs},
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": results_arn},
        ],
    )
    return dict(zip(INTAKE_STAGES, (prepare, resolve, sync_files, finalize)))


def apply_image(ctx: Context) -> pulumi.Output:
    """
    The apply executor's image, <repository>@<digest>: Pulumi, synapseformation (SYNAPSEFORMATION)
    and src/lambda_apply/, in the ECR repository {prefix}-apply.
    """
    context_dir = BUILD / "apply-context"
    shutil.rmtree(context_dir, ignore_errors=True)
    shutil.copytree(SRC / "lambda_apply", context_dir, ignore=shutil.ignore_patterns("__pycache__"))
    for name in (*SHARED, "synapse_stack.py"):
        shutil.copy(SRC / name, context_dir)
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps", "-w", str(context_dir)]
        + [SYNAPSEFORMATION],
        check=True,
    )
    repository = aws.ecr.Repository(
        "apply-repository",
        name=f"{ctx.prefix}-apply",
        image_tag_mutability="IMMUTABLE",
        image_scanning_configuration={"scan_on_push": True},
        force_delete=True,
        tags=ctx.tags,
    )
    aws.ecr.LifecyclePolicy(
        "apply-repository-lifecycle",
        repository=repository.name,
        policy='{"rules": [{"rulePriority": 1, "description": "Keep the last 5 images",'
        ' "selection": {"tagStatus": "any", "countType": "imageCountMoreThan",'
        ' "countNumber": 5}, "action": {"type": "expire"}}]}',
    )
    token = aws.ecr.get_authorization_token_output(registry_id=repository.registry_id)
    # The tag (immutable in ECR) hashes the build context. The wheel is hashed by its pinned
    # commit instead, since its bytes hold its build time
    digest = hashlib.sha256(SYNAPSEFORMATION.encode())
    for path in sorted(p for p in context_dir.iterdir() if p.suffix != ".whl"):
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
    return pulumi.Output.concat(repository.repository_url, "@", image.digest)


def apply_function(
    ctx: Context, key: aws.kms.Key, *, synapse: dict, state_bucket: str, image_uri
) -> aws.lambda_.Function:
    """
    The apply executor's function: Pulumi + synapseformation in a container, its Synapse stacks
    in s3://<state bucket>/synapse (the AWS stack's are under /aws, which it cannot write).
    """
    p, region, account = ctx.prefix, ctx.region, ctx.account
    state_arn = f"arn:aws:s3:::{state_bucket}"
    return function(
        ctx,
        "apply",
        image_uri=image_uri,
        architecture="x86_64",
        stage="apply",
        timeout=APPLY_TIMEOUT_SECONDS,
        memory=3008,
        environment={
            "ENVIRONMENT": ctx.environment,
            "SYNAPSE_ENDPOINT": _synapse_api(synapse),
            "PULUMI_BACKEND_URL": f"s3://{state_bucket}/synapse",
            "PULUMI_SECRETS_PROVIDER": f"awskms://alias/{p}-pulumi?region={region}",
            "SYNAPSEFORMATION_REQUIRE_TOKEN": "1",
        },
        statements=[
            *_read_token(ctx, key, EXECUTOR_IDS["apply"]),
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                "Resource": f"{state_arn}/synapse/*",
            },
            {
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": state_arn,
                "Condition": {"StringLike": {"s3:prefix": ["synapse/*", "synapse"]}},
            },
            # The key of the Pulumi secrets (infra/state.yaml), by its alias
            {
                "Effect": "Allow",
                "Action": ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey"],
                "Resource": f"arn:aws:kms:{region}:{account}:key/*",
                "Condition": {
                    "ForAnyValue:StringEquals": {"kms:ResourceAliases": f"alias/{p}-pulumi"}
                },
            },
        ],
    )


def state_machines(
    ctx: Context,
    *,
    intake: dict,
    apply: aws.lambda_.Function | None,
    sync: dict,
    projects: dict,
    results_bucket: aws.s3.Bucket,
) -> tuple[dict, dict]:
    """
    The intake state machine {prefix}-intake, and {prefix}-apply when there is an apply function,
    with the role they share: ({kind: state machine}, {kind: its log group}).
    """
    p, region, account = ctx.prefix, ctx.region, ctx.account
    names = {"intake": f"{p}-intake", **({"apply": f"{p}-apply"} if apply else {})}
    logs = {
        kind: aws.cloudwatch.LogGroup(
            f"{name}-logs",
            name=f"/aws/vendedlogs/states/{name}",
            retention_in_days=LOG_RETENTION_DAYS,
            tags=ctx.tags,
        )
        for kind, name in names.items()
    }
    role = aws.iam.Role(
        "states-role",
        name=f"{p}-states",
        assume_role_policy=assume_role_policy("states.amazonaws.com"),
        tags=ctx.tags,
    )
    lambdas = [*intake.values(), *([apply] if apply else [])]
    machine_arn = f"arn:aws:states:{region}:{account}:stateMachine:{names['intake']}"
    executions = f"arn:aws:states:{region}:{account}:execution:{names['intake']}"
    runs = results_bucket.arn.apply(lambda a: f"{a}/runs/*")
    policy = aws.iam.RolePolicy(
        "states-policy",
        role=role.id,
        policy=policy_document(
            [
                {
                    "Effect": "Allow",
                    "Action": "lambda:InvokeFunction",
                    "Resource": [
                        x for fn in lambdas for x in (fn.arn, fn.arn.apply(lambda a: f"{a}:*"))
                    ],
                },
                # The Distributed Map's child executions
                {"Effect": "Allow", "Action": "states:StartExecution", "Resource": machine_arn},
                {
                    "Effect": "Allow",
                    "Action": ["states:DescribeExecution", "states:StopExecution"],
                    "Resource": [f"{executions}:*", f"{executions}/*"],
                },
                # ItemReader (items.json) and ResultWriter (runs/<runId>/map/)
                {
                    "Effect": "Allow",
                    "Action": [
                        "s3:GetObject",
                        "s3:PutObject",
                        "s3:ListMultipartUploadParts",
                        "s3:AbortMultipartUpload",
                    ],
                    "Resource": runs,
                },
                {
                    "Effect": "Allow",
                    "Action": [
                        "logs:CreateLogDelivery",
                        "logs:GetLogDelivery",
                        "logs:UpdateLogDelivery",
                        "logs:DeleteLogDelivery",
                        "logs:ListLogDeliveries",
                        "logs:PutResourcePolicy",
                        "logs:DescribeResourcePolicies",
                        "logs:DescribeLogGroups",
                    ],
                    "Resource": "*",
                },
            ]
        ),
    )
    definitions = {
        "intake": pulumi.Output.all(
            prepare=_task_arn(ctx, "prepare", intake["prepare"]),
            resolve=_task_arn(ctx, "resolve-storage", intake["resolve-storage"]),
            sync=_task_arn(ctx, "sync", intake["sync"]),
            finalize=_task_arn(ctx, "finalize", intake["finalize"]),
            bucket=results_bucket.bucket,
        ).apply(lambda a: json.dumps(intake_definition(a, sync, projects))),
    }
    if apply:
        definitions["apply"] = apply.arn.apply(
            lambda arn: json.dumps(apply_definition(arn, projects))
        )
    machines = {
        kind: aws.sfn.StateMachine(
            {"intake": "intake", "apply": "apply-sm"}[kind],
            name=names[kind],
            role_arn=role.arn,
            type="STANDARD",
            definition=definition,
            # Every event, for the dashboard's stage timings; never a state's input or output
            logging_configuration={
                "level": "ALL",
                "include_execution_data": False,
                "log_destination": logs[kind].arn.apply(lambda a: f"{a}:*"),
            },
            tags=ctx.tags,
            # Step Functions checks the role may deliver logs when it creates the machine
            opts=pulumi.ResourceOptions(depends_on=[policy]),
        )
        for kind, definition in definitions.items()
    }
    return machines, logs


def _status_change(machines: dict, statuses: list) -> pulumi.Output:
    """The EventBridge pattern of the machines' executions that reach one of statuses."""
    return pulumi.Output.json_dumps(
        {
            "source": ["aws.states"],
            "detail-type": ["Step Functions Execution Status Change"],
            "detail": {
                "stateMachineArn": [sm.arn for sm in machines.values()],
                "status": statuses,
            },
        }
    )


def front_doors(
    ctx: Context, key: aws.kms.Key, *, synapse: dict, machines: dict
) -> SimpleNamespace:
    """
    Invoke, the intake and apply executors' front door; Cleanup, its dead-letter queue and the
    rule that sends it every stopped run; and the cirro-qc-stub when it is registered. Returns
    invoke, invoke_url, cleanup_dlq and cirro_stub_url (None without the stub).
    """
    p, region, account = ctx.prefix, ctx.region, ctx.account
    code = bundle("invoke", SRC / "lambda_invoke/requirements.txt", _files("lambda_invoke"))
    secrets = f"{_run_secrets(ctx)}/*"
    registered = synapse.get("executors") or {}
    issuer_env = {"SYNAPSE_ISSUER": issuer(synapse["endpoint"])}

    def client(executor_id: str, **extra) -> dict:
        return {
            "clientId": registered[executor_id]["client_id"],
            "clientSecret": f"{p}/executor/{executor_id}",
            **extra,
        }

    def read_client_secret(executor_ids) -> dict:
        # Secrets Manager appends a hyphen and 6 characters to a secret's name
        return {
            "Effect": "Allow",
            "Action": "secretsmanager:GetSecretValue",
            "Resource": [
                f"arn:aws:secretsmanager:{region}:{account}:secret:{client(i)['clientSecret']}-??????"
                for i in executor_ids
            ],
        }

    fronted = {
        executor_id: client(executor_id, stateMachine=machines[kind].arn)
        for kind, executor_id in EXECUTOR_IDS.items()
        if executor_id in registered and kind in machines
    }
    invoke_env = {
        "SYNAPSE_ENDPOINT": _synapse_api(synapse),
        **issuer_env,
        "SECRET_PREFIX": f"{p}/run",
        "EXECUTORS": pulumi.Output.json_dumps(fronted),
    }
    invoke = function(
        ctx,
        "invoke",
        handler="invoke.handler",
        code=code,
        stage="invoke",
        timeout=30,
        memory=256,
        reserved=FRONT_DOOR_CONCURRENCY,
        environment={**invoke_env, "TOKEN_KEY_ARN": key.arn},
        statements=[
            *([read_client_secret(fronted)] if fronted else []),
            {
                "Effect": "Allow",
                "Action": [
                    "secretsmanager:CreateSecret",
                    "secretsmanager:TagResource",
                    "secretsmanager:DeleteSecret",
                ],
                "Resource": secrets,
            },
            # CreateSecret with a customer managed key needs Decrypt as well
            {
                "Effect": "Allow",
                "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
                "Resource": key.arn,
                "Condition": _via_secrets(ctx),
            },
            {
                "Effect": "Allow",
                "Action": "states:StartExecution",
                "Resource": [sm.arn for sm in machines.values()],
            },
        ],
    )
    invoke_url = _public_url("invoke", invoke)
    # Where a stopped run's event goes when Cleanup cannot take it, or fails on it
    dlq = aws.sqs.Queue(
        "cleanup-dlq",
        name=f"{p}-cleanup-dlq",
        message_retention_seconds=14 * 86400,
        sqs_managed_sse_enabled=True,
        tags=ctx.tags,
    )
    cleanup = function(
        ctx,
        "cleanup",
        handler="invoke.cleanup",
        code=code,
        stage="cleanup",
        timeout=30,
        memory=256,
        environment=invoke_env,
        statements=[
            *_read_token(ctx, key, "*"),
            {"Effect": "Allow", "Action": "secretsmanager:DeleteSecret", "Resource": secrets},
            # Its on-failure destination
            {"Effect": "Allow", "Action": "sqs:SendMessage", "Resource": dlq.arn},
        ],
    )
    cirro_stub_url = None
    if CIRRO_STUB in registered:
        stub = function(
            ctx,
            CIRRO_STUB,
            handler="cirro_stub.handler",
            code=code,
            stage=CIRRO_STUB,
            timeout=30,
            memory=256,
            reserved=FRONT_DOOR_CONCURRENCY,
            environment={
                "SYNAPSE_ENDPOINT": _synapse_api(synapse),
                **issuer_env,
                "EXECUTORS": json.dumps({CIRRO_STUB: client(CIRRO_STUB)}),
            },
            statements=[read_client_secret([CIRRO_STUB])],
        )
        cirro_stub_url = _public_url(CIRRO_STUB, stub)
    stopped = aws.cloudwatch.EventRule(
        "stopped-rule",
        name=f"{p}-run-stopped",
        description="An executor run stopped: complete it if nothing did, delete its token secret",
        event_pattern=_status_change(machines, TERMINAL),
        tags=ctx.tags,
    )
    aws.sqs.QueuePolicy(
        "cleanup-dlq-policy",
        queue_url=dlq.url,
        policy=policy_document(
            [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sqs:SendMessage",
                    "Resource": dlq.arn,
                    "Condition": {"ArnEquals": {"aws:SourceArn": stopped.arn}},
                },
                {
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "sqs:*",
                    "Resource": dlq.arn,
                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                },
            ]
        ),
    )
    queue_age_alarm(ctx, "cleanup-dlq", dlq, "A stopped run whose token secret was not deleted")
    aws.lambda_.Permission(
        "cleanup-from-events",
        action="lambda:InvokeFunction",
        function=cleanup.name,
        principal="events.amazonaws.com",
        source_arn=stopped.arn,
    )
    # EventBridge invokes Cleanup asynchronously: an event that still fails after Lambda's
    # retries goes to the queue, whose alarm then fires
    aws.lambda_.FunctionEventInvokeConfig(
        "cleanup-on-failure",
        function_name=cleanup.name,
        destination_config={"on_failure": {"destination": dlq.arn}},
    )
    target = {"arn": cleanup.arn}
    if ctx.localstack:
        # The emulator's EventBridge cannot invoke a LocalStack function: the rule starts a
        # one-step state machine that runs Cleanup through its activity (_task_arn)
        machine = aws.sfn.StateMachine(
            "cleanup-sm",
            name=f"{p}-cleanup",
            role_arn=aws.iam.Role(
                "cleanup-states-role",
                name=f"{p}-cleanup-states",
                assume_role_policy=assume_role_policy("states.amazonaws.com"),
                tags=ctx.tags,
            ).arn,
            definition=_task_arn(ctx, "cleanup", cleanup).apply(
                lambda arn: json.dumps(
                    {"StartAt": "Cleanup", "States": {"Cleanup": _task(arn, End=True)}}
                )
            ),
            tags=ctx.tags,
        )
        events_role = aws.iam.Role(
            "cleanup-events-role",
            name=f"{p}-cleanup-events",
            assume_role_policy=assume_role_policy("events.amazonaws.com"),
            tags=ctx.tags,
        )
        aws.iam.RolePolicy(
            "cleanup-events-policy",
            role=events_role.id,
            policy=policy_document(
                [{"Effect": "Allow", "Action": "states:StartExecution", "Resource": machine.arn}]
            ),
        )
        target = {"arn": machine.arn, "role_arn": events_role.arn}
    aws.cloudwatch.EventTarget(
        "stopped-target",
        rule=stopped.name,
        **target,
        dead_letter_config={"arn": dlq.arn},
        retry_policy={"maximum_retry_attempts": 8, "maximum_event_age_in_seconds": 3600},
    )
    return SimpleNamespace(
        invoke=invoke, invoke_url=invoke_url, cleanup_dlq=dlq, cirro_stub_url=cirro_stub_url
    )


def failed_runs(ctx: Context, machines: dict) -> None:
    """
    Each failed, timed-out or aborted run emails the alarm topic: its name, status, error and
    cause, never its input.
    """
    region = ctx.region
    failed = aws.cloudwatch.EventRule(
        "failed-rule",
        name=f"{ctx.prefix}-run-failed",
        description="Email each failed, timed-out or aborted executor run",
        event_pattern=_status_change(machines, [s for s in TERMINAL if s != "SUCCEEDED"]),
        tags=ctx.tags,
    )
    aws.cloudwatch.EventTarget(
        "failed-target",
        rule=failed.name,
        arn=ctx.alarm_topic.arn,
        input_transformer={
            "input_paths": {
                "run": "$.detail.name",
                "time": "$.time",
                "status": "$.detail.status",
                "error": "$.detail.error",
                "cause": "$.detail.cause",
                "machine": "$.detail.stateMachineArn",
                "arn": "$.detail.executionArn",
            },
            # A JSON object, each field a bare value: EventBridge does not escape a value it
            # puts inside a quoted string
            "input_template": (
                '{"runId": <run>, "stateMachine": <machine>, "time": <time>, '
                '"status": <status>, "error": <error>, "cause": <cause>, '
                f'"console": "https://{region}.console.aws.amazon.com/states/home?region='
                f'{region}#/v2/executions/details/<arn>"}}'
            ),
        },
    )


def issuer(endpoint: str) -> str:
    """The iss of every run token a Synapse stack signs: its public OAuth server's URL."""
    return f"{endpoint}/auth/v1"


def _public_url(label: str, fn: aws.lambda_.Function) -> aws.lambda_.FunctionUrl:
    """A function URL anyone may call: the subject token in each call's body authenticates it."""
    url = aws.lambda_.FunctionUrl(f"{label}-url", function_name=fn.name, authorization_type="NONE")
    aws.lambda_.Permission(
        f"{label}-url-permission",
        action="lambda:InvokeFunctionUrl",
        function=fn.name,
        principal="*",
        function_url_auth_type="NONE",
    )
    # A function URL also needs InvokeFunction, which this grants through the URL only
    aws.lambda_.Permission(
        f"{label}-url-invoke-permission",
        action="lambda:InvokeFunction",
        function=fn.name,
        principal="*",
        invoked_via_function_url=True,
    )
    return url


def _task_arn(ctx: Context, label: str, fn: aws.lambda_.Function) -> pulumi.Output:
    """
    What a Task state names to run fn: its ARN, or on a local stack the activity
    lambda-<function name>, whose tasks synapse-in-a-box's lambda-bridge runs on the LocalStack
    function of that name: the sandbox's AWS emulator runs Step Functions and cannot invoke it.
    """
    if not ctx.localstack:
        return fn.arn
    return aws.sfn.Activity(f"{label}-activity", name=fn.name.apply(lambda n: f"lambda-{n}")).arn


def _task(resource: str, **extra) -> dict:
    return {"Type": "Task", "Resource": resource, **extra}


def _run_payload(projects: dict, keys: tuple) -> dict:
    """
    The input of a run's first state. What config gives each bucket's runs goes in the
    definition, not in Lambda environment variables (4 KB in all); the task comes from Synapse,
    and only the invocation from the input. projects: compile_projects()'s output, of which only
    the data managers' buckets, and of each only keys, are an executor's.
    """
    return {
        "invocation.$": "$",
        "runId.$": "$$.Execution.Name",
        "executionArn.$": "$$.Execution.Id",
        "startTime.$": "$$.Execution.StartTime",
        "projects": {
            bucket: {k: project[k] for k in keys}
            for bucket, project in projects.items()
            if "dataManagerId" in project
        },
    }


def intake_definition(arns: dict, sync: dict, projects: dict) -> dict:
    """
    The rapid-intake state machine's definition. arns: the prepare, resolve, sync and finalize
    functions' ARNs, and bucket, the results bucket's name. projects: compile_projects()'s output,
    of which each data manager's bucket gives its runs its contributorId, notify and
    dataManagerId.
    """
    batch_input = {
        k + ".$": v
        for k, v in {
            "runId": "$.runId",
            # The run in Synapse, and its size, for each batch's heartbeat
            "taskId": "$.taskId",
            "taskRunId": "$.taskRunId",
            "itemCount": "$.itemCount",
            "bucket": "$.bucket",
            "prefix": "$.prefix",
            "batchId": "$.batchId",
            "dataFolderId": "$.storage.dataFolderId",
            "dataStorageLocationId": "$.storage.dataStorageLocationId",
            "tokenRef": "$.tokenRef",
            "activityId": "$.storage.activityId",
            "sourceId": "$.sourceId",
            "contributorId": "$.contributorId",
            "sidecarId": "$.sidecarId",
            "sidecarVersion": "$.sidecarVersion",
            "submittedBy": "$.submitter.submittedBy",
            "annotationKeys": "$.annotationKeys",
            "traceparent": "$.traceparent",
        }.items()
    }
    caught = [{"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "Finalize"}]
    bucket = arns["bucket"]
    return {
        "Comment": "rapid-intake: one Upload Task run",
        "StartAt": "Prepare",
        "TimeoutSeconds": sync["run_timeout_hours"] * 3600,
        "States": {
            "Prepare": _task(
                arns["prepare"],
                Parameters=_run_payload(projects, ("contributorId", "notify", "dataManagerId")),
                Retry=[LAMBDA_RETRY],
                Next="CheckBusy",
            ),
            "CheckBusy": {
                "Type": "Choice",
                "Default": "ResolveStorage",
                "Choices": [{"Variable": "$.busy", "BooleanEquals": True, "Next": "BatchBusy"}],
            },
            "BatchBusy": {"Type": "Succeed"},
            "ResolveStorage": _task(
                arns["resolve"],
                ResultPath="$.storage.activityId",
                Next="CheckRejected",
                Catch=caught,
                Retry=[LAMBDA_RETRY, TASK_RETRY],
            ),
            "CheckRejected": {
                "Type": "Choice",
                "Default": "SyncFiles",
                "Choices": [{"Variable": "$.rejected", "BooleanEquals": True, "Next": "Finalize"}],
            },
            "SyncFiles": {
                "Type": "Map",
                "ResultPath": "$.results",
                "Next": "Finalize",
                "Catch": caught,
                "MaxConcurrency": sync["max_concurrency"],
                "ToleratedFailurePercentage": sync["tolerated_failure_percentage"],
                "ItemReader": {
                    "Resource": "arn:aws:states:::s3:getObject",
                    "ReaderConfig": {"InputType": "JSON"},
                    "Parameters": {"Bucket": bucket, "Key.$": "$.itemsKey"},
                },
                # Each Sync invocation receives {"BatchInput", "Items"}. Step Functions splits a
                # batch whose items would pass the Map's 256 KiB input to one invocation
                "ItemBatcher": {
                    "MaxItemsPerBatch": sync["files_per_batch"],
                    "MaxInputBytesPerBatch": 200_000,
                    "BatchInput": batch_input,
                },
                "ResultWriter": {
                    "Resource": "arn:aws:states:::s3:putObject",
                    "Parameters": {"Bucket": bucket, "Prefix.$": "$.mapResultsPrefix"},
                },
                "ItemProcessor": {
                    "ProcessorConfig": {"Mode": "DISTRIBUTED", "ExecutionType": "STANDARD"},
                    "StartAt": "SyncFile",
                    "States": {
                        "SyncFile": _task(
                            arns["sync"], End=True, Retry=[THROTTLE_RETRY, LAMBDA_RETRY, TASK_RETRY]
                        )
                    },
                },
            },
            "Finalize": _task(
                arns["finalize"], ResultPath="$.finalize", Retry=[LAMBDA_RETRY], Next="CheckOutcome"
            ),
            "CheckOutcome": {
                "Type": "Choice",
                "Default": "Synced",
                "Choices": [
                    {"Variable": "$.finalize.outcome", "StringEquals": "FAILED", "Next": "Failed"}
                ],
            },
            "Synced": {"Type": "Succeed"},
            "Failed": {"Type": "Fail", "Error": "SyncFailed", "CausePath": "$.finalize.cause"},
        },
    }


def apply_definition(arn: str, projects: dict) -> dict:
    """
    The rapid-infra-apply state machine's definition: one Apply state, whose failure fails the run.
    projects: compile_projects()'s output, of which each data manager's bucket gives its runs its
    dataManagerId and the synapseformation template they apply.
    """
    return {
        "Comment": "rapid-infra-apply: one config task run",
        "StartAt": "Apply",
        "TimeoutSeconds": APPLY_TIMEOUT_SECONDS + 300,
        "States": {
            "Apply": _task(
                arn,
                Parameters=_run_payload(projects, ("dataManagerId", "template")),
                ResultPath="$.apply",
                Retry=[LAMBDA_RETRY],
                Catch=[
                    {"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "ApplyFailed"}
                ],
                Next="Applied",
            ),
            "Applied": {"Type": "Succeed"},
            "ApplyFailed": {"Type": "Fail", "Error": "ApplyFailed", "CausePath": "$.error.Cause"},
        },
    }
