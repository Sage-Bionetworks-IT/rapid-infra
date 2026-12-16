# After the run

Each run ends `COMPLETED` in Synapse, with one outcome.
A run that reaches its last stage publishes the batch's [report][report], sends one message about the outcome, and gives Synapse the report as the run's result.
This page says what each outcome and each report status means, how to fix each finding, and when to send the batch again.

## Outcomes { #outcomes }

| Outcome | What it means | Message subject | Sent to | Next |
|---|---|---|---|---|
| [`SUCCEEDED`][succeeded] | Every file is registered. When the [Upload Task][upload-task] names a [next task][next-task], Synapse then creates it for the batch and starts its run. | `RAPID intake: succeeded` | [`notify.success`][notify-success] | [Finding your files](find-your-files.md) |
| [`SUCCEEDED_WITH_FINDINGS`][succeeded-with-findings] | The batch was rejected, or a report row has a [finding][finding]: a file not registered, or an [`ORPHANED`][orphaned] file. | `RAPID intake: succeeded with findings` | [`notify.contributors`][notify-contributors], [`notify.failure`][notify-failure] and [`notify.success`][notify-success] | Fix each row as [Statuses](#statuses) says, then [send the batch again](#send-the-batch-again). |
| [`FAILED`][failed] | A stage of the run failed, a file of a batch that was not rejected is [`ERROR`][error], the report could not be published, or the run ended before its last stage. | `RAPID intake: failed`, when the run reached its last stage | [`notify.failure`][notify-failure] | [A failed run](#a-failed-run) |

- **Synapse emails each message.** A principal on more than one of the outcome's lists gets one copy, and every member of a listed team gets it. When the outcome's lists are empty, no message is sent.
- **The message's body** has three lines: a notice of the outcome, a link to the batch's report and the [run ID][run-id]. It never names a path, a file or a finding.
- **The run's result** in Synapse is the report's CSV, so the run itself leads to the report.

## The report { #the-report }

Each batch has one report: a Synapse [RecordSet][recordset], a versioned table, named [`intake-report <sourceId> <batchId>`][report], in the project's [`intake-reports`][intake-reports] folder.
Opening it needs [`download`](../reference/schemas.md#acl.download) on it, from the project's [`project_acl`](../reference/schemas.md#project.project_acl) or its [`report_acl`](../reference/schemas.md#project.report_acl).

1. Open the report from the message's link, the run's result, or the project's [`intake-reports`][intake-reports] folder.
2. Read the sidecar's own row first, if the report has one. Its [`relativePath`][relativepath] is the sidecar's name, and its [`message`][message] lists every issue that rejected the batch.
3. Find the rows whose [`status`][status] is not [`REGISTERED`][registered]. Each row's [`relativePath`][relativepath] is its file's path inside the batch's folder.
4. Read each of those rows' [`message`][message], which lists every finding of the file. The row's [`status`][status] names the file's first finding.
5. Fix each row as [Statuses](#statuses) says.

| Report property | Value |
|---|---|
| Rows | One for each file in the sidecar, in the bucket's batch folder, or under the batch's folder in Synapse. The sidecar gets a row too when the batch is rejected. |
| Columns | [`batchId`][reportrow-batchid], [`relativePath`][relativepath], [`status`][status], [`expectedSize`][reportrow-expectedsize], [`observedSize`][reportrow-observedsize], [`expectedMd5`][reportrow-expectedmd5], [`checksumVerification`][reportrow-checksumverification], [`s3VersionId`][reportrow-s3versionid], [`fileHandleId`][reportrow-filehandleid], [`entityId`][reportrow-entityid] and [`message`][message], in that order, then one column per annotation key, sorted. [ReportRow][reportrow] describes each one. |
| [`checksumVerification`][reportrow-checksumverification] | Always [`UNVERIFIED`][reportrow-checksumverification], since no run reads a data file ([What no run checks](checks.md#what-no-run-checks)). A truncated upload shows as [`SIZE_MISMATCH`][size-mismatch]. |
| Versions | Each run whose rows differ from the latest version adds a version. A run whose rows match adds none. |
| A rejected batch's report | Named after its folder instead of its [`batchId`][rddc-sidecar-fields]: `_` followed by the folder's path, with each `/`, and each character that a Synapse name does not allow, as `_`. An example is `intake-report example-source-local _example-source-local_batch-01`. A rejected sidecar therefore never writes over the report of a batch that was accepted. |
| Cells | A list is JSON, such as `["a", "b"]`, a boolean is `true` or `false`, and a missing value is empty. A value that a spreadsheet would run as a formula starts with `'`. |

??? example "The worked example's report, as CSV"
    The report of batch `local-08` ([Sending a batch](send-a-batch.md#watch-the-run)): three rows, each [`REGISTERED`][registered] and [`created`](#registered-messages).

    ```text
    batchId,relativePath,status,expectedSize,observedSize,expectedMd5,checksumVerification,s3VersionId,fileHandleId,entityId,message,conformsTo,containsBiometricIdentifiers,containsDates,containsFreeText,containsSubStateGeography,directIdentifiersRemoved,fileSetId,modality,rddcClass,rddcFileId,recordCount,resourceType,synthetic
    local-08,docs/README.txt,REGISTERED,58,58,e99e07df9b9b0d9361fb1770dc28d388,UNVERIFIED,AaJuFNYZc7b.5ykZy9NQstWLgDMxAiy6,536,syn9603190.1,created,,false,true,false,false,true,,metadata,DocumentationFile,urn:uuid:9fe0217c-6114-58c1-be51-d4468a442317,,,true
    local-08,fhir/Patient.ndjson,REGISTERED,1200,1200,7ae471066dddc16a2c97c5cba9dfdfcd,UNVERIFIED,AaJuFNYahrsfCkI7PbSXN0Zxwa9Mds00,537,syn9603191.1,created,http://hl7.org/fhir/R4,true,true,true,true,true,fhir_bulk_export,clinical_fhir,FhirNdjsonFile,urn:uuid:de6d033d-ce7a-5190-b743-59ea8d4519ea,30,Patient,true
    local-08,registry/visits.csv,REGISTERED,73,73,ef7767222e015e347d2dcdcaed7dba8a,UNVERIFIED,AaJuFNYb9v7acLmDJiQ_bokCBmJggk6u,538,syn9603192.1,created,,true,true,true,true,true,,clinical_tabular,TabularFile,urn:uuid:140528e0-879c-55b8-beb4-4407fdb39f68,3,,true
    ```

## Statuses { #statuses }

A row's [`status`][status] is its file's first finding, and its [`message`][message] lists all of them.

| [`status`][status] | [`message`][message] | What it means | Fix |
|---|---|---|---|
| [`REGISTERED`][registered] | One of the [registered messages](#registered-messages) | The file is registered in Synapse. | Nothing. |
| <a id="fix-rejected"></a>[`ERROR`][error], on the sidecar's row | Every issue, separated by `;` | The batch was rejected, and no file was registered. | Fix each issue as [What rejects a batch](checks.md) says, in a [corrected batch](#send-a-corrected-batch). |
| <a id="fix-not-registered"></a>[`ERROR`][error], on a file's row | `not registered: the sidecar was rejected` | The batch was rejected, and the file has no finding of its own. | Fix the issues of the sidecar's row, in a [corrected batch](#send-a-corrected-batch). |
| <a id="fix-error"></a>[`ERROR`][error], on a file's row | `indexing failed (<error type>)` or `not processed` | Registering the file failed, or the run stopped before it reached the file. The run is [`FAILED`][failed]. | See [A failed run](#a-failed-run). |
| <a id="fix-missing"></a>[`MISSING`][missing] | `not in S3` | The sidecar lists the file, and the bucket's folder did not hold it when the run started, such as a file still uploading. | Upload the file. Once [the earlier run has completed](#send-the-batch-again), submit the same sidecar again, unchanged. Running [`contribute.py`][contribute-py] on the same local folder does both. To leave the file out instead, send a [corrected batch](#send-a-corrected-batch) without its entry. |
| <a id="fix-unexpected"></a>[`UNEXPECTED`][unexpected] | `not in the sidecar` or `another sidecar` | The folder holds the file, and the sidecar does not list it. The file stays [`UNEXPECTED`][unexpected] in every later run. | Send a [corrected batch](#send-a-corrected-batch) whose sidecar lists the file, or one without the file. |
| <a id="fix-size"></a>[`SIZE_MISMATCH`][size-mismatch] | `S3 has <n> bytes, the sidecar <m>`, or ``` `contentSize` `…` is not `<n> B` ``` | The object's size is not the sidecar's [`contentSize`][rddc-file-fields], as after a truncated upload, or the [`contentSize`][rddc-file-fields] is not written in bytes, such as `1 KB`. | Send a [corrected batch](#send-a-corrected-batch) with the whole file, or with the [`contentSize`][rddc-file-fields] written `<n> B`. |
| <a id="fix-checksum"></a>[`CHECKSUM_MISSING`][checksum-missing] | ``` `md5` is missing ``` or ``` `md5` `…` is not 32 lowercase hex ``` | The file has no [`md5`][rddc-file-fields], or one that is not 32 lowercase hexadecimal digits. | Send a [corrected batch](#send-a-corrected-batch) that gives the file's [`md5`][rddc-file-fields] as 32 lowercase hexadecimal digits. |
| <a id="fix-orphaned"></a>[`ORPHANED`][orphaned] | `in Synapse, but neither in the sidecar nor in S3` | A file under the batch's Synapse folder is in neither the sidecar nor the bucket, such as one added in Synapse by hand. | Nothing is required. Each later run reports the file, and has findings, until the file is deleted in Synapse. |

A missing or malformed [`md5`][rddc-file-fields], and a [`contentSize`][rddc-file-fields] that is not written `<n> B`, also break the sidecar schema, so they reject the batch as well ([The RDDC validator](checks.md#the-rddc-validator)).

### Registered messages { #registered-messages }

A [`REGISTERED`][registered] row's [`message`][message] says what the run did to the file's Synapse file.
Each run compares the file with its Synapse file as it is, and writes only what differs.

| [`message`][message] | When the Synapse file | What the run did |
|---|---|---|
| `created` | does not exist | Created it. |
| `new version` | has another MD5 or size | Gave it a new file handle, as a new version. |
| `metadata updated` | has another content type | Gave it a new file handle, without a new version. |
| `annotations updated` | has other annotations | Replaced the run's own annotation keys with the sidecar's, without a new version. |
| `provenance linked` | has no [provenance activity][provenance-activity] on its current version | Linked the version to the run's activity. |
| `unchanged` | matches in all of these | Nothing. |

## A failed run { #a-failed-run }

The outcome [`FAILED`][failed] means a stage of the run failed, a file could not be registered, or the run ended before its last stage.

- **What stays.** Files the run registered stay registered, and the report says which.
- **The cause.** A file's row says `indexing failed (<error type>)`, the only cause a report shows. A file the run never reached says `not processed`. A run that ended before its last stage has no report version of its own ([No message arrived](#no-message-arrived)).
- **Next.** Submit the same sidecar again, which is always safe. The new run registers what the failed run did not, and leaves the rest [`unchanged`](#registered-messages). Each failed run's message goes to the project's [`notify.failure`](../reference/schemas.md#notify.failure) list.

## No message arrived { #no-message-arrived }

| Cause | The run | The report | Next |
|---|---|---|---|
| You are on none of the outcome's [`notify`][notify] lists. [`notify.contributors`][notify-contributors] gets a message only about a batch with findings. | `COMPLETED`, with its outcome | Has the run's rows. | Read the run's outcome, then the report. |
| The outcome's lists are empty. | `COMPLETED`, with its outcome | Has the run's rows. | Read the run's outcome, then the report. |
| **Still running.** A larger batch takes longer. | `RUNNING` | Has no version from this run yet. | Wait. |
| **Busy.** Another run of the batch was going when this run started, so this run ended at once as [`BatchBusy`][batchbusy]. | `COMPLETED` [`FAILED`][failed], with the message `not run: another run of this batch folder is running` | Has no version from this run. | Submit the same sidecar again once [the earlier run has completed](#send-the-batch-again). |
| **Stopped early.** The run's first stage failed, or the run timed out or was stopped. | `COMPLETED` [`FAILED`][failed] | Has no version from this run. | Submit the same sidecar again. |
| **Synapse not ready.** The run's first stage refused the run: its project, storage location or sidecar is not one that the run's data manager set up ([The project comes from the Upload Task](../how-it-works/run.md#the-project-comes-from-the-upload-task)). | `COMPLETED` [`FAILED`][failed] | Has no version from this run. | Submit the same sidecar again once every [precondition](index.md#preconditions) holds. |
| **Publishing failed.** Storing the report or sending the message failed. | `COMPLETED` [`FAILED`][failed] | May have the run's rows. | See [A failed run](#a-failed-run). |

## Send the batch again { #send-the-batch-again }

Each submission of the sidecar starts a new run, which compares the batch with Synapse as it is.
Submitting the same sidecar again is always safe: files already registered come back [`unchanged`](#registered-messages).
Running [`contribute.py`][contribute-py] again on the same local folder uploads any file still missing, then submits the same sidecar.

- **Wait for the earlier run to complete.** A run of the batch has ended once its state is `COMPLETED`, or at the latest [`SYNC.run_timeout_hours`][run-timeout] (24 by default) after it started. A sidecar submitted while a run of the batch is going gets a [`BatchBusy`][batchbusy] run that does nothing ([Two submissions at once](../how-it-works/run.md#two-submissions-at-once)).
- **Only the same bytes.** A run rejects a sidecar whose bytes differ from the one its folder's files were registered from, and [upload credentials][upload-credentials] never replace or delete a data file ([An accepted batch does not change](../how-it-works/run.md#an-accepted-batch-does-not-change)). A batch whose files or sidecar must change goes up as a [corrected batch](#send-a-corrected-batch).
- **Each run sends its own message** about its outcome ([The message](../how-it-works/synapse.md#the-message)).
- **Some things stay as the first run left them**, such as each file's first [`submittedBy`][submittedby] ([What a second run leaves alone](../how-it-works/run.md#what-a-second-run-leaves-alone)).

## Send a corrected batch { #send-a-corrected-batch }

Any change to an accepted batch, even to one annotation, goes up as a new batch with a new [`batchId`][rddc-sidecar-fields].
A rejected batch registered nothing, so its corrected sidecar keeps the `batchId` and is simply submitted again.

1. Choose a new [`batchId`][rddc-sidecar-fields], which gives the batch a new folder, `<sourceId>/<batchId>/` ([Choose the batch ID](send-a-batch.md#1-choose-the-batch-id)).
2. Lay out every file of the batch in a local folder, the corrected files included.
3. Draft, confirm and validate the corrected sidecar with the new [`batchId`][rddc-sidecar-fields] ([Draft the sidecar](send-a-batch.md#draft-the-sidecar)).
4. Upload the folder and submit the sidecar with [`contribute.py`][contribute-py] ([Upload and submit the batch](send-a-batch.md#upload-and-submit-the-batch)).

**Result:** the new batch gets its own report and its own Synapse files.
The earlier batch and its Synapse files stay as they are.

!!! note "A corrected sidecar for the old folder is rejected"
    It differs from the sidecar that the folder's files were registered from, so its row says `the sidecar differs from the one first accepted for this folder`, and the old batch's report stays as it is.

[batchbusy]: ../reference/glossary.md#batchbusy
[checksum-missing]: ../reference/schemas.md#filestatus.checksum_missing
[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[error]: ../reference/schemas.md#filestatus.error
[failed]: ../reference/schemas.md#outcome.failed
[finding]: ../reference/glossary.md#finding
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[message]: ../reference/schemas.md#reportrow.message
[missing]: ../reference/schemas.md#filestatus.missing
[next-task]: ../reference/schemas.md#project.next_task_template
[notify]: ../reference/schemas.md#project.notify
[notify-contributors]: ../reference/schemas.md#notify.contributors
[notify-failure]: ../reference/schemas.md#notify.failure
[notify-success]: ../reference/schemas.md#notify.success
[orphaned]: ../reference/schemas.md#filestatus.orphaned
[provenance-activity]: ../reference/glossary.md#provenance-activity
[rddc-file-fields]: https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract
[rddc-sidecar-fields]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[recordset]: ../reference/glossary.md#recordset
[registered]: ../reference/schemas.md#filestatus.registered
[relativepath]: ../reference/schemas.md#reportrow.relativepath
[report]: ../reference/glossary.md#report
[reportrow]: ../reference/schemas.md#reportrow
[reportrow-batchid]: ../reference/schemas.md#reportrow.batchid
[reportrow-checksumverification]: ../reference/schemas.md#reportrow.checksumverification
[reportrow-entityid]: ../reference/schemas.md#reportrow.entityid
[reportrow-expectedmd5]: ../reference/schemas.md#reportrow.expectedmd5
[reportrow-expectedsize]: ../reference/schemas.md#reportrow.expectedsize
[reportrow-filehandleid]: ../reference/schemas.md#reportrow.filehandleid
[reportrow-observedsize]: ../reference/schemas.md#reportrow.observedsize
[reportrow-s3versionid]: ../reference/schemas.md#reportrow.s3versionid
[run-id]: ../reference/glossary.md#run-id
[run-timeout]: ../reference/schemas.md#sync.run_timeout_hours
[size-mismatch]: ../reference/schemas.md#filestatus.size_mismatch
[status]: ../reference/schemas.md#reportrow.status
[submittedby]: ../reference/schemas.md#fileannotations.submittedby
[succeeded]: ../reference/schemas.md#outcome.succeeded
[succeeded-with-findings]: ../reference/schemas.md#outcome.succeeded_with_findings
[unexpected]: ../reference/schemas.md#filestatus.unexpected
[upload-credentials]: ../reference/glossary.md#upload-credentials
[upload-task]: ../reference/glossary.md#upload-task
