# The pipeline's CloudWatch dashboard, rapid-<env>-sync: every run together, the functions and
# queues, then the run explorer. The explorer is a custom widget whose function
# (src/lambda_explorer/) lists every run in the dashboard's time range, then shows any one of
# them. No widget names a bucket.
#
# Each log widget shows a few named columns, never a whole log line (@message): a row's
# expansion in Logs Insights has the whole line.

locals {
  outcomes = ["SUCCEEDED", "SUCCEEDED_WITH_FINDINGS", "FAILED"]
  # A file's statuses in the report, each a run metric (finalize.run_metrics)
  statuses = ["REGISTERED", "UNEXPECTED", "MISSING", "SIZE_MISMATCH", "ERROR"]
  queries = {
    recent_runs = <<-EOT
      filter event = "run_finalized"
      | fields @timestamp as time, round(DurationSeconds) as seconds
      | display time, batch_id, Outcome, BatchesFailed, Files, ${join(", ", local.statuses)}, sidecar_status, seconds, run_id
      | sort @timestamp desc
      | limit 100
    EOT
    # Step Functions' events name their execution. A Map batch is a child execution,
    # <state machine>/<Map label>:<ID>, which the pattern leaves out
    failed_runs      = <<-EOT
      filter type in ["ExecutionFailed", "ExecutionAborted", "ExecutionTimedOut"] and execution_arn like /execution:[^\/:]+:[^:\/]+$/
      | parse execution_arn /:(?<run_id>[^:]+)$/
      | fields @timestamp as time, replace(type, "Execution", "") as outcome, details.error as error, substr(replace(details.cause, "\n", " "), 0, 220) as cause
      | display time, outcome, error, run_id, cause
      | sort @timestamp desc
      | limit 100
    EOT
    files_per_minute = <<-EOT
      filter event = "file_sync"
      | stats count(*) as files by bin(1m)
    EOT
    # A Map batch's states are its child execution's. A Choice, Succeed or Fail state takes no time
    stage_durations = <<-EOT
      filter type like /^(Task|Map)State(Entered|Exited)$/
      | fields details.name as state
      | stats (max(@timestamp) - min(@timestamp)) / 1000 as seconds by state, execution_arn
      | stats count(*) as times, round(pct(seconds, 50), 1) as p50_s, round(pct(seconds, 95), 1) as p95_s, round(max(seconds), 1) as max_s by state
      | sort p95_s desc
    EOT
    # Lambda's REPORT line of each invocation: only a cold start's has @initDuration
    lambda_health = <<-EOT
      filter @type = "REPORT"
      | parse @log /\/aws\/lambda\/(?<lambda>.+)$/
      | stats count(*) as invocations, sum(ispresent(@initDuration)) as cold_starts, round(pct(@duration, 95)) as p95_ms, round(max(@duration)) as max_ms, round(100 * max(@maxMemoryUsed / @memorySize)) as max_memory_pct, sum(strcontains(@message, "Status: timeout")) as timeouts by lambda
    EOT
    # synapseclient's line per call: HTTP Request: GET <url> "HTTP/1.1 200 OK"
    synapse_statuses = <<-EOT
      filter @message like "HTTP Request:"
      | parse @message /HTTP Request: \S+ \S+ "HTTP\/[0-9.]+ (?<code>\d{3})/
      | stats count(*) as requests, sum(strcontains(code, "429")) as throttled, sum(startsWith(code, "5")) as server_errors by bin(5m)
    EOT
  }
  state_logs = [aws_cloudwatch_log_group.state_machine.name]
  # A Logs Insights widget of the query over the log groups
  log_widget = {
    for name, groups in {
      recent_runs      = ["/aws/lambda/${local.functions.finalize}"]
      failed_runs      = local.state_logs
      files_per_minute = ["/aws/lambda/${local.functions.sync}"]
      stage_durations  = local.state_logs
      lambda_health    = [for name in values(local.functions) : "/aws/lambda/${name}"]
      synapse_statuses = [for k in ["resolve_storage", "sync", "finalize"] : "/aws/lambda/${local.functions[k]}"]
    } :
    name => join(" | ", concat([for group in groups : "SOURCE '${group}'"], [trimspace(local.queries[name])]))
  }
}

