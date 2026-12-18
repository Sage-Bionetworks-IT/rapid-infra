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
  prefix                  = "rapid-test"
  account                 = "111111111111"
  region                  = "us-east-1"
  synapse_endpoint        = "https://repo-prod.prod.sagebase.org"
  synapse_aws_account_ids = ["325565585839", "222222222222"]
  buckets = {
    rapid-test-a = { project_name = "RAPID test A", service_account_id = "3000001", source_id = "source-a", contributor_id = "contributor-a", notify = { contributors = [], failure = ["1000005"], success = [] } }
    # One service account may serve many buckets: it has one secret
    rapid-test-b = { project_name = "RAPID test B", service_account_id = "3000001", source_id = "source-b", contributor_id = "contributor-b", notify = { contributors = [], failure = [], success = [] } }
    rapid-test-c = { project_name = "RAPID test C", service_account_id = "3000002", source_id = "source-c", contributor_id = "contributor-c", notify = { contributors = [], failure = [], success = [] } }
  }
  sync                        = { sidecar_filename = "_sidecar.json", files_per_batch = 3, max_concurrency = 7, tolerated_failure_percentage = 5, results_retention_days = 30 }
  alarm_email                 = "alerts@example.org"
  lambda_errors_per_5_minutes = 2
  lambda_zips = {
    prepare  = { path = "tests/lambda.zip", hash = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=" }
    sync     = { path = "tests/lambda.zip", hash = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=" }
    explorer = { path = "tests/lambda.zip", hash = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=" }
  }
  data_store_tags        = { VantaContainsUserData = "true" }
  spans_log_group_exists = true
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
      rapid-test-a = ["/rapid-test-sync/buckets/rapid-test-a", { project_name = "RAPID test A", source_id = "source-a", contributor_id = "contributor-a", notify = { contributors = [], failure = ["1000005"], success = [] }, pat_secret = "rapid-test-synapse-pat-3000001" }]
      rapid-test-b = ["/rapid-test-sync/buckets/rapid-test-b", { project_name = "RAPID test B", source_id = "source-b", contributor_id = "contributor-b", notify = { contributors = [], failure = [], success = [] }, pat_secret = "rapid-test-synapse-pat-3000001" }]
      rapid-test-c = ["/rapid-test-sync/buckets/rapid-test-c", { project_name = "RAPID test C", source_id = "source-c", contributor_id = "contributor-c", notify = { contributors = [], failure = [], success = [] }, pat_secret = "rapid-test-synapse-pat-3000002" }]
    })
    error_message = "Each bucket's parameter must hold its project, source, contributor, notify lists and service account's secret, from config"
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

  # Each bucket's policy (modules/provider-bucket) gives Prepare its sidecars and listing, and no
  # other function an object
  assert {
    condition = jsondecode(aws_iam_role_policy.function["prepare"].policy).Statement == [
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:us-east-1:111111111111:parameter/rapid-test-sync/buckets/*"
      },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111/locks/*" },
      { Effect = "Allow", Action = "s3:PutObject", Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111/runs/*" },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111" },
    ]
    error_message = "Prepare must read the buckets' parameters, claim the batches, and write runs/, only"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.function["finalize"].policy).Statement == [
      {
        Effect   = "Allow"
        Action   = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue"]
        Resource = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-*"
      },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111/runs/*" },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111" },
    ]
    error_message = "Finalize must read the token secrets, and read and write runs/, only"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.function["wait_for_submitter"].policy).Statement == [{
      Effect   = "Allow"
      Action   = "logs:FilterLogEvents"
      Resource = "arn:aws:logs:us-east-1:111111111111:log-group:/aws/events/rapid-test-sidecar-uploads:*"
    }]
    error_message = "WaitForSubmitter must search the uploads log group only"
  }
  assert {
    condition = alltrue([
      for f in ["resolve_storage", "sync"] : jsondecode(aws_iam_role_policy.function[f].policy).Statement == [{
        Effect   = "Allow"
        Action   = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue"]
        Resource = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-test-synapse-pat-*"
      }]
    ])
    error_message = "ResolveStorage and Sync must read the token secrets only, and no object"
  }
  assert {
    condition = {
      for k, f in aws_lambda_function.function : k => [f.function_name, f.handler, f.architectures[0]]
      } == {
      prepare            = ["rapid-test-sync-prepare", "prepare.handler", "arm64"]
      resolve_storage    = ["rapid-test-sync-resolve-storage", "sync.resolve_storage", "arm64"]
      wait_for_submitter = ["rapid-test-sync-wait-for-submitter", "uploader.handler", "arm64"]
      sync               = ["rapid-test-sync-file", "sync.handler", "arm64"]
      finalize           = ["rapid-test-sync-finalize", "finalize.handler", "arm64"]
      explorer           = ["customWidget-rapid-test-explorer", "explorer.handler", "arm64"]
    }
    error_message = "The six functions must be the bundles' handlers, on arm64"
  }
  assert {
    condition     = [for k in ["prepare", "finalize"] : aws_lambda_function.function[k].memory_size] == [10240, 10240]
    error_message = "Prepare and Finalize must have Lambda's most memory, for the largest sidecar"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.function["explorer"].policy).Statement == [
      { Effect = "Allow", Action = "states:ListExecutions", Resource = "arn:aws:states:us-east-1:111111111111:stateMachine:rapid-test-sync" },
      { Effect = "Allow", Action = ["states:DescribeExecution", "states:GetExecutionHistory"], Resource = "arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:*" },
      { Effect = "Allow", Action = "s3:GetObject", Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111/runs/*" },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = "arn:aws:s3:::rapid-test-sync-results-111111111111" },
      {
        Effect = "Allow"
        Action = ["logs:StartQuery", "logs:GetQueryResults"]
        Resource = [
          for group in ["lambda/rapid-test-sync-finalize", "lambda/rapid-test-sync-prepare", "lambda/rapid-test-sync-resolve-storage", "lambda/rapid-test-sync-file", "lambda/rapid-test-sync-wait-for-submitter"] :
          "arn:aws:logs:us-east-1:111111111111:log-group:/aws/${group}:*"
        ]
      },
      { Effect = "Allow", Action = "logs:StopQuery", Resource = "*" },
    ]
    error_message = "The run explorer must only read the runs, their outcome.json and the run's log groups"
  }
}

run "each_run_function_sends_its_spans_to_xray_which_keeps_them_365_days" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = {
      for k, f in aws_lambda_function.function : k => lookup(f.environment[0].variables, "OTEL_SERVICE_NAME", "")
      } == {
      prepare            = "rapid-test-sync-prepare"
      resolve_storage    = "rapid-test-sync-resolve-storage"
      wait_for_submitter = "rapid-test-sync-wait-for-submitter"
      sync               = "rapid-test-sync-file"
      finalize           = "rapid-test-sync-finalize"
      explorer           = ""
    }
    error_message = "Each run function, and not the explorer, must trace under its own name"
  }
  assert {
    condition = {
      for k, f in aws_lambda_function.function : k => lookup(f.environment[0].variables, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
      } == {
      for k in keys(aws_lambda_function.function) : k => k == "explorer" ? "" : "https://xray.us-east-1.amazonaws.com/v1/traces"
    } && keys(aws_iam_role_policy_attachment.function_traces) == ["finalize", "prepare", "resolve_storage", "sync", "wait_for_submitter"]
    error_message = "Each run function must send its spans to the region's X-Ray OTLP endpoint, which its role may write to"
  }
  assert {
    condition = (
      aws_cloudwatch_log_group.spans[0].retention_in_days == 365 &&
      aws_xray_trace_segment_destination.transaction_search.destination == "CloudWatchLogs"
    )
    error_message = "Transaction Search must keep every span in aws/spans for 365 days, as Vanta requires"
  }
}

run "an_account_without_aws_spans_turns_transaction_search_on_and_leaves_aws_spans_to_x_ray" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  variables {
    spans_log_group_exists = false
  }

  assert {
    condition     = length(aws_cloudwatch_log_group.spans) == 0 && aws_xray_trace_segment_destination.transaction_search.destination == "CloudWatchLogs"
    error_message = "A deploy must turn Transaction Search on, and make no aws/spans, a name only X-Ray may make"
  }
}

run "the_dashboard_ends_with_the_run_explorer_and_names_no_bucket" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = (
      jsondecode(aws_cloudwatch_dashboard.sync.dashboard_body).widgets[length(jsondecode(aws_cloudwatch_dashboard.sync.dashboard_body).widgets) - 1].properties.endpoint ==
      "arn:aws:lambda:us-east-1:111111111111:function:customWidget-rapid-test-explorer"
    )
    error_message = "The dashboard's last widget must be the run explorer"
  }
  assert {
    condition     = alltrue([for bucket in keys(var.buckets) : !strcontains(aws_cloudwatch_dashboard.sync.dashboard_body, bucket)])
    error_message = "No widget may name a bucket: a shared resource lists no bucket"
  }
}

run "a_run_maps_over_the_files_prepare_lists_then_finalizes" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition     = jsondecode(aws_sfn_state_machine.sync.definition).StartAt == "Prepare"
    error_message = "A run must start with Prepare"
  }
  assert {
    condition = jsondecode(aws_sfn_state_machine.sync.definition).States.Prepare.Parameters == {
      "detail.$"     = "$", "run_id.$" = "$$.Execution.Name", "execution_arn.$" = "$$.Execution.Id",
      "start_time.$" = "$$.Execution.StartTime"
    }
    error_message = "Prepare must get the event's detail, and the run's ID, ARN and start"
  }
  assert {
    condition = {
      for name, s in jsondecode(aws_sfn_state_machine.sync.definition).States : name => try(s.Next, s.Default, s.Type)
      } == {
      Prepare          = "CheckBusy"
      CheckBusy        = "ResolveStorage"
      BatchBusy        = "Succeed"
      ResolveStorage   = "CheckRejected"
      CheckRejected    = "WaitForSubmitter"
      WaitForSubmitter = "SyncFiles"
      SyncFiles        = "Finalize"
      Finalize         = "CheckOutcome"
      CheckOutcome     = "Synced"
      Failed           = "Fail"
      Synced           = "Succeed"
    }
    error_message = "A run must go Prepare, ResolveStorage, WaitForSubmitter, SyncFiles, then Finalize"
  }
  assert {
    condition = [
      for name in ["CheckBusy", "CheckRejected", "CheckOutcome"] : jsondecode(aws_sfn_state_machine.sync.definition).States[name].Choices[0].Next
    ] == ["BatchBusy", "Finalize", "Failed"]
    error_message = "A busy batch must end the run, a rejected one go to Finalize, and a FAILED outcome fail the run"
  }
  assert {
    condition     = jsondecode(aws_sfn_state_machine.sync.definition).States.Failed.CausePath == "$.finalize.cause"
    error_message = "A failed run must give Finalize's cause"
  }
  assert {
    condition = alltrue([
      for name in ["ResolveStorage", "WaitForSubmitter", "SyncFiles"] : jsondecode(aws_sfn_state_machine.sync.definition).States[name].Catch == [
        { ErrorEquals = ["States.ALL"], ResultPath = "$.error", Next = "Finalize" }
      ]
    ])
    error_message = "A failed step after Prepare must go to Finalize"
  }
  assert {
    condition = jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ItemReader == {
      Resource     = "arn:aws:states:::s3:getObject"
      ReaderConfig = { InputType = "JSON" }
      Parameters   = { Bucket = "rapid-test-sync-results-111111111111", "Key.$" = "$.items_key" }
    }
    error_message = "The map must read the files to register from Prepare's items.json"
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
    condition = jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ItemBatcher == {
      MaxItemsPerBatch = 3
      BatchInput = {
        "run_id.$"              = "$.run_id"
        "traceparent.$"         = "$.traceparent"
        "bucket.$"              = "$.bucket"
        "pat_secret.$"          = "$.pat_secret"
        "project_id.$"          = "$.storage.project_id"
        "storage_location_id.$" = "$.storage.storage_location_id"
        "activity_id.$"         = "$.storage.activity_id"
        "submitted_by.$"        = "$.uploader.submitted_by"
      }
    }
    error_message = "Each Sync must get SYNC.files_per_batch files, with their run, its trace, bucket, secret, project, location, activity and uploader"
  }
  assert {
    condition = (
      jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.MaxConcurrency == 7 &&
      jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ToleratedFailurePercentage == 5
    )
    error_message = "The map must run SYNC's files at once and tolerate SYNC's failures"
  }
  assert {
    condition = jsondecode(aws_sfn_state_machine.sync.definition).States.SyncFiles.ResultWriter.Parameters == {
      Bucket = "rapid-test-sync-results-111111111111", "Prefix.$" = "$.results_prefix"
    }
    error_message = "Each run's results must go to its folder in the results bucket, where Finalize reads them"
  }
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.state_machine.policy).Statement : !contains(flatten([s.Action]), "s3:ListBucket")
    ])
    error_message = "A run must list a bucket only through that bucket's policy (modules/provider-bucket)"
  }
  assert {
    condition = !anytrue([
      for r in jsondecode(aws_iam_role_policy.state_machine.policy).Statement[0].Resource : strcontains(r, "explorer")
    ])
    error_message = "A run must not invoke the run explorer"
  }
  assert {
    condition = jsondecode(aws_sfn_state_machine.sync.definition).States.Prepare.Retry[1] == {
      ErrorEquals = ["InvalidSidecarError"], MaxAttempts = 0
    }
    error_message = "An event of no sidecar must fail Prepare at once, which another error retries"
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
        object = { key = [{ suffix = "/_sidecar.json" }] }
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

run "each_buckets_uploaded_rule_puts_its_sidecar_writes_in_the_uploads_log_group" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  assert {
    condition = jsondecode(aws_cloudwatch_event_rule.sidecar_uploaded["rapid-test-a"].event_pattern) == {
      source      = ["aws.s3"]
      detail-type = ["AWS API Call via CloudTrail"]
      detail = {
        eventSource = ["s3.amazonaws.com"]
        eventName   = ["PutObject", "CompleteMultipartUpload"]
        errorCode   = [{ exists = false }]
        requestParameters = {
          bucketName = ["rapid-test-a"]
          key        = [{ suffix = "/_sidecar.json" }]
        }
      }
    }
    error_message = "A bucket's uploaded rule must match a successful write of a sidecar of that bucket only"
  }
  assert {
    condition = alltrue([
      for b, t in aws_cloudwatch_event_target.sidecar_uploaded :
      t.rule == aws_cloudwatch_event_rule.sidecar_uploaded[b].name && t.arn == aws_cloudwatch_log_group.sidecar_uploads.arn
    ])
    error_message = "Each uploaded rule must put its events in the uploads log group"
  }
  assert {
    condition = jsondecode(aws_cloudwatch_log_resource_policy.sidecar_uploads.policy_document).Statement[0].Condition == {
      ArnLike = { "aws:SourceArn" = "arn:aws:events:us-east-1:111111111111:rule/rapid-test-sidecar-uploaded-*" }
    }
    error_message = "Only the pipeline's uploaded rules may write the uploads log group"
  }
  assert {
    condition     = aws_lambda_function.function["wait_for_submitter"].environment[0].variables.SYNAPSE_AWS_ACCOUNT_IDS == "325565585839,222222222222"
    error_message = "WaitForSubmitter must take an upload session's user only from Synapse's accounts"
  }
}

run "a_rules_name_fits_for_the_longest_bucket_name" {
  command = plan

  module {
    source = "./modules/sync-pipeline"
  }

  variables {
    prefix  = "rapid-sandbox"
    buckets = { "${join("", [for i in range(63) : "a"])}" = { project_name = "RAPID long", service_account_id = "3000001", source_id = "s", contributor_id = "c", notify = { contributors = [], failure = [], success = [] } } }
  }

  assert {
    condition     = alltrue([for r in concat(values(aws_cloudwatch_event_rule.sidecar_created), values(aws_cloudwatch_event_rule.sidecar_uploaded)) : length(r.name) <= 64])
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
      "rapid-test-explorer-errors",
      "rapid-test-sidecar-created-dlq-age",
      "rapid-test-sidecar-created-dlq-messages",
      "rapid-test-sync-file-errors",
      "rapid-test-sync-finalize-errors",
      "rapid-test-sync-prepare-errors",
      "rapid-test-sync-resolve-storage-errors",
      "rapid-test-sync-wait-for-submitter-errors",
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
    condition = (
      aws_cloudwatch_event_target.run_failed.role_arn == aws_iam_role.run_failed.arn &&
      jsondecode(aws_iam_role_policy.run_failed.policy).Statement == [
        { Effect = "Allow", Action = "sns:Publish", Resource = "arn:aws:sns:us-east-1:111111111111:rapid-test-alarms" }
      ] &&
      !anytrue([for st in jsondecode(aws_sns_topic_policy.alarms.policy).Statement : try(st.Principal.Service, "") == "events.amazonaws.com"])
    )
    error_message = "The failed-run rule must publish as its own role, which may only publish to the alarm topic, and the topic must grant EventBridge nothing"
  }
  assert {
    condition = [
      for st in jsondecode(aws_sns_topic_policy.alarms.policy).Statement : [st.Principal, st.Condition]
      if st.Sid == "Alarms"
      ] == [[{ Service = "cloudwatch.amazonaws.com" }, {
        StringEquals   = { "aws:SourceAccount" = "111111111111" }
        ArnLike        = { "aws:SourceArn" = "arn:aws:cloudwatch:us-east-1:111111111111:alarm:rapid-test-*" }
    }]]
    error_message = "The pipeline's alarms, and only they, must publish to the alarm topic"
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
