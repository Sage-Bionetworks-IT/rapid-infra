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
  sync                        = { sidecar_filename = "sidecar.json", max_concurrency = 7, tolerated_failure_percentage = 5, results_retention_days = 30, lambda_architecture = "arm64" }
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
    condition = jsonencode({
      for name, p in aws_ssm_parameter.bucket : name => [p.name, jsondecode(p.insecure_value)]
      }) == jsonencode({
      rapid-test-a = ["/rapid-test-sync/buckets/rapid-test-a", { project_name = "RAPID test A", pat_secret = "rapid-test-synapse-pat-3000001" }]
      rapid-test-b = ["/rapid-test-sync/buckets/rapid-test-b", { project_name = "RAPID test B", pat_secret = "rapid-test-synapse-pat-3000001" }]
      rapid-test-c = ["/rapid-test-sync/buckets/rapid-test-c", { project_name = "RAPID test C", pat_secret = "rapid-test-synapse-pat-3000002" }]
    })
    error_message = "Each bucket's parameter must hold its project and its service account's secret, from config"
  }
  assert {
    condition     = aws_lambda_function.function["prepare"].environment[0].variables.BUCKET_PARAMETERS == "/rapid-test-sync/buckets"
    error_message = "Prepare must read each bucket's parameter under /rapid-<env>-sync/buckets"
  }
}

run "each_function_reads_only_what_its_step_needs" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  # Each bucket's policy (infra/bucket) gives Prepare its sidecars and Sync its objects
  assert {
    condition = jsondecode(aws_iam_role_policy.function["prepare"].policy).Statement == [{
      Effect   = "Allow"
      Action   = "ssm:GetParameter"
      Resource = "arn:aws:ssm:us-east-1:111111111111:parameter/rapid-test-sync/buckets/*"
    }]
    error_message = "Prepare must read the buckets' parameters only"
  }
  assert {
    condition = alltrue([
      for f in ["resolve_storage", "sync"] : jsondecode(aws_iam_role_policy.function[f].policy).Statement == [{
        Effect   = "Allow"
        Action   = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue"]
        Resource = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-*"
      }]
    ])
    error_message = "ResolveStorage and Sync must read the token secrets only"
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
    condition     = jsondecode(aws_sfn_state_machine.sync.definition).States.Prepare.Resource == "arn:aws:lambda:us-east-1:111111111111:function:rapid-test-sync-prepare" && length(aws_sfn_activity.function) == 0
    error_message = "A task must invoke its function, with no activity"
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
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.state_machine.policy).Statement : !contains(flatten([s.Action]), "s3:ListBucket")
    ])
    error_message = "A run must list a bucket only through that bucket's policy (infra/bucket)"
  }
}

run "a_sidecar_in_a_folder_of_a_bucket_starts_a_run_through_the_buckets_own_rule" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = jsondecode(aws_cloudwatch_event_rule.sidecar_created["rapid-test-a"].event_pattern) == {
      source      = ["aws.s3"]
      detail-type = ["Object Created"]
      detail = {
        bucket = { name = ["rapid-test-a"] }
        object = { key = [{ suffix = "/sidecar.json" }] }
      }
    }
    error_message = "A bucket's rule must match a sidecar in a folder of that bucket only"
  }
  # The first 8 hex digits of each bucket name's SHA-1
  assert {
    condition = { for b, r in aws_cloudwatch_event_rule.sidecar_created : b => r.name } == {
      rapid-test-a = "rapid-test-sidecar-created-2929d0af"
      rapid-test-b = "rapid-test-sidecar-created-95a182d5"
      rapid-test-c = "rapid-test-sidecar-created-88609f5c"
    }
    error_message = "Each bucket must have one rule, named after a hash of the bucket's name"
  }
  assert {
    condition = alltrue([
      for b, t in aws_cloudwatch_event_target.sidecar_created :
      t.rule == aws_cloudwatch_event_rule.sidecar_created[b].name && t.input_path == "$.detail" &&
      t.dead_letter_config[0].arn == aws_sqs_queue.sidecar_dlq.arn
    ])
    error_message = "Each rule must start a run with the event's detail, and put an event it cannot deliver in the DLQ"
  }
  assert {
    condition = [
      for st in jsondecode(aws_sqs_queue_policy.sidecar_dlq.policy).Statement : st.Condition
      if st.Sid == "SidecarRuleDeadLetters"
    ] == [{ ArnLike = { "aws:SourceArn" = "arn:aws:events:us-east-1:111111111111:rule/rapid-test-sidecar-created-*" } }]
    error_message = "Only the pipeline's sidecar rules may send to the DLQ"
  }
}

run "a_rules_name_fits_for_the_longest_bucket_name" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  variables {
    prefix  = "rapid-sandbox"
    buckets = { "${join("", [for i in range(63) : "a"])}" = { project_name = "RAPID long", service_account_id = "3000001" } }
  }

  assert {
    condition     = alltrue([for r in aws_cloudwatch_event_rule.sidecar_created : length(r.name) <= 64])
    error_message = "A rule's name must be at most 64 characters"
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

run "on_synapse_in_a_box_each_task_runs_its_function_through_its_activity" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  variables {
    synapse_in_a_box = true
    sync             = { sidecar_filename = "sidecar.json", max_concurrency = 7, tolerated_failure_percentage = 5, results_retention_days = 30, lambda_architecture = "x86_64" }
  }

  assert {
    condition = [
      jsondecode(aws_sfn_state_machine.sync.definition).States.Prepare.Resource,
      jsondecode(aws_sfn_state_machine.sync.definition).States.ResolveStorage.Resource,
      jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ItemProcessor.States.SyncFile.Resource,
      ] == [
      aws_sfn_activity.function["prepare"].id,
      aws_sfn_activity.function["resolve_storage"].id,
      aws_sfn_activity.function["sync"].id,
    ]
    error_message = "Each task must name its function's activity"
  }
  assert {
    condition = { for k, a in aws_sfn_activity.function : k => a.name } == {
      prepare         = "lambda-rapid-test-sync-prepare"
      resolve_storage = "lambda-rapid-test-sync-resolve-storage"
      sync            = "lambda-rapid-test-sync-file"
    }
    error_message = "Each activity must be lambda-<function name>, which the sandbox runs on that function"
  }
  assert {
    condition = alltrue([
      for f in aws_lambda_function.function :
      f.environment[0].variables.AWS_ENDPOINT_URL == "http://localhost.localstack.cloud:4566" && f.architectures[0] == "x86_64"
    ])
    error_message = "Each function must call AWS at the sandbox's emulator, on SYNC.lambda_architecture"
  }
}
