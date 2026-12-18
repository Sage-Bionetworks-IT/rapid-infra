# The audit trail of the buckets that hold controlled data: the CloudTrail trail rapid-<env>-audit
# of every read and write of the provider buckets' objects (S3 data events), and its Object Lock
# bucket rapid-<env>-audit-<account>. Each log file is locked in AUDIT.object_lock_mode for
# AUDIT.retention_days, and expires when its lock ends. Only the trail may write the bucket, and no one may bypass or change a log file's
# retention, or delete one. An environment with no provider bucket has no audit trail.

locals {
  audited = length(module.config.buckets) > 0
  trail   = "rapid-${var.env}-audit"
  # Built from its parts: the bucket policy names the trail, and CloudTrail needs that policy
  # before the trail is made
  trail_arn    = "arn:aws:cloudtrail:${local.region}:${local.config.AWS_ACCOUNT}:trail/${local.trail}"
  from_trail   = { "aws:SourceArn" = local.trail_arn }
  audit_bucket = "${local.trail}-${local.config.AWS_ACCOUNT}"
  audit_arn    = "arn:aws:s3:::${local.audit_bucket}"
}

module "audit_bucket" {
  source = "./modules/hardened-bucket"
  count  = local.audited ? 1 : 0

  name                = local.audit_bucket
  object_lock_enabled = true
  # Its log files list the provider buckets' file paths
  tags = local.config.DATA_STORE_TAGS
  statements = [
    {
      Sid       = "CloudTrailAclCheck"
      Effect    = "Allow"
      Principal = { Service = "cloudtrail.amazonaws.com" }
      Action    = "s3:GetBucketAcl"
      Resource  = local.audit_arn
      Condition = { StringEquals = local.from_trail }
    },
    {
      Sid       = "CloudTrailWrite"
      Effect    = "Allow"
      Principal = { Service = "cloudtrail.amazonaws.com" }
      Action    = "s3:PutObject"
      Resource  = "${local.audit_arn}/AWSLogs/${local.config.AWS_ACCOUNT}/*"
      Condition = {
        StringEquals = merge(local.from_trail, { "s3:x-amz-acl" = "bucket-owner-full-control" })
      }
    },
    # In one account an identity policy's Allow is enough on its own: only a Deny here stops an
    # administrator, or the deploy role, from writing a forged log file, or from deleting a
    # GOVERNANCE log file early. Removing the Deny takes s3:PutBucketPolicy, a management event,
    # and the next deploy puts it back
    {
      Sid       = "DenyNonTrailWrite"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${local.audit_arn}/*"
      # ArnNotEquals also matches a request without aws:SourceArn, and no request from an IAM
      # principal carries aws:SourceArn
      Condition = { ArnNotEquals = local.from_trail }
    },
    {
      Sid       = "DenyRetentionBypass"
      Effect    = "Deny"
      Principal = "*"
      Action    = ["s3:BypassGovernanceRetention", "s3:PutObjectRetention"]
      Resource  = "${local.audit_arn}/*"
    },
    # Object Lock still lets a delete add a delete marker, which hides a locked log file from
    # listings and reads. The lifecycle rule's expiration is S3's own, which no bucket policy stops
    {
      Sid       = "DenyDelete"
      Effect    = "Deny"
      Principal = "*"
      Action    = ["s3:DeleteObject", "s3:DeleteObjectVersion"]
      Resource  = "${local.audit_arn}/*"
    },
  ]
}

resource "aws_s3_bucket_object_lock_configuration" "audit" {
  count = local.audited ? 1 : 0

  bucket = module.audit_bucket[0].bucket
  rule {
    default_retention {
      mode = local.config.AUDIT.object_lock_mode
      days = local.config.AUDIT.retention_days
    }
  }
  # Object Lock needs versioning on
  depends_on = [module.audit_bucket]

  lifecycle {
    destroy = false
  }
}

# A log file's version becomes noncurrent when it expires, its lock already over: S3 deletes it the
# next day
resource "aws_s3_bucket_lifecycle_configuration" "audit" {
  count = local.audited ? 1 : 0

  bucket = module.audit_bucket[0].bucket
  rule {
    id     = "retention"
    status = "Enabled"
    filter {}
    expiration {
      days = local.config.AUDIT.retention_days
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
  }
  depends_on = [module.audit_bucket]

  lifecycle {
    destroy = false
  }
}

# Data events only: the account's management events are the organization trail's
resource "aws_cloudtrail" "audit" {
  count = local.audited ? 1 : 0

  name                       = local.trail
  s3_bucket_name             = module.audit_bucket[0].bucket
  enable_log_file_validation = true
  advanced_event_selector {
    name = "Every read and write of a controlled bucket's objects"
    field_selector {
      field  = "eventCategory"
      equals = ["Data"]
    }
    field_selector {
      field  = "resources.type"
      equals = ["AWS::S3::Object"]
    }
    field_selector {
      field       = "resources.ARN"
      starts_with = [for name in keys(module.config.buckets) : "arn:aws:s3:::${name}/"]
    }
  }
  tags = local.config.DATA_STORE_TAGS
  # CloudTrail checks that it may write the bucket when the trail is made, and the first log file
  # must already be locked
  depends_on = [module.audit_bucket, aws_s3_bucket_object_lock_configuration.audit]

  lifecycle {
    destroy = false
  }
}
