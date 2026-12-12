"""
S3 buckets. secure_bucket() gives every bucket this program makes what Vanta's AWS tests and the
RAPID boundary ask of a bucket: Block Public Access, owner-enforced objects (no ACLs), HTTPS only,
encryption at rest, versioning, and replication to the replica bucket in another region.

provider_bucket() is a provider's bucket, usable as a Synapse external storage location
(https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html):

- Synapse's AWS accounts (one per Synapse stack the environment uses) may list the bucket and
  read and write objects, as Synapse needs for uploads, downloads and STS credentials
  (ReadAccess, WriteAccess).
- Synapse STS sessions (upload credentials, which Synapse issues for the whole bucket with read,
  list, write and delete) get only what uploading needs:
    - DenyStsRead: no s3:GetObject* on any object
    - DenyStsDelete: no s3:DeleteObject* on any object
    - DenyStsOverwrite: an object is created only with If-None-Match: *, so no upload replaces
      an object. Sidecars are no exception: a sidecar goes to the project's submissions folder
      through Synapse, never to the bucket
- DenySynapseOwnerFileWrite: no one in Synapse's accounts, STS sessions included, writes or
  deletes a key ending in owner.txt, at the root or under any prefix. Otherwise an STS session
  could write <prefix>/owner.txt naming its user, make its own storage location on that prefix
  and register (and so download) any key in the bucket.
- owner.txt at the root lists the principals who may create a storage location on the bucket,
  always including the bucket's data manager, who must be the location's creator.
- CORS for browser uploads from synapse.org.
"""

import pulumi
import pulumi_aws as aws

from functions import assume_role_policy, policy_document

# aws:userid of a Synapse STS session: "<role ID>:<session name>", the session name being
# sts-<user ID>-<entity ID> (Synapse's StsManagerImpl). Only the session name is matched: Synapse
# creates its temporary-credentials role per release, under a generated name and ID
STS_SESSION_USERID = "*:sts-*"


def _tls_only(arn: pulumi.Output) -> dict:
    return {
        "Sid": "DenyInsecureTransport",
        "Effect": "Deny",
        "Principal": {"AWS": "*"},
        "Action": "s3:*",
        "Resource": [arn, arn.apply(lambda a: f"{a}/*")],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }


class Replication:
    """The replica bucket in another region and the role S3 replicates with."""

    def __init__(self, prefix: str, bucket_name: str, region: str, tags: dict):
        self.bucket = aws.s3.Bucket(
            "replica",
            bucket=bucket_name,
            region=region,
            tags=tags,
            opts=pulumi.ResourceOptions(retain_on_delete=True),
        )
        self.versioning, _ = _harden("replica", self.bucket, region, statements=[], tags=tags)
        self.role = aws.iam.Role(
            "replication-role",
            name=f"{prefix}-replication",
            assume_role_policy=assume_role_policy("s3.amazonaws.com"),
            tags=tags,
        )
        self.sources: list[pulumi.Output] = []

    def add(
        self,
        label: str,
        bucket_name: pulumi.Input[str],
        bucket_arn: pulumi.Input[str],
        depends_on: list,
    ):
        """Replicate every object of a versioned source bucket to the replica."""
        arn = pulumi.Output.from_input(bucket_arn)
        aws.iam.RolePolicy(
            f"{label}-replication-policy",
            role=self.role.id,
            policy=policy_document(
                [
                    {
                        "Effect": "Allow",
                        "Action": ["s3:GetReplicationConfiguration", "s3:ListBucket"],
                        "Resource": arn,
                    },
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObjectVersionForReplication",
                            "s3:GetObjectVersionAcl",
                            "s3:GetObjectVersionTagging",
                        ],
                        "Resource": arn.apply(lambda a: f"{a}/*"),
                    },
                    {
                        "Effect": "Allow",
                        "Action": ["s3:ReplicateObject", "s3:ReplicateTags"],
                        "Resource": self.bucket.arn.apply(lambda a: f"{a}/*"),
                    },
                ]
            ),
        )
        # ponytail: one replica for every bucket, so keys must not collide across sources (the
        # provider bucket's <sourceId>/ and owner.txt, results' runs/ and locks/, state's
        # .pulumi/); give each provider bucket its own replica when a second one lands
        aws.s3.BucketReplicationConfig(
            f"{label}-replication",
            bucket=bucket_name,
            role=self.role.arn,
            rules=[
                {
                    "id": "everything-to-replica",
                    "status": "Enabled",
                    "filter": {},
                    "delete_marker_replication": {"status": "Disabled"},
                    "destination": {"bucket": self.bucket.arn, "storage_class": "STANDARD_IA"},
                }
            ],
            # S3 replicates only between versioned buckets
            opts=pulumi.ResourceOptions(depends_on=[*depends_on, self.versioning]),
        )


