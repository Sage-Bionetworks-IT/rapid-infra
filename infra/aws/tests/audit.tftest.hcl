# The audit trail, planned with a mock AWS provider

mock_provider "aws" {}

variables {
  env                     = "test"
  aws_account             = "111111111111"
  tags                    = {}
  data_store_tags         = { VantaContainsUserData = "true" }
  audit                   = { object_lock_mode = "COMPLIANCE", retention_days = 2555 }
  synapse_aws_account_ids = ["325565585839"]
  buckets = {
    rapid-test-a = { service_account_id = "3000001", owner_ids = [] }
    rapid-test-b = { service_account_id = "3000002", owner_ids = [] }
  }
}

run "no_provider_bucket_no_audit_trail" {
  command = plan

  variables {
    buckets = {}
  }

  assert {
    condition     = length(aws_cloudtrail.audit) == 0 && length(module.audit_bucket) == 0
    error_message = "An environment with no provider bucket must have no audit trail"
  }
}

run "the_trail_records_every_object_event_of_every_provider_bucket" {
  command = plan

  assert {
    condition     = aws_cloudtrail.audit[0].name == "rapid-test-audit"
    error_message = "The trail must be rapid-<env>-audit"
  }
  assert {
    condition     = module.audit_bucket[0].bucket == "rapid-test-audit-111111111111"
    error_message = "The audit bucket must be rapid-<env>-audit-<account>"
  }
  assert {
    condition = jsonencode({
      for s in aws_cloudtrail.audit[0].advanced_event_selector[0].field_selector :
      s.field => coalescelist(s.equals, s.starts_with)
      }) == jsonencode({
      eventCategory    = ["Data"]
      "resources.type" = ["AWS::S3::Object"]
      "resources.ARN"  = ["arn:aws:s3:::rapid-test-a/", "arn:aws:s3:::rapid-test-b/"]
    })
    error_message = "The trail must record the data events of every provider bucket's objects"
  }
  assert {
    condition     = aws_cloudtrail.audit[0].enable_log_file_validation
    error_message = "The trail must sign a digest of its log files"
  }
  assert {
    condition     = aws_cloudtrail.audit[0].tags == tomap({ VantaContainsUserData = "true" })
    error_message = "The trail lists the provider buckets' file paths, so it carries DATA_STORE_TAGS"
  }
}

run "each_log_file_is_locked_for_its_days_then_expires" {
  command = plan

  assert {
    condition = (
      aws_s3_bucket_object_lock_configuration.audit[0].rule[0].default_retention[0].mode == "COMPLIANCE" &&
      aws_s3_bucket_object_lock_configuration.audit[0].rule[0].default_retention[0].days == 2555
    )
    error_message = "Each log file must be locked in AUDIT's mode for its days"
  }
  assert {
    condition = (
      aws_s3_bucket_lifecycle_configuration.audit[0].rule[0].expiration[0].days == 2555 &&
      aws_s3_bucket_lifecycle_configuration.audit[0].rule[0].noncurrent_version_expiration[0].noncurrent_days == 1
    )
    error_message = "Each log file must expire once its lock is over"
  }
}

run "only_the_trail_writes_the_audit_bucket" {
  command = plan

  assert {
    condition = {
      for s in jsondecode(module.audit_bucket[0].policy).Statement : s.Sid => s.Effect
      } == {
      DenyInsecureTransport = "Deny"
      CloudTrailAclCheck    = "Allow"
      CloudTrailWrite       = "Allow"
      DenyNonTrailWrite     = "Deny"
      DenyRetentionBypass   = "Deny"
    }
    error_message = "The audit bucket's policy must have exactly these statements"
  }
  assert {
    condition = [
      for s in jsondecode(module.audit_bucket[0].policy).Statement : s.Condition
      if s.Sid == "DenyNonTrailWrite"
    ] == [{ ArnNotEquals = { "aws:SourceArn" = "arn:aws:cloudtrail:us-east-1:111111111111:trail/rapid-test-audit" } }]
    error_message = "Every write that does not come from the trail must be denied"
  }
  assert {
    condition = [
      for s in jsondecode(module.audit_bucket[0].policy).Statement : s.Action
      if s.Sid == "DenyRetentionBypass"
    ] == [["s3:BypassGovernanceRetention", "s3:PutObjectRetention"]]
    error_message = "No one may bypass or change a log file's retention"
  }
}
