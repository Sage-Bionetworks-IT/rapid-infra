# A run, step by step

A run is one run of a project's [Upload Task](../reference/glossary.md#upload-task) in Synapse, started by one submission of a sidecar.
The [`rapid-intake`](../reference/glossary.md#executor) executor does the run's work as one execution of its Step Functions [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py).
The execution's name is the run's [run ID](../reference/glossary.md#run-id), and every message and log line about the run carries it.

## What starts a run

1. **The submission.** [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) submits the sidecar to the Upload Task, after every data file is in the bucket, as a Synapse asynchronous job.
   Synapse validates the whole sidecar against the task's schema, stores it as a new version of a file in the project's [`submissions`](../reference/glossary.md#submissions-folder) folder, and creates a run.
2. **The invocation.** Synapse invokes the executor for the run, at its [Invoke](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py) function's URL, and the executor acts for the data manager on that run only. Synapse's [curation task API](https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.CurationTaskController) documents the run.
3. **The run's tokens.** Invoke keeps the run's tokens in a Secrets Manager secret of that run alone, under the stack's token key.
4. **The execution.** Invoke starts the state machine with the run's IDs and the secret's name, never a token, so no token is in the execution's history, its events or an alarm email.

- **Why.** The sidecar is the list that the run checks the folder against, so it goes last, once the folder is whole.
- **Cost.** A run does not wait for files. A sidecar submitted too early gets [`MISSING`](../reference/schemas.md#filestatus.missing) rows, and a file that lands later is registered only when the sidecar is [submitted again](#sending-a-batch-again).

## The stages

```mermaid
flowchart TB
    U([Synapse invokes rapid-intake for a run]) --> P[Prepare]
    P --> B{Another run of the batch<br>holds its lock?}
    B -- yes --> BB([BatchBusy: the run ends at once])
    B -- no --> RS[ResolveStorage]
    RS --> RJ{Batch rejected?}
    RJ -- yes --> F[Finalize]
    RJ -- no --> M[SyncFiles<br>Distributed Map of Sync invocations]
    M --> F
    RS -. error .-> F
    M -. error .-> F
    F --> O{Outcome FAILED?}
    O -- yes --> X([Failed])
    O -- no --> S([Synced])
    BB -.-> C[Cleanup]
    X -.-> C
    S -.-> C
```

| Stage | Does | Writes | When it fails |
|---|---|---|---|
| [Prepare](#prepare) | Reads the run, its Upload Task and its sidecar from Synapse, takes the batch's [lock](../reference/glossary.md#lock), checks the [sidecar](../reference/glossary.md#sidecar) and its folder, and compares the folder with the sidecar. | [`receipt.json`](../reference/glossary.md#receipt) and [`items.json`](#prepare) in the [results bucket](../reference/glossary.md#results-bucket), and the run's progress in Synapse | Nothing catches the error, and [Cleanup](#cleanup) completes the run [`FAILED`](../reference/schemas.md#outcome.failed). The lock stays until a later run's Prepare [takes it over](#one-run-per-batch). |
| [ResolveStorage](#resolvestorage) | Creates the run's [provenance activity](../reference/glossary.md#provenance-activity), unless the batch is rejected. | the provenance activity | An error is retried 3 times, then [Finalize](#finalize) runs. |
| [SyncFiles](#syncfiles) | Registers each file without a finding, one [Sync](#syncfiles) invocation per [Map batch](../reference/glossary.md#map-batch). | Synapse folders and files, and each Map batch's results in [`runs/<runId>/map/`](../reference/glossary.md#map-batch) | A failed Map batch is retried 3 times. By default the first that still fails stops the Map, and [Finalize](#finalize) runs. |
| [Finalize](#finalize) | Publishes the report, sends the message, releases the [lock](../reference/glossary.md#lock) and completes the run in Synapse. | the [report](../reference/glossary.md#report), the [message](synapse.md#the-message), [`outcome.json`](../reference/glossary.md#outcome) and the run's outcome | A publishing error makes the run [`FAILED`](../reference/schemas.md#outcome.failed), and the lock is still released. |
| [Cleanup](#cleanup) | Completes the run [`FAILED`](../reference/schemas.md#outcome.failed) if nothing completed it, then deletes the run's token secret. | the run's outcome, when no stage gave one | EventBridge tries it again, then keeps the event in a dead-letter queue that raises an [alarm](observability.md#alarms). |

**Example:** the worked example's run `118` ([Sending a batch](../contribute/send-a-batch.md#watch-the-run)) was the execution `118-7990af7c`, which entered these states:

| Time | State |
|---|---|
| 07:00:35 | `Prepare`, `CheckBusy`, `ResolveStorage` |
| 07:00:36 | `CheckRejected`, `SyncFiles` |
| 07:00:38 | `Finalize` |
| 07:00:40 | `CheckOutcome`, `Synced` |

## What every run guarantees

- **One run per batch at a time** ([One run per batch](#one-run-per-batch)).
- **The project comes from the Upload Task, never from the sidecar** ([The project comes from the Upload Task](#the-project-comes-from-the-upload-task)).
- **No data file is read** ([The executors' own access](access.md#the-executors-own-access)).
- **Every run that is not busy ends in Finalize.** [ResolveStorage](#resolvestorage) and [SyncFiles](#syncfiles) each hand an error that their retries do not clear to Finalize, which records the outcome and releases the lock. Only an error in Prepare, a timeout or a stop skips Finalize.
- **Every run is completed in Synapse**, by Finalize or else by [Cleanup](#cleanup), so no run stays `RUNNING`.
- **A running run reports at least every 5 minutes while a stage works** ([The run's progress](#the-runs-progress)), so Synapse never takes it for one that stopped.
- **No token outlives its run.** Cleanup deletes the run's token secret once the execution stops, however it stopped.
- **A rejection is not a failure** ([A rejection is a successful run](#a-rejection-is-a-successful-run)).
- **A failed run raises an alarm.** An EventBridge rule publishes every execution that fails, times out or is stopped to the [alarm topic](observability.md#alarms), with its run ID and error, and without its input.

## Prepare

[Prepare](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) builds the [run context](../reference/glossary.md#run-context), the only input that later stages read.

1. It reads the run and its Upload Task from Synapse with the run's token, and downloads the sidecar that the run names from the [`submissions`](../reference/glossary.md#submissions-folder) folder.
2. It takes the batch folder from the sidecar's [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), in the Upload Task's bucket, and takes the folder's [lock](#one-run-per-batch).
3. It runs every check of the sidecar and its folder ([What rejects a batch](../contribute/checks.md)), and compares the sidecar with the one that the folder's registered files were generated from, which the files' provenance names in Synapse.
4. It lists the folder's latest object versions, without reading any object, and compares them with the sidecar's files.
5. It writes the receipt and the items, and reports `prepared: <n> files`, or `prepared: the sidecar was rejected`, to Synapse.
   Until then it reports `preparing: checking the sidecar and its folder` ([The run's progress](#the-runs-progress)).

An issue with the sidecar or its folder rejects the whole batch.
A problem with one file is a finding on that file's report row, and stops only that file ([SyncFiles](#syncfiles)).

Prepare writes two files for the later stages to the [results bucket](../reference/glossary.md#results-bucket):

- **The receipt.** [`runs/<runId>/receipt.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) holds the [run context](../reference/glossary.md#run-context), every issue, every report row and the sidecar's own row, with the pinned [RDDC validator](../contribute/checks.md#the-rddc-validator)'s commit and model ref. [Finalize](#finalize) builds the report from it.
- **The items.** [`runs/<runId>/items.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) lists the files to register, each with its content type and annotations, and is empty for a rejected batch. [SyncFiles](#syncfiles) reads it.

### A batch is the sidecar's folder

A batch is the folder that its sidecar's [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names, and that folder must be [`<sourceId>/<batchId>/`](../reference/glossary.md#batch), the RDDC batch location.
Prepare finds every file of a batch by listing that one folder, subfolders included, and rejects a sidecar that names any other folder.

- **Why.** Each [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) then has exactly one folder within its source. The batch's report and [provenance activity](../reference/glossary.md#provenance-activity) are named with the batch's [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).
- **Cost.** The layout above a batch is fixed.

### The project comes from the Upload Task

The run's Upload Task names the project, its storage location and its folders, and the run acts for the task's run-as user, the bucket's [data manager](../reference/glossary.md#data-manager).
Prepare accepts a run only when:

- **the task is an Upload Task** in a project that its run-as user created;
- **its storage location** is that user's own location without STS, on a bucket of this environment, which is the batch's bucket;
- **the sidecar** is a [`*_sidecar.json`](../reference/glossary.md#sidecar) in the task's [`submissions`](../reference/glossary.md#submissions-folder) folder.

Prepare refuses any other run, before it reads anything else, and the run is completed [`FAILED`](../reference/schemas.md#outcome.failed).
A sidecar's [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) and [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) are only checked against the bucket's [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id), and nothing in a sidecar or in the invocation picks a project.

- **Why.** Whatever a sidecar or an invocation says, its batch stays in its Upload Task's project, which its data manager set up.
- **Cost.** A new project or source takes a config change, a deploy and an apply.

### Settings travel in the state machine, not in the functions

Each bucket's settings from config, its [`contributor_id`](../reference/schemas.md#bucket.contributor_id) and its project's [`notify`](../reference/schemas.md#project.notify) lists, are written into the [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py)'s definition, and passed to Prepare with every run.

- **Why.** Lambda allows 4 KB of environment variables per function, which a growing list of buckets would outgrow.

## One run per batch

The lock is an object in the [results bucket](../reference/glossary.md#results-bucket), [`locks/<bucket>/<folder>/lock.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py), which names the execution that holds it.
Prepare's [`take_lock`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) writes it only if it is absent, with an S3 [conditional write](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), before Prepare checks the sidecar.
A run that finds the lock held ends at once ([Two submissions at once](#two-submissions-at-once)).

- **Why.** The results bucket already exists and conditional writes are atomic, so the lock needs no other resource.
- **Cost.** A submission made while a run holds the lock is not queued ([Two submissions at once](#two-submissions-at-once)).

??? note "A lock left behind"
    [Finalize](#finalize) releases the lock whenever its invocation finishes, in failed runs too.
    A run that timed out, was stopped, failed in Prepare, or whose Finalize invocation ran out of time or memory leaves its lock behind.

    The next run's Prepare asks Step Functions whether the lock's holder is still running.
    If it is not, Prepare takes the lock over with a write that succeeds only if the lock has not changed since Prepare read it, and logs [`lock_taken_over`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py).

## ResolveStorage

[ResolveStorage](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) creates the run's [provenance activity](synapse.md#provenance), for a batch that is not rejected.
The activity uses the submitted sidecar, at the version that the run read.
The project, its storage location and its folders are already in the run context, from the Upload Task.

## SyncFiles

[SyncFiles](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) is a [Distributed Map](../reference/glossary.md#distributed-map) over [`items.json`](#prepare).
The Map groups the files into Map batches of [`SYNC.files_per_batch`](../reference/schemas.md#sync.files_per_batch) (25 by default), and runs up to [`SYNC.max_concurrency`](../reference/schemas.md#sync.max_concurrency) (20) [Sync](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) invocations at once ([Limits](index.md#limits)).
The Map writes each Map batch's results to [`runs/<runId>/map/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) in the [results bucket](../reference/glossary.md#results-bucket), where [Finalize](#finalize) reads them.

Each Sync invocation acts for the data manager with the run's token, reports `registering <n> files` to Synapse ([The run's progress](#the-runs-progress)), and registers each file of its Map batch with [`index_file`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py).
For each file, Sync creates the Synapse folders of the file's path under the project's `data` folder, and creates or updates the Synapse file.
A file that fails is [`ERROR`](../reference/schemas.md#filestatus.error) without stopping the others.

- **Why.** Because Sync registers file by file, one bad file in 100,000 leaves 99,999 registered on the first run.
- **Cost.** Synapse can hold part of a batch. The report says which files are missing from it, and why.

A Map batch whose invocation fails, such as on a failed login or a Lambda timeout, is retried up to three times.
Retrying is safe, since a file registered already comes back [`unchanged`](../contribute/after-the-run.md#registered-messages).
With [`SYNC.tolerated_failure_percentage`](../reference/schemas.md#sync.tolerated_failure_percentage) at 0, the default, the first Map batch that still fails stops the Map, and the run is [`FAILED`](../reference/schemas.md#outcome.failed).

## Finalize

[Finalize](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) reports `publishing the report` to Synapse, then builds the report from the [receipt](../reference/glossary.md#receipt) and the Map's results.
Acting for the data manager with the run's token, Finalize then:

1. deletes each [provenance activity](../reference/glossary.md#provenance-activity) that has no linked file;
2. adds an [`ORPHANED`](../reference/schemas.md#filestatus.orphaned) row for each file under the batch's Synapse folder that no other row names ([`orphaned_rows`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/report.py));
3. publishes the report to the batch's [RecordSet](../reference/glossary.md#recordset) ([The report](synapse.md#the-report));
4. sends the outcome's message to the project's [`notify`](../reference/schemas.md#project.notify) lists.

Whatever happened while publishing, Finalize writes the run's [`outcome.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), releases the lock ([`release_lock`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py)) and completes the run in Synapse with its outcome and the report's CSV as its result.
Finalize picks the run's outcome by the rules in [`outcome`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), and [Outcomes](../contribute/after-the-run.md#outcomes) says what each one means.
A [`FAILED`](../reference/schemas.md#outcome.failed) outcome ends the execution as failed, with Finalize's cause.

The run's outcome file, [`runs/<runId>/outcome.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py) in the [results bucket](../reference/glossary.md#results-bucket), holds the outcome, every row, what the run published and who submitted the batch ([RunOutcome](../reference/schemas.md#runoutcome)).

### A rejection is a successful run

A rejected batch's run ends with a successful execution and the outcome [`SUCCEEDED_WITH_FINDINGS`](../reference/schemas.md#outcome.succeeded_with_findings), unless a stage or the publishing fails.

- **Why.** A rejection is a finding about the batch, not a failure of the executor. Failing the execution would send the [alarm email](observability.md#alarms) for every bad sidecar, and bury the real failures.
- **Cost.** An execution's status does not say whether its batch registered. The run's outcome does, in Synapse, the report, the message and the run's records.

## Cleanup

An EventBridge rule invokes [Cleanup](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/invoke.py) for every execution that stops: succeeded, failed, timed out or aborted.
Cleanup completes the run [`FAILED`](../reference/schemas.md#outcome.failed) if no stage completed it, then deletes the run's token secret without recovery.

- **Why.** A Step Functions catch misses a timeout and a stop, and Prepare's own errors. One rule on every stopped execution leaves no run `RUNNING` and no token behind.
- **Cost.** A run that Prepare turned away as busy, or that failed before Finalize, has the outcome [`FAILED`](../reference/schemas.md#outcome.failed) and no report of its own.

## The run's progress { #the-runs-progress }

Synapse moves a `RUNNING` run that reports nothing for its task's `heartbeatSeconds`, 600 to 86,400 seconds and 600 when the task leaves it out, to `NEEDS_ATTENTION`, and revokes its tokens.
So each stage reports the run's progress when it starts, and again every 4 minutes until it ends ([`task_run.heartbeat`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/task_run.py)).
A report only reads the run's access token, and nothing refreshes it.

| Stage | Progress | Message |
|---|---|---|
| [Prepare](#prepare) | 0, then 10 | `preparing: checking the sidecar and its folder`, then `prepared: <n> files`, `prepared: the sidecar was rejected` or `not run: another run of this batch folder is running` |
| [ResolveStorage](#resolvestorage), unless the batch is rejected, and each [Sync](#syncfiles) invocation | 50 | `registering <n> files` |
| [Finalize](#finalize) | 90 | `publishing the report`, until the run's outcome is written |
| The apply executor's Apply | 50 | `applying the project's template`, until Synapse matches the template |
| [cirro-qc-stub](#the-next-task) | 50 | `checking <input> of run <runId> of task <taskId>`, within its 30-second invocation |

- **Why every 4 minutes.** Prepare and Finalize of a large batch, a slow Map batch and an apply can each hold a run for up to 15 minutes, a Lambda invocation's limit.
  A report every 4 minutes keeps within 5 minutes, half of Synapse's least `heartbeatSeconds`, 600, so one late report does not stop the run.
- **One report per container, not per Map batch.** A Sync invocation skips its first report when its container made the same report for the run less than 4 minutes before, and reports 4 minutes after that one instead.
  So the reports grow with the run's time and Sync's concurrency, not with its files.
- **The Upload Task's `heartbeatSeconds` is 2,700 seconds, 45 minutes** ([`UPLOAD_HEARTBEAT_SECONDS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py)).
  A run whose Map batches all wait for a Sync slot reports nothing while they wait, for up to about 31 minutes ([`THROTTLE_RETRY`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py)), after up to 4 minutes of quiet before them.
  45 minutes outlasts both, so Synapse never takes a queued run for one that stopped.
  The other tasks keep Synapse's default, 600 seconds, since none of their stages waits.

> **Note.** Every run's Map shares Sync's [`SYNC.max_concurrency`](../reference/schemas.md#sync.max_concurrency) invocations.
> A run whose Map batches all wait for slots that other runs hold gives up after about 31 minutes, and is [`FAILED`](../reference/schemas.md#outcome.failed) with its report.
> Submit the sidecar again once the other runs are done.
> With [`SYNC.tolerated_failure_percentage`](../reference/schemas.md#sync.tolerated_failure_percentage) above 0, the Map starts more batches after one gives up, and they wait again: a run that stays queued past 45 minutes goes to `NEEDS_ATTENTION`, with no report.

## The next task { #the-next-task }

When a project's [`next_task_template`](../reference/schemas.md#project.next_task_template) is set, a run that completes [`SUCCEEDED`](../reference/schemas.md#outcome.succeeded) makes Synapse create the next task for the batch, as the data manager, and start its run on the executor that the template names.
A run with findings, or one that failed, starts none, so the chain waits until the batch is submitted again and its run succeeds.

**Example:** run `118` made Synapse create task `1137`, `qc:example-source-local:local-08`, whose run `119` of [`cirro-qc-stub`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_invoke/cirro_stub.py), a stand-in for a Cirro QC pipeline, completed `SUCCEEDED` with the message `checking synapse-run://samplesheet.csv of run 118 of task 1001`.

## Sending a batch again

Every submission of a sidecar starts a new run of its batch.
A second run is how a batch resumes after a failure or picks up a late file.
[What Synapse gets](synapse.md) says what each run adds to the project.

A run compares each file of the batch with its current Synapse file ([Where the state lives](index.md#where-the-state-lives)), and writes only what differs ([`index_file`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)).
[What each `REGISTERED` message means](../contribute/after-the-run.md#registered-messages) lists each case.

Because finished files come back [`unchanged`](../contribute/after-the-run.md#registered-messages), submitting the same sidecar again is how a batch restarts:

- **No rollback.** A rollback would undo a large batch's registrations, only for the next run to make them again.
- **No redrive.** A Step Functions redrive is not needed, since a fresh run already skips what is done.

### An accepted batch does not change

[Upload credentials](../reference/glossary.md#upload-credentials) cannot replace or delete an object ([What the bucket allows an upload](access.md#what-the-bucket-allows-an-upload)), and Prepare rejects a sidecar whose bytes differ from the one that the folder's files were registered from ([A sidecar may be submitted again](access.md#a-sidecar-may-be-submitted-again)).

- **Why.** The [RDDC lifecycle](https://sage-bionetworks.github.io/rddc-model/lifecycle.html#immutability) makes delivery credentials write-only and an accepted sidecar immutable. No upload can then change the bytes that a registered Synapse file points at.
- **Cost.** Any correction, even to one annotation, is a new batch in a new folder with a new [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). The earlier batch and its Synapse files stay as they are ([Send a corrected batch](../contribute/after-the-run.md#send-a-corrected-batch)).

### What a second run leaves alone

- **The submitter.** A file keeps the first [`submittedBy`](../reference/schemas.md#fileannotations.submittedby) it gets. A run gives a file its submitter only if the file has none, so someone else submitting the same sidecar again does not replace it.
- **Deleted objects.** Deleting an object from S3 does not delete its Synapse file. Each later run reports the file [`MISSING`](../reference/schemas.md#filestatus.missing).
- **Files added in Synapse.** A run never deletes a file under the batch's Synapse folder that is in neither the sidecar nor the bucket. Finalize reports the file [`ORPHANED`](../reference/schemas.md#filestatus.orphaned) ([Fix an `ORPHANED` file](../contribute/after-the-run.md#fix-orphaned)).

### Two submissions at once

A submission whose run starts while another run of its batch holds the lock is not queued.
Its run reports `not run: another run of this batch folder is running`, ends at once as [`BatchBusy`](../reference/glossary.md#batchbusy), and is completed [`FAILED`](../reference/schemas.md#outcome.failed) by [Cleanup](#cleanup), with no report and no message ([One run per batch](#one-run-per-batch)).
Submitting the same sidecar again once the first run has completed starts a run that does the work.
