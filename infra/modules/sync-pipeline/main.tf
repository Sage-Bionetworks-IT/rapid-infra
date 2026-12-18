# Sidecar-triggered S3 → Synapse indexing for every provider bucket. A batch's sidecar arrives last
# (<sourceId>/<batchId>/<sidecar_filename>), and its "Object Created" event starts a run:
#
#   EventBridge rule, one per bucket: a sidecar in a folder of the bucket
#     → Step Functions rapid-<env>-sync:
#         Prepare         claims the batch for good (claimed by another run: BatchBusy, and the
#                         run ends), checks the sidecar with rddc-sidecar's validator and against the
#                         folder, and writes the receipt and the files to register to the results
#                         bucket. The bucket's project, source, contributor and the secret of its
#                         service account's token come from the bucket's SSM parameter, made from
#                         config, never from the sidecar
#         ResolveStorage  the project's ID and its storage location on the bucket, looked up as
#                         the service account and never made here (modules/provider-bucket),
#                         and the run's provenance activity. A rejected batch goes on to Finalize
#         WaitForSubmitter
#                         the Synapse user who uploaded the sidecar, from the audit trail's
#                         CloudTrail event of the upload, which the bucket's uploaded rule puts
#                         in a log group; the run goes on without one after 5 minutes
#         SyncFiles       a Distributed Map over the files to register, SYNC.files_per_batch to
#                         each Sync Lambda, which makes each a Synapse file at the same path with
#                         the sidecar's MD5 and size, as the service account, and reads no object;
#                         each file gets the sidecar's metadata as annotations, and is linked to
#                         the run's activity
#         Finalize        the run's outcome from the receipt; its report, a RecordSet in the
#                         project's intake-reports folder; a Synapse message to the project's
#                         notify lists; runs/<run ID>/outcome.json; the run's activity deleted
#                         when no file is linked to it. A FAILED
#                         outcome, which a caught ResolveStorage or SyncFiles error gives, fails
#                         the run
#
# A failed run, an event the rule could not deliver, and a Lambda error are emailed.
#
# Each bucket has its own sidecar rules, targets and parameter here, so no shared resource lists
# every bucket. modules/provider-bucket makes the bucket's EventBridge notification, and the
# bucket's policy grants the roles here their S3 access. A bucket that config drops destroys its rules, targets and
# parameter, so its sidecars start no run, and an ALARM_EMAIL that config changes or clears
# destroys its subscription; every other resource is kept in AWS when config drops it
# (lifecycle { destroy = false }).

locals {
  run_name = "${var.prefix}-sync"
  # Finalize's run metrics (finalize.run_metrics)
  metrics_namespace = "${var.prefix}/intake"
  rule_name         = "${var.prefix}-sidecar-created"
  functions = {
    prepare            = "${var.prefix}-sync-prepare"
    resolve_storage    = "${var.prefix}-sync-resolve-storage"
    wait_for_submitter = "${var.prefix}-sync-wait-for-submitter"
    sync               = "${var.prefix}-sync-file"
    finalize           = "${var.prefix}-sync-finalize"
    # The dashboard's run explorer, named with the prefix CloudWatch gives a custom widget's
    # function
    explorer = "customWidget-${var.prefix}-explorer"
  }
  # The functions of a run, whose lines name it, each of which is traced (src/telemetry.py)
  run_functions  = { for k, name in local.functions : k => name if k != "explorer" }
  run_log_groups = [for name in values(local.run_functions) : "/aws/lambda/${name}"]
  # How long WaitForSubmitter waits for the CloudTrail event of the sidecar's upload, which
  # CloudTrail usually delivers within 5 minutes
  submitter_wait_seconds = 300
  # Built from names, not read from the resources: the policies that name them come first
  function_arns     = { for k, name in local.functions : k => "arn:aws:lambda:${var.region}:${var.account}:function:${name}" }
  state_machine_arn = "arn:aws:states:${var.region}:${var.account}:stateMachine:${local.run_name}"
  execution_arns    = "arn:aws:states:${var.region}:${var.account}:execution:${local.run_name}:*"
  results_arn       = "arn:aws:s3:::${var.prefix}-sync-results-${var.account}"
  # Every bucket's sidecar rule, each named after its bucket
  rule_arns         = "arn:aws:events:${var.region}:${var.account}:rule/${local.rule_name}-*"
  uploads           = "/aws/events/${var.prefix}-sidecar-uploads"
  uploads_arn       = "arn:aws:logs:${var.region}:${var.account}:log-group:${local.uploads}"
  dlq_arn           = "arn:aws:sqs:${var.region}:${var.account}:${local.rule_name}-dlq"
  alarms_arn        = "arn:aws:sns:${var.region}:${var.account}:${var.prefix}-alarms"
  bucket_parameters = "/${local.run_name}/buckets"
  # Each service account's token is in its own secret, which the deploy keeps equal to the
  # environment's copy: the pipeline signs in to Synapse as the bucket's service account, the
  # creator of its storage locations, the only user who may register files in them
  pat_secrets = { for id in distinct([for b in values(var.buckets) : b.service_account_id]) : id => "${var.prefix}-synapse-pat-${id}" }
  # Lambda's own errors, which Step Functions retries
  lambda_retry = {
    ErrorEquals     = ["Lambda.ClientExecutionTimeoutException", "Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException"]
    IntervalSeconds = 2
    MaxAttempts     = 6
    BackoffRate     = 2
  }
  # Synapse's own errors (throttling, 5xx, a folder made at once by two workers) are usually
  # transient
  task_retry = {
    ErrorEquals     = ["States.TaskFailed"]
    IntervalSeconds = 5
    MaxAttempts     = 3
    BackoffRate     = 2
  }
  # A step's error, once its retries are spent, goes to Finalize as $.error. Prepare has none: a
  # batch whose Prepare fails has no receipt to finalize, and is sent again under a new batchId
  catch = { ErrorEquals = ["States.ALL"], ResultPath = "$.error", Next = "Finalize" }
}

