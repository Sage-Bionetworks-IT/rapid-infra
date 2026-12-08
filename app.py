import os

import aws_cdk as cdk

from src.alarms import LambdaErrorAlarms
from src.synapse_bucket_stack import SynapseBucketStack
from src.sync_pipeline_stack import SyncPipelineStack
from src.synapse_template import load_template, project_settings
from src.utils import load_context_config

cdk_app = cdk.App()
env_name = cdk_app.node.try_get_context("env") or "dev"
config = load_context_config(env_name=env_name)
STACK_NAME_PREFIX = f"{config['PROJECT_NAME']}-{env_name}"

# From active credentials (OIDC in CI, AWS profile locally), unless the config pins an account:
# then credentials for any other account fail the deploy instead of deploying there
env = cdk.Environment(
    account=str(config.get("AWS_ACCOUNT") or os.environ.get("CDK_DEFAULT_ACCOUNT") or "") or None,
    region=os.environ.get("CDK_DEFAULT_REGION", "us-east-1"),
)

for key, value in (config.get("TAGS") or {}).items():
    cdk.Tags.of(cdk_app).add(key, value)

buckets = config.get("BUCKETS") or []

# One stack per data provider bucket, so each can be added or retired on its own
for bucket in buckets:
    SynapseBucketStack(
        scope=cdk_app,
        construct_id=f"{STACK_NAME_PREFIX}-bucket-{bucket['bucket_name']}",
        bucket_config=bucket,
        synapse_aws_account_id=config["SYNAPSE"]["aws_account_id"],
        data_store_tags=config.get("DATA_STORE_TAGS"),
        env=env,
    )

# One pipeline for all buckets. It refers to them by name (from config), not by cross-stack
# reference, so bucket stacks come and go without export/import ordering.
alarm_topic = None
if buckets:
    pipeline_stack = SyncPipelineStack(
        scope=cdk_app,
        construct_id=f"{STACK_NAME_PREFIX}-pipeline",
        buckets=buckets,
        projects=project_settings(load_template(f"config/synapse/{env_name}.yaml"), buckets),
        sync_config=config["SYNC"],
        synapse_aws_account_id=config["SYNAPSE"]["aws_account_id"],
        alarm_email=config.get("ALARM_EMAIL") or "",
        telemetry=config.get("TELEMETRY"),
        project_name=config["PROJECT_NAME"],
        env_name=env_name,
        env=env,
    )
    alarm_topic = pipeline_stack.alarm_topic

# Add an Errors alarm to every Lambda function in every stack (required by Vanta).
# The alarms email the pipeline's SNS topic. Bucket stacks import that topic, but the pipeline
# doesn't depend on them, so bucket stacks can still be deleted freely.
cdk.Aspects.of(cdk_app).add(
    LambdaErrorAlarms(
        errors_per_5_minutes=(config.get("LAMBDA_ERROR_ALARMS") or {}).get(
            "errors_per_5_minutes", 1
        ),
        alarm_topic=alarm_topic,
    )
)

cdk_app.synth()
