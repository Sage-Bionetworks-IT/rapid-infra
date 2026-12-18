# The sync pipeline

The sync pipeline indexes each batch into its bucket's Synapse project when the batch's [sidecar](../reference/glossary.md#sidecar) arrives.
It checks the sidecar first, with the RDDC model's validator, [rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar).
Each file that the sidecar lists becomes a Synapse file at the same path as its S3 key, pointing at the S3 object: no data is copied.
[`infra/modules/sync-pipeline`][module] declares the pipeline, one for every bucket of the environment ([`infra/pipeline.tf`][pipeline.tf]), with two sidecar rules and a parameter for each bucket.

```mermaid
flowchart LR
    S3[("Provider bucket")] -- "Object Created:<br>sourceId/batchId/_sidecar.json" --> R["The bucket's EventBridge rule<br>rapid-env-sidecar-created-hash"]
    R -- "3 retries in 24 hours,<br>then the dead-letter queue" --> Q[("rapid-env-sidecar-created-dlq")]
    R --> P
    subgraph sfn["Step Functions: rapid-env-sync"]
        P["Prepare"] --> RS["ResolveStorage"] --> W["WaitForSubmitter"] --> M["SyncFiles:<br>one Sync per batch of files"] --> F["Finalize"]
        RS -- "a rejected batch" --> F
    end
    S3 -. "the upload's CloudTrail event,<br>through the bucket's uploaded rule" .-> L[("rapid-env-sidecar-uploads<br>log group")]
    W -- "who uploaded the sidecar" --> L
    P -- "the receipt and the files" --> RB[("Results bucket")]
    M -- "as the service account" --> SYN["Provider's project"]
    M -- "each file's result" --> RB
```

## What starts a run

Each provider bucket sends its S3 events to EventBridge ([`infra/modules/provider-bucket/bucket.tf`][bucket.tf]).
Each bucket of [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) has its own rule, `rapid-<env>-sidecar-created-<hash>`, where `<hash>` is the first 8 hex digits of the SHA-1 of the bucket's name, and the rule's description names the bucket.
A bucket's rule matches an `Object Created` event of a key in that bucket that ends in `/<sidecar_filename>`, and starts a run of the state machine `rapid-<env>-sync` with the event.

- **A bucket that config drops starts no run.** The next deploy destroys its rule ([Removing a provider](../develop/add-a-provider.md#removing-a-provider)).

- **A sidecar at the bucket's root starts no run,** since its key has no folder.
- **EventBridge retries a run it could not start** 3 times within 24 hours, then puts the event in the queue `rapid-<env>-sidecar-created-dlq`, which keeps it 14 days and sets off [an alarm](#the-alarms).
- **One sidecar, one run.** The bucket refuses an upload that would replace an object, the sidecar included, so a batch's folder is indexed once ([Write the sidecar last](../contribute/upload-with-other-tools.md#write-the-sidecar-last)).
- **One run of a batch, ever.** Prepare claims the batch, with `locks/<bucket>/<sourceId>/<batchId>/lock.json` in the results bucket, which names the run, is written only where none is, and is never deleted. A second run of the batch, from an event that EventBridge delivers twice, ends at once as `BatchBusy`. A batch whose run failed is sent again under a new `batchId`.

## What a run does

| Step | Lambda function | Does | When it fails |
|---|---|---|---|
| Prepare | `rapid-<env>-sync-prepare` | Claims the batch, checks the sidecar and compares it with the batch's folder ([What Prepare checks](#what-prepare-checks)), and writes the run's receipt and the files to register to the results bucket. It takes the bucket's project, source, contributor and the secret of its service account's token from the bucket's SSM parameter, `/rapid-<env>-sync/buckets/<bucket_name>`, which the deploy writes from config, never from the sidecar. | An event of no configured bucket's sidecar fails the run, without a retry. Any other error is retried 3 times, then fails the run. |
| ResolveStorage | `rapid-<env>-sync-resolve-storage` | Signs in as the bucket's [service account](../reference/glossary.md#service-account), and finds the project by name and the project's storage location on the bucket, without STS, that the service account created. It creates neither. It creates the run's [provenance activity](synapse.md#the-files), which used the sidecar. A rejected batch gets no activity, and goes on to Finalize. | A missing project or storage location goes to Finalize at once. Any other error is retried 3 times first. |
| WaitForSubmitter | `rapid-<env>-sync-wait-for-submitter` | Finds the Synapse user who uploaded the sidecar ([Who uploaded the sidecar](#who-uploaded-the-sidecar)). | No upload's event in 5 minutes leaves the uploader unknown, and the run goes on. |
| SyncFiles | `rapid-<env>-sync-file`, once per batch of [`SYNC.files_per_batch`](../reference/schemas.md#awsconfig.sync.files_per_batch) files | Runs Sync on each batch of the files to register, at most [`SYNC.max_concurrency`](../reference/schemas.md#awsconfig.sync.max_concurrency) batches at once. | A file that fails is its batch's `ERROR` result, and the batch goes on. A batch that fails, when Sync cannot sign in or times out, is retried 3 times. SyncFiles fails when more than [`SYNC.tolerated_failure_percentage`](../reference/schemas.md#awsconfig.sync.tolerated_failure_percentage) of the batches fail, and goes on to Finalize. |
| Finalize | `rapid-<env>-sync-finalize` | Gives the run's outcome from the receipt ([The receipt and the outcome](#the-receipt-and-the-outcome)), deletes the run's activity when Synapse links no file to it, publishes the run's report and messages the project's [`notify`](../reference/schemas.md#project.notify) lists ([The report and the message](#the-report-and-the-message)), and writes `runs/<run ID>/outcome.json`. | A report that cannot be published makes the outcome `FAILED`. A message that cannot be sent is logged, and leaves the outcome as it is. A `FAILED` outcome fails the run, as `SyncFailed`, with Finalize's cause. |

Sync, the function `rapid-<env>-sync-file`, signs in as the service account, then, for each file of its batch:

1. makes the Synapse folders of the key's path in the project, where they are missing, and remembers each folder for the rest of its warm container's life;
2. makes the object a Synapse file at the same path: an external S3 file handle in the project's storage location, with the sidecar's MD5, size and `encodingFormat`, then a file entity that points at it ([`src/lambda_sync/indexer.py`][indexer.py]);
3. gives the file the sidecar's metadata as [annotations](synapse.md#the-files), with the uploader as `submittedBy` when it is known, and links the file to the run's activity.

Sync reads no object: the file handle's MD5, size and content type are the sidecar's.
A Synapse call that keeps failing is retried for about a minute, then fails its file.

### Who uploaded the sidecar { #who-uploaded-the-sidecar }

The [audit trail](access.md#the-audit-trail) records each write of a provider bucket's objects, and EventBridge gets each of its CloudTrail events.
Each bucket's uploaded rule, `rapid-<env>-sidecar-uploaded-<hash>`, puts the event of each successful write of a sidecar in the bucket in the log group `/aws/events/rapid-<env>-sidecar-uploads`, kept 365 days.
WaitForSubmitter ([`src/lambda_prepare/uploader.py`][uploader.py]) looks there every 15 seconds, for up to 5 minutes, for the event with the upload's S3 request ID.

The uploader is the Synapse user that the upload session's name gives, `sts-<user ID>-<sts folder's ID>`, when the session is a role's in one of [`SYNAPSE.aws_account_ids`](../reference/schemas.md#awsconfig.synapse.aws_account_ids).
An upload with other credentials, or no event within 5 minutes, leaves the uploader unknown: the sidecar's receipt row is then `UPLOADER_UNKNOWN`, and no file gets `submittedBy`.

### What Prepare checks { #what-prepare-checks }

Prepare ([`src/lambda_prepare/prepare.py`][prepare.py]) rejects the batch when the sidecar has any of these issues, and then registers no file:

| The sidecar must | Checked by |
|---|---|
| pass rddc-sidecar's `validate --no-data`: the sidecar's JSON Schema and the model's rules, without the files | The validator, the static build of the release that [`infra/rddc-sidecar.sh`][rddc-sidecar.sh] pins, in Prepare's bundle |
| name the bucket's [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id) as its `sourceId` and `contributorId` | Prepare |
| be in its batch's folder, `<source_id>/<batchId>/`, with its own folder as its `url` | Prepare |
| add files: an `interaction` other than `add`, such as a withdrawal notice, is not supported | Prepare |
| give each folder and file a name that Synapse allows: letters, digits, spaces and `_ . + ' ( ) -` | Prepare |
| be the only sidecar in its folder and below it | Prepare |

The validator reads the sidecar on its standard input, and runs with no environment, so it gets none of the function's AWS credentials.
Its findings name rules and JSON pointers, never a data value, and its warnings reject nothing.

Prepare then compares the sidecar's files with the batch's folder.
A file that the sidecar lists and the folder holds at the sidecar's size is registered, with its annotations from the sidecar and from rddc-sidecar's `inspect --files`.
Any other file is a finding of the receipt, and is not registered: the batch's other files still are.

A file with the same name, MD5 and size in Synapse is left alone, and a file whose MD5 or size differs becomes a new version of its Synapse file ([The files](synapse.md#the-files)).
A run that lasts more than 24 hours times out.

### Why the service account

The pipeline signs in to Synapse as the bucket's service account, the creator of the bucket's storage locations, and the only user who may register files in them.
Each service account's [personal access token](../reference/glossary.md#personal-access-token) is in the Secrets Manager secret `rapid-<env>-synapse-pat-<user ID>`, which the deploy keeps equal to its token in the GitHub secret [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](../develop/deploy.md#synapse-service-accounts-and-their-tokens).
Only ResolveStorage, Sync and Finalize may read the secrets.
Each bucket's policy gives the pipeline its S3 access ([`infra/modules/provider-bucket/bucket.tf`][bucket.tf]): Prepare reads only sidecars in a folder and lists the bucket, and no other function reads an object of the bucket.

## The receipt and the outcome { #the-receipt-and-the-outcome }

Each run writes to the [results bucket](../reference/glossary.md#results-bucket), `rapid-<env>-sync-results-<account>`, under `runs/`:

| Object | Holds |
|---|---|
| `runs/<run ID>/receipt.json` | Prepare's run context, the sidecar's issues, and one row per file that the sidecar lists or the folder holds, with its status |
| `runs/<run ID>/items.json` | The files to register, each with its key, its size, its MD5, its content type and its annotations from the sidecar; none when the batch is rejected |
| `runs/<run ID>/map/` | Each file's result from Sync, as Step Functions' [result writer](https://docs.aws.amazon.com/step-functions/latest/dg/input-output-resultwriter.html) lays it out, which Finalize reads |
| `runs/<run ID>/outcome.json` | Finalize's record of the run: its outcome and a `FAILED` run's cause, how its uploader was decided, its activity, its trace's ID, its report's RecordSet and version, and every row, a failed file's with its `error`. The [run explorer](#the-run-explorer) reads it, and no run reads an earlier run's. |

The run ID is the run's execution name.
Every object expires after [`SYNC.results_retention_days`](../reference/schemas.md#awsconfig.sync.results_retention_days).

| A row's status | Means |
|---|---|
| `REGISTERED` | Sync made the file a Synapse file, or found it there already, as the row's `message` says: `created`, `new version`, `annotations updated`, `provenance linked` or `unchanged`. `entityId` is the file's Synapse ID and version, such as `syn123.1`. |
| `UPLOADER_UNKNOWN` | The sidecar's own row, first: CloudTrail names no Synapse user as its uploader ([Who uploaded the sidecar](#who-uploaded-the-sidecar)). |
| `UNEXPECTED` | The folder holds the file, and the sidecar does not list it. |
| `MISSING` | The sidecar lists the file, and the folder does not hold it. |
| `SIZE_MISMATCH` | The file's size in S3 differs from the sidecar's `contentSize`. |
| `ERROR` | The batch is rejected, and the sidecar's own row, first, gives every issue; or Sync failed on the file, as `indexing failed (<the error's type>)`, and the row's `error` in `outcome.json` gives the error's type and message; or the file's batch never ran, as `not processed`. |

Prepare writes each row of the receipt, with no status for a file to register.
Finalize completes those rows from Sync's results, then gives the run's outcome ([`src/lambda_sync/finalize.py`][finalize.py]):

| Outcome | When |
|---|---|
| `SUCCEEDED` | Every row is `REGISTERED`. |
| `SUCCEEDED_WITH_FINDINGS` | The batch is rejected, or a row is `UNEXPECTED`, `MISSING`, `SIZE_MISMATCH` or `UPLOADER_UNKNOWN`. |
| `FAILED` | ResolveStorage, WaitForSubmitter or SyncFiles failed, a file of a batch that is not rejected is `ERROR`, or the report could not be published. The run fails as `SyncFailed`, with Finalize's cause: the caught step's error, the failed Map batches, the `ERROR` rows' most common messages, the failed files' most common errors, and why the report was not published, each cut to 300 characters. |

### The report and the message { #the-report-and-the-message }

Every run with a project, rejected and failed runs included, publishes its report as the service account ([`src/lambda_sync/report.py`][report.py]):

- **A RecordSet.** The rows, as a CSV in Synapse's own storage, never the provider bucket, are a new version of the RecordSet `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder, one record per `relativePath`. A rejected batch's report is named after its folder, each character that Synapse refuses written `_`.
- **Its columns.** `relativePath`, `status`, `expectedSize`, `observedSize`, `expectedMd5`, `entityId` and `message`. A cell that a spreadsheet would run as a formula starts with `'`.
- **Who reads it.** The `intake-reports` folder's principals, [`project_acl`](../reference/schemas.md#project.project_acl)'s and [`report_acl`](../reference/schemas.md#project.report_acl)'s ([What Synapse gets](synapse.md#the-projects-resources)).
- **One message.** One Synapse message goes to the project's [`notify`](../reference/schemas.md#project.notify) lists of the run's outcome, each principal once: `success` for `SUCCEEDED`; `failure` for `FAILED`; all three lists for `SUCCEEDED_WITH_FINDINGS`. It gives a notice, the report's link and the run ID, never a path or a finding, since Synapse delivers it by email.

## The alarms { #the-alarms }

Every alarm emails [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email), through the SNS topic `rapid-<env>-alarms`.
The emails start once the SNS subscription email sent to that address is confirmed.

| Alarm | Emails when | [Vanta](../reference/glossary.md#vanta) test it satisfies |
|---|---|---|
| Failed run, the rule `rapid-<env>-sync-failed` | A run fails, times out or is aborted. The email gives the run's input, error and cause, and a link to the run in the AWS console. | – |
| `rapid-<env>-sidecar-created-dlq-messages` | EventBridge could not start a run, so the event is in the queue. | – |
| `rapid-<env>-sidecar-created-dlq-age` | An event is still in the queue an hour later. | Messaging queue message age monitored |
| `<function name>-errors`, one per Lambda function, and `rapid-<env>-explorer-errors` for the [run explorer](#the-run-explorer)'s | A function has at least [`LAMBDA_ERROR_ALARMS.errors_per_5_minutes`](../reference/schemas.md#awsconfig.lambda_error_alarms.errors_per_5_minutes) errors in 5 minutes, 1 by default. The alarm emails again when the function recovers. | Serverless function error rate monitored (AWS) |

??? note "Changing an alarm"
    - **Each Lambda function has its alarm.** `aws_cloudwatch_metric_alarm.function_errors` makes one for each function of `local.functions` in [`modules/sync-pipeline`][module], so a new function belongs in `local.functions`.
    - **A threshold of 1 is noisy on purpose.** A Sync error emails even when Step Functions retries it and the retry succeeds.
    - **Each SQS queue needs an age alarm.** Vanta wants an `ApproximateAgeOfOldestMessage` alarm at 5000 seconds or less on every queue, as `aws_cloudwatch_metric_alarm.sidecar_dlq_age` is.
    - **Each alarm stays a plain metric alarm,** with a top-level metric name and dimensions, since Vanta does not recognize a metric math alarm.

## The dashboard { #the-dashboard }

The CloudWatch dashboard `rapid-<env>-sync` ([`modules/sync-pipeline/dashboard.tf`][dashboard.tf]) shows every run of the environment, then the run explorer.
No widget names a bucket.

| Section | Widgets |
|---|---|
| Runs | The executions started, succeeded, failed, aborted and timed out; the runs by outcome, and the longest run; the alarms; the recent runs, each with its outcome, files by status and seconds; the failed, aborted and timed-out runs, each with its error and cause; the files indexed per minute; the files by status; each stage's p50, p95 and longest duration |
| Functions, Synapse and queues | Each function's invocations, errors, longest duration and throttles; each function's cold starts, memory use and timeouts; Sync's concurrency against [`SYNC.max_concurrency`](../reference/schemas.md#awsconfig.sync.max_concurrency); Synapse's HTTP status codes; WaitForSubmitter's duration against its 5-minute wait; the dead-letter queue's depth and its oldest message's age |
| One run | The [run explorer](#the-run-explorer) |

Finalize's `run_finalized` line ([`run_metrics`][finalize.py]) is in CloudWatch's [embedded metric format](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch_Embedded_Metric_Format_Specification.html), so it gives the run's metrics in the namespace `rapid-<env>/intake`:

- **`Runs`,** by `Outcome`.
- **`Files`,** the run's rows but the sidecar's own, and one count of those files per status, such as `REGISTERED`.
- **`DurationSeconds`,** from the run's start to Finalize.
- **`BatchesFailed`,** the Map batches that failed every attempt.

The line also names the run's `run_id`, `bucket`, `prefix` and `batch_id`, whether it was `rejected`, how its `uploader` was decided, and the `sidecar_status` of the sidecar's own row.

### The run explorer { #the-run-explorer }

The dashboard's last widget is the run explorer, a [custom widget](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/add_custom_widget_dashboard.html) whose Lambda function, `customWidget-rapid-<env>-explorer` ([`src/lambda_explorer/`][explorer]), returns HTML in Synapse's theme:

- **Every run** that started in the dashboard's time range, newest first, with its batch folder, `batchId`, outcome, files registered, with findings and with errors, duration and uploader. Its filters keep the runs of a batch folder, a `batchId` or an outcome. A run whose `run_finalized` line has not reached Logs Insights yet says *details pending*.
- **One run,** from its run ID:
  - why it ended as it did, every issue of a rejected sidecar, the files by status, and the next step for each;
  - its registered files and their Synapse entities, and the report's RecordSet at the version the run stored;
  - who uploaded the sidecar, how that was decided, and whether the run claimed the batch;
  - each stage's start, time, attempts and end, from the execution's history, and the run's failures, retries, Lambda timeouts, failed Map batches, and Synapse 429s and 5xx, with a link to [the run's trace](#traces).

Each column, label and badge gives its meaning on hover.
The explorer reads Step Functions' executions and their histories, each run's `outcome.json`, and Logs Insights queries of the run functions' log groups over the run's own time only.
It never signs in to Synapse, its role may read nothing else, and it escapes every value it shows.

## Traces { #traces }

Each run is one [OpenTelemetry](https://opentelemetry.io/) trace ([`src/telemetry.py`][telemetry.py]), in every environment:

- **Its spans.** Each step is a span: `prepare`, `resolve storage`, `wait for submitter`, one `sync batch` per Map batch, and `finalize`. Each file is an `index file` span of its batch's, and each AWS call and Synapse call is a span of the step that made it. Prepare's span is the trace's root, and Prepare passes its `traceparent` to every later step in the run context.
- **Where they go.** Each run function sends its spans to X-Ray's [OTLP endpoint](https://docs.aws.amazon.com/xray/latest/devguide/xray-opentelemetry.html), signed with the function's own role, which `AWSXrayWriteOnlyAccess` lets write. X-Ray keeps them in the log group `aws/spans`, 365 days, and indexes 1% of them as traces.
- **What they never hold.** A span names no path, file name or sidecar key: each span name is cut at its first `: `, synapseclient's attributes that can hold a name, such as `synapse.name`, are dropped, each URL is cut to its origin unless it is a Synapse REST call, and each exception keeps its type, not its message. The run's own log lines hold those values, and no line holds a URL's query string, which is a presigned URL's signature.
- **Finding a run's trace.** `outcome.json` gives the run's `trace_id`, and the [run explorer](#the-run-explorer) links it.

[Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search.html), which sends X-Ray's spans to `aws/spans`, is a setting of the whole account and region, and the deploy owns it ([`modules/sync-pipeline/tracing.tf`][tracing.tf]): the trace segment destination, the log group `aws/spans`, and the account's log resource policy that lets X-Ray write to it.
Only X-Ray makes `aws/spans`, when an account's Transaction Search is first turned on, since CloudWatch Logs reserves every log group name that starts with `aws/`.

- **An account whose Transaction Search is on already.** The deploy imports its `aws/spans` ([`infra/pipeline.tf`][pipeline.tf]), and keeps its spans 365 days.
- **An account whose Transaction Search was never on.** The deploy turns it on, and X-Ray makes `aws/spans`. That deploy's last plan then shows the import of `aws/spans`, so the deploy fails its check that the plan after the apply is empty ([What each deploy runs](../develop/deploy.md#what-each-deploy-runs)). The next deploy imports `aws/spans`, and keeps its spans 365 days.

## Watching a run { #watching-a-run }

List the runs of an environment's state machine:

```console
aws stepfunctions list-executions --state-machine-arn \
  arn:aws:states:us-east-1:<account>:stateMachine:rapid-<env>-sync
```

| To see | Look in |
|---|---|
| A run's steps, input and error | The run's page in the Step Functions console, which the failed-run email links |
| The batch's report | The RecordSet `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder, which the message about the run links |
| The sidecar's issues and each file's status | The run's `runs/<run ID>/receipt.json` in the results bucket `rapid-<env>-sync-results-<account>` |
| Each batch's results from Sync | The run's `runs/<run ID>/map/` in the results bucket |
| Every run, and any one of them | The [dashboard](#the-dashboard) `rapid-<env>-sync` |
| One function's log | The log group `/aws/lambda/<function name>`, kept 365 days, each of whose lines names its run as `run_id`, with one `{"event": "file_sync", ...}` line per file from Sync |
| Every event of every run, without any state's input or output | The log group `/aws/vendedlogs/states/rapid-<env>-sync`, kept 365 days |
| A run's steps, files and calls, and how long each took | The run's [trace](#traces), which the run explorer links |

A run that fails at ResolveStorage finds no project, or no storage location of the service account on the bucket: the bucket's Synapse project has not been applied yet, or its apply failed.
Fix the deploy and run it again, then upload the batch again under a new `batchId`, since the bucket refuses a second sidecar at the same key.

## The indexing code

[`src/lambda_sync/indexer.py`][indexer.py] is ported from [s3-synapse-sync](https://github.com/Sage-Bionetworks/s3-synapse-sync), under the Apache License 2.0, with the attribution and the list of changes in its docstring.
The port takes only the indexing core, and uses synapseclient's [object models](https://python-docs.synapse.org/en/stable/reference/oop/models/).
Each Synapse Lambda function runs with `PYTHONWARNINGS=default::DeprecationWarning`, so any deprecation in synapseclient shows up in the function's log.

[finalize.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py
[telemetry.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py
[tracing.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/tracing.tf
[dashboard.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/dashboard.tf
[explorer]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/src/lambda_explorer
[indexer.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py
[prepare.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py
[report.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/report.py
[uploader.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/uploader.py
[rddc-sidecar.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/rddc-sidecar.sh
[bucket.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/bucket.tf
[module]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/main.tf
[pipeline.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/pipeline.tf