resource "aws_secretsmanager_secret" "synapse_pat" {
  for_each = local.pat_secrets

  name        = each.value
  description = "The Synapse personal access token of service account ${each.key}, which the sync pipeline signs in with"

  lifecycle {
    destroy = false
  }
}

# Each bucket's project, source, contributor and notify lists, and the secret of its service
# account's token, which Prepare reads
resource "aws_ssm_parameter" "bucket" {
  for_each = var.buckets

  name        = "${local.bucket_parameters}/${each.key}"
  description = "The Synapse project, source and contributor of sync runs of ${each.key}, and the secret they sign in with"
  type        = "String"
  # None is secret, so each plan shows the value
  insecure_value = jsonencode({
    project_name   = each.value.project_name
    source_id      = each.value.source_id
    contributor_id = each.value.contributor_id
    notify         = each.value.notify
    pat_secret     = local.pat_secrets[each.value.service_account_id]
  })
}

# The Lambda functions

resource "aws_iam_role" "function" {
  for_each = local.functions

  name = each.value
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  lifecycle {
    destroy = false
  }
}

# Each run function sends its spans to X-Ray's OTLP endpoint, which takes xray:PutTraceSegments
resource "aws_iam_role_policy_attachment" "function_traces" {
  for_each = local.run_functions

  role       = aws_iam_role.function[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/AWSXrayWriteOnlyAccess"

  lifecycle {
    destroy = false
  }
}

resource "aws_iam_role_policy_attachment" "function_logs" {
  for_each = local.functions

  role       = aws_iam_role.function[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"

  lifecycle {
    destroy = false
  }
}

locals {
  read_pat_secrets = {
    Effect = "Allow"
    Action = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue"]
    # Every service account's secret, the only secrets named so
    Resource = "arn:aws:secretsmanager:${var.region}:${var.account}:secret:${var.prefix}-synapse-pat-*"
  }
  # A missing lock or receipt reads as NoSuchKey, not AccessDenied
  list_results = { Effect = "Allow", Action = "s3:ListBucket", Resource = local.results_arn }
  # Each bucket's policy (modules/provider-bucket) gives Prepare its sidecars and its listing
  function_policies = {
    prepare = [
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:${var.region}:${var.account}:parameter${local.bucket_parameters}/*"
      },
      # A claim is written once, then read to see which run wrote it
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "${local.results_arn}/locks/*" },
      { Effect = "Allow", Action = "s3:PutObject", Resource = "${local.results_arn}/runs/*" },
      local.list_results,
    ]
    resolve_storage    = [local.read_pat_secrets]
    wait_for_submitter = [{ Effect = "Allow", Action = "logs:FilterLogEvents", Resource = "${local.uploads_arn}:*" }]
    sync               = [local.read_pat_secrets]
    finalize = [
      local.read_pat_secrets,
      # The run's receipt and results, and its outcome.json
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "${local.results_arn}/runs/*" },
      local.list_results,
    ]
    # Read only: the runs, their outcome.json, and Logs Insights queries of the run's log groups
    explorer = [
      { Effect = "Allow", Action = "states:ListExecutions", Resource = local.state_machine_arn },
      { Effect = "Allow", Action = ["states:DescribeExecution", "states:GetExecutionHistory"], Resource = local.execution_arns },
      { Effect = "Allow", Action = "s3:GetObject", Resource = "${local.results_arn}/runs/*" },
      # A run without outcome.json reads as NoSuchKey, not AccessDenied
      local.list_results,
      {
        Effect   = "Allow"
        Action   = ["logs:StartQuery", "logs:GetQueryResults"]
        Resource = [for group in local.run_log_groups : "arn:aws:logs:${var.region}:${var.account}:log-group:${group}:*"]
      },
      # StopQuery has no resource type: only the ID of the query, which StartQuery returned
      { Effect = "Allow", Action = "logs:StopQuery", Resource = "*" },
    ]
  }
}

resource "aws_iam_role_policy" "function" {
  for_each = local.functions

  name   = "access"
  role   = aws_iam_role.function[each.key].name
  policy = jsonencode({ Version = "2012-10-17", Statement = local.function_policies[each.key] })

  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_log_group" "function" {
  for_each = local.functions

  name              = "/aws/lambda/${each.value}"
  retention_in_days = 365

  lifecycle {
    destroy = false
  }
}

locals {
  synapse_environment = {
    SYNAPSE_ENDPOINT = var.synapse_endpoint
    # Python hides DeprecationWarning by default; log synapseclient's (once per call site), so a
    # deprecation shows up before the major version that removes it
    PYTHONWARNINGS = "default::DeprecationWarning"
  }
  function_settings = {
    # Lambda's most, for a sidecar of up to 1 GiB (prepare.MAX_SIDECAR_BYTES): Prepare holds its
    # bytes while the validator checks them, then its parsed JSON
    prepare = {
      handler = "prepare.handler"
      zip     = var.lambda_zips.prepare
      timeout = 900
      memory  = 10240
      environment = {
        SIDECAR_FILENAME  = var.sync.sidecar_filename
        BUCKET_PARAMETERS = local.bucket_parameters
        RESULTS_BUCKET    = module.results_bucket.bucket
      }
    }
    resolve_storage = {
      handler     = "sync.resolve_storage"
      zip         = var.lambda_zips.sync
      timeout     = 120
      memory      = 512
      environment = local.synapse_environment
    }
    # Each invocation indexes SYNC.files_per_batch files, a few Synapse calls each
    sync = {
      handler     = "sync.handler"
      zip         = var.lambda_zips.sync
      timeout     = 900
      memory      = 1024
      environment = local.synapse_environment
    }
    # Waits for CloudTrail by itself, then returns
    wait_for_submitter = {
      handler = "uploader.handler"
      zip     = var.lambda_zips.prepare
      timeout = local.submitter_wait_seconds + 60
      memory  = 256
      environment = {
        UPLOADS_LOG_GROUP       = local.uploads
        WAIT_SECONDS            = local.submitter_wait_seconds
        SYNAPSE_AWS_ACCOUNT_IDS = join(",", var.synapse_aws_account_ids)
      }
    }
    # Lambda's most: Finalize holds the receipt, every file's result and the report
    finalize = {
      handler = "finalize.handler"
      zip     = var.lambda_zips.sync
      timeout = 300
      memory  = 10240
      environment = merge(local.synapse_environment, {
        RESULTS_BUCKET    = module.results_bucket.bucket
        METRICS_NAMESPACE = local.metrics_namespace
      })
    }
    # One widget call, whose Logs Insights queries stop after 40 s
    explorer = {
      handler = "explorer.handler"
      zip     = var.lambda_zips.explorer
      timeout = 60
      memory  = 512
      environment = {
        STATE_MACHINE_ARN  = local.state_machine_arn
        RESULTS_BUCKET     = module.results_bucket.bucket
        FINALIZE_LOG_GROUP = "/aws/lambda/${local.functions.finalize}"
        RUN_LOG_GROUPS     = join(",", local.run_log_groups)
      }
    }
  }
}

# arm64, the architecture the sync bundle's compiled wheels are built for
resource "aws_lambda_function" "function" {
  for_each = local.functions

  function_name    = each.value
  role             = aws_iam_role.function[each.key].arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = local.function_settings[each.key].handler
  filename         = local.function_settings[each.key].zip.path
  source_code_hash = local.function_settings[each.key].zip.hash
  timeout          = local.function_settings[each.key].timeout
  memory_size      = local.function_settings[each.key].memory
  # A run function's spans go to X-Ray, under the function's name
  environment {
    variables = merge(local.function_settings[each.key].environment, contains(keys(local.run_functions), each.key) ? {
      OTEL_EXPORTER_OTLP_TRACES_ENDPOINT = "https://xray.${var.region}.amazonaws.com/v1/traces"
      OTEL_SERVICE_NAME                  = each.value
    } : {})
  }
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function[each.key].name
  }
  depends_on = [aws_iam_role_policy_attachment.function_logs, aws_iam_role_policy.function]

  lifecycle {
    destroy = false
  }
}

# Each function's Errors alarm, which Vanta requires of every Lambda function
resource "aws_cloudwatch_metric_alarm" "function_errors" {
  for_each = local.functions

  # Named after var.prefix, as the alarm topic's policy requires
  alarm_name          = "${trimprefix(each.value, "customWidget-")}-errors"
  alarm_description   = "Lambda ${each.value} had ${var.lambda_errors_per_5_minutes}+ errors in 5 minutes. Check its log group, ${aws_cloudwatch_log_group.function[each.key].name}."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = each.value }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = var.lambda_errors_per_5_minutes
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]

  lifecycle {
    destroy = false
  }
}

# The results bucket: each run's receipt, files and per-file results, under runs/<run ID>/, and
# each batch's claim, under locks/

module "results_bucket" {
  source = "../hardened-bucket"

  name       = "${var.prefix}-sync-results-${var.account}"
  tags       = var.data_store_tags
  statements = []
}

# A result's version becomes noncurrent when it expires: S3 deletes it the next day
resource "aws_s3_bucket_lifecycle_configuration" "results" {
  bucket = module.results_bucket.bucket
  rule {
    id     = "retention"
    status = "Enabled"
    filter {}
    expiration {
      days = var.sync.results_retention_days
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
  }
  depends_on = [module.results_bucket]

  lifecycle {
    destroy = false
  }
}

# The state machine

resource "aws_iam_role" "state_machine" {
  name = local.run_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "states.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        ArnLike      = { "aws:SourceArn" = "arn:aws:states:${var.region}:${var.account}:stateMachine:*" }
        StringEquals = { "aws:SourceAccount" = var.account }
      }
    }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_iam_role_policy" "state_machine" {
  name = "run"
  role = aws_iam_role.state_machine.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = "lambda:InvokeFunction"
        # Every function but the run explorer, which only the dashboard invokes
        Resource = flatten([for k, arn in local.function_arns : [arn, "${arn}:*"] if k != "explorer"])
      },
      # The Distributed Map's results
      {
        Effect   = "Allow"
        Action   = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:ListMultipartUploadParts", "s3:PutObject"]
        Resource = "arn:aws:s3:::${module.results_bucket.bucket}/*"
      },
      # The Distributed Map runs each batch of items as a child execution
      {
        Effect   = "Allow"
        Action   = "states:StartExecution"
        Resource = local.state_machine_arn
      },
      {
        Effect   = "Allow"
        Action   = ["states:DescribeExecution", "states:StopExecution"]
        Resource = "arn:aws:states:${var.region}:${var.account}:execution:${local.run_name}:*"
      },
      {
        Effect   = "Allow"
        Action   = "states:RedriveExecution"
        Resource = "arn:aws:states:${var.region}:${var.account}:execution:${local.run_name}/*:*"
      },
      # Its error log
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogDelivery", "logs:DeleteLogDelivery", "logs:DescribeLogGroups",
          "logs:DescribeResourcePolicies", "logs:GetLogDelivery", "logs:ListLogDeliveries",
          "logs:PutResourcePolicy", "logs:UpdateLogDelivery",
        ]
        Resource = "*"
      },
    ]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_log_group" "state_machine" {
  name              = "/aws/vendedlogs/states/${local.run_name}"
  retention_in_days = 365

  lifecycle {
    destroy = false
  }
}

resource "aws_sfn_state_machine" "sync" {
  name     = local.run_name
  role_arn = aws_iam_role.state_machine.arn
  type     = "STANDARD"
  definition = jsonencode({
    StartAt        = "Prepare"
    TimeoutSeconds = 86400
    States = {
      Prepare = {
        Type     = "Task"
        Resource = local.function_arns.prepare
        Parameters = {
          "detail.$"        = "$"
          "run_id.$"        = "$$.Execution.Name"
          "execution_arn.$" = "$$.Execution.Id"
          "start_time.$"    = "$$.Execution.StartTime"
        }
        # Its own claim lets a retried Prepare go on; an event of no sidecar fails at once
        Retry = [local.lambda_retry, { ErrorEquals = ["InvalidSidecarError"], MaxAttempts = 0 }, local.task_retry]
        Next  = "CheckBusy"
      }
      CheckBusy = {
        Type    = "Choice"
        Choices = [{ Variable = "$.busy", BooleanEquals = true, Next = "BatchBusy" }]
        Default = "ResolveStorage"
      }
      # Another run claimed the batch
      BatchBusy = { Type = "Succeed" }
      # Missing setup (no project, or no location on the bucket) fails at once; anything else
      # is retried. The first matching retrier applies
      ResolveStorage = {
        Type       = "Task"
        Resource   = local.function_arns.resolve_storage
        ResultPath = "$.storage"
        Retry      = [local.lambda_retry, { ErrorEquals = ["IndexingError"], MaxAttempts = 0 }, local.task_retry]
        Catch      = [local.catch]
        Next       = "CheckRejected"
      }
      CheckRejected = {
        Type    = "Choice"
        Choices = [{ Variable = "$.rejected", BooleanEquals = true, Next = "Finalize" }]
        Default = "WaitForSubmitter"
      }
      WaitForSubmitter = {
        Type       = "Task"
        Resource   = local.function_arns.wait_for_submitter
        ResultPath = "$.uploader"
        Retry      = [local.lambda_retry, local.task_retry]
        Catch      = [local.catch]
        Next       = "SyncFiles"
      }
      SyncFiles = {
        Type = "Map"
        # Prepare's items.json: the files to register, each with its key, size and MD5
        ItemReader = {
          Resource     = "arn:aws:states:::s3:getObject"
          ReaderConfig = { InputType = "JSON" }
          Parameters   = { Bucket = module.results_bucket.bucket, "Key.$" = "$.items_key" }
        }
        ItemBatcher = {
          MaxItemsPerBatch = var.sync.files_per_batch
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
        ItemProcessor = {
          ProcessorConfig = { Mode = "DISTRIBUTED", ExecutionType = "STANDARD" }
          StartAt         = "SyncFile"
          States = {
            SyncFile = {
              Type     = "Task"
              Resource = local.function_arns.sync
              Retry    = [local.lambda_retry, local.task_retry]
              End      = true
            }
          }
        }
        MaxConcurrency             = var.sync.max_concurrency
        ToleratedFailurePercentage = var.sync.tolerated_failure_percentage
        # Without a writer, every file's result goes into the state output (256 KiB limit).
        # Finalize reads them from runs/<run ID>/map/
        ResultWriter = {
          Resource   = "arn:aws:states:::s3:putObject"
          Parameters = { Bucket = module.results_bucket.bucket, "Prefix.$" = "$.results_prefix" }
        }
        ResultPath = "$.results"
        Catch      = [local.catch]
        Next       = "Finalize"
      }
      Finalize = {
        Type       = "Task"
        Resource   = local.function_arns.finalize
        ResultPath = "$.finalize"
        Retry      = [local.lambda_retry, local.task_retry]
        Next       = "CheckOutcome"
      }
      CheckOutcome = {
        Type    = "Choice"
        Choices = [{ Variable = "$.finalize.outcome", StringEquals = "FAILED", Next = "Failed" }]
        Default = "Synced"
      }
      # Finalize's cause: the caught error, the failed batches and files, the unpublished report
      Failed = {
        Type      = "Fail"
        Error     = "SyncFailed"
        CausePath = "$.finalize.cause"
      }
      Synced = { Type = "Succeed" }
    }
  })
  # Every event, which the dashboard's run widgets read, without any state's input or output
  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.state_machine.arn}:*"
    level                  = "ALL"
    include_execution_data = false
  }
  depends_on = [aws_iam_role_policy.state_machine, aws_lambda_function.function]

  lifecycle {
    destroy = false
  }
}

# The sidecar rule, which starts a run

resource "aws_sqs_queue" "sidecar_dlq" {
  name                      = "${local.rule_name}-dlq"
  message_retention_seconds = 1209600

  lifecycle {
    destroy = false
  }
}

resource "aws_sqs_queue_policy" "sidecar_dlq" {
  queue_url = aws_sqs_queue.sidecar_dlq.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = "sqs:*"
        Resource  = local.dlq_arn
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "SidecarRuleDeadLetters"
        Effect    = "Allow"
        Principal = { Service = "events.amazonaws.com" }
        Action    = "sqs:SendMessage"
        Resource  = local.dlq_arn
        Condition = { ArnLike = { "aws:SourceArn" = local.rule_arns } }
      },
    ]
  })

  lifecycle {
    destroy = false
  }
}

# A rule's name is at most 64 characters, and a bucket's 63, so each rule is named after a hash
# of its bucket's name, which its description gives
resource "aws_cloudwatch_event_rule" "sidecar_created" {
  for_each = var.buckets

  name        = "${local.rule_name}-${substr(sha1(each.key), 0, 8)}"
  description = "S3 → Synapse sync: a ${var.sync.sidecar_filename} landed in a data folder of ${each.key}"
  event_pattern = jsonencode({
    source      = ["aws.s3"]
    detail-type = ["Object Created"]
    detail = {
      bucket = { name = [each.key] }
      object = { key = [{ suffix = "/${var.sync.sidecar_filename}" }] }
    }
  })
}

resource "aws_iam_role" "sidecar_rule" {
  name = local.rule_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_iam_role_policy" "sidecar_rule" {
  name = "start-run"
  role = aws_iam_role.sidecar_rule.name
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "states:StartExecution", Resource = local.state_machine_arn }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_event_target" "sidecar_created" {
  for_each = var.buckets

  rule       = aws_cloudwatch_event_rule.sidecar_created[each.key].name
  target_id  = "start-run"
  arn        = aws_sfn_state_machine.sync.arn
  role_arn   = aws_iam_role.sidecar_rule.arn
  input_path = "$.detail"
  retry_policy {
    maximum_retry_attempts       = 3
    maximum_event_age_in_seconds = 86400
  }
  dead_letter_config {
    arn = aws_sqs_queue.sidecar_dlq.arn
  }
}

# Who uploaded each sidecar: the audit trail (infra/audit.tf) records each write of a provider
# bucket's objects, and EventBridge gets each CloudTrail event. Each bucket's uploaded rule puts
# the event of each sidecar write in the uploads log group, where WaitForSubmitter finds it

resource "aws_cloudwatch_log_group" "sidecar_uploads" {
  name              = local.uploads
  retention_in_days = 365

  lifecycle {
    destroy = false
  }
}

# EventBridge writes to a log group only as this policy of the account's lets it
resource "aws_cloudwatch_log_resource_policy" "sidecar_uploads" {
  policy_name = "${var.prefix}-sidecar-uploads"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "SidecarUploadedRules"
      Effect    = "Allow"
      Principal = { Service = ["events.amazonaws.com", "delivery.logs.amazonaws.com"] }
      Action    = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource  = "${local.uploads_arn}:*"
      Condition = { ArnLike = { "aws:SourceArn" = "arn:aws:events:${var.region}:${var.account}:rule/${var.prefix}-sidecar-uploaded-*" } }
    }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_event_rule" "sidecar_uploaded" {
  for_each = var.buckets

  name        = "${var.prefix}-sidecar-uploaded-${substr(sha1(each.key), 0, 8)}"
  description = "S3 → Synapse sync: who wrote a ${var.sync.sidecar_filename} in a folder of ${each.key}"
  event_pattern = jsonencode({
    source      = ["aws.s3"]
    detail-type = ["AWS API Call via CloudTrail"]
    detail = {
      eventSource = ["s3.amazonaws.com"]
      # The writes that make an object a contributor uploads
      eventName = ["PutObject", "CompleteMultipartUpload"]
      # CloudTrail records a refused write too, with its errorCode
      errorCode = [{ exists = false }]
      requestParameters = {
        bucketName = [each.key]
        key        = [{ suffix = "/${var.sync.sidecar_filename}" }]
      }
    }
  })
}

resource "aws_cloudwatch_event_target" "sidecar_uploaded" {
  for_each = var.buckets

  rule       = aws_cloudwatch_event_rule.sidecar_uploaded[each.key].name
  target_id  = "uploads-log-group"
  arn        = aws_cloudwatch_log_group.sidecar_uploads.arn
  depends_on = [aws_cloudwatch_log_resource_policy.sidecar_uploads]
}

# The alarms, each emailed through one topic

resource "aws_sns_topic" "alarms" {
  name = "${var.prefix}-alarms"

  lifecycle {
    destroy = false
  }
}

resource "aws_sns_topic_policy" "alarms" {
  arn = aws_sns_topic.alarms.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "sns:Publish"
        Resource  = local.alarms_arn
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        # This policy replaces SNS's default one, without which no CloudWatch alarm could publish
        Sid       = "Alarms"
        Effect    = "Allow"
        Principal = { Service = "cloudwatch.amazonaws.com" }
        Action    = "sns:Publish"
        Resource  = local.alarms_arn
        # Only this pipeline's alarms, each named after var.prefix
        Condition = {
          StringEquals = { "aws:SourceAccount" = var.account }
          ArnLike      = { "aws:SourceArn" = "arn:aws:cloudwatch:${var.region}:${var.account}:alarm:${var.prefix}-*" }
        }
      },
    ]
  })

  lifecycle {
    destroy = false
  }
}

# Confirm the subscription email once
# An ALARM_EMAIL that config changes or clears destroys it, which unsubscribes the address
resource "aws_sns_topic_subscription" "alarm_email" {
  count = var.alarm_email == "" ? 0 : 1

  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_event_rule" "run_failed" {
  name        = "${local.run_name}-failed"
  description = "Email each failed, timed-out or aborted sync run"
  event_pattern = jsonencode({
    source      = ["aws.states"]
    detail-type = ["Step Functions Execution Status Change"]
    detail = {
      stateMachineArn = [local.state_machine_arn]
      status          = ["FAILED", "TIMED_OUT", "ABORTED"]
    }
  })

  lifecycle {
    destroy = false
  }
}

# The failed-run rule publishes as this role, so the topic's policy grants EventBridge nothing: no
# rule in another account can pass a role of this one
resource "aws_iam_role" "run_failed" {
  name = "${local.run_name}-failed"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_iam_role_policy" "run_failed" {
  name = "email-failed-run"
  role = aws_iam_role.run_failed.name
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sns:Publish", Resource = local.alarms_arn }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_event_target" "run_failed" {
  rule     = aws_cloudwatch_event_rule.run_failed.name
  arn      = aws_sns_topic.alarms.arn
  role_arn = aws_iam_role.run_failed.arn
  input_transformer {
    input_paths = {
      status       = "$.detail.status"
      input        = "$.detail.input"
      error        = "$.detail.error"
      cause        = "$.detail.cause"
      executionArn = "$.detail.executionArn"
    }
    input_template = <<-EOT
      "S3 → Synapse sync run <status>"
      "Input: <input>"
      "Error: <error>"
      "Cause: <cause>"
      "https://${var.region}.console.aws.amazon.com/states/home?region=${var.region}#/v2/executions/details/<executionArn>"
    EOT
  }

  lifecycle {
    destroy = false
  }
}

resource "aws_cloudwatch_metric_alarm" "sidecar_dlq" {
  alarm_name          = "${local.rule_name}-dlq-messages"
  alarm_description   = "EventBridge failed to start an S3 → Synapse sync run"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.sidecar_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  lifecycle {
    destroy = false
  }
}

# Vanta requires an age alarm on every queue, at 5000 s or less
resource "aws_cloudwatch_metric_alarm" "sidecar_dlq_age" {
  alarm_name          = "${local.rule_name}-dlq-age"
  alarm_description   = "A sidecar event has sat in the DLQ for an hour: redrive or purge it"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.sidecar_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 3600
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  lifecycle {
    destroy = false
  }
}
