import functools
import shutil
import tempfile
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_cloudtrail as cloudtrail
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from aws_cdk import aws_xray as xray
from constructs import Construct

from src.alarms import dlq_age_alarm
from src.dashboard import add_dashboard

_RUNTIME = lambda_.Runtime.PYTHON_3_13
# synapseclient pulls in compiled wheels; build and run on one architecture
_ARCH = lambda_.Architecture.ARM_64

# Any key that ends in this is a sidecar, in any folder
_SIDECAR_SUFFIX = "_sidecar.json"
# The S3 calls that write an object a contributor uploads (CopyObject is not one)
_WRITES = ["PutObject", "CompleteMultipartUpload"]

# Lambda service errors are retried by LambdaInvoke's default retrier (retry_on_service_exceptions)


def _code(directory: str) -> lambda_.Code:
    """
    A Lambda directory of src/ with its requirements.txt (and the Prepare Lambda's schema files),
    and src/telemetry.py, which both bundles use. The asset is all of src/, so its hash changes
    with telemetry.py too.
    """
    return lambda_.Code.from_asset(
        "src",
        exclude=["__pycache__"],
        bundling=cdk.BundlingOptions(
            image=_RUNTIME.bundling_image,
            platform="linux/arm64",
            command=[
                "bash",
                "-c",
                "shopt -s nullglob"
                f" && pip install --no-cache-dir -r {directory}/requirements.txt -t /asset-output"
                f" && cp {directory}/*.py {directory}/*.json telemetry.py /asset-output/"
                # synapseclient's wheel installs a sample home/runner/.synapseConfig data file
                " && rm -rf /asset-output/home",
            ],
        ),
    )


@functools.cache
def _explorer_bundle() -> str:
    """
    The run explorer's Lambda code in one directory: src/lambda_explorer/'s modules, src/web/,
    and schema/rapid-config.schema.json, which its help comes from. Nothing to install: the
    runtime has boto3.
    """
    bundle = Path(tempfile.mkdtemp(prefix="rapid-explorer-"))
    for module in Path("src/lambda_explorer").glob("*.py"):
        shutil.copy(module, bundle)
    shutil.copy("schema/rapid-config.schema.json", bundle)
    shutil.copytree("src/web", bundle / "web")
    return str(bundle)


