# The hardening every bucket gets, planned with a mock AWS provider

mock_provider "aws" {}

run "every_bucket_is_private_owner_enforced_encrypted_versioned_and_tls_only" {
  command = plan

  module {
    source = "./modules/hardened-bucket"
  }

  variables {
    name       = "rapid-test-a"
    tags       = {}
    statements = [{ Sid = "Extra", Effect = "Allow", Principal = "*", Action = "s3:GetObject", Resource = "*" }]
  }

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.this.block_public_acls,
      aws_s3_bucket_public_access_block.this.block_public_policy,
      aws_s3_bucket_public_access_block.this.ignore_public_acls,
      aws_s3_bucket_public_access_block.this.restrict_public_buckets,
    ])
    error_message = "Every public access block setting must be on"
  }
  assert {
    condition     = aws_s3_bucket_ownership_controls.this.rule[0].object_ownership == "BucketOwnerEnforced"
    error_message = "The bucket must own every object, with ACLs off"
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.this.rule).apply_server_side_encryption_by_default).sse_algorithm == "AES256"
    error_message = "The bucket must encrypt every object with SSE-S3"
  }
  assert {
    condition     = aws_s3_bucket_versioning.this.versioning_configuration[0].status == "Enabled"
    error_message = "The bucket must be versioned"
  }
  assert {
    condition = jsondecode(aws_s3_bucket_policy.this.policy).Statement[0] == {
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = "s3:*"
      Resource  = ["arn:aws:s3:::rapid-test-a", "arn:aws:s3:::rapid-test-a/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }
    error_message = "The policy must first deny every request without TLS"
  }
  assert {
    condition     = jsondecode(aws_s3_bucket_policy.this.policy).Statement[1].Sid == "Extra"
    error_message = "The policy must keep the caller's statements after the TLS deny"
  }
}
