# What Synapse gets

A run writes to its Upload Task's project, acting for the bucket's [data manager](../reference/glossary.md#data-manager) with the run's token.

| What | Where | Written by | A later run |
|---|---|---|---|
| [Files](#files-that-point-at-the-bucket) | at each object's S3 key, as a path under the project's `data` folder | each run, for each file without a finding | updates a file only where it differs ([Sending a batch again](run.md#sending-a-batch-again)) |
| [Annotations](#annotations) | on each file | each run, with its file | replaces only the keys a run owns |
| [The report](#the-report) | a [RecordSet](../reference/glossary.md#recordset) in [`intake-reports`](../reference/glossary.md#intake-reports-folder) | each run that reaches [Finalize](run.md#finalize) | adds a version only when the rows differ |
| [The message](#the-message) | the [`notify`](../reference/schemas.md#project.notify) lists, by email | each run that publishes a report | sends its own |
| [The provenance activity](#provenance) | linked to each file version the run wrote | each run that is not rejected | gets its own |
| [The run's outcome](#the-runs-outcome) | the run of the [Upload Task](../reference/glossary.md#upload-task) | each run, by Finalize or [Cleanup](run.md#cleanup) | completes its own run |

## Files that point at the bucket

Each registered file is a Synapse file entity with an external S3 file handle, at the same path under the project's `data` folder as its key in the bucket ([`index_file`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)).
No byte is copied or read.

| File handle field | Comes from |
|---|---|
| Content type | the sidecar's [`encodingFormat`](https://sage-bionetworks.github.io/rddc-model/describing-files.html#media-type-and-compression) |
| MD5 | the sidecar's [`md5`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) |
| Size | the object's size in Prepare's listing of the folder |
| Storage location | the Upload Task's storage location without STS, on the bucket |

Mirroring the path keeps a file easy to find from either side.
It is also why every folder and file name in a batch must be a valid Synapse name ([Rules this pipeline adds](../contribute/checks.md#rules-this-pipeline-adds)).

**Example:** the worked example's `example-source-local/local-08/registry/visits.csv` is the Synapse file `syn9603192`, at `data/example-source-local/local-08/registry/visits.csv` ([Finding your files](../contribute/find-your-files.md#open-one-file)).

## Annotations

Each file gets annotations from five places ([`file_metadata`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/receipt.py)).
[FileAnnotations](../reference/schemas.md#fileannotations) lists every key.

- **The file's class.** [`modality`](../reference/schemas.md#fileannotations.modality) comes from the RDDC class table, not from the sidecar. [`rddcClass`](../reference/schemas.md#fileannotations.rddcclass) is the class without `rddc:`.
- **The file's own fields.** The file's [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) becomes [`rddcFileId`](../reference/schemas.md#fileannotations.rddcfileid). Each field of the file's class that holds a string, number, boolean or list of strings becomes an annotation of the same name, such as [`recordCount`](../reference/schemas.md#fileannotations.recordcount) or [`measurementTechnique`](https://sage-bionetworks.github.io/rddc-model/describing-files.html#how-the-data-was-produced-measurementtechnique).
- **Extensions and file sets.** Each [`additionalProperty`](https://sage-bionetworks.github.io/rddc-model/reference.html#extension) extension [`ext:<namespace>:<key>`](https://sage-bionetworks.github.io/rddc-model/concepts.html#extensions-and-hints) becomes the annotation `ext.<namespace>.<key>`. Membership of a file set adds [`fileSetId`](../reference/schemas.md#fileannotations.filesetid) and [`conformsTo`](../reference/schemas.md#fileannotations.conformsto).
- **Sensitivity.** Each of the six flags takes the value that the class fixes, else the file's, else the batch's, else the class default. A flag still unset takes the value that claims less: `true` for the four [`contains*`](../reference/schemas.md#fileannotations) flags, and `false` for [`synthetic`](../reference/schemas.md#fileannotations.synthetic) and [`directIdentifiersRemoved`](../reference/schemas.md#fileannotations.directidentifiersremoved).
- **The batch and the run.** [`sourceId`](../reference/schemas.md#fileannotations.sourceid), [`batchId`](../reference/schemas.md#fileannotations.batchid), [`contributorId`](../reference/schemas.md#fileannotations.contributorid), [`sidecarId`](../reference/schemas.md#fileannotations.sidecarid), [`sidecarVersion`](../reference/schemas.md#fileannotations.sidecarversion), and [`submittedBy`](../reference/schemas.md#fileannotations.submittedby), the Synapse user who submitted the sidecar, as the run records it.

What a run guarantees about annotations:

- **Not copied.** The executor copies no subject IDs, descriptions, nested objects or file-handle fields, and none of the sidecar's own fields such as [`contributorContact`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). Subject IDs and contact details stay in the sidecar, in the [`submissions`](../reference/glossary.md#submissions-folder) folder, which has the project's sharing settings.
- **Only its own keys.** A run compares and replaces only the keys it owns, so an annotation that someone adds to a file in Synapse is kept.

## The report

- **A RecordSet per batch.** Each batch's report is a [RecordSet](../reference/glossary.md#recordset) in the project's [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder, apart from the data. A run adds a version only when its rows differ from the latest version's ([`store_report`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/report.py)).
- **Apart from the data.** The report's CSV is in Synapse's own storage, never in the provider bucket, so opening the report takes [`download`](../reference/schemas.md#acl.download) on it, from the project's [`project_acl`](../reference/schemas.md#project.project_acl) or its [`report_acl`](../reference/schemas.md#project.report_acl), and no access to the bucket.

[The report](../contribute/after-the-run.md#the-report) describes the report's rows and columns.

## The message

Each run that publishes a report sends one Synapse message to the project's [`notify`](../reference/schemas.md#project.notify) lists for its outcome ([`send_message`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/report.py)).
Synapse delivers messages by email, so the message carries only a notice, the report's link and the [run ID](../reference/glossary.md#run-id), never a path, file name or finding.

The paths, names and findings stay in the report, behind the project's [sharing settings](../reference/glossary.md#sharing-settings).
[Outcomes](../contribute/after-the-run.md#outcomes) lists who gets each outcome's message.

## Provenance

- **One activity per run.** Each run that is not rejected has one [provenance activity](../reference/glossary.md#provenance-activity), `intake <sourceId> <batchId>` ([`create_activity`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)).
- **The sidecar, by version.** The activity lists the submitted sidecar as used: its file in the [`submissions`](../reference/glossary.md#submissions-folder) folder, at the version that the run read. A sidecar submitted again later is a newer version, so it never changes what an earlier run's activity points at.
- **Linked to what the run wrote.** Each file the run writes has its current version linked to the activity, and so does a file whose current version has no activity. A file that the run leaves [`unchanged`](../contribute/after-the-run.md#registered-messages) keeps the activity it had.
- **Deleted when unused.** [Finalize](run.md#finalize) deletes the run's activity when no file is linked to it, as after a run in which every file was [`unchanged`](../contribute/after-the-run.md#registered-messages). Finalize also deletes an earlier run's activity once the run's in-place updates have moved the last file off it.

**Example:** the worked example's three files are linked to the activity `intake example-source-local local-08`, which used version 5 of `syn9602628`, the sidecar that run `118` read.

## The run's outcome

[Finalize](run.md#finalize) completes the run in Synapse with its [outcome](../reference/glossary.md#outcome) and the report's CSV as the run's result.
A run that ends any other way is completed [`FAILED`](../reference/schemas.md#outcome.failed) by [Cleanup](run.md#cleanup).
A [`SUCCEEDED`](../reference/schemas.md#outcome.succeeded) run of an Upload Task with a [`next_task_template`](../reference/schemas.md#project.next_task_template) makes Synapse start the next task ([The next task](run.md#the-next-task)).