resource "aws_cloudwatch_dashboard" "sync" {
  dashboard_name = local.run_name
  # Widgets without x and y go left to right, a row at a time, on the 24-column grid
  dashboard_body = jsonencode({ widgets = concat([
    { type = "text", width = 24, height = 1, properties = { markdown = "## Runs" } },
    {
      type = "metric", width = 8, height = 6
      properties = {
        title = "Executions", region = var.region, stat = "Sum", period = 300
        metrics = [
          for metric in ["Started", "Succeeded", "Failed", "Aborted", "TimedOut"] :
          ["AWS/States", "Executions${metric}", "StateMachineArn", local.state_machine_arn, { label = lower(metric) }]
        ]
      }
    },
    {
      type = "metric", width = 8, height = 6
      properties = {
        title = "Runs by outcome, and the longest run (s)", region = var.region, stat = "Sum", period = 300
        metrics = concat(
          [for outcome in local.outcomes : [local.metrics_namespace, "Runs", "Outcome", outcome, { label = outcome }]],
          [[local.metrics_namespace, "DurationSeconds", { stat = "Maximum", yAxis = "right", label = "longest run" }]],
        )
      }
    },
    {
      type = "alarm", width = 8, height = 6
      properties = {
        title = "Alarms"
        alarms = concat(
          [for alarm in aws_cloudwatch_metric_alarm.function_errors : alarm.arn],
          [aws_cloudwatch_metric_alarm.sidecar_dlq.arn, aws_cloudwatch_metric_alarm.sidecar_dlq_age.arn],
        )
      }
    },
    {
      type       = "log", width = 24, height = 9
      properties = { title = "Recent runs: how each ended, its files by status, and its seconds", region = var.region, view = "table", query = local.log_widget.recent_runs }
    },
    # From Step Functions' events, so it lists runs that never reached Finalize too
    {
      type       = "log", width = 24, height = 7
      properties = { title = "Failed, aborted and timed-out runs: why each stopped", region = var.region, view = "table", query = local.log_widget.failed_runs }
    },
    {
      type       = "log", width = 8, height = 6
      properties = { title = "Files indexed per minute", region = var.region, view = "timeSeries", query = local.log_widget.files_per_minute }
    },
    {
      type = "metric", width = 8, height = 6
      properties = {
        title   = "Files by status, all runs per period", region = var.region, stat = "Sum", period = 300
        metrics = [for status in local.statuses : [local.metrics_namespace, status, { label = status }]]
      }
    },
    {
      type       = "log", width = 8, height = 6
      properties = { title = "Stage durations, all runs: which stage is slow", region = var.region, view = "table", query = local.log_widget.stage_durations }
    },
    { type = "text", width = 24, height = 1, properties = { markdown = "## Functions, Synapse and queues" } },
    ], [
    for metric, stat in { Invocations = "Sum", Errors = "Sum", Duration = "Maximum", Throttles = "Sum" } : {
      type                            = "metric", width = 6, height = 6
      properties = {
        title   = stat == "Maximum" ? "${metric} (max)" : metric, region = var.region, stat = stat, period = 300
        metrics = [for k, name in local.functions : ["AWS/Lambda", metric, "FunctionName", name, { label = k }]]
      }
    }
    ], [
    {
      type       = "log", width = 18, height = 6
      properties = { title = "Cold starts, memory and timeouts: each function's health", region = var.region, view = "table", query = local.log_widget.lambda_health }
    },
    {
      type = "metric", width = 6, height = 6
      properties = {
        title = "Sync concurrency", region = var.region, period = 60
        metrics = [
          for stat in ["Maximum", "Average"] :
          ["AWS/Lambda", "ConcurrentExecutions", "FunctionName", local.functions.sync, { stat = stat, label = stat }]
        ]
        # The limit is per run: concurrent runs add up past it
        annotations = { horizontal = [{ value = var.sync.max_concurrency, label = "SYNC.max_concurrency" }] }
      }
    },
    {
      type       = "log", width = 8, height = 6
      properties = { title = "Synapse HTTP status codes", region = var.region, view = "timeSeries", query = local.log_widget.synapse_statuses }
    },
    {
      type = "metric", width = 8, height = 6
      properties = {
        title = "Uploader wait: WaitForSubmitter's duration (ms)", region = var.region, period = 300
        metrics = [
          for stat in ["Average", "Maximum"] :
          ["AWS/Lambda", "Duration", "FunctionName", local.functions.wait_for_submitter, { stat = stat, label = stat }]
        ]
        annotations = { horizontal = [{ value = local.submitter_wait_seconds * 1000, label = "the wait's limit" }] }
      }
    },
    {
      type = "metric", width = 8, height = 6
      properties = {
        title = "Sidecar rule DLQ: its depth, and its oldest message's age (s)", region = var.region, stat = "Maximum", period = 300
        metrics = [
          ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.sidecar_dlq.name, { label = "depth" }],
          ["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", aws_sqs_queue.sidecar_dlq.name, { label = "age", yAxis = "right" }],
        ]
      }
    },
    {
      type = "metric", width = 8, height = 6
      properties = {
        # Each bucket's two rules, by their name's prefix, so no widget lists the buckets
        title = "Sidecar rules' failed invocations", region = var.region, period = 300
        metrics = [[{
          expression = "SEARCH('{AWS/Events,RuleName} MetricName=\"FailedInvocations\" RuleName=${var.prefix}-sidecar', 'Sum', 300)"
        }]]
      }
    },
    {
      type       = "text", width = 24, height = 2
      properties = { markdown = "## One run\nThe run explorer lists every run in the dashboard's time range: open a run by its run ID, and go back by the link at the top. Hover over a column, label or badge for what it shows." }
    },
    {
      type = "custom", width = 24, height = 20
      properties = {
        title    = "Run explorer: every run, then one run"
        endpoint = local.function_arns.explorer
        updateOn = { refresh = true, resize = false, timeRange = true }
      }
    },
  ]) })

  lifecycle {
    destroy = false
  }
}