class SyncPipelineStack(cdk.Stack):
    """
    Sidecar-triggered S3 → Synapse indexing for every bucket in config BUCKETS.

    A data provider uploads a folder of files, then writes ``{folder}/<name>_sidecar.json`` last:

        S3 "Object Created" (EventBridge, from each SynapseBucketStack bucket)
          → EventBridge rule: key ends with _sidecar.json, bucket is a configured one
            → Step Functions:
                Prepare         take the batch's lock (busy: Succeed BatchBusy), check the
                                sidecar and its folder, write the receipt and the items to
                                the results bucket, and build the run context (prepare.py)
                ResolveStorage  the project's ID, its storage location on the bucket and its
                                intake-reports folder, looked up, never created:
                                tools/setup_synapse_projects.py sets them up after every
                                deploy; and the run's own new provenance activity. A
                                rejected batch (no activity) goes on to Finalize
                WaitForSubmitter
                                who uploaded the sidecar (submittedBy): waits up to
                                SYNC.submitter_wait_seconds for its CloudTrail record (below),
                                then goes on without it
                SyncFiles       Distributed Map over the files to register (items.json, with
                                each file's content type and annotations), in batches of
                                SYNC.files_per_batch → one sync Lambda per batch
                                (indexer.index_file), which reads no S3 object, adds the
                                run's attribution annotations, and links each file it writes
                                to the activity
                Finalize        the report from the receipt and the Map's results, published to
                                the project's intake-reports folder as a RecordSet, with the
                                batch's files task (report.py); the outcome, in a Synapse
                                message to the project's notify lists; deletes the run's
                                activity, and any its in-place updates left, if no file is
                                linked to it; writes runs/<runId>/outcome.json; releases the
                                lock.
                                FAILED: Fail (also after a
                                caught ResolveStorage, WaitForSubmitter or SyncFiles error)

        CloudTrail data event of a sidecar write (a trail of those only)
          → EventBridge rule: bucket is a configured one → the recorder (submitter.record):
            the Synapse user in the STS session name → submitters/ in the results bucket

    Re-uploading a sidecar re-runs the batch: a file whose Synapse file has the same MD5, size,
    content type and annotations is left alone, so a run that failed partway is resumed.
    Deleting from S3 does not delete from Synapse.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        buckets: list,
        projects: dict,
        sync_config: dict,
        synapse_aws_account_id: str,
        alarm_email: str = "",
        telemetry: dict | None = None,
        project_name: str = "",
        env_name: str = "",
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        bucket_names = [b["bucket_name"] for b in buckets]
        bucket_arns = [f"arn:{self.partition}:s3:::{name}" for name in bucket_names]

        # -------------------
        # One PAT secret per Synapse service account (BUCKETS service_account_id), shared by
        # its buckets. Created with a placeholder value; the deploy workflow sets each to the
        # GitHub environment's SYNAPSE_AUTH_TOKEN_<id> (sandbox: README, by hand).
        # -------------------
        self.pat_secrets = {
            account: secretsmanager.Secret(
                self,
                f"SynapsePat{account}",
                secret_name=f"{construct_id}/synapse-pat/{account}",
                description=f"Synapse personal access token of service account {account}",
            )
            for account in sorted({str(b["service_account_id"]) for b in buckets})
        }

        # -------------------
        # Per-run files (runs/<runId>/: receipt, items, Map results, outcome), the batch locks
        # (locks/) and each sidecar's uploader (submitters/), in the results bucket. Only runs/
        # expires: the report in Synapse is the lasting record
        # -------------------
        self.results_bucket = s3.Bucket(
            self,
            "ResultsBucket",
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            enforce_ssl=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    prefix="runs/",
                    expiration=cdk.Duration.days(sync_config["runs_retention_days"]),
                )
            ],
        )
        results_env = {"RESULTS_BUCKET": self.results_bucket.bucket_name}
        locks = self.results_bucket.arn_for_objects("locks/*")
        runs = self.results_bucket.arn_for_objects("runs/*")
        submitters = self.results_bucket.arn_for_objects("submitters/*")

        # -------------------
        # Prepare Lambda: sidecar event → the run context, after the receipt checks
        # -------------------
        self.prepare_fn = lambda_.Function(
            self,
            "PrepareFunction",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="prepare.handler",
            code=_code("lambda_prepare"),
            environment=results_env,
            # Parses the whole sidecar in memory, and validates every file entry
            timeout=cdk.Duration.minutes(15),
            memory_size=sync_config["prepare_memory_mb"],
            log_group=logs.LogGroup(
                self, "PrepareFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )
        # Sidecars are the only objects it reads, never a data file
        self.prepare_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[f"{arn}/*{_SIDECAR_SUFFIX}" for arn in bucket_arns],
            )
        )
        # The batch folder's latest versions, and sidecars in the folders above it
        self.prepare_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket", "s3:ListBucketVersions"], resources=bucket_arns
            )
        )
        # Conditional writes: If-Match needs s3:GetObject as well as s3:PutObject
        self.prepare_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:GetObject", "s3:PutObject"], resources=[locks])
        )
        # So that a lock just released reads as 404 NoSuchKey, not 403
        self.prepare_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"], resources=[self.results_bucket.bucket_arn]
            )
        )
        self.prepare_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:PutObject"], resources=[runs])
        )

        # -------------------
        # Sync Lambda: a batch of files → Synapse (indexer.py, ported from s3-synapse-sync). No
        # permission on the provider buckets: it reads no data file
        # -------------------
        synapse_env = {
            # Python hides DeprecationWarning by default; log synapseclient's (once per call site)
            # so a deprecation shows up before the major version that removes it
            "PYTHONWARNINGS": "default::DeprecationWarning",
        }
        self.sync_fn = lambda_.Function(
            self,
            "SyncFunction",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="sync.handler",
            code=_code("lambda_sync"),
            environment=synapse_env,
            # files_per_batch files, a few Synapse calls each
            timeout=cdk.Duration.minutes(15),
            memory_size=sync_config["sync_memory_mb"],
            log_group=logs.LogGroup(
                self, "SyncFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )

        # Same bundle, once per execution: finds the project, its location on the bucket and
        # its intake-reports folder, and the run's provenance activity
        self.storage_fn = lambda_.Function(
            self,
            "ResolveStorageFunction",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="sync.resolve_storage",
            code=_code("lambda_sync"),
            environment=synapse_env,
            timeout=cdk.Duration.minutes(2),
            memory_size=512,
            log_group=logs.LogGroup(
                self, "ResolveStorageFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )
        for secret in self.pat_secrets.values():
            secret.grant_read(self.sync_fn)
            secret.grant_read(self.storage_fn)

        # Same bundle, once per execution that was not busy: the report published to Synapse,
        # the outcome, and the lock released
        self.finalize_fn = lambda_.Function(
            self,
            "FinalizeFunction",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="finalize.handler",
            code=_code("lambda_sync"),
            environment={
                **synapse_env,
                **results_env,
                # Its run metrics' namespace and Environment dimension (src/dashboard.py)
                "METRICS_NAMESPACE": f"{project_name}/Intake",
                "ENVIRONMENT": env_name,
            },
            # A large batch's report, built in memory, after a walk of the batch's Synapse folder
            # 50 files per call
            timeout=cdk.Duration.minutes(15),
            memory_size=sync_config["finalize_memory_mb"],
            log_group=logs.LogGroup(
                self, "FinalizeFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )
        for secret in self.pat_secrets.values():
            secret.grant_read(self.finalize_fn)
        self.finalize_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:GetObject", "s3:DeleteObject"], resources=[locks])
        )
        # The run's receipt and Map results, and its outcome.json
        self.finalize_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:GetObject", "s3:PutObject"], resources=[runs])
        )
        # To find the Map Run's manifest under runs/<runId>/map/
        self.finalize_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"], resources=[self.results_bucket.bucket_arn]
            )
        )

        # Prepare's bundle, once per execution that is not rejected: waits for the sidecar's
        # uploader (submitter.wait)
        wait_seconds = sync_config["submitter_wait_seconds"]
        self.waiter_fn = lambda_.Function(
            self,
            "WaitForSubmitterFunction",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="submitter.wait",
            code=_code("lambda_prepare"),
            environment={**results_env, "SUBMITTER_WAIT_SECONDS": str(wait_seconds)},
            # It returns by itself once the wait is over
            timeout=cdk.Duration.seconds(wait_seconds + 60),
            memory_size=256,
            log_group=logs.LogGroup(
                self, "WaitForSubmitterFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )
        self.waiter_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:GetObject"], resources=[submitters])
        )
        # So that a record not there yet is 404 NoSuchKey, not 403
        self.waiter_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"], resources=[self.results_bucket.bucket_arn]
            )
        )

        # -------------------
        # State machine
        # -------------------
        # Each bucket's settings, in the definition rather than Lambda environment variables
        # (4 KB in all): its project's (synapse_template.project_settings), then its own
        sources = {
            b["bucket_name"]: {
                **projects[b["bucket_name"]],
                "source_id": b["source_id"],
                "contributor_id": b["contributor_id"],
                "service_account_id": str(b["service_account_id"]),
                "pat_secret_arn": self.pat_secrets[str(b["service_account_id"])].secret_arn,
            }
            for b in buckets
        }
        prepare = tasks.LambdaInvoke(
            self,
            "Prepare",
            lambda_function=self.prepare_fn,
            payload=sfn.TaskInput.from_object(
                {
                    "detail": sfn.JsonPath.entire_payload,
                    "runId": sfn.JsonPath.string_at("$$.Execution.Name"),
                    "executionArn": sfn.JsonPath.string_at("$$.Execution.Id"),
                    "startTime": sfn.JsonPath.string_at("$$.Execution.StartTime"),
                    "sources": sources,
                }
            ),
            payload_response_only=True,
        )

        resolve_storage = tasks.LambdaInvoke(
            self,
            "ResolveStorage",
            lambda_function=self.storage_fn,
            payload_response_only=True,
            result_path="$.storage",
        )
        # The first matching retrier applies: missing setup (no project, or no location on the
        # bucket) fails at once; anything else (Synapse 5xx, throttling) is retried
        resolve_storage.add_retry(errors=["IndexingError"], max_attempts=0)
        resolve_storage.add_retry(
            errors=["States.TaskFailed"],
            interval=cdk.Duration.seconds(5),
            backoff_rate=2.0,
            max_attempts=3,
        )

        wait_for_submitter = tasks.LambdaInvoke(
            self,
            "WaitForSubmitter",
            lambda_function=self.waiter_fn,
            payload_response_only=True,
            result_path="$.submitter",
        )
        wait_for_submitter.add_retry(
            errors=["States.TaskFailed"],
            interval=cdk.Duration.seconds(5),
            backoff_rate=2.0,
            max_attempts=3,
        )

        sync_file = tasks.LambdaInvoke(
            self,
            "SyncFile",
            lambda_function=self.sync_fn,
            payload_response_only=True,
        )
        # A batch fails only when its login fails (Synapse 5xx, throttling) or its Lambda does
        # (timeout, out of memory). Running it again is safe: a file indexed already is unchanged.
        sync_file.add_retry(
            errors=["States.TaskFailed"],
            interval=cdk.Duration.seconds(5),
            backoff_rate=2.0,
            max_attempts=3,
        )

        sync_files = sfn.DistributedMap(
            self,
            "SyncFiles",
            # Prepare's items.json: the files to register, with their MD5 and size. A bucket
            # object, so CDK grants the read; only the key comes from state.
            item_reader=sfn.S3JsonItemReader(
                bucket=self.results_bucket, key=sfn.JsonPath.string_at("$.itemsKey")
            ),
            # CDK passes batch_input through as it is: JsonPath keys are written by hand
            item_batcher=sfn.ItemBatcher(
                max_items_per_batch=sync_config["files_per_batch"],
                batch_input={
                    # On each file's log line and the batch's span
                    "runId.$": "$.runId",
                    "bucket.$": "$.bucket",
                    "prefix.$": "$.prefix",
                    "batchId.$": "$.batchId",
                    "projectId.$": "$.storage.projectId",
                    "dataStorageLocationId.$": "$.storage.dataStorageLocationId",
                    "patSecretArn.$": "$.patSecretArn",
                    "activityId.$": "$.storage.activityId",
                    # Every file's attribution annotations
                    "sourceId.$": "$.sourceId",
                    "contributorId.$": "$.contributorId",
                    "sidecarId.$": "$.sidecarId",
                    "sidecarVersion.$": "$.sidecarVersion",
                    "submittedBy.$": "$.submitter.submittedBy",
                    # The annotations the run owns, which it compares and replaces
                    "annotationKeys.$": "$.annotationKeys",
                    # Each file's annotations must follow it, when the project names one
                    "metadataSchema.$": "$.metadataSchema",
                    # Prepare's span, the parent of each batch's (src/telemetry.py)
                    "traceparent.$": "$.traceparent",
                },
            ),
            max_concurrency=sync_config["max_concurrency"],
            tolerated_failure_percentage=sync_config["tolerated_failure_percentage"],
            # Without a writer, every file's result goes into the state output (256 KiB limit).
            # Finalize reads them from runs/<runId>/map/.
            result_writer_v2=sfn.ResultWriterV2(
                bucket=self.results_bucket,
                prefix=sfn.JsonPath.string_at("$.mapResultsPrefix"),
            ),
            result_path="$.results",
        )
        sync_files.item_processor(sync_file)

        finalize = tasks.LambdaInvoke(
            self,
            "Finalize",
            lambda_function=self.finalize_fn,
            payload_response_only=True,
            result_path="$.finalize",
        )
        finalize.next(
            sfn.Choice(self, "CheckOutcome")
            .when(
                sfn.Condition.string_equals("$.finalize.outcome", "FAILED"),
                # Finalize's why: the execution's cause, in its event and email
                sfn.Fail(self, "Failed", error="SyncFailed", cause_path="$.finalize.cause"),
            )
            .otherwise(sfn.Succeed(self, "Synced"))
        )
        # The error goes to $.error. Prepare has no catch: if it fails, the liveness check frees
        # the lock it may hold.
        resolve_storage.add_catch(finalize, result_path="$.error")
        wait_for_submitter.add_catch(finalize, result_path="$.error")
        sync_files.add_catch(finalize, result_path="$.error")

        definition = prepare.next(
            sfn.Choice(self, "CheckBusy")
            .when(sfn.Condition.boolean_equals("$.busy", True), sfn.Succeed(self, "BatchBusy"))
            .otherwise(
                resolve_storage.next(
                    sfn.Choice(self, "CheckRejected")
                    .when(sfn.Condition.boolean_equals("$.rejected", True), finalize)
                    # ResolveStorage's: another folder has the batchId
                    .when(sfn.Condition.is_present("$.storage.rejection"), finalize)
                    .otherwise(wait_for_submitter.next(sync_files.next(finalize)))
                )
            )
        )

        state_machine_logs = logs.LogGroup(
            self, "SyncStateMachineLogs", retention=logs.RetentionDays.ONE_YEAR
        )
        self.state_machine = sfn.StateMachine(
            self,
            "SyncStateMachine",
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            state_machine_type=sfn.StateMachineType.STANDARD,
            timeout=cdk.Duration.hours(sync_config["run_timeout_hours"]),
            # Every event, for the dashboard's stage timings; no state's input or output
            logs=sfn.LogOptions(
                destination=state_machine_logs,
                level=sfn.LogLevel.ALL,
                include_execution_data=False,
            ),
        )
        # Prepare asks whether a lock's execution is still running. A policy of its own: in
        # Prepare's default policy, the state machine's name would make the function depend on
        # the state machine, which depends on the function.
        iam.Policy(
            self,
            "PrepareDescribeExecution",
            roles=[self.prepare_fn.role],
            statements=[
                iam.PolicyStatement(
                    actions=["states:DescribeExecution"],
                    resources=[
                        f"arn:{self.partition}:states:{self.region}:{self.account}:execution:"
                        f"{self.state_machine.state_machine_name}:*"
                    ],
                )
            ],
        )

        # -------------------
        # EventBridge: sidecar created → start an execution
        # -------------------
        self.rule_dlq = sqs.Queue(
            self, "SidecarRuleDLQ", retention_period=cdk.Duration.days(14), enforce_ssl=True
        )
        sidecar_rule = events.Rule(
            self,
            "SidecarCreatedRule",
            description=f"S3 → Synapse sync: a key ending in {_SIDECAR_SUFFIX} landed",
            event_pattern=events.EventPattern(
                source=["aws.s3"],
                detail_type=["Object Created"],
                detail={
                    "bucket": {"name": bucket_names},
                    "object": {"key": [{"suffix": _SIDECAR_SUFFIX}]},
                },
            ),
            targets=[
                targets.SfnStateMachine(
                    self.state_machine,
                    input=events.RuleTargetInput.from_event_path("$.detail"),
                    dead_letter_queue=self.rule_dlq,
                    retry_attempts=3,
                )
            ],
        )

        # -------------------
        # Who uploaded each sidecar: a trail of sidecar writes only → EventBridge rule →
        # the recorder (submitter.record) → submitters/<bucket>/<key>/<requestID>.json, which
        # WaitForSubmitter reads
        # -------------------
        self.trail_bucket = s3.Bucket(
            self,
            "SidecarTrailBucket",
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.RETAIN,
            lifecycle_rules=[
                s3.LifecycleRule(expiration=cdk.Duration.days(sync_config["trail_retention_days"]))
            ],
        )
        # The L2 adds CloudTrail's bucket policy. No management events: none are selected
        trail = cloudtrail.Trail(
            self,
            "SidecarTrail",
            bucket=self.trail_bucket,
            enable_file_validation=True,
            is_multi_region_trail=False,
            include_global_service_events=False,
        )
        # The L2 has no advanced event selectors, and a trail cannot have both kinds. Conditions
        # on different fields must all hold; a StartsWith <bucket> condition on resources.ARN
        # would be OR'd with the EndsWith and log every write, so the rule picks the buckets.
        cfn_trail = trail.node.default_child
        cfn_trail.add_property_deletion_override("EventSelectors")
        field = cloudtrail.CfnTrail.AdvancedFieldSelectorProperty
        cfn_trail.advanced_event_selectors = [
            cloudtrail.CfnTrail.AdvancedEventSelectorProperty(
                name="Sidecar writes",
                field_selectors=[
                    field(field="eventCategory", equal_to=["Data"]),
                    field(field="resources.type", equal_to=["AWS::S3::Object"]),
                    field(field="resources.ARN", ends_with=[_SIDECAR_SUFFIX]),
                    field(field="eventSource", equal_to=["s3.amazonaws.com"]),
                    field(field="eventName", equal_to=_WRITES),
                    field(field="readOnly", equal_to=["false"]),
                ],
            )
        ]

        self.recorder_fn = lambda_.Function(
            self,
            "SubmitterRecorderFunction",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="submitter.record",
            code=_code("lambda_prepare"),
            environment={**results_env, "SYNAPSE_AWS_ACCOUNT_ID": synapse_aws_account_id},
            timeout=cdk.Duration.seconds(30),
            memory_size=256,
            log_group=logs.LogGroup(
                self, "SubmitterRecorderFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )
        self.recorder_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:PutObject"], resources=[submitters])
        )
        self.submitter_dlq = sqs.Queue(
            self, "SubmitterRuleDLQ", retention_period=cdk.Duration.days(14), enforce_ssl=True
        )
        uploaded_rule = events.Rule(
            self,
            "SidecarUploadedRule",
            description=f"S3 → Synapse sync: who wrote a key ending in {_SIDECAR_SUFFIX}",
            event_pattern=events.EventPattern(
                source=["aws.s3"],
                detail_type=["AWS API Call via CloudTrail"],
                detail={
                    "eventSource": ["s3.amazonaws.com"],
                    "eventName": _WRITES,
                    # A denied write is logged too
                    "errorCode": [{"exists": False}],
                    "requestParameters": {
                        "bucketName": bucket_names,
                        "key": [{"suffix": _SIDECAR_SUFFIX}],
                    },
                },
            ),
            targets=[
                targets.LambdaFunction(
                    self.recorder_fn, dead_letter_queue=self.submitter_dlq, retry_attempts=3
                )
            ],
        )

        # -------------------
        # OpenTelemetry traces to CloudWatch (TELEMETRY, src/telemetry.py), when enabled: every
        # Lambda signs its spans for the region's X-Ray OTLP endpoint, and X-Ray stores them in
        # the aws/spans log group once Transaction Search is on. Transaction Search is a setting
        # of the whole account and region: it applies to every X-Ray trace there, the
        # pipeline's or not.
        # -------------------
        if telemetry and telemetry["enabled"]:
            for stage, function in (
                ("prepare", self.prepare_fn),
                ("resolve-storage", self.storage_fn),
                ("wait-for-submitter", self.waiter_fn),
                ("sync", self.sync_fn),
                ("finalize", self.finalize_fn),
                ("recorder", self.recorder_fn),
            ):
                for name, value in {
                    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": (
                        f"https://xray.{self.region}.amazonaws.com/v1/traces"
                    ),
                    "OTEL_SERVICE_NAME": f"{project_name}-{env_name}-{stage}",
                    "OTEL_RESOURCE_ATTRIBUTES": f"deployment.environment={env_name}",
                    "TELEMETRY_REDACT": ",".join(telemetry.get("redact_attributes", [])),
                }.items():
                    function.add_environment(name, value)
                # The OTLP traces endpoint authorizes each request as PutTraceSegments, which
                # has no resource type
                function.add_to_role_policy(
                    iam.PolicyStatement(actions=["xray:PutTraceSegments"], resources=["*"])
                )
            # Lets X-Ray write spans to aws/spans (and Application Signals' log group), as
            # Transaction Search requires
            spans_policy = logs.CfnResourcePolicy(
                self,
                "TransactionSearchLogsPolicy",
                policy_name=f"{construct_id}-transaction-search",
                policy_document=self.to_json_string(
                    {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Principal": {"Service": "xray.amazonaws.com"},
                                "Action": "logs:PutLogEvents",
                                "Resource": [
                                    f"arn:{self.partition}:logs:{self.region}:{self.account}"
                                    f":log-group:{group}:*"
                                    for group in ("aws/spans", "/aws/application-signals/data")
                                ],
                                "Condition": {
                                    "ArnLike": {
                                        "aws:SourceArn": (
                                            f"arn:{self.partition}:xray:{self.region}"
                                            f":{self.account}:*"
                                        )
                                    },
                                    "StringEquals": {"aws:SourceAccount": self.account},
                                },
                            }
                        ],
                    }
                ),
            )
            # Every span goes to aws/spans; 1% (the free share) is also indexed as X-Ray trace
            # summaries
            search = xray.CfnTransactionSearchConfig(
                self, "TransactionSearch", indexing_percentage=1
            )
            search.node.add_dependency(spans_policy)

        # -------------------
        # Alarms. All email this topic:
        # - each failed sync execution
        # - EventBridge couldn't send that email (SyncFailedRule's FailedInvocations)
        # - EventBridge couldn't start a sync (event in the DLQ); again if still there after 1 hour
        # - a sidecar's CloudTrail event still in its DLQ after 1 hour (the recorder's errors
        #   already email)
        # - any Lambda error, in any stack (added in app.py by LambdaErrorAlarms)
        # -------------------
        self.alarm_topic = sns.Topic(self, "AlarmTopic", enforce_ssl=True)
        # A topic with a policy (EventBridge's, below) loses SNS's default one, which let this
        # account's CloudWatch alarms publish: they need their own statement
        self.alarm_topic.add_to_resource_policy(
            iam.PolicyStatement(
                actions=["sns:Publish"],
                principals=[iam.ServicePrincipal("cloudwatch.amazonaws.com")],
                resources=[self.alarm_topic.topic_arn],
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:*"
                    },
                },
            )
        )
        if alarm_email:
            self.alarm_topic.add_subscription(subs.EmailSubscription(alarm_email))

        execution_arn = events.EventField.from_path("$.detail.executionArn")
        failed_rule = events.Rule(
            self,
            "SyncFailedRule",
            description="Email each failed, timed-out or aborted sync execution",
            event_pattern=events.EventPattern(
                source=["aws.states"],
                detail_type=["Step Functions Execution Status Change"],
                detail={
                    "stateMachineArn": [self.state_machine.state_machine_arn],
                    "status": ["FAILED", "TIMED_OUT", "ABORTED"],
                },
            ),
            targets=[
                targets.SnsTopic(
                    self.alarm_topic,
                    # A JSON object, each field a bare value: EventBridge does not escape a value
                    # it puts inside a quoted string, and the input and the cause are JSON text
                    message=events.RuleTargetInput.from_object(
                        {
                            "execution": "S3 → Synapse sync",
                            # The dashboard's Run ID, and when the execution stopped
                            "runId": events.EventField.from_path("$.detail.name"),
                            "time": events.EventField.from_path("$.time"),
                            "status": events.EventField.from_path("$.detail.status"),
                            "error": events.EventField.from_path("$.detail.error"),
                            "cause": events.EventField.from_path("$.detail.cause"),
                            "input": events.EventField.from_path("$.detail.input"),
                            # An ARN has no quotes
                            "console": f"https://{self.region}.console.aws.amazon.com/states/home"
                            f"?region={self.region}#/v2/executions/details/{execution_arn}",
                        }
                    ),
                )
            ],
        )
        dlq_alarm = cw.Alarm(
            self,
            "SidecarRuleDLQAlarm",
            metric=self.rule_dlq.metric_approximate_number_of_messages_visible(
                period=cdk.Duration.minutes(5)
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            alarm_description="EventBridge failed to start an S3 → Synapse sync execution",
        )
        dlq_alarm.add_alarm_action(cw_actions.SnsAction(self.alarm_topic))
        email_alarm = cw.Alarm(
            self,
            "SyncFailedRuleAlarm",
            metric=cw.Metric(
                namespace="AWS/Events",
                metric_name="FailedInvocations",
                dimensions_map={"RuleName": failed_rule.rule_name},
                statistic="Sum",
                period=cdk.Duration.minutes(5),
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            alarm_description="EventBridge failed to email a failed S3 → Synapse sync execution",
        )
        email_alarm.add_alarm_action(cw_actions.SnsAction(self.alarm_topic))
        alarms = [
            dlq_alarm,
            email_alarm,
            dlq_age_alarm(
                self, "SidecarRuleDLQAgeAlarm", self.rule_dlq, "A sidecar event", self.alarm_topic
            ),
            dlq_age_alarm(
                self,
                "SubmitterRuleDLQAgeAlarm",
                self.submitter_dlq,
                "A sidecar's CloudTrail event",
                self.alarm_topic,
            ),
        ]

        # -------------------
        # The dashboard's run explorer (src/lambda_explorer/), a CloudWatch custom widget's
        # Lambda. Read-only: the state machine's executions and their histories, runs/ in the
        # results bucket, and Logs Insights queries of the pipeline's own log groups
        # -------------------
        spans = bool(telemetry and telemetry["enabled"])
        # The Lambdas whose lines name a run: all but the recorder, which runs before it
        run_logs = [
            fn.log_group.log_group_name
            for fn in (self.prepare_fn, self.storage_fn, self.waiter_fn, self.sync_fn)
        ] + [self.finalize_fn.log_group.log_group_name]
        queried = [*run_logs, state_machine_logs.log_group_name, *(["aws/spans"] if spans else [])]
        self.explorer_fn = lambda_.Function(
            self,
            "ExplorerFunction",
            # The prefix CloudWatch recommends for a custom widget's function
            function_name=f"customWidget-{construct_id}-explorer",
            runtime=_RUNTIME,
            architecture=_ARCH,
            handler="explorer.handler",
            code=lambda_.Code.from_asset(_explorer_bundle()),
            environment={
                "STATE_MACHINE_ARN": self.state_machine.state_machine_arn,
                "RESULTS_BUCKET": self.results_bucket.bucket_name,
                "FINALIZE_LOG_GROUP": self.finalize_fn.log_group.log_group_name,
                "SYNC_LOG_GROUP": self.sync_fn.log_group.log_group_name,
                "RUN_LOG_GROUPS": ",".join(run_logs),
                "STATE_MACHINE_LOG_GROUP": state_machine_logs.log_group_name,
                "SPANS_LOG_GROUP": "aws/spans" if spans else "",
            },
            # The widget's call: its Logs Insights queries are stopped after 40 s
            timeout=cdk.Duration.seconds(60),
            memory_size=512,
            log_group=logs.LogGroup(
                self, "ExplorerFunctionLogs", retention=logs.RetentionDays.ONE_YEAR
            ),
        )
        self.explorer_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:GetObject"], resources=[runs])
        )
        # So that a run without outcome.json reads as 404 NoSuchKey, not 403
        self.explorer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"], resources=[self.results_bucket.bucket_arn]
            )
        )
        self.explorer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["states:ListExecutions"],
                resources=[self.state_machine.state_machine_arn],
            )
        )
        self.explorer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["states:DescribeExecution", "states:GetExecutionHistory"],
                resources=[
                    f"arn:{self.partition}:states:{self.region}:{self.account}:execution:"
                    f"{self.state_machine.state_machine_name}:*"
                ],
            )
        )
        log_group = f"arn:{self.partition}:logs:{self.region}:{self.account}:log-group:"
        self.explorer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["logs:StartQuery", "logs:GetQueryResults"],
                resources=[f"{log_group}{name}{end}" for name in queried for end in ("", ":*")],
            )
        )
        # StopQuery has no resource type: only its query's ID, which StartQuery returned
        self.explorer_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["logs:StopQuery"], resources=["*"])
        )

        # A CloudWatch dashboard of every run, then the run explorer
        add_dashboard(
            self,
            functions={
                "Prepare": self.prepare_fn,
                "ResolveStorage": self.storage_fn,
                "WaitForSubmitter": self.waiter_fn,
                "Sync": self.sync_fn,
                "Finalize": self.finalize_fn,
                "SubmitterRecorder": self.recorder_fn,
                "Explorer": self.explorer_fn,
            },
            state_machine=self.state_machine,
            state_machine_logs=state_machine_logs,
            queues={"Sidecar rule DLQ": self.rule_dlq, "Submitter rule DLQ": self.submitter_dlq},
            rules={
                "Sidecar rule": sidecar_rule,
                "Submitter rule": uploaded_rule,
                "Failure email rule": failed_rule,
            },
            alarms=alarms,
            metrics_namespace=f"{project_name}/Intake",
            environment=env_name,
            wait_seconds=wait_seconds,
            max_concurrency=sync_config["max_concurrency"],
            explorer=self.explorer_fn,
        )

        cdk.CfnOutput(self, "SyncStateMachineArn", value=self.state_machine.state_machine_arn)
        # Read by the deploy workflow, which sets each from SYNAPSE_AUTH_TOKEN_<id>
        for account, secret in self.pat_secrets.items():
            cdk.CfnOutput(self, f"SynapsePatSecretArn{account}", value=secret.secret_arn)
        cdk.CfnOutput(self, "ResultsBucketName", value=self.results_bucket.bucket_name)
        cdk.CfnOutput(self, "SidecarTrailBucketName", value=self.trail_bucket.bucket_name)
