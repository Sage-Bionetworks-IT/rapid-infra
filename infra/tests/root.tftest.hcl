# The root module, planned with mock providers, with the config in tests/config/ (env test):
#   tofu -chdir=infra test -var env=test -var config_dir=tests/config
# The backend and the Synapse providers are evaluated before any run's variables, so env and
# config_dir come from the command line. tests/unit/test_tofu.py reads the plans of this file's
# runs from `tofu test -json -verbose` and checks every planned action of a dropped bucket

mock_provider "aws" {
  # ARNs that the aws provider's own validation accepts, in place of the mock's random
  # strings, for each resource whose ARN another resource takes
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::111111111111:role/mock"
    }
  }

  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-1:111111111111:mock"
    }
  }

  mock_resource "aws_sqs_queue" {
    defaults = {
      arn = "arn:aws:sqs:us-east-1:111111111111:mock"
    }
  }

  mock_resource "aws_sfn_state_machine" {
    defaults = {
      arn = "arn:aws:states:us-east-1:111111111111:stateMachine:mock"
    }
  }

  mock_resource "aws_cloudwatch_log_group" {
    defaults = {
      arn = "arn:aws:logs:us-east-1:111111111111:log-group:mock"
    }
  }
}

# One instance per service account, as the root makes them (providers.tf)
mock_provider "synapse" {
  alias    = "service_account"
  for_each = toset(["3000001", "3000002"])

  # What Synapse returns for a location the service account makes
  mock_resource "synapse_storage_location" {
    defaults = {
      created_by = "3000001"
      id         = "42"
    }
  }
  # Synapse IDs, which the provider checks where a resource takes one
  mock_resource "synapse_project" {
    defaults = {
      id = "syn100"
    }
  }
  mock_resource "synapse_folder" {
    defaults = {
      id = "syn101"
    }
  }
}

mock_provider "archive" {
  mock_data "archive_file" {
    defaults = {
      output_base64sha256 = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="
    }
  }
}

# rapid-test-b's locations are its own service account's
override_resource {
  target = module.provider_bucket["rapid-test-b"].synapse_storage_location.bucket
  values = {
    created_by = "3000002"
    id         = "43"
  }
}

override_resource {
  target = module.provider_bucket["rapid-test-b"].synapse_storage_location.sts
  values = {
    created_by = "3000002"
    id         = "44"
  }
}

variables {
  synapse_tokens = { "3000001" = "a token", "3000002" = "b token" }
}

run "two_buckets" {}

run "bucket_b_dropped" {
  command = plan

  override_module {
    target = module.config
    outputs = {
      buckets = {
        rapid-test-a = {
          service_account_id = "3000001"
          source_id          = "source-a"
          contributor_id     = "contributor-a"
          owner_ids          = ["1000001", "2000001"]
          project_name       = "RAPID test A"
          sts_folder         = "sts"
          project_acl        = []
          sts_acl            = []
          report_acl         = []
          notify             = { contributors = [], failure = [], success = [] }
        }
      }
    }
  }
}

run "every_bucket_dropped" {
  command = plan

  override_module {
    target  = module.config
    outputs = { buckets = {} }
  }
}

run "an_empty_token_is_refused" {
  command = plan

  variables {
    synapse_tokens = { "3000001" = "", "3000002" = "b token" }
  }

  expect_failures = [var.synapse_tokens]
}

run "the_config_merges_the_env_file_into_base_key_by_key" {
  command = plan

  assert {
    condition     = local.config.SYNC.max_concurrency == 7 && local.config.SYNC.sidecar_filename == "_sidecar.json"
    error_message = "The env file's SYNC.max_concurrency must override base's, which keeps its other SYNC keys"
  }
  assert {
    condition     = local.service_accounts == toset(["3000001", "3000002"])
    error_message = "Each service account of BUCKETS must have its own Synapse provider"
  }
}

run "no_provider_bucket_no_audit_trail" {
  command = plan

  override_module {
    target  = module.config
    outputs = { buckets = {} }
  }

  assert {
    condition     = length(aws_cloudtrail.audit) == 0 && length(module.audit_bucket) == 0
    error_message = "An environment with no provider bucket must have no audit trail"
  }
  assert {
    condition     = length(module.sync_pipeline) == 0
    error_message = "An environment with no provider bucket must have no sync pipeline"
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
      DenyDelete            = "Deny"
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
  assert {
    condition = [
      for s in jsondecode(module.audit_bucket[0].policy).Statement : [s.Principal, s.Action]
      if s.Sid == "DenyDelete"
    ] == [["*", ["s3:DeleteObject", "s3:DeleteObjectVersion"]]]
    error_message = "No one may delete a log file, nor hide one under a delete marker"
  }
}
