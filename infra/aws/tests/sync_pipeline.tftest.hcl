# The sync pipeline, planned with a mock AWS provider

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
  prefix           = "rapid-test"
  account          = "111111111111"
  region           = "us-east-1"
  synapse_endpoint = "https://repo-prod.prod.sagebase.org"
  buckets = {
    rapid-test-a = { project_name = "RAPID test A", service_account_id = "3000001" }
    # One service account may serve many buckets: it has one secret
    rapid-test-b = { project_name = "RAPID test B", service_account_id = "3000001" }
    rapid-test-c = { project_name = "RAPID test C", service_account_id = "3000002" }
  }
  sync                        = { sidecar_filename = "sidecar.json", max_concurrency = 7, tolerated_failure_percentage = 5, results_retention_days = 30 }
  alarm_email                 = "alerts@example.org"
  lambda_errors_per_5_minutes = 2
  lambda_zips                 = { prepare = "tests/lambda.zip", sync = "tests/lambda.zip" }
  data_store_tags             = { VantaContainsUserData = "true" }
}

run "each_bucket_signs_in_as_its_service_account_from_its_own_secret" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition     = keys(aws_secretsmanager_secret.synapse_pat) == ["3000001", "3000002"]
    error_message = "Each service account must have one secret"
  }
  assert {
    condition     = aws_secretsmanager_secret.synapse_pat["3000002"].name == "rapid-test-synapse-pat-3000002"
    error_message = "A service account's secret must be rapid-<env>-synapse-pat-<user ID>"
  }
  assert {
    condition = jsondecode(aws_lambda_function.function["prepare"].environment[0].variables.BUCKET_PAT_SECRETS) == {
      rapid-test-a = "rapid-test-synapse-pat-3000001"
      rapid-test-b = "rapid-test-synapse-pat-3000001"
      rapid-test-c = "rapid-test-synapse-pat-3000002"
    }
    error_message = "Prepare must take each bucket's service account's secret from config"
  }
  assert {
    condition = jsondecode(aws_lambda_function.function["prepare"].environment[0].variables.BUCKET_PROJECTS) == {
      rapid-test-a = "RAPID test A"
      rapid-test-b = "RAPID test B"
      rapid-test-c = "RAPID test C"
    }
    error_message = "Prepare must take each bucket's project from config"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.function["sync"].policy).Statement[0].Resource == [
      "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-3000001-*",
      "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-3000002-*",
    ]
    error_message = "The Synapse functions must read the service accounts' secrets only"
  }
}

run "each_function_reads_only_what_its_step_needs" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = jsondecode(aws_iam_role_policy.function["prepare"].policy).Statement == [{
      Effect   = "Allow"
      Action   = "s3:GetObject"
      Resource = ["arn:aws:s3:::rapid-test-a/*/sidecar.json", "arn:aws:s3:::rapid-test-b/*/sidecar.json", "arn:aws:s3:::rapid-test-c/*/sidecar.json"]
    }]
    error_message = "Prepare must read the sidecars in a folder only"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.function["resolve_storage"].policy).Statement == [{
      Effect = "Allow"
      Action = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue"]
      Resource = [
        "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-3000001-*",
        "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-3000002-*",
      ]
    }]
    error_message = "ResolveStorage must read the token secrets only"
  }
  assert {
    condition = {
      for k, f in aws_lambda_function.function : k => [f.function_name, f.handler, f.architectures[0]]
      } == {
      prepare         = ["rapid-test-sync-prepare", "prepare.handler", "arm64"]
      resolve_storage = ["rapid-test-sync-resolve-storage", "sync.resolve_storage", "arm64"]
      sync            = ["rapid-test-sync-file", "sync.handler", "arm64"]
    }
    error_message = "The three functions must be the bundles' handlers, on arm64"
  }
}

run "a_run_maps_over_the_sidecars_folder" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition     = jsondecode(aws_sfn_state_machine.sync.definition).StartAt == "Prepare"
    error_message = "A run must start with Prepare"
  }
  assert {
    condition = [
      for r in jsondecode(aws_sfn_state_machine.sync.definition).States.ResolveStorage.Retry : r.ErrorEquals[0]
    ] == ["Lambda.ClientExecutionTimeoutException", "IndexingError", "States.TaskFailed"]
    error_message = "Missing setup (IndexingError) must match before the catch-all retrier"
  }
  assert {
    condition     = jsondecode(aws_sfn_state_machine.sync.definition).States.ResolveStorage.Retry[1].MaxAttempts == 0
    error_message = "Missing setup must fail the run at once"
  }
  assert {
    condition = jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ItemSelector == {
      "bucket.$"              = "$.bucket"
      "pat_secret.$"          = "$.pat_secret"
      "project_id.$"          = "$.storage.project_id"
      "storage_location_id.$" = "$.storage.storage_location_id"
      "key.$"                 = "$$.Map.Item.Value.Key"
    }
    error_message = "Each file's Sync must get its bucket, secret, project, location and key"
  }
  assert {
    condition = (
      jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.MaxConcurrency == 7 &&
      jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ToleratedFailurePercentage == 5
    )
    error_message = "The map must run SYNC's files at once and tolerate SYNC's failures"
  }
  assert {
    condition     = jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ResultWriter.Parameters.Bucket == "rapid-test-sync-results-111111111111"
    error_message = "Each run's results must go to the results bucket"
  }
  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.state_machine.policy).Statement : [s.Effect, try(s.Resource, s.NotResource)]
      if s.Action == "s3:ListBucket"
      ] == [
      ["Allow", ["arn:aws:s3:::rapid-test-a", "arn:aws:s3:::rapid-test-b", "arn:aws:s3:::rapid-test-c"]],
      ["Deny", ["arn:aws:s3:::rapid-test-a", "arn:aws:s3:::rapid-test-b", "arn:aws:s3:::rapid-test-c"]],
    ]
    error_message = "A run may list the provider buckets and no other"
  }
}

