# Observability

A run leaves records for two audiences. The batch's report in Synapse is for the people who sent and use the data. Everything else stays in the pipeline's AWS account, in CloudWatch and the [results bucket](../reference/glossary.md#results-bucket), where only that account's access controls reach it.

## What each record is for

| Record | Where | Holds |
|---|---|---|
| The report | Synapse, [`intake-reports`](../reference/glossary.md#intake-reports-folder) | each file's status and findings, for anyone with [`download`](../reference/schemas.md#acl.download) on it, from the project's [`project_acl`](../reference/schemas.md#project.project_acl) or its [`report_acl`](../reference/schemas.md#project.report_acl) |
| The run's files | [results bucket](../reference/glossary.md#results-bucket), [`runs/<runId>/`](run.md) | the receipt, the items to register, each [Map batch](../reference/glossary.md#map-batch)'s results and [`outcome.json`](../reference/glossary.md#outcome) |
| Log lines | CloudWatch Logs, one group per function and one for the [state machine](run.md) | one JSON line per event of the pipeline's own. Every function's lines but the [recorder](run.md#waitforsubmitter)'s name the run by [`runId`](../reference/glossary.md#run-id). |
| Run metrics | CloudWatch metrics, namespace [`rapid/Intake`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) | runs by outcome, files by status, durations and failed Map batches |
| Traces | CloudWatch, the [`aws/spans`](#a-setting-of-the-whole-account) log group | one trace per run, with a span per stage, per file and per AWS or Synapse call |
| Alarms | CloudWatch alarms, through an [SNS topic](#alarms) | an email to [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) for each failed run and each failing function or queue |

[`outcome.json`](../reference/glossary.md#outcome) holds more than the report, such as a failed file's error type and message (at most 500 characters), how the uploader was decided and what the run published. A file of a failed [Map batch](../reference/glossary.md#map-batch) has no error of its own there. The report leaves a failed file's error message out, since every principal with [`download`](../reference/schemas.md#acl.download) on the report can read it.

## The dashboard

The [pipeline stack](../reference/glossary.md#pipeline-stack)'s CloudWatch dashboard, named for the stack, shows these records in three parts ([`add_dashboard`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/dashboard.py)):

- **Every run together.** Executions, runs by outcome, files by status, each stage's duration and the alarms' state, with the latest runs and the failed runs from their log lines.
- **The functions, Synapse and the queues.** Each function's invocations, errors, duration, throttles, cold starts and memory, Sync's concurrency, Synapse's HTTP status codes, the wait for the uploader's record, and the dead-letter queues.
- **One run at a time.** The run explorer widget lists every run in the dashboard's time range, then shows any one run, then any one of its files ([`explorer.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_explorer/explorer.py)). The explorer is a Lambda function that only reads the runs' files in the results bucket, the executions' histories and the log groups.

## Alarms

Every alarm, and the rule for failed runs, notifies [`AlarmTopic`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), an SNS topic that emails [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) when it is set.

| Alarm or rule | Notifies when |
|---|---|
| [`SyncFailedRule`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) | A run's execution fails, times out or is stopped. The message has the [run ID](../reference/glossary.md#run-id), the time, the status, the error and cause, the input and a console link to the execution. |
| [`<stack>-<function>-errors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/alarms.py) | A Lambda function's [`Errors`](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics-types.html) metric reaches [`LAMBDA_ERROR_ALARMS.errors_per_5_minutes`](../reference/schemas.md#awsconfig.lambda_error_alarms.errors_per_5_minutes) (1 by default) in 5 minutes. Every Lambda function of every stack has this alarm, which notifies again on recovery. |
| [`SidecarRuleDLQAlarm`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) | A run did not start: [`SidecarCreatedRule`](run.md#what-starts-a-run)'s event is in its dead-letter queue. |
| [`SidecarRuleDLQAgeAlarm`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), [`SubmitterRuleDLQAgeAlarm`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) | An event has been in a dead-letter queue for an hour: a run that did not start, or an [uploader record](run.md#waitforsubmitter) that was not saved. |
| [`SyncFailedRuleAlarm`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) | [`SyncFailedRule`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) could not publish a failed run's message. |

## Metrics without a run dimension

[Finalize](run.md#finalize) writes each run's metrics as one [`run_finalized`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) log line in CloudWatch's [embedded metric format](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch_Embedded_Metric_Format.html). [`Runs`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) is counted by [`Environment`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) and [`Outcome`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), and every other metric by [`Environment`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) only.

No metric has a run or batch dimension, which would make a new metric for every run. The run and batch IDs are on the [`run_finalized`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) log line.

## One trace per run

With [`TELEMETRY.enabled`](../reference/schemas.md#telemetry.enabled), every pipeline Lambda but the [run explorer](#the-dashboard)'s sends [OpenTelemetry](https://opentelemetry.io/docs/concepts/signals/traces/) spans. [Prepare](run.md#prepare)'s span is the root of the run's trace, and its [`traceparent`](../reference/schemas.md#runcontext.traceparent) travels in the [run context](../reference/glossary.md#run-context) to every later stage and into each [Map batch](../reference/glossary.md#map-batch), so a run of thousands of files is still one trace. Each span started in a stage carries the run's [`rapid.run.id`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py).

The spans go as [OTLP](https://opentelemetry.io/docs/specs/otlp/) over HTTP to the region's X-Ray endpoint, signed with each function's own role, and X-Ray stores them in the [`aws/spans`](#a-setting-of-the-whole-account) log group. Nothing leaves the account, and no collector or agent runs beside the functions.

Telemetry never fails a run. An export that fails, or a flush that does not finish before the handler returns, logs a [`span_export_failed`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py) warning, so a missing span is never silent.

## Keeping identifying values out

Spans carry IDs, counts, statuses, sizes, timings and error messages. Of the sidecar's values they carry only the batch ID and file paths, and they never carry contributors' Synapse user IDs or credentials.

- **Redacted by config.** A file path, a file name, a sidecar key or an exception message can still identify someone. [`TELEMETRY.redact_attributes`](../reference/schemas.md#telemetry.redact_attributes) lists the [attributes](#identifying-attributes) whose values are replaced with `[REDACTED]` before export. Prod lists the file and sidecar attributes, and cuts every span name at its first `: `, since some synapseclient span names hold a folder's name.
- **Query strings, always.** Every URL's query string, which may hold a presigned URL's signature, is stripped from spans and from synapseclient's request log lines.
- **State input and output, always.** The [state machine](run.md) logs every Step Functions event without any state's input or output.

<a id="identifying-attributes"></a>The attributes that [`TELEMETRY.redact_attributes`](../reference/schemas.md#telemetry.redact_attributes) can list, since their values can identify someone:

| Attribute | On | Holds |
|---|---|---|
| [`rapid.file.path`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) | each file's span | the file's [`relativePath`](../reference/schemas.md#reportrow.relativepath) |
| [`rapid.file.name`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) | each file's span | the last segment of the file's key |
| [`rapid.sidecar.key`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py) | every stage span | the sidecar's S3 key |
| [`synapse.file.name`](https://github.com/Sage-Bionetworks/synapsePythonClient) | synapseclient's spans | a file's name |
| [`exception.message`](https://opentelemetry.io/docs/specs/semconv/registry/attributes/exception/#exception-message) | a span that raised | the exception's message. Listing it also redacts the stack trace and the span status, which repeat the message. |

## A setting of the whole account

!!! warning "Telemetry turns Transaction Search on for the whole account and region"
    Turning telemetry on also turns on X-Ray [Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search.html), a setting of the whole AWS account and region rather than of the stack ([`TransactionSearch`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py)). Turning telemetry off, or deleting the [pipeline stack](../reference/glossary.md#pipeline-stack), turns it off for the whole account and region, so each environment's pipeline stack owns its account's setting.

While Transaction Search is on, X-Ray puts every span sent in that account and region in [`aws/spans`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), the pipeline's or not, and indexes 1% of them as trace summaries.

An account and region hold one Transaction Search setting. A second pipeline stack there deploys with the CDK context [`transaction_search_owned_elsewhere`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) set, as in `cdk deploy --context transaction_search_owned_elsewhere=true`, and leaves the setting to the stack that owns it.
