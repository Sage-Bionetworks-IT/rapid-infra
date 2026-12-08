import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import custom_resources as cr
from constructs import Construct

# aws:userid of a Synapse STS session: "<role ID>:<session name>", the session name being
# sts-<user ID>-<entity ID> (Synapse's StsManagerImpl). The pattern matches only the session
# name because Synapse creates its temporary-credentials role per release, under a generated name
# and ID
STS_SESSION_USERID = "*:sts-*"


class SynapseBucketStack(cdk.Stack):
    """
    One S3 bucket usable as a Synapse external storage location
    (https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html).

    The CDK form of s3-synapse-sync's s3-synapse-sync-bucket.j2, minus its Lambda notification
    wiring: the bucket sends every event to EventBridge, and the sync pipeline's rule picks out
    sidecar uploads, so the stack deploys in one pass where the template needs two.

    - Bucket policy: Synapse's AWS account may list the bucket and read/write objects, as
      Synapse needs for uploads/downloads through Synapse clients
    - Synapse STS sessions (upload credentials, which Synapse issues for the whole
      bucket with read, list, write and delete) get only what uploading needs:
      - DenyStsRead: no s3:GetObject* on any object. STS sessions never read data; Synapse's own
        sessions (downloads, workers) are not STS sessions, so they are unaffected
      - DenyStsDelete: no s3:DeleteObject* on any object
      - DenyStsOverwrite: an object is created only with If-None-Match: *, so no upload replaces
        an object, except a sidecar sent again to resume its batch
    - Versioned, so every version of every object is kept
    - Synapse's whole AWS account, STS sessions included:
      - DenySynapseOwnerFileWrite: no s3:PutObject* or s3:DeleteObject* on a key ending in
        owner.txt, at the root or under any prefix. Synapse never needs to write or delete an
        owner.txt; this stack writes the root one as this account
    - owner.txt at the root, listing the Synapse users/teams allowed to create a storage
      location on the bucket (always including the bucket's service account)
    - CORS for browser uploads from synapse.org
    - The bucket is retained when the stack is deleted
    - `data_store_tags` (config DATA_STORE_TAGS) on the bucket, e.g. Vanta's data classification

    The bucket's Synapse project (config/synapse/{env}.yaml) is set up from this stack's outputs
    by tools/setup_synapse_projects.py, which CI runs after every deploy. Never create the project
    by hand: a new project uploads to Synapse's default storage.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        bucket_config: dict,
        synapse_aws_account_id: str,
        data_store_tags: dict | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.bucket = s3.Bucket(
            self,
            "Bucket",
            bucket_name=bucket_config["bucket_name"],
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            enforce_ssl=True,
            versioned=True,
            removal_policy=cdk.RemovalPolicy.RETAIN,
            cors=[
                s3.CorsRule(
                    id="SynapseCORSRule",
                    allowed_headers=["*"],
                    allowed_origins=["*"],
                    allowed_methods=[
                        s3.HttpMethods.GET,
                        s3.HttpMethods.POST,
                        s3.HttpMethods.PUT,
                        s3.HttpMethods.HEAD,
                    ],
                    max_age=3000,
                )
            ],
        )
        for key, value in (data_store_tags or {}).items():
            cdk.Tags.of(self.bucket).add(key, value)

        # Every S3 event goes to EventBridge, where the pipeline's rule picks out sidecars. Set on
        # the CloudFormation resource: `event_bridge_enabled=True` would add a custom-resource
        # Lambda to do the same thing.
        self.bucket.node.default_child.notification_configuration = (
            s3.CfnBucket.NotificationConfigurationProperty(
                event_bridge_configuration=s3.CfnBucket.EventBridgeConfigurationProperty(
                    event_bridge_enabled=True
                )
            )
        )

        synapse = iam.AccountPrincipal(synapse_aws_account_id)
        self.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="ReadAccess",
                principals=[synapse],
                actions=["s3:ListBucket*", "s3:GetBucketLocation"],
                resources=[self.bucket.bucket_arn],
            )
        )
        self.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="WriteAccess",
                principals=[synapse],
                actions=["s3:*Object*", "s3:*MultipartUpload*"],
                resources=[self.bucket.arn_for_objects("*")],
            )
        )

        sts_sessions = {
            "StringEquals": {"aws:PrincipalAccount": synapse_aws_account_id},
            "StringLike": {"aws:userid": STS_SESSION_USERID},
        }
        # s3:GetObject* also covers HeadObject
        self.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyStsRead",
                effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],
                actions=["s3:GetObject*"],
                resources=[self.bucket.arn_for_objects("*")],
                conditions=sts_sessions,
            )
        )
        # Covers DeleteObjectVersion, which Synapse's session policy does not grant anyway, and
        # the delete marker a DeleteObject would add to a versioned bucket. AbortMultipartUpload
        # deletes no object and stays allowed
        self.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyStsDelete",
                effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],
                actions=["s3:DeleteObject*"],
                resources=[self.bucket.arn_for_objects("*")],
                conditions=sts_sessions,
            )
        )
        # Every write that creates an object (PutObject, CompleteMultipartUpload, CopyObject)
        # must send If-None-Match: *, so S3 refuses it where the key exists (412).
        # CreateMultipartUpload and UploadPart take no such header and are exempt. A sidecar may
        # be sent again to resume its batch; Prepare rejects one whose bytes changed
        # (https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html)
        self.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenyStsOverwrite",
                effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],
                actions=["s3:PutObject"],
                not_resources=[self.bucket.arn_for_objects("*_sidecar.json")],
                conditions={
                    **sts_sessions,
                    "Null": {"s3:if-none-match": "true"},
                    "Bool": {"s3:ObjectCreationOperation": "true"},
                },
            )
        )
        synapse_account = {"StringEquals": {"aws:PrincipalAccount": synapse_aws_account_id}}
        # Synapse never needs to write or delete an owner.txt. s3:PutObject also authorizes
        # multipart uploads and copies to the key.
        self.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="DenySynapseOwnerFileWrite",
                effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],
                actions=["s3:PutObject*", "s3:DeleteObject*"],
                resources=[self.bucket.arn_for_objects("*owner.txt")],
                conditions=synapse_account,
            )
        )

        # owner.txt proves bucket ownership to Synapse when a storage location is created. The
        # creator must be listed, and only the storage location's creator may create file
        # handles in it, so the bucket's service account is always included.
        service_account_id = str(bucket_config["service_account_id"])
        synapse_owners = bucket_config.get("synapse_owners", {})
        owners = [
            str(o) for o in synapse_owners.get("team_ids", []) + synapse_owners.get("user_ids", [])
        ]
        if service_account_id not in owners:
            owners.append(service_account_id)
        put_owner_file = cr.AwsSdkCall(
            service="S3",
            action="putObject",
            parameters={
                "Bucket": self.bucket.bucket_name,
                "Key": "owner.txt",
                "Body": ",".join(owners),
                "ContentType": "text/plain",
            },
            # The ID holds the owner list, so a new list replaces the resource and rewrites the file
            physical_resource_id=cr.PhysicalResourceId.of(f"owner.txt:{','.join(owners)}"),
        )
        owner_file = cr.AwsCustomResource(
            self,
            "SynapseOwnerFile",
            on_create=put_owner_file,
            on_update=put_owner_file,
            policy=cr.AwsCustomResourcePolicy.from_sdk_calls(
                resources=[self.bucket.arn_for_objects("owner.txt")]
            ),
            install_latest_aws_sdk=False,
        )
        # Write owner.txt after the bucket policy exists; enforce_ssl always creates that policy
        owner_file.node.add_dependency(self.bucket.policy)

        cdk.CfnOutput(self, "BucketName", value=self.bucket.bucket_name)
        cdk.CfnOutput(self, "BucketArn", value=self.bucket.bucket_arn)
        # Read by tools/setup_synapse_projects.py (from the CDK outputs), which must run as this user
        cdk.CfnOutput(self, "SynapseServiceAccountId", value=service_account_id)
        # Read by tools/setup_synapse_projects.py, for the rddc-sidecar command in the upload
        # task's instructions: a sidecar must name the bucket's sourceId and contributorId
        cdk.CfnOutput(self, "SourceId", value=bucket_config["source_id"])
        cdk.CfnOutput(self, "ContributorId", value=bucket_config["contributor_id"])
