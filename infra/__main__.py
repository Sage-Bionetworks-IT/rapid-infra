"""
rapid-infra's AWS resources: one Pulumi stack per environment, named after it, configured by
config/aws/{env}.yaml, and run with an AWS role, never with a Synapse credential.
infra/deploy.sh runs it with its state in s3://rapid-{env}-pulumi-state-{account}/aws
(infra/state.yaml), then applies each service account's Synapse projects (infra/projects.py).

Every environment gets each provider's bucket and its owner.txt, the replica every bucket
replicates to, and the audit trail of the buckets' objects. Every bucket is hardened and
replicated (storage.py), except the audit bucket, which is locked instead, as Vanta's AWS tests
require.
"""

import sys
from pathlib import Path

import pulumi
import pulumi_aws as aws

from storage import Replication, audit_trail, provider_bucket

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.synapse_template import ids  # noqa: E402
from src.utils import load_context_config  # noqa: E402

REPLICA_REGION = "us-west-2"

env = pulumi.get_stack()
config = load_context_config(env, config_dir=str(ROOT / "config/aws"))
account = aws.get_caller_identity().account_id
region = aws.get_region().region
if config.get("AWS_ACCOUNT") and account != config["AWS_ACCOUNT"]:
    raise ValueError(f"{env} deploys to account {config['AWS_ACCOUNT']}, not {account}")
# What every resource name but a provider bucket's starts with, as in infra/state.yaml
prefix = f"rapid-{env}"
tags = {**(config.get("TAGS") or {}), "Environment": env, "ManagedBy": "pulumi:rapid-infra"}
# Every bucket can hold a contributor's data or a copy of it
data_tags = {**tags, **(config.get("DATA_STORE_TAGS") or {})}
buckets = config.get("BUCKETS") or []

replica = f"{prefix}-replica-{account}"
replication = Replication(prefix, replica, REPLICA_REGION, data_tags)
state_bucket = f"{prefix}-pulumi-state-{account}"
replication.add("state", state_bucket, f"arn:aws:s3:::{state_bucket}", depends_on=[])
providers = {}
for b in buckets:
    owners = [str(o) for o in ids(b.get("synapse_owners") or {})]
    # The storage location's creator must be in owner.txt, and only the creator may register
    # file handles in it
    if b["service_account_id"] not in owners:
        owners.append(b["service_account_id"])
    providers[b["bucket_name"]] = provider_bucket(
        f"bucket-{b['bucket_name']}",
        b["bucket_name"],
        synapse_accounts=config["SYNAPSE"]["aws_account_ids"],
        owners=owners,
        replication=replication,
        tags=data_tags,
    )

if providers:
    audit = config["AUDIT"]
    audit_bucket = audit_trail(
        prefix,
        account,
        region,
        # The replica holds a copy of every provider bucket's objects
        [*providers, replica],
        object_lock_mode=audit["object_lock_mode"],
        retention_days=audit["retention_days"],
        tags=data_tags,
    )
    pulumi.export("auditBucket", audit_bucket.bucket)

pulumi.export("providerBuckets", list(providers))
pulumi.export("replicaBucket", replication.bucket.bucket)
