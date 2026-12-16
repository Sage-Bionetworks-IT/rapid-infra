# A bucket with what Vanta's AWS tests and the RAPID boundary ask of every bucket: Block Public
# Access, owner-enforced objects (no ACLs), HTTPS only, encryption at rest and versioning. Every
# resource is kept in AWS when config drops it (lifecycle { destroy = false }).

locals {
  arn = "arn:aws:s3:::${var.name}"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = "s3:*"
        Resource  = [local.arn, "${local.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
    ], var.statements)
  })
}

resource "aws_s3_bucket" "this" {
  bucket              = var.name
  object_lock_enabled = var.object_lock_enabled
  tags                = var.tags

  lifecycle {
    destroy = false
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket                  = aws_s3_bucket.this.bucket
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true

  lifecycle {
    destroy = false
  }
}

resource "aws_s3_bucket_ownership_controls" "this" {
  bucket = aws_s3_bucket.this.bucket
  rule {
    object_ownership = "BucketOwnerEnforced"
  }

  lifecycle {
    destroy = false
  }
}

# SSE-S3, not SSE-KMS: Synapse's account signs the uploads and downloads of a provider bucket and
# has no grant on this account's keys
resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.bucket
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }

  lifecycle {
    destroy = false
  }
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.bucket
  versioning_configuration {
    status = "Enabled"
  }

  lifecycle {
    destroy = false
  }
}

resource "aws_s3_bucket_policy" "this" {
  bucket = aws_s3_bucket.this.bucket
  policy = local.policy
  # S3 refuses a policy with a public statement until Block Public Access is set
  depends_on = [aws_s3_bucket_public_access_block.this]

  lifecycle {
    destroy = false
  }
}