def _harden(label: str, bucket: aws.s3.Bucket, region: str | None, statements: list, tags):
    """Block Public Access, owner-enforced objects, HTTPS only, SSE-S3, versioning."""
    regional = {"region": region} if region else {}
    access = aws.s3.BucketPublicAccessBlock(
        f"{label}-public-access-block",
        bucket=bucket.id,
        block_public_acls=True,
        block_public_policy=True,
        ignore_public_acls=True,
        restrict_public_buckets=True,
        **regional,
    )
    aws.s3.BucketOwnershipControls(
        f"{label}-ownership",
        bucket=bucket.id,
        rule={"object_ownership": "BucketOwnerEnforced"},
        **regional,
    )
    # SSE-S3, not SSE-KMS: Synapse's account signs the uploads and downloads of a provider bucket
    # and has no grant on this account's keys (README "SSE-KMS")
    aws.s3.BucketServerSideEncryptionConfiguration(
        f"{label}-encryption",
        bucket=bucket.id,
        rules=[{"apply_server_side_encryption_by_default": {"sse_algorithm": "AES256"}}],
        **regional,
    )
    versioning = aws.s3.BucketVersioning(
        f"{label}-versioning",
        bucket=bucket.id,
        versioning_configuration={"status": "Enabled"},
        **regional,
    )
    policy = aws.s3.BucketPolicy(
        f"{label}-policy",
        bucket=bucket.id,
        policy=policy_document([_tls_only(bucket.arn), *statements]),
        opts=pulumi.ResourceOptions(depends_on=[access]),
        **regional,
    )
    return versioning, policy


def secure_bucket(
    label: str,
    bucket_name: str,
    *,
    replication: Replication,
    tags: dict,
    statements=lambda arn: [],
    lifecycle_rules=None,
    retain=False,
):
    """A bucket in the program's region, hardened by _harden() and replicated."""
    bucket = aws.s3.Bucket(
        label, bucket=bucket_name, tags=tags, opts=pulumi.ResourceOptions(retain_on_delete=retain)
    )
    versioning, policy = _harden(label, bucket, None, statements(bucket.arn), tags)
    if lifecycle_rules:
        aws.s3.BucketLifecycleConfiguration(
            f"{label}-lifecycle",
            bucket=bucket.id,
            rules=lifecycle_rules,
            opts=pulumi.ResourceOptions(depends_on=[versioning]),
        )
    replication.add(label, bucket.id, bucket.arn, depends_on=[versioning])
    return bucket, policy


def provider_bucket(
    label: str,
    config: dict,
    *,
    synapse_accounts: list[str],
    owners: list[str],
    replication: Replication,
    tags: dict,
) -> aws.s3.Bucket:
    """A provider's bucket, as the module docstring describes; owners go in owner.txt."""

    def statements(arn):
        objects = arn.apply(lambda a: f"{a}/*")
        synapse = {"AWS": [f"arn:aws:iam::{account}:root" for account in synapse_accounts]}
        sts_sessions = {
            "StringEquals": {"aws:PrincipalAccount": synapse_accounts},
            "StringLike": {"aws:userid": STS_SESSION_USERID},
        }
        anyone = {"AWS": "*"}
        return [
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
            # s3:GetObject* also covers HeadObject
            {
                "Sid": "DenyStsRead",
                "Effect": "Deny",
                "Principal": anyone,
                "Action": "s3:GetObject*",
                "Resource": objects,
                "Condition": sts_sessions,
            },
            # Also the delete marker a DeleteObject would add to a versioned bucket.
            # AbortMultipartUpload deletes no object and stays allowed
            {
                "Sid": "DenyStsDelete",
                "Effect": "Deny",
                "Principal": anyone,
                "Action": "s3:DeleteObject*",
                "Resource": objects,
                "Condition": sts_sessions,
            },
            # Every write that creates an object must send If-None-Match: *, so S3 refuses it
            # where the key exists (412). CreateMultipartUpload and UploadPart take no such
            # header and are exempt
            {
                "Sid": "DenyStsOverwrite",
                "Effect": "Deny",
                "Principal": anyone,
                "Action": "s3:PutObject",
                "Resource": objects,
                "Condition": {
                    **sts_sessions,
                    "Null": {"s3:if-none-match": "true"},
                    "Bool": {"s3:ObjectCreationOperation": "true"},
                },
            },
            # s3:PutObject also authorizes multipart uploads and copies to the key
            {
                "Sid": "DenySynapseOwnerFileWrite",
                "Effect": "Deny",
                "Principal": anyone,
                "Action": ["s3:PutObject*", "s3:DeleteObject*"],
                "Resource": arn.apply(lambda a: f"{a}/*owner.txt"),
                "Condition": {"StringEquals": {"aws:PrincipalAccount": synapse_accounts}},
            },
        ]

    bucket, policy = secure_bucket(
        label,
        config["bucket_name"],
        replication=replication,
        tags=tags,
        statements=statements,
        retain=True,
    )
    aws.s3.BucketCorsConfiguration(
        f"{label}-cors",
        bucket=bucket.id,
        cors_rules=[
            {
                "id": "SynapseCORSRule",
                "allowed_headers": ["*"],
                "allowed_origins": ["*"],
                "allowed_methods": ["GET", "POST", "PUT", "HEAD"],
                "max_age_seconds": 3000,
            }
        ],
    )
    # After the bucket policy, which keeps Synapse's account from writing it
    aws.s3.BucketObjectv2(
        f"{label}-owner-txt",
        bucket=bucket.id,
        key="owner.txt",
        content=",".join(owners),
        content_type="text/plain",
        opts=pulumi.ResourceOptions(depends_on=[policy]),
    )
    return bucket
