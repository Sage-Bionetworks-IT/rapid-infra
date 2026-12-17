# The provider bucket, usable as a Synapse external storage location
# (https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html):
#
# - Synapse's AWS accounts (one per Synapse stack the environment uses) may list the bucket and
#   read and write objects, as Synapse needs for uploads, downloads and STS credentials
#   (ReadAccess, WriteAccess).
# - Synapse STS sessions (upload credentials, which Synapse issues for the whole bucket with read,
#   list, write and delete) get only what uploading needs:
#     - DenyStsRead: no s3:GetObject* on any object
#     - DenyStsDelete: no s3:DeleteObject* on any object
#     - DenyStsOverwrite: an object is created only with If-None-Match: *, so no upload replaces
#       an object
# - DenySynapseOwnerFileWrite: no one in Synapse's accounts, STS sessions included, writes or
#   deletes owner.txt or <prefix>/owner.txt, the keys Synapse reads a storage location's owners
#   from. Otherwise an STS session could write <prefix>/owner.txt naming its user, make its own
#   storage location on that prefix and register (and so download) any key in the bucket.
# - owner.txt at the root lists the principals who may create a storage location on the bucket,
#   always including the bucket's service account, who must be the location's creator.
# - The sync pipeline (infra/aws/modules/sync-pipeline) reads the bucket's sidecars as Prepare
#   (SyncPipelineReadSidecars), reads its objects as Sync (SyncPipelineReadObjects) and lists it
#   as a run (SyncPipelineList). infra/aws makes those roles and applies first: S3 refuses a
#   policy that names a role that does not exist.
# - The bucket sends its S3 events to EventBridge, where its sidecar rule (infra/aws) picks out
#   sidecars.
# - CORS for browser uploads (any origin).
#
# A bucket that config drops is no longer planned (src/projects.py), so it keeps its data, its
# hardening, its CORS and its owner.txt.

locals {
  synapse = { AWS = [for account in var.synapse_aws_account_ids : "arn:aws:iam::${account}:root"] }
  # aws:userid of a Synapse STS session is "<role ID>:<session name>", the session name being
  # sts-<user ID>-<entity ID> (Synapse's StsManagerImpl). Only the session name is matched:
  # Synapse creates its temporary-credentials role per release, under a generated name and ID
  sts_sessions = {
    StringEquals = { "aws:PrincipalAccount" = var.synapse_aws_account_ids }
    StringLike   = { "aws:userid" = "*:sts-*" }
  }
  # The sync pipeline's run role; its functions' roles add -prepare and -file
  pipeline_role = "arn:aws:iam::${var.aws_account}:role/rapid-${var.env}-sync"
}

module "provider_bucket" {
  source = "../aws/modules/hardened-bucket"

  name = var.bucket
  tags = var.data_store_tags
  # A synapse-in-a-box sandbox's one AWS account is both Synapse's and the deploy's, so
  # DenySynapseOwnerFileWrite would also deny the deploy its owner.txt
  statements = [
    for s in local.statements : s if !(var.synapse_in_a_box && s.Sid == "DenySynapseOwnerFileWrite")
  ]
}

locals {
  statements = [
    {
      Sid       = "ReadAccess"
      Effect    = "Allow"
      Principal = local.synapse
      Action    = ["s3:ListBucket*", "s3:GetBucketLocation"]
      Resource  = "arn:aws:s3:::${var.bucket}"
    },
    {
      Sid       = "WriteAccess"
      Effect    = "Allow"
      Principal = local.synapse
      Action    = ["s3:*Object*", "s3:*MultipartUpload*"]
      Resource  = "arn:aws:s3:::${var.bucket}/*"
    },
    # s3:GetObject* also covers HeadObject
    {
      Sid       = "DenyStsRead"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = "s3:GetObject*"
      Resource  = "arn:aws:s3:::${var.bucket}/*"
      Condition = local.sts_sessions
    },
    # Denies too the delete marker a DeleteObject adds to a versioned bucket.
    # AbortMultipartUpload deletes no object and stays allowed
    {
      Sid       = "DenyStsDelete"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = "s3:DeleteObject*"
      Resource  = "arn:aws:s3:::${var.bucket}/*"
      Condition = local.sts_sessions
    },
    # Every write that creates an object must send If-None-Match: *, so S3 refuses it where the
    # key exists (412). CreateMultipartUpload and UploadPart take no such header and are exempt,
    # but on a synapse-in-a-box sandbox, whose AWS emulator refuses s3:ObjectCreationOperation:
    # there an STS session uploads no object in parts
    {
      Sid       = "DenyStsOverwrite"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = "s3:PutObject"
      Resource  = "arn:aws:s3:::${var.bucket}/*"
      Condition = merge(
        local.sts_sessions,
        { Null = { "s3:if-none-match" = "true" } },
        var.synapse_in_a_box ? {} : { Bool = { "s3:ObjectCreationOperation" = "true" } },
      )
    },
    # s3:PutObject also authorizes multipart uploads and copies to the key
    {
      Sid       = "DenySynapseOwnerFileWrite"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["s3:PutObject*", "s3:DeleteObject*"]
      Resource  = ["arn:aws:s3:::${var.bucket}/owner.txt", "arn:aws:s3:::${var.bucket}/*/owner.txt"]
      Condition = { StringEquals = { "aws:PrincipalAccount" = var.synapse_aws_account_ids } }
    },
    # Only sidecars, in a folder
    {
      Sid       = "SyncPipelineReadSidecars"
      Effect    = "Allow"
      Principal = { AWS = "${local.pipeline_role}-prepare" }
      Action    = "s3:GetObject"
      Resource  = "arn:aws:s3:::${var.bucket}/*/${var.sidecar_filename}"
    },
    # A file's MD5, when its ETag is not one, is read from the object
    {
      Sid       = "SyncPipelineReadObjects"
      Effect    = "Allow"
      Principal = { AWS = "${local.pipeline_role}-file" }
      Action    = "s3:GetObject"
      Resource  = "arn:aws:s3:::${var.bucket}/*"
    },
    # A run's Distributed Map lists the sidecar's folder
    {
      Sid       = "SyncPipelineList"
      Effect    = "Allow"
      Principal = { AWS = local.pipeline_role }
      Action    = "s3:ListBucket"
      Resource  = "arn:aws:s3:::${var.bucket}"
    },
  ]
}

# Every S3 event goes to EventBridge, where the bucket's sidecar rule picks out sidecars
resource "aws_s3_bucket_notification" "this" {
  bucket      = module.provider_bucket.bucket
  eventbridge = true

  lifecycle {
    destroy = false
  }
}

resource "aws_s3_bucket_cors_configuration" "this" {
  bucket = module.provider_bucket.bucket
  cors_rule {
    id              = "SynapseCORSRule"
    allowed_headers = ["*"]
    allowed_origins = ["*"]
    allowed_methods = ["GET", "POST", "PUT", "HEAD"]
    max_age_seconds = 3000
  }

  lifecycle {
    destroy = false
  }
}

# The storage location's creator must be in owner.txt, and only the creator may register file
# handles in it, so the bucket's service account is always listed
resource "aws_s3_object" "owner_txt" {
  bucket       = module.provider_bucket.bucket
  key          = "owner.txt"
  content      = join(",", distinct(concat(var.owner_ids, [var.service_account_id])))
  content_type = "text/plain"
  # Made after the bucket policy, which denies Synapse's accounts any write of owner.txt
  depends_on = [module.provider_bucket]

  lifecycle {
    destroy = false
  }
}
