# A bucket dropped from config destroys only its sidecar rule, its target and its parameter; every
# other resource is forgotten. tests/unit/test_tofu.py reads this file's plans from
# `tofu test -json -verbose` and checks every planned action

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
  tags                        = {}
  data_store_tags             = {}
  audit                       = { object_lock_mode = "GOVERNANCE", retention_days = 90 }
  sync                        = { sidecar_filename = "sidecar.json", max_concurrency = 5, tolerated_failure_percentage = 0, results_retention_days = 30, lambda_architecture = "arm64" }
  alarm_email                 = ""
  lambda_errors_per_5_minutes = 1
  lambda_zips                 = { prepare = "tests/lambda.zip", sync = "tests/lambda.zip" }
  synapse_endpoint            = "https://repo-prod.prod.sagebase.org"
  buckets = {
    rapid-test-a = { service_account_id = "3000001", project_name = "RAPID test" }
    rapid-test-b = { service_account_id = "3000002", project_name = "RAPID test" }
  }
}

run "two_buckets" {}

run "bucket_b_dropped" {
  command = plan

  variables {
    buckets = {
      rapid-test-a = { service_account_id = "3000001", project_name = "RAPID test" }
    }
  }
}

run "every_bucket_dropped" {
  command = plan

  variables {
    buckets = {}
  }
}
