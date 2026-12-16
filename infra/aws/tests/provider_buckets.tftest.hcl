# The provider buckets, planned with a mock AWS provider: every value asserted here is built
# from config, never computed by AWS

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

variables {
  env                         = "test"
  aws_account                 = "111111111111"
  tags                        = { CostCenter = "RAPID test" }
  data_store_tags             = { VantaContainsUserData = "true" }
  audit                       = { object_lock_mode = "GOVERNANCE", retention_days = 90 }
  sync                        = { sidecar_filename = "sidecar.json", max_concurrency = 5, tolerated_failure_percentage = 0, results_retention_days = 30 }
  alarm_email                 = ""
  lambda_errors_per_5_minutes = 1
  lambda_zips                 = { prepare = "tests/lambda.zip", sync = "tests/lambda.zip" }
  synapse_endpoint            = "https://repo-prod.prod.sagebase.org"
  synapse_aws_account_ids     = ["325565585839", "222222222222"]
  buckets = {
    rapid-test-a = { service_account_id = "3000001", project_name = "RAPID test", owner_ids = ["1000001", "2000001"] }
    # The service account is listed once, where config puts it
    rapid-test-b = { service_account_id = "3000002", project_name = "RAPID test", owner_ids = ["3000002", "1000002"] }
  }
}

run "owner_txt_lists_the_owners_then_the_service_account" {
  command = plan

  assert {
    condition     = aws_s3_object.owner_txt["rapid-test-a"].content == "1000001,2000001,3000001"
    error_message = "owner.txt must list the owners, then the service account"
  }
  assert {
    condition     = aws_s3_object.owner_txt["rapid-test-b"].content == "3000002,1000002"
    error_message = "owner.txt must list each principal once, in config order"
  }
  assert {
    condition     = aws_s3_object.owner_txt["rapid-test-a"].key == "owner.txt"
    error_message = "owner.txt must be at the bucket's root"
  }
}

run "synapse_reads_and_writes_but_its_sts_sessions_only_upload" {
  command = plan

  assert {
    condition = {
      for s in jsondecode(module.provider_bucket["rapid-test-a"].policy).Statement : s.Sid => s.Effect
      } == {
      DenyInsecureTransport     = "Deny"
      ReadAccess                = "Allow"
      WriteAccess               = "Allow"
      DenyStsRead               = "Deny"
      DenyStsDelete             = "Deny"
      DenyStsOverwrite          = "Deny"
      DenySynapseOwnerFileWrite = "Deny"
    }
    error_message = "The provider bucket's policy must have exactly these statements"
  }
  assert {
    condition = [
      for s in jsondecode(module.provider_bucket["rapid-test-a"].policy).Statement : s.Principal
      if s.Sid == "WriteAccess"
    ] == [{ AWS = ["arn:aws:iam::325565585839:root", "arn:aws:iam::222222222222:root"] }]
    error_message = "Every Synapse account must be able to write the bucket's objects"
  }
  assert {
    condition = [
      for s in jsondecode(module.provider_bucket["rapid-test-a"].policy).Statement : s.Condition
      if s.Sid == "DenyStsOverwrite"
      ] == [{
        StringEquals = { "aws:PrincipalAccount" = ["325565585839", "222222222222"] }
        StringLike   = { "aws:userid" = "*:sts-*" }
        Null         = { "s3:if-none-match" = "true" }
        Bool         = { "s3:ObjectCreationOperation" = "true" }
    }]
    error_message = "An STS session must create objects with If-None-Match: * only"
  }
  assert {
    condition = [
      for s in jsondecode(module.provider_bucket["rapid-test-a"].policy).Statement : s.Resource
      if s.Sid == "DenySynapseOwnerFileWrite"
    ] == [["arn:aws:s3:::rapid-test-a/owner.txt", "arn:aws:s3:::rapid-test-a/*/owner.txt"]]
    error_message = "Synapse's accounts must write no owner.txt, at the root or under a prefix"
  }
}

run "buckets_carry_the_data_store_tags" {
  command = plan

  assert {
    condition     = module.provider_bucket["rapid-test-a"].tags == tomap({ VantaContainsUserData = "true" })
    error_message = "A provider bucket must carry DATA_STORE_TAGS"
  }
}
