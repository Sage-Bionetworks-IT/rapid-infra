# RAPID intake: Using intake

<!-- Written by tools/make_schema_docs.py from schema/src/: edit those, then run it. -->

What happens, in order, from a provider's config entry to a batch's files task: what starts each step, what it creates in Synapse, and whom it hands off to. Each person is named by the config key that lists them.

Every key and object: [README.md](README.md). As a page: [using.html](using.html).

## 1. Set up a provider

Once per provider, in each environment.

| When | What happens | Handed to |
|---|---|---|
| A pull request with the provider's entries ([Adding a provider](README.md#adding-a-provider)) merges into `dev` or `prod`. | CI deploys the provider's bucket stack, `rapid-{env}-bucket-<bucket_name>`. | CI's `synapse-setup` job. |
| The deploy finishes. | `tools/setup_synapse_projects.py` runs as the bucket's service account. It creates the project, makes the bucket its only upload destination, and creates the `sts` folder, shared by [`sts_acl`](README.md#project), and the `intake-reports` folder. It shares the project by [`acl`](README.md#project), and creates the project's file view `files` and its `upload` curation task, whose instructions give the `contribute.py` command. The job summary lists each project's ID, `sts` folder and upload task. | [`assignees.upload`](README.md#assignees), through the `upload` task. No message is sent. |

- The setup runs after every deploy and creates only what is missing. It never updates the `upload` task, so a later change to `assignees.upload` does not reassign it.
- Reading a task needs `view` on the project (`acl`). `edit_delete` on the `sts` folder (`sts_acl`), which uploading needs, does not include it.
- `sts_acl` grants `edit_delete` only once the project's access requirement is set, so the grant is a config change then. The pipeline sets no access requirement.

## 2. Upload a batch

Once per batch. A batch is a local folder of files with one `*_sidecar.json` at its top, whose `url` is the S3 folder it goes to, `s3://<bucket>/<folder>/`. How to write a sidecar: https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html

| When | What happens | Handed to |
|---|---|---|
| Anyone `sts_acl` gives `edit_delete` runs the `upload` task's command: `python tools/contribute.py --sts-folder <sts folder ID> <local folder>`. | It gets read-write STS credentials from the `sts` folder, uploads every file to the sidecar's `url`, then the sidecar, last. | The pipeline. |
| The sidecar arrives in the bucket. | EventBridge starts a run of the `rapid-{env}-pipeline` state machine. The run's ID is the execution's name. | The run (3). |

- The run checks the folder as it is when the sidecar arrives, so a file still uploading is `MISSING`.
- A sidecar written without Synapse STS credentials has no known `submittedBy`, so its run has findings.

## 3. The run

| Step | What it does | Unless |
|---|---|---|
| Prepare | Takes the batch folder's lock, checks the sidecar and the folder, and checks each file against the sidecar. | Another run holds the lock. The run ends as `BatchBusy`, with no report and no message. A rejected sidecar registers no file, and its run goes from ResolveStorage to Finalize. |
| ResolveStorage | Finds the project and its `intake-reports` folder. | It finds no project. The run is `FAILED`, with no report and no message. A `batchId` that another folder's report has is rejected, and skips to Finalize. |
| WaitForSubmitter | Waits up to [`SYNC.submitter_wait_seconds`](README.md#sync) for CloudTrail's record of who uploaded the sidecar (`submittedBy`). | It never stops it. Without a record, the sidecar's report row is `METADATA_MISSING`. |
| SyncFiles | Registers each file without a finding as a Synapse file that points at its S3 object, at the same path in the project, with its annotations. | A file fails. It is `ERROR`, and the run is `FAILED`. |
| Finalize | Publishes the report, creates the batch's files task (5) once a file is registered, sends the outcome's message (4) and releases the lock. | The run timed out or was aborted first. The Failed sync alarm emails `ALARM_EMAIL`, and the next upload takes over the lock. |

- The report is the RecordSet `intake-report <sourceId> <batchId>` in `intake-reports`, one row per file ([ReportRow](README.md#reportrow), [FileStatus](README.md#filestatus)). A run adds a version to it only when its rows changed.

## 4. What each outcome hands off

| Outcome | Synapse message to | Next |
|---|---|---|
| [`SUCCEEDED`](README.md#outcome): every file is registered. | `notify.success` | [`assignees.files`](README.md#assignees) works the batch's files task (5). |
| [`SUCCEEDED_WITH_FINDINGS`](README.md#outcome): the sidecar was rejected, or a file was not registered. | `notify.contributors`, `notify.failure` and `notify.success` | Fix the batch, then upload a new sidecar (6). Files that were registered are already in the files task's view. |
| [`FAILED`](README.md#outcome): a step failed, or a file is `ERROR`. | `notify.failure`. The Failed sync alarm also emails [`ALARM_EMAIL`](README.md#awsconfig) the run ID, the error and its cause. | Fix the cause, then upload the same sidecar again (6). |

- The message's subject is `RAPID intake: <outcome>`, and its body a notice, the report's link and the run ID, never a path or a finding. The report says what each file needs.
- The run ID opens the run in the pipeline's CloudWatch dashboard (its run explorer), with what needs fixing and why.
- No message is sent when the outcome's lists are empty ([Notify](README.md#notify)).

## 5. Curation tasks

A curation task points a team or user at a folder and a file view in Synapse. A project allows one task per `dataType`, so a batch's task is named for its batch.

| Task | Created | On | Assigned to |
|---|---|---|---|
| `upload` | By the setup script, once per project (1). | The `sts` folder and the project's file view `files`, in `intake-reports`. | `assignees.upload` |
| `files:<sourceId>:<batchId>` | By the batch's first run that registers a file, whatever its outcome. | The batch's folder and its file view `files <sourceId> <batchId>`, in `intake-reports`. | `assignees.files` |

- The sample-sheet generator is started from the files task.
- A rejected batch registers no file, so it gets no files task until a later run of it registers one.
- No message announces a task. The run's message goes to `notify`, not to `assignees`.
- Neither task is ever updated, because an update would clear a due date set in Synapse. So a change to `assignees` does not reassign an existing task, and a task created while its key was unset stays unassigned.
- The batch's file view lists every file under its folder, so files a later run registers appear in it. Its columns are the first registering run's annotation keys.

## 6. Run a batch again

Each upload of a sidecar starts a new run, which compares the batch with Synapse as it is: a file that is the same is left `unchanged`, a changed one gets a new version, and a new one is created.

| When | Upload |
|---|---|
| The run had findings. | A fixed sidecar, after fixing the files. |
| The run failed. | The same sidecar, once the cause is fixed. It registers what the failed run did not. |
| The run was busy, or a file arrived after the sidecar. | The same sidecar, once no run of the batch is running. |

- Each run sends its own message. The files task is created by the first run that registers a file, and is never created again.
- A `batchId` belongs to one folder. A batch moved to another folder needs a new `batchId`.
- Deleting a file from S3 does not delete it from Synapse. Once it is in neither the sidecar nor S3, each run reports it `ORPHANED`.
