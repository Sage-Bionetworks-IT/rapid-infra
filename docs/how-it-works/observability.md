# Observability

A run leaves records for two audiences.
The run and the batch's report in Synapse are for the people who sent and use the data.
Everything else stays in the stack's AWS account, in CloudWatch and the [results bucket](../reference/glossary.md#results-bucket), where only that account's access controls reach it.

## What each record is for

| Record | Where | Holds |
|---|---|---|
| The run | Synapse, the [Upload Task](../reference/glossary.md#upload-task)'s run | its state, progress, message and outcome, for anyone who can view the project |
| The report | Synapse, [`intake-reports`](../reference/glossary.md#intake-reports-folder) | each file's status and findings, for anyone with [`download`](../reference/schemas.md#acl.download) on it, from the project's [`project_acl`](../reference/schemas.md#project.project_acl) or its [`report_acl`](../reference/schemas.md#project.report_acl) |
| The run's files | [results bucket](../reference/glossary.md#results-bucket), [`runs/<runId>/`](run.md) | the receipt, the items to register, each [Map batch](../reference/glossary.md#map-batch)'s results and [`outcome.json`](../reference/glossary.md#outcome) |
| Log lines | CloudWatch Logs, one group per function and one per [state machine](run.md), each kept 365 days | one JSON line per event of the executors' own, each naming the run by its [`runId`](../reference/glossary.md#run-id) |
| Run metrics | CloudWatch metrics, namespace `rapid-<env>/Intake` | runs by outcome, files by status, durations and failed Map batches |
| Traces | CloudWatch, the [`aws/spans`](#a-setting-of-the-whole-account) log group | one trace per run, [Synapse's](#one-trace-per-run), with a span per stage, per file and per AWS or Synapse call |
| Alarms | CloudWatch alarms, through an [SNS topic](#alarms) | an email to [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) for each failed run and each failing function or queue |
| The audit trail | the [audit bucket](../reference/glossary.md#audit-bucket), through CloudTrail | every read and write of the objects of the provider buckets, the replica and the results bucket: who, when, from where, and which object ([The audit trail](#the-audit-trail)) |

[`outcome.json`](../reference/glossary.md#outcome) holds more than the report, such as a failed file's error type and message (at most 500 characters) and what the run published.
A file of a failed [Map batch](../reference/glossary.md#map-batch) has no error of its own there.
The report leaves a failed file's error message out, since every principal with [`download`](../reference/schemas.md#acl.download) on the report can read it.

## The audit trail

The trail `rapid-<env>-audit` records every read and write of the objects of the buckets that hold controlled data, their S3 data events, as CloudTrail log files in the [audit bucket](../reference/glossary.md#audit-bucket), `rapid-<env>-audit-<account>` ([`audit_trail`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py)).
Those buckets are the provider buckets, the replica, which holds a copy of their objects in another region, and the [results bucket](../reference/glossary.md#results-bucket), whose receipts and items list every file of a batch.
The trail records every region.
Each event names the object, the action, the time, and the principal with its account and source address, whether a contributor's upload credentials, Synapse or anyone else.

> **Note.** The audit bucket is a stand-in in the stack's own account.
> PSI-258 REQ-06 asks for these data events to be delivered to log-central, and whether and how they are (IT-5276) is IT's decision.

- **Locked.** Each log file is locked with S3 Object Lock in [`AUDIT.object_lock_mode`](../reference/schemas.md#audit.object_lock_mode) for [`AUDIT.retention_days`](../reference/schemas.md#audit.retention_days): 365 days by default, and 2,555 days, 7 years, in `prod`.
  It expires when its retention ends.
- **Only CloudTrail writes it, and no one bypasses its lock.** The audit bucket's policy denies every write but this trail's, under its `aws:SourceArn`, and denies `s3:BypassGovernanceRetention` and `s3:PutObjectRetention` to every principal, the account's administrators and the deploy role included.
  Undoing either takes changing the bucket's policy, which the next deploy puts back.
- **Governance mode, not compliance.** In [`GOVERNANCE`](../reference/schemas.md#audit.object_lock_mode.governance) mode, only that policy stops an early delete.
  [`COMPLIANCE`](../reference/schemas.md#audit.object_lock_mode.compliance) mode would stop even the account's root user, and cannot be undone for a file written in it, so whether `prod` switches to it is Milen's and IT's decision ([Deploying](../develop/deploy.md#the-audit-trail)).
- **Validated.** CloudTrail writes a digest file each hour, so [`aws cloudtrail validate-logs`](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-cli.html) shows whether any log file was changed or deleted.
- **Data events only.** The trail records no management events, such as a change to a bucket's policy: the AWS organization's own trail is assumed to record those for every account.
- **Kept when the stack drops it.** The trail and its bucket are kept, not deleted, when a stack no longer has a provider bucket or is destroyed.

## The dashboard

The stack's CloudWatch dashboard, named `rapid-<env>`, shows these records in four parts ([`infra/dashboard.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/dashboard.py)):

- **Every intake run together.** Executions, runs by outcome, files by status, each state's duration, the latest runs and the failed runs.
- **Apply runs and tokens.** The apply executions and what each changed, and each Invoke and Cleanup, so that every token secret written is seen deleted.
- **The functions.** Each function's invocations, errors, duration, throttles, cold starts and memory, Sync's concurrency, Synapse's HTTP status codes, the cleanup dead-letter queue and every alarm.
- **One run at a time.** The run explorer widget lists every intake run in the dashboard's time range, then shows any one run, then any one of its files ([`explorer.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_explorer/explorer.py)). The explorer is a Lambda function that only reads the runs' files in the results bucket, the executions' histories and the log groups.

## Alarms

Every alarm, and the rule for failed runs, notifies the stack's alarm topic, an SNS topic that emails [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) when it is set ([`infra/__main__.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py)).

| Alarm or rule | Notifies when |
|---|---|
| [`rapid-<env>-run-failed`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) | An executor's execution fails, times out or is aborted. The message has the [run ID](../reference/glossary.md#run-id), the state machine, the time, the status, the error and cause, and a console link to the execution, never its input. |
| [`<function>-errors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py) | A Lambda function's [`Errors`](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics-types.html) metric reaches [`LAMBDA_ERROR_ALARMS.errors_per_5_minutes`](../reference/schemas.md#awsconfig.lambda_error_alarms.errors_per_5_minutes) (1 by default) in 5 minutes. Every Lambda function has this alarm, which notifies again on recovery. |
| [`rapid-<env>-cleanup-dlq-depth`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py) | A stopped run's event is in the cleanup dead-letter queue: its run may be left `RUNNING`, and its token secret undeleted. |
| [`rapid-<env>-cleanup-dlq-age`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py) | That event has been in the queue for an hour. |

## Metrics without a run dimension

[Finalize](run.md#finalize) writes each run's metrics as one [`run_finalized`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) log line in CloudWatch's [embedded metric format](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch_Embedded_Metric_Format.html).
[`Runs`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) is counted by [`Environment`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) and [`Outcome`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), and every other metric by [`Environment`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) only.

No metric has a run or batch dimension, which would make a new metric for every run.
The run and batch IDs are on the [`run_finalized`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) log line.

## One trace per run

With [`TELEMETRY.enabled`](../reference/schemas.md#telemetry.enabled), every executor function but the [run explorer](#the-dashboard) sends [OpenTelemetry](https://opentelemetry.io/docs/concepts/signals/traces/) spans, the [cirro-qc-stub](run.md#the-next-task)'s included.

A run's trace is Synapse's.
Synapse invokes the executor with a [W3C `traceparent`](https://www.w3.org/TR/trace-context/#traceparent-header) header, and [Invoke](run.md#what-starts-a-run)'s span is the child of the span that it names.
Synapse records that trace context on the run, its `traceparent`, but exports no spans, so Invoke's span is the first of the run's trace in [`aws/spans`](#a-setting-of-the-whole-account), and the trace ID is the one in the run's `traceparent` in Synapse.
An invocation without a `traceparent` header, or with a malformed one, is still accepted, and its run gets a trace of its own, rooted at Invoke's span.

Invoke's [`traceparent`](../reference/schemas.md#runcontext.traceparent) travels in the execution's input and the [run context](../reference/glossary.md#run-context) to every stage and into each [Map batch](../reference/glossary.md#map-batch), so a run of thousands of files is still one trace.
[Cleanup](run.md#cleanup) reads it from the stopped execution's input, so a run it completes is in the same trace.
Each span started in a stage carries the run's [`rapid.run.id`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py).

- **Every call through `task_run` or the exchange carries the trace.**
  The token exchange, each read of the run, each status and each completion send the current span's `traceparent` ([`task_run.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/task_run.py)), and so does every synapseclient call while tracing is on.
  Two kinds of call are outside it: Invoke's fetch of Synapse's signing keys, and the calls to Synapse that the apply executor's synapseformation provider makes from Pulumi's own process.
- **RAPID keeps its spans whatever Synapse samples.** Every function samples every span (`OTEL_TRACES_SAMPLER=always_on`, [`infra/functions.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py)), so a `traceparent` whose flags say that Synapse's span was not sampled drops none of the run's.
- **With tracing off, the trace still travels.**
  No span is sent, and Synapse's `traceparent` goes on unchanged to every stage and to each call through [`task_run.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/task_run.py) or the exchange.

The spans go as [OTLP](https://opentelemetry.io/docs/specs/otlp/) over HTTP to the region's X-Ray endpoint, signed with each function's own role, and X-Ray stores them in the [`aws/spans`](#a-setting-of-the-whole-account) log group.
Nothing leaves the account, and no collector or agent runs beside the functions.

Telemetry never fails a run.
An export that fails, or a flush that does not finish before the handler returns, logs a [`span_export_failed`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py) warning, so a missing span is never silent.

## Keeping identifying values out

Spans carry IDs, counts, statuses, sizes, timings and error messages.
Of the sidecar's values they carry only the batch ID and file paths, and they never carry contributors' Synapse user IDs or credentials.

- **Redacted by config.** A file path, a file name, a sidecar key or an exception message can still identify someone.
  [`TELEMETRY.redact_attributes`](../reference/schemas.md#telemetry.redact_attributes) lists the [attributes](#identifying-attributes) whose values are replaced with `[REDACTED]` before export.
  Prod lists the file and sidecar attributes and exception messages, and cuts every span name at its first `: `, since some synapseclient span names hold a folder's name.
  Spans are telemetry, not a record of who read what: [the audit trail](#the-audit-trail) is.
- **Not redacted in log lines.** The redaction is of spans only.
  A `file_sync` line keeps its file's key, and a failed file's error text and traceback, `stage_failed` and `heartbeat_failed` lines keep their error's text, and [`outcome.json`](../reference/glossary.md#outcome) keeps a failed file's error, each for as long as it is kept: 365 days for a log line.
  Whoever can read the log groups can read them.
- **Query strings, always.** Every URL's query string, which may hold a presigned URL's signature, is stripped from spans and from synapseclient's request log lines.
- **State input and output, always.** Each [state machine](run.md) logs every Step Functions event without any state's input or output.
- **No token, anywhere.** An execution carries the name of its run's token secret, never a token. [`tools/check_no_token.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/check_no_token.py) scans the executions' histories, the log groups, the spans, the run records and the Synapse half's Pulumi state for anything shaped like a token.

<a id="identifying-attributes"></a>The attributes that [`TELEMETRY.redact_attributes`](../reference/schemas.md#telemetry.redact_attributes) can list, since their values can identify someone:

| Attribute | On | Holds |
|---|---|---|
| [`rapid.file.path`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) | each file's span | the file's [`relativePath`](../reference/schemas.md#reportrow.relativepath) |
| [`rapid.file.name`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) | each file's span | the last segment of the file's key |
| [`rapid.sidecar.key`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py) | every stage span | the key the sidecar would have in the batch's folder |
| [`synapse.file.name`](https://github.com/Sage-Bionetworks/synapsePythonClient) | synapseclient's spans | a file's name |
| [`exception.message`](https://opentelemetry.io/docs/specs/semconv/registry/attributes/exception/#exception-message) | a span that raised | the exception's message. Listing it also redacts the stack trace and the span status, which repeat the message. |
| [`span.name`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py) | every span | the span's name: listing it cuts each name at its first `: ` |

## A setting of the whole account

!!! warning "Traces need Transaction Search, a setting of the whole account and region"
    X-Ray stores spans in `aws/spans` only while [Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search.html) is on, a setting of the whole AWS account and region rather than of the stack.
    The stack never changes it: each deploy's [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) warns when it is off, and keeps `aws/spans` for 365 days.

While Transaction Search is on, X-Ray puts every span sent in that account and region in `aws/spans`, the executors' or not, and indexes 1% of them as trace summaries.