run "a_sidecar_in_a_folder_of_a_provider_bucket_starts_a_run" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = jsondecode(aws_cloudwatch_event_rule.sidecar_created.event_pattern) == {
      source      = ["aws.s3"]
      detail-type = ["Object Created"]
      detail = {
        bucket = { name = ["rapid-test-a", "rapid-test-b", "rapid-test-c"] }
        object = { key = [{ suffix = "/sidecar.json" }] }
      }
    }
    error_message = "The rule must match a sidecar in a folder of a provider bucket"
  }
  assert {
    condition     = alltrue([for n in aws_s3_bucket_notification.provider : n.eventbridge])
    error_message = "Every provider bucket must send its events to EventBridge"
  }
  assert {
    condition     = aws_cloudwatch_event_target.sidecar_created.input_path == "$.detail"
    error_message = "A run's input must be the event's detail"
  }
  assert {
    condition     = aws_cloudwatch_event_target.sidecar_created.dead_letter_config[0].arn == aws_sqs_queue.sidecar_dlq.arn
    error_message = "A sidecar event the rule cannot deliver must go to the DLQ"
  }
}

run "every_alarm_is_emailed" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = jsonencode(sort(concat(
      [for a in aws_cloudwatch_metric_alarm.function_errors : a.alarm_name],
      [aws_cloudwatch_metric_alarm.sidecar_dlq.alarm_name, aws_cloudwatch_metric_alarm.sidecar_dlq_age.alarm_name],
      ))) == jsonencode([
      "rapid-test-sidecar-created-dlq-age",
      "rapid-test-sidecar-created-dlq-messages",
      "rapid-test-sync-file-errors",
      "rapid-test-sync-prepare-errors",
      "rapid-test-sync-resolve-storage-errors",
    ])
    error_message = "Each function must have an Errors alarm, and the DLQ a count and an age alarm"
  }
  assert {
    condition     = alltrue([for a in aws_cloudwatch_metric_alarm.function_errors : a.threshold == 2])
    error_message = "A function's alarm must go off at LAMBDA_ERROR_ALARMS' errors"
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.sidecar_dlq_age.threshold <= 5000
    error_message = "Vanta requires a queue's age alarm at 5000 s or less"
  }
  assert {
    condition     = aws_sns_topic_subscription.alarm_email[0].endpoint == "alerts@example.org"
    error_message = "The alarms must be emailed to ALARM_EMAIL"
  }
  assert {
    condition = alltrue([
      for a in concat(values(aws_cloudwatch_metric_alarm.function_errors), [aws_cloudwatch_metric_alarm.sidecar_dlq, aws_cloudwatch_metric_alarm.sidecar_dlq_age]) :
      a.alarm_actions == toset([aws_sns_topic.alarms.arn])
    ])
    error_message = "Every alarm must publish to the alarm topic"
  }
  assert {
    condition     = alltrue([for a in aws_cloudwatch_metric_alarm.function_errors : a.ok_actions == toset([aws_sns_topic.alarms.arn])])
    error_message = "A function's alarm must also email when it recovers"
  }
  assert {
    condition = (
      jsondecode(aws_cloudwatch_event_rule.run_failed.event_pattern).detail.status == ["FAILED", "TIMED_OUT", "ABORTED"] &&
      aws_cloudwatch_event_target.run_failed.arn == aws_sns_topic.alarms.arn
    )
    error_message = "Each failed, timed-out or aborted run must be emailed"
  }
  assert {
    condition = [
      for st in jsondecode(aws_sns_topic_policy.alarms.policy).Statement : st.Condition
      if st.Sid == "FailedRuns"
    ] == [{ ArnEquals = { "aws:SourceArn" = "arn:aws:events:us-east-1:111111111111:rule/rapid-test-sync-failed" } }]
    error_message = "Only the pipeline's failed-run rule may publish to the alarm topic"
  }
}

run "no_alarm_email_no_subscription" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  variables {
    alarm_email = ""
  }

  assert {
    condition     = length(aws_sns_topic_subscription.alarm_email) == 0
    error_message = "An empty ALARM_EMAIL must email no one"
  }
}
