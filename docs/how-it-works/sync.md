# The sync pipeline

The sync pipeline indexes each batch into its bucket's Synapse project when the batch's [sidecar](../reference/glossary.md#sidecar) arrives.
Each file becomes a Synapse file at the same path as its S3 key, pointing at the S3 object: no data is copied.
[`infra/modules/sync-pipeline`][module] declares the pipeline, one for every bucket of the environment ([`infra/pipeline.tf`][pipeline.tf]), with a sidecar rule and a parameter for each bucket.

```mermaid
flowchart LR
    S3[("Provider bucket")] -- "Object Created:<br>folder/sidecar.json" --> R["The bucket's EventBridge rule<br>rapid-env-sidecar-created-hash"]
    R -- "3 retries in 24 hours,<br>then the dead-letter queue" --> Q[("rapid-env-sidecar-created-dlq")]
    R --> P
    subgraph sfn["Step Functions: rapid-env-sync"]
        P["Prepare"] --> RS["ResolveStorage"] --> M["SyncFiles:<br>one Sync per object"]
    end
    M -- "as the service account" --> SYN["Provider's project"]
    M -- "each file's result" --> RB[("Results bucket")]
```

## What starts a run

Each provider bucket sends its S3 events to EventBridge ([`infra/modules/provider-bucket/bucket.tf`][bucket.tf]).
Each bucket of [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) has its own rule, `rapid-<env>-sidecar-created-<hash>`, where `<hash>` is the first 8 hex digits of the SHA-1 of the bucket's name, and the rule's description names the bucket.
A bucket's rule matches an `Object Created` event of a key in that bucket that ends in `/<sidecar_filename>`, and starts a run of the state machine `rapid-<env>-sync` with the event.

- **A bucket that config drops starts no run.** The next deploy destroys its rule ([Removing a provider](../develop/add-a-provider.md#removing-a-provider)).

- **A sidecar at the bucket's root starts no run,** since its key has no folder.
- **EventBridge retries a run it could not start** 3 times within 24 hours, then puts the event in the queue `rapid-<env>-sidecar-created-dlq`, which keeps it 14 days and sets off [an alarm](#the-alarms).
- **One sidecar, one run.** The bucket refuses an upload that would replace an object, the sidecar included, so a batch's folder is indexed once ([Write the sidecar last](../contribute/upload-with-other-tools.md#write-the-sidecar-last)).

## What a run does

| Step | Lambda function | Does | When it fails |
|---|---|---|---|
| Prepare | `rapid-<env>-sync-prepare` | Checks that the key is a sidecar inside a folder with no empty path segment (such as `a//b/`) and that it holds a JSON object, and takes the bucket's project name and the secret of its service account's token from the bucket's SSM parameter, `/rapid-<env>-sync/buckets/<bucket_name>`, which the deploy writes from config, never from the sidecar. | The run fails, without a retry. |
| ResolveStorage | `rapid-<env>-sync-resolve-storage` | Signs in as the bucket's [service account](../reference/glossary.md#service-account), and finds the project by name and the project's storage location on the bucket, without STS, that the service account created. It creates neither. | A missing project or storage location fails the run at once. Any other error is retried 3 times. |
| SyncFiles | `rapid-<env>-sync-file`, once per object | Lists every object under the sidecar's folder, subfolders included, and runs Sync on each, at most [`SYNC.max_concurrency`](../reference/schemas.md#awsconfig.sync.max_concurrency) at once. | A failed object is retried 3 times. The run fails when more than [`SYNC.tolerated_failure_percentage`](../reference/schemas.md#awsconfig.sync.tolerated_failure_percentage) of the objects fail. |

Sync, the function `rapid-<env>-sync-file`, signs in as the service account, then:

1. skips a folder marker, and every sidecar, the trigger's or a subfolder's;
2. makes the Synapse folders of the key's path in the project, where they are missing;
3. makes the object a Synapse file at the same path: an external S3 file handle in the project's storage location, then a file entity that points at it ([`src/lambda_sync/indexer.py`][indexer.py]).

A file with the same name and MD5 in Synapse is left alone, and a file whose MD5 differs becomes a new version of its Synapse file ([The files](synapse.md#the-files)).
A run that lasts more than 24 hours times out.

### Why the service account

The pipeline signs in to Synapse as the bucket's service account, the creator of the bucket's storage locations, and the only user who may register files in them.
Each service account's [personal access token](../reference/glossary.md#personal-access-token) is in the Secrets Manager secret `rapid-<env>-synapse-pat-<user ID>`, which the deploy keeps equal to its token in the GitHub secret [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](../develop/deploy.md#synapse-service-accounts-and-their-tokens).
Only ResolveStorage and Sync may read the secrets.
Each bucket's policy gives the pipeline its S3 access ([`infra/modules/provider-bucket/bucket.tf`][bucket.tf]): Prepare reads only sidecars in a folder, Sync reads each object's metadata, and its content only to compute its MD5 when neither the object's ETag nor its `content-md5` metadata is one, and a run lists the bucket.

## Each file's result { #each-files-result }

Each run writes the result of each file to the [results bucket](../reference/glossary.md#results-bucket), `rapid-<env>-sync-results-<account>`, in a folder under `runs/`, as Step Functions' [result writer](https://docs.aws.amazon.com/step-functions/latest/dg/input-output-resultwriter.html) lays it out.
The results expire after [`SYNC.results_retention_days`](../reference/schemas.md#awsconfig.sync.results_retention_days).

| Status | Means |
|---|---|
| `created` | The object is a new Synapse file. |
| `updated` | The object's MD5 differs from its Synapse file's, so the file has a new version. |
| `unchanged` | The Synapse file has the object's MD5 already. |
| `skipped` | The object is a folder marker or a sidecar, as its `reason` says. |
| an error | Sync failed on the object, after its retries. |

## The alarms { #the-alarms }

Every alarm emails [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email), through the SNS topic `rapid-<env>-alarms`.
The emails start once the SNS subscription email sent to that address is confirmed.

| Alarm | Emails when | [Vanta](../reference/glossary.md#vanta) test it satisfies |
|---|---|---|
| Failed run, the rule `rapid-<env>-sync-failed` | A run fails, times out or is aborted. The email gives the run's input, error and cause, and a link to the run in the AWS console. | – |
| `rapid-<env>-sidecar-created-dlq-messages` | EventBridge could not start a run, so the event is in the queue. | – |
| `rapid-<env>-sidecar-created-dlq-age` | An event is still in the queue an hour later. | Messaging queue message age monitored |
| `<function name>-errors`, one per Lambda function | A function has at least [`LAMBDA_ERROR_ALARMS.errors_per_5_minutes`](../reference/schemas.md#awsconfig.lambda_error_alarms.errors_per_5_minutes) errors in 5 minutes, 1 by default. The alarm emails again when the function recovers. | Serverless function error rate monitored (AWS) |

??? note "Changing an alarm"
    - **Each Lambda function has its alarm.** `aws_cloudwatch_metric_alarm.function_errors` makes one for each function of `local.functions` in [`modules/sync-pipeline`][module], so a new function belongs in `local.functions`.
    - **A threshold of 1 is noisy on purpose.** A Sync error emails even when Step Functions retries it and the retry succeeds.
    - **Each SQS queue needs an age alarm.** Vanta wants an `ApproximateAgeOfOldestMessage` alarm at 5000 seconds or less on every queue, as `aws_cloudwatch_metric_alarm.sidecar_dlq_age` is.
    - **Each alarm stays a plain metric alarm,** with a top-level metric name and dimensions, since Vanta does not recognize a metric math alarm.

## Watching a run { #watching-a-run }

List the runs of an environment's state machine:

```console
aws stepfunctions list-executions --state-machine-arn \
  arn:aws:states:us-east-1:<account>:stateMachine:rapid-<env>-sync
```

| To see | Look in |
|---|---|
| A run's steps, input and error | The run's page in the Step Functions console, which the failed-run email links |
| Each file's result | The run's folder under `runs/` in the results bucket `rapid-<env>-sync-results-<account>` |
| One function's log | The log group `/aws/lambda/<function name>`, kept 365 days, with one `{"event": "file_sync", ...}` line per file from Sync |
| The state machine's errors | The log group `/aws/vendedlogs/states/rapid-<env>-sync`, kept 365 days |

A run that fails at ResolveStorage finds no project, or no storage location of the service account on the bucket: the bucket's Synapse project has not been applied yet, or its apply failed.
Fix the deploy and run it again, then upload the batch again under a new `batchId`, since the bucket refuses a second sidecar at the same key.

## The indexing code

[`src/lambda_sync/indexer.py`][indexer.py] is ported from [s3-synapse-sync](https://github.com/Sage-Bionetworks/s3-synapse-sync), under the Apache License 2.0, with the attribution and the list of changes in its docstring.
The port takes only the indexing core, and uses synapseclient's [object models](https://python-docs.synapse.org/en/stable/reference/oop/models/).
Each Synapse Lambda function runs with `PYTHONWARNINGS=default::DeprecationWarning`, so any deprecation in synapseclient shows up in the function's log.

[indexer.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py
[bucket.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/bucket.tf
[module]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/main.tf
[pipeline.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/pipeline.tf
