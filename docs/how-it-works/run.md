# A run, step by step

A run is one execution of the pipeline's Step Functions [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), started by one sidecar upload. The run's [run ID](../reference/glossary.md#run-id) is the execution's name, and every message and log line about the run carries it.

```mermaid
flowchart TB
    U([A *_sidecar.json lands in a provider bucket]) --> P[Prepare]
    P --> B{Another run of the batch<br>holds its lock?}
    B -- yes --> BB([BatchBusy: the run ends at once])
    B -- no --> RS[ResolveStorage]
    RS --> RJ{Batch rejected?}
    RJ -- yes --> F[Finalize]
    RJ -- no --> W[WaitForSubmitter]
    W --> M[SyncFiles<br>Distributed Map of Sync invocations]
    M --> F
    RS -. error .-> F
    W -. error .-> F
    M -. error .-> F
    F --> O{Outcome FAILED?}
    O -- yes --> X([Failed])
    O -- no --> S([Synced])
```

| Stage | Does | Writes | When it fails |
|---|---|---|---|
| [Prepare](#prepare) | Takes the batch's [lock](../reference/glossary.md#lock), checks the [sidecar](../reference/glossary.md#sidecar) and its folder, and compares the folder with the sidecar. | [`receipt.json`](../reference/glossary.md#receipt) and [`items.json`](#prepare) in the [results bucket](../reference/glossary.md#results-bucket) | Nothing catches the error. The lock stays until a later run's Prepare [takes it over](#one-run-per-batch). |
| [ResolveStorage](#resolvestorage) | Finds the bucket's Synapse project, its [storage location](../reference/glossary.md#storage-location) on the bucket and its [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder. | the run's [provenance activity](../reference/glossary.md#provenance-activity), unless the batch is rejected | Missing Synapse setup is not retried. Any other error is retried 3 times. Either way, [Finalize](#finalize) runs. |
| [WaitForSubmitter](#waitforsubmitter) | Waits for [CloudTrail](#waitforsubmitter)'s record of who uploaded the sidecar. A rejected batch skips this stage. | nothing | A missing record never fails the stage. An error is retried 3 times, then [Finalize](#finalize) runs. |
| [SyncFiles](#syncfiles) | Registers each file without a finding, one [Sync](#syncfiles) invocation per [Map batch](../reference/glossary.md#map-batch). | Synapse folders and files, and each Map batch's results in [`runs/<runId>/map/`](../reference/glossary.md#map-batch) | A failed Map batch is retried 3 times. By default the first that still fails stops the Map, and [Finalize](#finalize) runs. |
| [Finalize](#finalize) | Publishes the report, sends the message and releases the [lock](../reference/glossary.md#lock). | the [report](../reference/glossary.md#report), the [message](synapse.md#the-message) and [`outcome.json`](../reference/glossary.md#outcome) | A publishing error makes the run [`FAILED`](../reference/schemas.md#outcome.failed), and the lock is still released. |

## What starts a run

A run starts when a key ending in [`_sidecar.json`](../reference/glossary.md#sidecar) lands in a configured bucket ([`SidecarCreatedRule`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py)), so the sidecar goes up after every data file.

- **Why.** The run sees the whole folder at once, and the sidecar is the list that the run checks the folder against. A trigger on each data file would see a batch half uploaded.
- **Cost.** A run does not wait for files. A sidecar sent too early gets [`MISSING`](../reference/schemas.md#filestatus.missing) rows, and a file that lands after the sidecar is registered only when the sidecar is [sent again](#sending-a-batch-again).

EventBridge retries a start that fails 3 times, then keeps the event 14 days in [`SidecarRuleDLQ`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), which raises an [alarm](observability.md#alarms).

## What every run guarantees

- **One run per batch at a time** ([One run per batch](#one-run-per-batch)).
- **The project comes from config, never from the sidecar** ([The project comes from config](#the-project-comes-from-config)).
- **No data file is read** ([The pipeline's own access](access.md#the-pipelines-own-access)).
- **Every run that is not busy ends in Finalize.** [ResolveStorage](#resolvestorage), [WaitForSubmitter](#waitforsubmitter) and [SyncFiles](#syncfiles) each hand an error that their retries do not clear to Finalize, which records the outcome and releases the lock. Only an error in Prepare, a timeout or a stop skips Finalize.
- **A rejection is not a failure** ([A rejection is a successful run](#a-rejection-is-a-successful-run)).
- **A failed run raises an alarm.** [`SyncFailedRule`](observability.md#alarms) publishes every execution that fails, times out or is stopped to the [alarm topic](observability.md#alarms), with its run ID and error.

## Prepare

[Prepare](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) turns the sidecar's S3 event into the [run context](../reference/glossary.md#run-context), the only input that later stages read. Prepare runs every check of the sidecar and its folder ([What rejects a batch](../contribute/checks.md)), then lists the folder's latest object versions and compares them with the sidecar's files.

An issue with the sidecar or its folder rejects the whole batch. A problem with one file is a finding on that file's report row, and stops only that file ([SyncFiles](#syncfiles)).

Prepare writes two files for the later stages to the [results bucket](../reference/glossary.md#results-bucket):

- **The receipt.** [`runs/<runId>/receipt.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) holds the [run context](../reference/glossary.md#run-context), every issue, every report row and the sidecar's own row, with the pinned [RDDC validator](../contribute/checks.md#the-rddc-validator)'s commit and model ref. [Finalize](#finalize) builds the report from it.
- **The items.** [`runs/<runId>/items.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) lists the files to register, each with its content type and annotations, and is empty for a rejected batch. [SyncFiles](#syncfiles) reads it.

### A batch is the sidecar's folder

A batch is the folder that holds its sidecar, and that folder must be [`<sourceId>/<batchId>/`](../reference/glossary.md#batch), the RDDC batch location. Prepare finds every file of a batch by listing that one folder, subfolders included, and rejects a sidecar in any other folder.

- **Why.** Each [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) then has exactly one folder within its source. The batch's report and [provenance activity](../reference/glossary.md#provenance-activity) are named with the batch's [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).
- **Cost.** The layout above a batch is fixed.

### The project comes from config

A bucket's entry in config names its [service account](../reference/glossary.md#service-account), and the [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id) that its sidecars must carry. The bucket's Synapse project is the one whose [`bucket`](../reference/schemas.md#project.bucket) key names the bucket. A sidecar's [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) and [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) are only checked against those two keys, and nothing in a sidecar picks a project.

- **Why.** Whatever a sidecar says, its batch stays in its own bucket's project, so anyone who can write to a bucket can only ever reach that bucket's project.
- **Cost.** A new project or source takes a config change and a deploy.

### Settings travel in the state machine, not in the functions

Each bucket's settings, its project's included, are written into the [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py)'s definition, and passed to Prepare with every run. Prepare copies the bucket's settings into the run context.

- **Why.** Lambda allows 4 KB of environment variables per function, which a growing list of buckets would outgrow.

## One run per batch

The lock is an object in the [results bucket](../reference/glossary.md#results-bucket), [`locks/<bucket>/<folder>/lock.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py), which names the execution that holds it. Prepare's [`take_lock`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) writes it only if it is absent, with an S3 [conditional write](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), before Prepare reads the sidecar's content. A run that finds the lock held ends at once ([Two uploads at once](#two-uploads-at-once)), and its execution succeeds.

- **Why.** The results bucket already exists and conditional writes are atomic, so the lock needs no other resource.
- **Cost.** An upload made while a run holds the lock is not queued ([Two uploads at once](#two-uploads-at-once)).

??? note "A lock left behind"
    [Finalize](#finalize) releases the lock whenever its invocation finishes, in failed runs too. A run that timed out, was stopped, failed in Prepare, or whose Finalize invocation ran out of time or memory leaves its lock behind.

    The next upload's Prepare asks Step Functions whether the lock's holder is still running. If it is not, Prepare takes the lock over with a write that succeeds only if the lock has not changed since Prepare read it, and logs [`lock_taken_over`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py).

## ResolveStorage

[ResolveStorage](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) logs in to Synapse as the bucket's [service account](../reference/glossary.md#service-account) and looks up the project, its [storage location](../reference/glossary.md#storage-location) on the bucket and its [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder ([`resolve_storage`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)). ResolveStorage never creates any of the three, and refuses a project that the service account did not create ([The service account is the boundary](access.md#the-service-account-is-the-boundary)).

Missing setup is not retried, since no retry can create what is missing. The [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) creates the project, the storage location and the folder after every deploy ([AWS and Synapse are set up separately](index.md#aws-and-synapse-are-set-up-separately)).

For a batch that is not rejected, ResolveStorage also creates the run's [provenance activity](synapse.md#provenance).

## WaitForSubmitter

The S3 event that starts a run names no user. A [CloudTrail trail](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) records each sidecar write, and the [recorder](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/submitter.py) Lambda saves the Synapse user ID from the write's STS session name as a [submitter record](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/submitter.py) in the results bucket.

- **The trail.** The trail records only the S3 data events [`PutObject`](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html) and [`CompleteMultipartUpload`](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CompleteMultipartUpload.html) on keys ending in [`_sidecar.json`](../reference/glossary.md#sidecar).
- **The recorder.** [`SidecarUploadedRule`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) invokes the recorder for each successful sidecar write in a configured bucket. An event that fails 3 retries waits in [`SubmitterRuleDLQ`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), which raises an [alarm](observability.md#alarms) after an hour.
- **The record.** Each record's key is [`submitters/<bucket>/<key>/<request ID>.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/submitter.py), named by the write's S3 request ID.

[WaitForSubmitter](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/submitter.py) waits up to [`SYNC.submitter_wait_seconds`](../reference/schemas.md#sync.submitter_wait_seconds), 300 by default, for the record of the very upload that started the run, matched by the upload's S3 request ID ([`wait`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/submitter.py)). CloudTrail usually delivers within five minutes.

The wait never stops a run. When no uploader is known, the run goes on, and the sidecar's report row is [`METADATA_MISSING`](../reference/schemas.md#filestatus.metadata_missing).

??? note "Only Synapse's own STS sessions name an uploader"
    [`submitted_by`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/submitter.py) takes a user ID only from a role session of Synapse's AWS account. A write with any other credentials has no known uploader, even from a role session given the same name in another account.

## SyncFiles

[SyncFiles](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) is a [Distributed Map](../reference/glossary.md#distributed-map) over [`items.json`](#prepare). The Map groups the files into Map batches of [`SYNC.files_per_batch`](../reference/schemas.md#sync.files_per_batch) (25 by default), and runs up to [`SYNC.max_concurrency`](../reference/schemas.md#sync.max_concurrency) (20) [Sync](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) invocations at once ([Limits](index.md#limits)). The Map writes each Map batch's results to [`runs/<runId>/map/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) in the [results bucket](../reference/glossary.md#results-bucket), where [Finalize](#finalize) reads them.

Each Sync invocation logs in as the [service account](../reference/glossary.md#service-account), and registers each file of its Map batch with [`index_file`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py). For each file, Sync creates the Synapse folders of the file's path, and creates or updates the Synapse file. A file that fails is [`ERROR`](../reference/schemas.md#filestatus.error) without stopping the others.

- **Why.** Because Sync registers file by file, one bad file in 100,000 leaves 99,999 registered on the first run.
- **Cost.** Synapse can hold part of a batch. The report says which files are missing from it, and why.

A Map batch whose invocation fails, such as on a failed login or a Lambda timeout, is retried up to three times. Retrying is safe, since a file registered already comes back [`unchanged`](../contribute/after-the-run.md#registered-messages). With [`SYNC.tolerated_failure_percentage`](../reference/schemas.md#sync.tolerated_failure_percentage) at 0, the default, the first Map batch that still fails stops the Map, and the run is [`FAILED`](../reference/schemas.md#outcome.failed).

## Finalize

[Finalize](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) builds the report from the [receipt](../reference/glossary.md#receipt) and the Map's results. Acting as the [service account](../reference/glossary.md#service-account), Finalize then:

1. deletes each [provenance activity](../reference/glossary.md#provenance-activity) that has no linked file;
2. adds an [`ORPHANED`](../reference/schemas.md#filestatus.orphaned) row for each file under the batch's Synapse folder that no other row names ([`orphaned_rows`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/report.py));
3. publishes the report to the batch's [RecordSet](../reference/glossary.md#recordset) ([The report](synapse.md#the-report));
4. sends the outcome's message to the project's [`notify`](../reference/schemas.md#project.notify) lists.

Whatever happened while publishing, Finalize writes the run's [`outcome.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) and releases the lock ([`release_lock`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py)). Finalize picks the run's outcome by the rules in [`outcome`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), and [Outcomes](../contribute/after-the-run.md#outcomes) says what each one means. A [`FAILED`](../reference/schemas.md#outcome.failed) outcome ends the execution as failed, with Finalize's cause.

The run's outcome file, [`runs/<runId>/outcome.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) in the [results bucket](../reference/glossary.md#results-bucket), holds the outcome, every row, what the run published and how its uploader was decided ([RunOutcome](../reference/schemas.md#runoutcome)).

??? note "A run whose ResolveStorage failed"
    A run whose [ResolveStorage](#resolvestorage) failed has no project, so Finalize publishes no report and sends no message for it. Finalize still records the outcome, [`FAILED`](../reference/schemas.md#outcome.failed), and releases the lock.

### A rejection is a successful run

A rejected batch's run ends with a successful execution and the outcome [`SUCCEEDED_WITH_FINDINGS`](../reference/schemas.md#outcome.succeeded_with_findings), unless a stage or the publishing fails.

- **Why.** A rejection is a finding about the batch, not a failure of the pipeline. Failing the execution would send the [alarm email](observability.md#alarms) for every bad sidecar, and bury the real failures.
- **Cost.** An execution's status does not say whether its batch registered. The run's outcome does, in the report, the message and the run's records.

## Sending a batch again

Every upload of a sidecar starts a new run of its batch. A second run is how a batch resumes after a failure, picks up a late file, or gets the uploader it lacked. [What Synapse gets](synapse.md) says what each run adds to the project.

A run compares each file of the batch with its current Synapse file ([Where the state lives](index.md#where-the-state-lives)), and writes only what differs ([`index_file`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)). [What each `REGISTERED` message means](../contribute/after-the-run.md#registered-messages) lists each case.

Because finished files come back [`unchanged`](../contribute/after-the-run.md#registered-messages), uploading the same sidecar again is how a batch restarts:

- **No rollback.** A rollback would undo a large batch's registrations, only for the next run to make them again.
- **No redrive.** A Step Functions redrive is not needed, since a fresh run already skips what is done.

### A received batch does not change

[Upload credentials](../reference/glossary.md#upload-credentials) cannot replace or delete a data file ([What the bucket allows an upload](access.md#what-the-bucket-allows-an-upload)), and Prepare rejects a sidecar sent again with other bytes ([A sidecar may be sent again](access.md#a-sidecar-may-be-sent-again)).

- **Why.** The [RDDC lifecycle](https://sage-bionetworks.github.io/rddc-model/lifecycle.html#immutability) makes delivery credentials write-only and a received sidecar immutable. No upload can then change the bytes that a registered Synapse file points at.
- **Cost.** Any correction, even to one annotation, is a new batch in a new folder with a new [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). The earlier batch and its Synapse files stay as they are ([Send a corrected batch](../contribute/after-the-run.md#send-a-corrected-batch)).

### What a second run leaves alone

- **The uploader.** A file keeps the first [`submittedBy`](../reference/schemas.md#fileannotations.submittedby) it gets. A run gives a file its uploader only if the file has none, so someone else sending the same sidecar again does not replace it.
- **Deleted objects.** Deleting an object from S3 does not delete its Synapse file. Each later run reports the file [`MISSING`](../reference/schemas.md#filestatus.missing).
- **Files added in Synapse.** A run never deletes a file under the batch's Synapse folder that is in neither the sidecar nor the bucket. Finalize reports the file [`ORPHANED`](../reference/schemas.md#filestatus.orphaned) ([Fix an `ORPHANED` file](../contribute/after-the-run.md#fix-orphaned)).

### Two uploads at once

A sidecar upload that arrives while a run of its batch holds the lock is not queued. Its run ends at once as [`BatchBusy`](../reference/glossary.md#batchbusy), with no report and no message ([One run per batch](#one-run-per-batch)). Uploading the same sidecar again once the first run has finished starts a run that does the work.
