# RAPID intake: Using intake

<!-- Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it. -->

What happens, in order, from a provider's config entry to a batch's report: what starts each step, what it creates in Synapse, and whom it hands off to. Each person is named by the config key that lists them.

Every key and object: [README.md](README.md).

## 1. Set up a provider

Once per provider, in each environment.

| When | What happens | Handed to |
|---|---|---|
| A pull request with the provider's entries ([Adding a provider](README.md#adding-a-provider)) merges into `dev` or `prod`. | CI deploys the provider's bucket stack, `rapid-{env}-bucket-<bucket_name>`. | CI's `synapse-setup` job. |
| The deploy finishes. | `tools/setup_synapse_projects.py` runs as the bucket's service account. It creates the project, makes the bucket its only upload destination, and creates two folders: `sts`, shared by [`sts_acl`](README.md#project), and `intake-reports`. It shares the project by [`project_acl`](README.md#project). The job summary lists each project's ID and `sts` folder. | The contributors (2). No message is sent. |

- The setup runs after every deploy, creates only what is missing, and makes the project's and the `sts` folder's sharing match config.
- Opening the project needs `view` on it (`project_acl`). `edit_delete` on the `sts` folder (`sts_acl`), which uploading needs, does not include `view` on the project.
- Only the principals in `sts_acl` get upload (read-write STS) credentials, which Synapse issues only with `edit_delete`. With no `sts_acl`, only the service account gets upload credentials.

## 2. Upload a batch

Once per batch. A batch is the S3 folder `<sourceId>/<batchId>/` that holds its `*_sidecar.json`, the RDDC batch location. `contribute.py` uploads a local folder, with the sidecar at its top, to the sidecar's `url`, `s3://<bucket>/<folder>/`. The RDDC model says [how to write a sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html).

| When | What happens | Handed to |
|---|---|---|
| Before uploading, on the contributor's machine: the [rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar) commands, the RDDC model's own tool. | `rddc-sidecar generate` drafts the sidecar from the local folder, with the bucket's `sourceId` and `contributorId`. `rddc-sidecar confirm` accepts or corrects each value it inferred, and `rddc-sidecar validate` checks the sidecar against the schema and the files, offline. | `contribute.py`. The run checks the sidecar again with the same validator (3). |
| Anyone `sts_acl` gives `edit_delete` runs `python tools/contribute.py --sts-folder <sts folder ID> <local folder>`. | `contribute.py` gets read-write STS credentials from the `sts` folder, uploads every file to the sidecar's `url`, then uploads the sidecar last. | The pipeline. |
| The sidecar arrives in the bucket. | EventBridge starts a run of the state machine in the `rapid-{env}-pipeline` stack. The run's ID is the execution's name. | The run (3). |

- The run checks the folder as it is when the sidecar arrives, so a file still uploading is `MISSING`.
- A sidecar written without Synapse STS credentials has no known `submittedBy`, so its run has findings.

## 3. The run

| Step | What it does | Unless |
|---|---|---|
| Prepare | Takes the batch folder's lock, checks the sidecar and the folder, and checks each file against the sidecar. | Another run holds the lock. This run ends as `BatchBusy`, with no report and no message. A rejected sidecar registers no file, and its run goes from ResolveStorage to Finalize. |
| ResolveStorage | Finds the project and its `intake-reports` folder. | ResolveStorage finds no project. The run is `FAILED`, with no report and no message. |
| WaitForSubmitter | Waits up to [`SYNC.submitter_wait_seconds`](README.md#sync) for CloudTrail's record of who uploaded the sidecar (`submittedBy`). | The wait never stops the run, and is skipped for a rejected batch. When no Synapse uploader is known (no record in time, or a write with other credentials), the sidecar's report row is `METADATA_MISSING`. |
| SyncFiles | Registers each file without a finding as a Synapse file that points at its S3 object, at the same path in the project, with its annotations. | A file fails. That file is `ERROR`, and the run is `FAILED`. |
| Finalize | Publishes the report, sends the outcome's message (4) and releases the lock. | The run timed out or was aborted first. The Failed sync alarm emails `ALARM_EMAIL`, and the next upload's run takes over the lock. |

- The report is the RecordSet `intake-report <sourceId> <batchId>` in `intake-reports`, one row per file ([ReportRow](README.md#reportrow), [FileStatus](README.md#filestatus)). A run adds a version to the RecordSet only when its rows changed.

## 4. What each outcome hands off

| Outcome | Synapse message to | Next |
|---|---|---|
| [`SUCCEEDED`](README.md#outcome): every file is registered. | `notify.success` | Nothing to fix. |
| [`SUCCEEDED_WITH_FINDINGS`](README.md#outcome): the sidecar was rejected, or a report row has a finding (a file not registered, an `ORPHANED` file, an unknown uploader). | `notify.contributors`, `notify.failure` and `notify.success` | Upload a missing file and then the same sidecar again, or the corrected batch with a new `batchId` (5). Files that were registered are already in Synapse. |
| [`FAILED`](README.md#outcome): a step failed, a file is `ERROR` in a batch that was not rejected, or the report was not published. | `notify.failure`. The Failed sync alarm also emails [`ALARM_EMAIL`](README.md#awsconfig) the run ID, the error and its cause. | Fix the cause, then upload the same sidecar again (5). |

- The message's subject is `RAPID intake: succeeded`, `RAPID intake: succeeded with findings` or `RAPID intake: failed`, and its body holds a notice, the report's link and the run ID, never a path or a finding. The report says what each file needs.
- With access to the pipeline's AWS account, the run ID opens the run in its CloudWatch dashboard (the run explorer), with what needs fixing and why.
- No message is sent when the outcome's lists are empty ([Notify](README.md#notify)).

## 5. Run a batch again

Each upload of a sidecar starts a new run, which compares the batch with Synapse as it is: a file that is the same is left `unchanged`, one with another MD5 or size gets a new version, one with other annotations or content type is updated in place, and a new one is created. Upload credentials neither replace nor delete a file, and a sidecar can be sent again only with the same bytes, so a batch whose files or sidecar must change is uploaded as a new batch, with a new `batchId`.

| When | Upload |
|---|---|
| The run had findings. | The same sidecar after uploading a listed file that was missing. For any other finding, a new batch. |
| The run failed. | The same sidecar, once the cause is fixed. The new run registers what the failed run did not. |
| The run was busy. | The same sidecar, once no run of the batch is running. |
| A file arrived after the sidecar. | The same sidecar if it lists the file, else a new batch. |

- Each run sends its own message.
- A `batchId` belongs to one folder. A batch moved to another folder needs a new `batchId`.
- Deleting a file from S3, which only credentials other than upload credentials can do, does not delete it from Synapse, and each later run of the batch reports it `MISSING`.
- A file in the batch's Synapse folder that is in neither the sidecar nor S3, such as one added there by hand, is reported `ORPHANED` by each run, which has findings until the file is deleted in Synapse.
- A write that replaces a file, which only credentials other than upload credentials can make, replaces the bytes its earlier Synapse versions point at.
- A file keeps the first `submittedBy` it gets, so a run of a batch that someone else sends again, or whose uploader is unknown, leaves each file's uploader as it was.
