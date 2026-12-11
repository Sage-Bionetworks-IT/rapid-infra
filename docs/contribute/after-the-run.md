# After the run

Each run ends with one outcome. A run that reaches its last stage with its project found publishes the batch's [report][report] and sends one message about the outcome. Start from the message, or from the report when no message came. This page says what each outcome and each report status means, how to fix each finding, and when to send the batch again.

## Outcomes { #outcomes }

| Outcome | What it means | Message subject | Sent to | Next |
|---|---|---|---|---|
| [`SUCCEEDED`][succeeded] | Every file is registered. | `RAPID intake: succeeded` | [`notify.success`][notify-success] | [Finding your files](find-your-files.md) |
| [`SUCCEEDED_WITH_FINDINGS`][succeeded-with-findings] | The batch was rejected, or a report row has a [finding][finding]: a file not registered, an [`ORPHANED`][orphaned] file or an unknown uploader. | `RAPID intake: succeeded with findings` | [`notify.contributors`][notify-contributors], [`notify.failure`][notify-failure] and [`notify.success`][notify-success] | Fix each row as [Statuses](#statuses) says, then [send the batch again](#send-the-batch-again). |
| [`FAILED`][failed] | A stage of the run failed, a file of a batch that was not rejected is [`ERROR`][error], or the report could not be published. | `RAPID intake: failed` | [`notify.failure`][notify-failure] | [A failed run](#a-failed-run) |

- **Synapse emails each message.** A principal on more than one of the outcome's lists gets one copy, and every member of a listed team gets it. When the outcome's lists are empty, no message is sent.
- **The message's body** has three lines: a notice, a link to the batch's report and the [run ID][run-id]. It never names a path, a file or a finding.

??? example "The three message bodies"

    === "succeeded"

        ```text
        A RAPID intake run registered every file of its batch.
        https://www.synapse.org/Synapse:syn123
        Run ID: <run ID>
        ```

    === "succeeded with findings"

        ```text
        A RAPID intake run has findings for its batch: its report says what they are. Upload a missing file and then the same sidecar again, or the corrected batch with a new batchId, to run intake again.
        https://www.synapse.org/Synapse:syn123
        Run ID: <run ID>
        ```

    === "failed"

        ```text
        A RAPID intake run failed: once the cause is fixed, upload the same sidecar again to resume it.
        https://www.synapse.org/Synapse:syn123
        Run ID: <run ID>
        ```

## The report { #the-report }

Each batch has one report: a Synapse [RecordSet][recordset], a versioned table, named [`intake-report <sourceId> <batchId>`][report], in the project's [`intake-reports`][intake-reports] folder. Opening it needs [`download`](../reference/schemas.md#acl.download) on it, from the project's [`project_acl`](../reference/schemas.md#project.project_acl) or its [`report_acl`](../reference/schemas.md#project.report_acl).

1. Open the report from the message's link, or from the project's [`intake-reports`][intake-reports] folder.
2. Read the sidecar's own row first, if the report has one. Its [`relativePath`][relativepath] is the sidecar's name, and its [`message`][message] lists every issue that rejected the batch, or says why the uploader is unknown.
3. Find the rows whose [`status`][status] is not [`REGISTERED`][registered]. Each row's [`relativePath`][relativepath] is its file's path inside the batch's folder.
4. Read each of those rows' [`message`][message], which lists every finding of the file. The row's [`status`][status] names the file's first finding.
5. Fix each row as [Statuses](#statuses) says.

| Report property | Value |
|---|---|
| Rows | One for each file in the sidecar, in the bucket's batch folder, or under the batch's folder in Synapse. The sidecar gets a row too when the batch is rejected or its uploader is unknown. |
| Columns | [`batchId`][reportrow-batchid], [`relativePath`][relativepath], [`status`][status], [`expectedSize`][reportrow-expectedsize], [`observedSize`][reportrow-observedsize], [`expectedMd5`][reportrow-expectedmd5], [`checksumVerification`][reportrow-checksumverification], [`missingMetadata`][missingmetadata], [`s3VersionId`][reportrow-s3versionid], [`fileHandleId`][reportrow-filehandleid], [`entityId`][reportrow-entityid] and [`message`][message], in that order, then one column per annotation key, sorted. [ReportRow][reportrow] describes each one. |
| [`checksumVerification`][reportrow-checksumverification] | Always [`UNVERIFIED`][reportrow-checksumverification], since no run reads a data file ([What no run checks](checks.md#what-no-run-checks)). A truncated upload shows as [`SIZE_MISMATCH`][size-mismatch]. |
| Versions | Each run whose rows differ from the latest version adds a version. A run whose rows match adds none. |
| A rejected batch's report | Named after its folder instead of its [`batchId`][rddc-sidecar-fields]: `_` followed by the folder's path, with each `/`, and each character that a Synapse name does not allow, as `_`. An example is `intake-report example-source-dev _example-source-dev_batch-01`. A rejected sidecar therefore never writes over the report of a batch that was received. |
| Cells | A list is JSON, such as `["a", "b"]`, a boolean is `true` or `false`, and a missing value is empty. A value that a spreadsheet would run as a formula starts with `'`. |

## Statuses { #statuses }

A row's [`status`][status] is its file's first finding, and its [`message`][message] lists all of them.

| [`status`][status] | [`message`][message] | What it means | Fix |
|---|---|---|---|
| [`REGISTERED`][registered] | One of the [registered messages](#registered-messages) | The file is registered in Synapse. | Nothing. |
| <a id="fix-rejected"></a>[`ERROR`][error], on the sidecar's row | Every issue, separated by `;` | The batch was rejected, and no file was registered. | Fix each issue as [What rejects a batch](checks.md) says, in a [corrected batch](#send-a-corrected-batch). |
| <a id="fix-not-registered"></a>[`ERROR`][error], on a file's row | `not registered: the sidecar was rejected` | The batch was rejected, and the file has no finding of its own. | Fix the issues of the sidecar's row, in a [corrected batch](#send-a-corrected-batch). |
| <a id="fix-error"></a>[`ERROR`][error], on a file's row | `indexing failed (<error type>)` or `not processed` | Registering the file failed, or the run stopped before it reached the file. The run is [`FAILED`][failed]. | See [A failed run](#a-failed-run). |
| <a id="fix-uploader"></a>[`METADATA_MISSING`][metadata-missing], on the sidecar's row | ``` `submittedBy` is unknown: the sidecar was not uploaded with Synapse STS credentials ```, or ``` …: CloudTrail's record of the upload did not arrive in time ``` | The files are registered without [`submittedBy`][submittedby]. | Upload the same sidecar again with [upload credentials][upload-credentials] from the [`sts`][sts] folder, through [`contribute.py`][contribute-py] or [another tool](upload-with-other-tools.md). The next run gives each file that has no [`submittedBy`][submittedby] its uploader. |
| <a id="fix-missing"></a>[`MISSING`][missing] | `not in S3` | The sidecar lists the file, and the bucket's folder did not hold it when the sidecar arrived, such as a file still uploading. | Upload the file. Once [the earlier run has ended](#send-the-batch-again), upload the same sidecar again, unchanged and under the same name. Running [`contribute.py`][contribute-py] on the same local folder does both. To leave the file out instead, send a [corrected batch](#send-a-corrected-batch) without its entry. |
| <a id="fix-unexpected"></a>[`UNEXPECTED`][unexpected] | `not in the sidecar` or `another sidecar` | The folder holds the file, and the sidecar does not list it. The file stays [`UNEXPECTED`][unexpected] in every later run. | Send a [corrected batch](#send-a-corrected-batch) whose sidecar lists the file, or one without the file. |
| <a id="fix-size"></a>[`SIZE_MISMATCH`][size-mismatch] | `S3 has <n> bytes, the sidecar <m>`, or ``` `contentSize` `…` is not `<n> B` ``` | The object's size is not the sidecar's [`contentSize`][rddc-file-fields], as after a truncated upload, or the [`contentSize`][rddc-file-fields] is not written in bytes, such as `1 KB`. | Send a [corrected batch](#send-a-corrected-batch) with the whole file, or with the [`contentSize`][rddc-file-fields] written `<n> B`. |
| <a id="fix-checksum"></a>[`CHECKSUM_MISSING`][checksum-missing] | ``` `md5` is missing ``` or ``` `md5` `…` is not 32 lowercase hex ``` | The file has no [`md5`][rddc-file-fields], or one that is not 32 lowercase hexadecimal digits. | Send a [corrected batch](#send-a-corrected-batch) that gives the file's [`md5`][rddc-file-fields] as 32 lowercase hexadecimal digits. |
| <a id="fix-orphaned"></a>[`ORPHANED`][orphaned] | `in Synapse, but neither in the sidecar nor in S3` | A file under the batch's Synapse folder is in neither the sidecar nor the bucket, such as one added in Synapse by hand. | Nothing is required. Each later run reports the file, and has findings, until the file is deleted in Synapse. |

A missing or malformed [`md5`][rddc-file-fields], and a [`contentSize`][rddc-file-fields] that is not written `<n> B`, also break the sidecar schema, so they reject the batch as well ([The RDDC validator](checks.md#the-rddc-validator)).

### Registered messages { #registered-messages }

A [`REGISTERED`][registered] row's [`message`][message] says what the run did to the file's Synapse file. Each run compares the file with its Synapse file as it is, and writes only what differs.

| [`message`][message] | When the Synapse file | What the run did |
|---|---|---|
| `created` | does not exist | Created it. |
| `new version` | has another MD5 or size | Gave it a new file handle, as a new version. |
| `metadata updated` | has another content type | Gave it a new file handle, without a new version. |
| `annotations updated` | has other annotations | Replaced the run's own annotation keys with the sidecar's, without a new version. |
| `provenance linked` | has no [provenance activity][provenance-activity] on its current version | Linked the version to the run's activity. |
| `unchanged` | matches in all of these | Nothing. |

## A failed run { #a-failed-run }

The subject `RAPID intake: failed` means a stage of the run failed, or a file could not be registered.

- **What stays.** Files the run registered stay registered, and the report says which.
- **The cause.** A file's row says `indexing failed (<error type>)`, the only cause a report shows. A file the run never reached says `not processed`.
- **Next.** Upload the same sidecar again, which is always safe. The new run registers what the failed run did not, and leaves the rest [`unchanged`](#registered-messages). A run that fails the same way again has a cause that is not fixed yet.

## No message arrived { #no-message-arrived }

<a id="when-no-message-is-sent"></a>

| Cause | The report | Next |
|---|---|---|
| You are on none of the outcome's [`notify`][notify] lists. [`notify.contributors`][notify-contributors] gets a message only about a batch with findings. | Has the run's rows. | Open the report. |
| The outcome's lists are empty. | Has the run's rows. | Open the report. |
| **Busy.** Another run of the batch was going when the sidecar arrived, so this run ended at once as [`BatchBusy`][batchbusy]. | Has no version from this upload. | Upload the same sidecar again once [the earlier run has ended](#send-the-batch-again). |
| **Still running.** A larger batch takes longer. | Has no version from this run yet. | Wait. |
| **Stopped early.** The run's first stage failed, or the run timed out or was stopped. | Has no version from this run. | Upload the same sidecar again. |
| **Synapse not ready.** The run could not log in to Synapse, create its [provenance activity][provenance-activity], or find the bucket's project, the project's [storage location][storage-location] on the bucket or its [`intake-reports`][intake-reports] folder. A project that the bucket's [service account][service-account] did not create is not used. | Has no version from this run. | Upload the same sidecar again once every [precondition](index.md#preconditions) holds. |
| **Publishing failed.** Storing the report or sending the message failed, so the run is [`FAILED`][failed]. | May have the run's rows. | See [A failed run](#a-failed-run). |

## Send the batch again { #send-the-batch-again }

Each upload of the sidecar starts a new run, which compares the batch with Synapse as it is. Sending the same sidecar again is always safe: files already registered come back [`unchanged`](#registered-messages), and a file that gets the [`submittedBy`][submittedby] it lacked comes back `annotations updated`.

- **Wait for the earlier run to end.** A run of the batch has ended once its message arrives, or at the latest [`SYNC.run_timeout_hours`][run-timeout] (24 by default) after its sidecar arrived. A sidecar uploaded while a run of the batch is going gets a [`BatchBusy`][batchbusy] run that does nothing ([Two uploads at once](../how-it-works/run.md#two-uploads-at-once)).
- **Only the same bytes.** A run rejects a sidecar whose bytes differ from the first one received in its folder, and [upload credentials][upload-credentials] never replace or delete a data file ([A received batch does not change](../how-it-works/run.md#a-received-batch-does-not-change)). A batch whose files or sidecar must change goes up as a [corrected batch](#send-a-corrected-batch).
- **Each run sends its own message** about its outcome ([The message](../how-it-works/synapse.md#the-message)).
- **Some things stay as the first run left them**, such as each file's first [`submittedBy`][submittedby] ([What a second run leaves alone](../how-it-works/run.md#what-a-second-run-leaves-alone)).

## Send a corrected batch { #send-a-corrected-batch }

Any change to a received batch, even to one annotation, goes up as a new batch with a new [`batchId`][rddc-sidecar-fields].

1. Choose a new [`batchId`][rddc-sidecar-fields], which gives the batch a new folder, `<sourceId>/<batchId>/` ([Choose the batch ID](send-a-batch.md#1-choose-the-batch-id)).
2. Lay out every file of the batch in a local folder, the corrected files included.
3. Draft, confirm and validate the corrected sidecar with the new [`batchId`][rddc-sidecar-fields] ([Draft the sidecar](send-a-batch.md#draft-the-sidecar)).
4. Upload the folder with [`contribute.py`][contribute-py] ([Upload the batch](send-a-batch.md#upload-the-batch)).

**Result:** the new batch gets its own report and its own Synapse files. The earlier batch and its Synapse files stay as they are.

!!! note "A corrected sidecar in the old folder is rejected"
    Under the same name, it differs from the sidecar first received there, so its row says `the sidecar differs from the one first received in this folder`, and the old batch's report stays as it is. Under another name, the old sidecar is [another sidecar in its folder](checks.md#the-sidecar-and-its-folder).

[batchbusy]: ../reference/glossary.md#batchbusy
[checksum-missing]: ../reference/schemas.md#filestatus.checksum_missing
[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[error]: ../reference/schemas.md#filestatus.error
[failed]: ../reference/schemas.md#outcome.failed
[finding]: ../reference/glossary.md#finding
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[message]: ../reference/schemas.md#reportrow.message
[metadata-missing]: ../reference/schemas.md#filestatus.metadata_missing
[missing]: ../reference/schemas.md#filestatus.missing
[missingmetadata]: ../reference/schemas.md#reportrow.missingmetadata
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
[run-timeout]: ../reference/schemas.md#sync.run_timeout_hours
[run-id]: ../reference/glossary.md#run-id
[service-account]: ../reference/glossary.md#service-account
[size-mismatch]: ../reference/schemas.md#filestatus.size_mismatch
[status]: ../reference/schemas.md#reportrow.status
[storage-location]: ../reference/glossary.md#storage-location
[sts]: ../reference/glossary.md#sts-folder
[submittedby]: ../reference/schemas.md#fileannotations.submittedby
[succeeded]: ../reference/schemas.md#outcome.succeeded
[succeeded-with-findings]: ../reference/schemas.md#outcome.succeeded_with_findings
[unexpected]: ../reference/schemas.md#filestatus.unexpected
[upload-credentials]: ../reference/glossary.md#upload-credentials
[view]: ../reference/schemas.md#acl.view
