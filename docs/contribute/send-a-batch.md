# Sending a batch

Lay out a local folder, draft and validate its [sidecar][sidecar], upload the files, submit the sidecar to your project's [Upload Task][upload-task], and watch the run.
The steps are the same for every batch.

**Before starting:** every row of the [preconditions](index.md#preconditions) holds.

**The worked example.** Each step ends with batch `local-08`: three synthetic files sent to the [local stack](../develop/local.md) on 2026-12-13, with the values of [Your values](index.md#your-values).
Its commands and outputs are real; only the token is left out.

!!! note "A test batch stays"
    [Upload credentials][upload-credentials] delete nothing, so a test batch's files stay in your bucket and your project.
    Send test data to a project meant for it, if you have one.

## 1. Choose the batch ID

1. Choose a [`batchId`][rddc-sidecar-fields] that no other batch of your source has used, by the [naming rules](#naming-rules).
2. Your batch's folder in the bucket is `<sourceId>/<batchId>/`. A sidecar whose [`url`][rddc-sidecar-fields] names any other folder rejects the batch.

**Example:** the batch ID `local-08` gives the folder `example-source-local/local-08/`.

### Naming rules { #naming-rules }

Synapse holds each file at the same path as its key in the bucket, so every name must be a valid Synapse name.

| Name | May hold | May not hold |
|---|---|---|
| [`batchId`][rddc-sidecar-fields] | Letters, digits, `.`, `_` and `-` | `:`, which the RDDC schema allows and a Synapse name cannot hold, and `.` or `..` as the whole ID |
| Each folder and file name | Letters, digits, spaces and `_ . + ' ( ) -` | Any other character ([Rules this pipeline adds](checks.md#rules-this-pipeline-adds)) |

!!! warning "Keep participant identifiers out of names"
    Anyone who can view the project sees every folder name, file name and [`batchId`][rddc-sidecar-fields].

## 2. Lay out the local folder

Lay out a local folder exactly as the batch's folder should look in the bucket and in Synapse, subfolders included.
Keep anything that is not part of the batch, such as a file table for [step 3](#draft-the-sidecar), outside the folder, since every file in it is uploaded.

**Example:** three synthetic files, the ones [`tools/make_fixtures.py`][make-fixtures] writes for its `good` batch: a FHIR export, a CSV table and a README.

```console
$ find /tmp/fixtures/good -type f | sort
/tmp/fixtures/good/docs/README.txt
/tmp/fixtures/good/fhir/Patient.ndjson
/tmp/fixtures/good/registry/visits.csv
```

## 3. Draft the sidecar { #draft-the-sidecar }

1. Start the [`rddc-sidecar generate`][generate] command with your bucket's [`--source-id`][generate], [`--contributor-id`][generate] and [`--bucket`][generate] ([Your values](index.md#your-values)), and [`--prefix '{sourceId}/{batchId}/'`][generate]. That prefix makes the sidecar's [`url`][rddc-sidecar-fields] the batch's folder.
2. Fill in [`--batch-id`][generate] with the batch ID from [step 1](#1-choose-the-batch-id), and [`--contributor-contact`][generate] with the contact address the sidecar records.
3. Add [`--attest-direct-identifiers-removed`][generate] once direct identifiers are removed from the data, and [`--synthetic`][generate] for made-up data.
4. Give the tool what it cannot detect, such as a FHIR export's [`--export-time`][generate] or a file's subjects in a file table ([`--files`][generate]). The [rddc-sidecar README](https://github.com/Sage-Bionetworks/rddc-sidecar#file-tables) lists the table's columns.
5. Run the command on the local folder.
6. Check each file's class, [`additionalType`][rddc-file-fields], against the RDDC model's [guide to choosing a class](https://sage-bionetworks.github.io/rddc-model/data-overview.html#choosing-a-class). The class sets the file's [`modality`][modality] annotation.
7. Check the batch's sensitivity flags, and each file's own flags, against the [sensitivity flags by class](https://sage-bionetworks.github.io/rddc-model/data-overview.html#sensitivity-flags-by-class). A flag that neither the file, its class nor the batch sets takes the value that claims less: `false` for [`directIdentifiersRemoved`][directidentifiersremoved] and [`synthetic`][synthetic], and `true` for each [`contains*`][fileannotations] flag.

**Result:** the last line that [`rddc-sidecar generate`][generate] prints says the sidecar is `ok`.
The notes and the warning about a source descriptor are expected: a run checks the sidecar's [`sourceId`][rddc-sidecar-fields] and [`contributorId`][rddc-sidecar-fields] against your bucket's values instead.

**Example:** the export has no status manifest, so [`--export-time`][generate] gives its time.

```console
$ rddc-sidecar generate /tmp/fixtures/good \
    --source-id example-source-local --contributor-id example-contributor-local \
    --bucket rapid-local-provider --prefix '{sourceId}/{batchId}/' \
    --batch-id local-08 --contributor-contact data-steward@example.org \
    --export-time 2026-12-01T00:00:00Z --synthetic --attest-direct-identifiers-removed
note: no source descriptor: register checks are deferred to receipt (FR-29)
note: docs/README.txt: documentation file with nothing to document in its directory; `about` is left out
wrote /tmp/fixtures/good/_sidecar.json
sidecar
  warning register.descriptor_absent    no source descriptor; register checks are deferred to receipt
/tmp/fixtures/good/_sidecar.json: ok (0 errors, 1 warnings, 0 info)
```

The RDDC model's [sidecar overview](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html) and [schema reference](https://sage-bionetworks.github.io/rddc-model/reference.html) describe every field of a sidecar.

## 4. Confirm and validate the sidecar { #confirm-and-validate-the-sidecar }

1. Accept or correct each value the tool inferred with [`rddc-sidecar confirm`][confirm]. A value left unconfirmed rejects the batch.
2. Validate the sidecar against the schema and your files with [`rddc-sidecar validate`][validate], and fix every error. Warnings reject nothing.
3. Check the [rules this pipeline adds](checks.md#rules-this-pipeline-adds), which [`rddc-sidecar validate`][validate] does not check. With the pinned rddc-sidecar, a sidecar that the command of [Draft the sidecar](#draft-the-sidecar) writes meets every rule this pipeline adds but the [naming rules](#naming-rules).

Each run validates the sidecar again with the [same validator](checks.md#the-rddc-validator), at the [commit this pipeline pins][pinned-commit].

**Result:** [`rddc-sidecar validate`][validate] prints `ok (0 errors, …)`.
The sidecar's [`url`][rddc-sidecar-fields] is the batch's folder, `s3://<bucket>/<sourceId>/<batchId>/`.

**Example:**

```console
$ rddc-sidecar confirm /tmp/fixtures/good/_sidecar.json --all-inferred
confirmed 0, rejected 0; previous version kept as /tmp/fixtures/good/_sidecar.json.bak
$ rddc-sidecar validate /tmp/fixtures/good/_sidecar.json
sidecar
  warning register.descriptor_absent    no source descriptor; register checks are deferred to receipt
/tmp/fixtures/good/_sidecar.json: ok (0 errors, 1 warnings, 0 info)
```

The sidecar names the batch's folder, and gives each file's class ([`additionalType`][rddc-file-fields]), its path inside the folder ([`contentUrl`][rddc-file-fields]), its size ([`contentSize`][rddc-file-fields]) and its [`md5`][rddc-file-fields]:

```json
"url": "s3://rapid-local-provider/example-source-local/local-08/",
"sourceId": "example-source-local",
"batchId": "local-08",
```

```json
"additionalType": "rddc:TabularFile",
"contentUrl": "registry/visits.csv",
"contentSize": "73 B",
"md5": "ef7767222e015e347d2dcdcaed7dba8a",
```

??? example "The sidecar the example run submitted"
    The sidecar that [`rddc-sidecar generate`][generate] wrote and [`rddc-sidecar confirm`][confirm] kept, as the run submitted it.
    Its long [`@context`](https://sage-bionetworks.github.io/rddc-model/foundations.html#json-ld-json-with-meaning-attached), 28 of its 30 subjects and 28 of the FHIR file's 30 `subjectIds` are shortened here to `…`.

    ```json
    {
      "@context": "…",
      "@id": "urn:uuid:ec5beab0-1028-4ad4-a901-0c9f5baf7675",
      "@type": "sc:Dataset",
      "conformsTo": ["http://mlcommons.org/croissant/1.1", "https://w3id.org/rddc/sidecar/0.1.0"],
      "name": "example-source-local/local-08",
      "url": "s3://rapid-local-provider/example-source-local/local-08/",
      "dateCreated": "2026-12-13T07:00:32Z",
      "wasAttributedTo": {"@type": "sc:SoftwareApplication", "name": "rddc-sidecar", "softwareVersion": "0.1.0"},
      "contributorId": "example-contributor-local",
      "contributorContact": "data-steward@example.org",
      "sourceId": "example-source-local",
      "batchId": "local-08",
      "interaction": "add",
      "sensitivity": {"directIdentifiersRemoved": true, "synthetic": true, "containsDates": true},
      "subjects": [
        {"subjectId": "S0001", "idSystem": "fhir_patient_id"},
        "…",
        {"subjectId": "S0030", "idSystem": "fhir_patient_id"}
      ],
      "distribution": [
        {
          "@id": "fhir_bulk_export",
          "@type": "cr:FileSet",
          "additionalType": "rddc:FhirBulkExport",
          "name": "FHIR bulk export (fhir/)",
          "encodingFormat": "application/fhir+ndjson",
          "includes": ["fhir/*.ndjson"],
          "hasPart": [{"@id": "urn:uuid:de6d033d-ce7a-5190-b743-59ea8d4519ea"}],
          "conformsTo": ["http://hl7.org/fhir/R4"],
          "exportTime": "2026-12-01T00:00:00Z",
          "subjectCount": 30,
          "valueOrigins": [{"fieldPath": "/exportTime", "origin": "declared", "method": "option.export_time"}]
        },
        {
          "@id": "urn:uuid:9fe0217c-6114-58c1-be51-d4468a442317",
          "@type": "cr:FileObject",
          "additionalType": "rddc:DocumentationFile",
          "name": "docs/README.txt",
          "contentUrl": "docs/README.txt",
          "contentSize": "58 B",
          "encodingFormat": "text/plain",
          "md5": "e99e07df9b9b0d9361fb1770dc28d388",
          "sha256": "e4f165d0effec2f0711a5c2ac4467169ea91a35475cfd5debb184feacbed2433"
        },
        {
          "@id": "urn:uuid:de6d033d-ce7a-5190-b743-59ea8d4519ea",
          "@type": "cr:FileObject",
          "additionalType": "rddc:FhirNdjsonFile",
          "name": "fhir/Patient.ndjson",
          "contentUrl": "fhir/Patient.ndjson",
          "contentSize": "1200 B",
          "encodingFormat": "application/fhir+ndjson",
          "md5": "7ae471066dddc16a2c97c5cba9dfdfcd",
          "sha256": "694ed92a104565572073825c3653e4868baed754280a75add4e105186c50b445",
          "resourceType": "Patient",
          "subjectIds": ["S0001", "…", "S0030"],
          "recordCount": 30
        },
        {
          "@id": "urn:uuid:140528e0-879c-55b8-beb4-4407fdb39f68",
          "@type": "cr:FileObject",
          "additionalType": "rddc:TabularFile",
          "name": "registry/visits.csv",
          "contentUrl": "registry/visits.csv",
          "contentSize": "73 B",
          "encodingFormat": "text/csv",
          "md5": "ef7767222e015e347d2dcdcaed7dba8a",
          "sha256": "4a50b8aaaf1e2be56f58efb5adb72aa235a97723780ffbab66bfcf85e077bcad",
          "recordCount": 3,
          "valueOrigins": [
            {
              "fieldPath": "/tableName",
              "origin": "detected",
              "method": "file_stem",
              "confidence": 0.9
            }
          ]
        }
      ],
      "valueOrigins": [
        {"fieldPath": "/contributorId", "origin": "declared", "method": "option"},
        {"fieldPath": "/contributorContact", "origin": "declared", "method": "option"},
        {"fieldPath": "/sourceId", "origin": "declared", "method": "option"},
        {"fieldPath": "/url", "origin": "declared", "method": "option"},
        {"fieldPath": "/sensitivity/containsDates", "origin": "detected", "method": "content"},
        {
          "fieldPath": "/sensitivity/directIdentifiersRemoved",
          "origin": "declared",
          "method": "option.attest"
        },
        {
          "fieldPath": "/sensitivity/synthetic",
          "origin": "declared",
          "method": "option.synthetic"
        }
      ]
    }
    ```

## 5. Upload and submit the batch { #upload-and-submit-the-batch }

1. Export your [personal access token][pat] as [`SYNAPSE_AUTH_TOKEN`][token-env]. When the variable is unset, [`contribute.py`][contribute-py] logs in with [`~/.synapseConfig`][synapseconfig].
2. In the folder where you saved [`contribute.py`][contribute-py], run it on the local folder of [step 2](#2-lay-out-the-local-folder), with these options from [Your values](index.md#your-values):

    | Option | Value |
    |---|---|
    | `--sts-folder` | The [`sts`][sts] folder's Synapse ID, which issues the [upload credentials][upload-credentials] |
    | `--task` | The [Upload Task][upload-task]'s ID |
    | `--attest` | The version of the attestation text you accept, the project's [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version), which the run records |
    | `--endpoint` | The Synapse stack's base URL, only for a stack other than Synapse's production stack |

**Result:** the script prints a line for each file it uploads or skips.
It then waits while Synapse checks the whole sidecar, which takes longer for a larger one.
Its last line says the sidecar is submitted, with the run that Synapse created: its `runId`, its `taskId` and its `state`, `PENDING`.

> **Note.** If Synapse is still checking the sidecar after an hour, the script stops with an error that names the submission's job.
> The sidecar is submitted, and the job may still start its run, so do not run the script again, which would start a second run.
> Read the job as the error says, until it answers with the run.

**Example:** the run ran from a rapid-infra checkout, hence `tools/`. The local stack's bucket is the sandbox's AWS emulator's, so `AWS_ENDPOINT_URL` points the upload credentials there; a bucket on AWS needs no such line.

```console
$ export SYNAPSE_AUTH_TOKEN=<your personal access token>
$ export AWS_ENDPOINT_URL=http://localhost:4566
$ python tools/contribute.py --endpoint http://localhost:8080/services-repository-develop-SNAPSHOT \
    --sts-folder syn9602621 --task 1001 --attest intake-attestation-v1 /tmp/fixtures/good
uploaded s3://rapid-local-provider/example-source-local/local-08/docs/README.txt
uploaded s3://rapid-local-provider/example-source-local/local-08/fhir/Patient.ndjson
uploaded s3://rapid-local-provider/example-source-local/local-08/registry/visits.csv
submitted _sidecar.json: {"runId": 118, "taskId": 1001, "trigger": "SUBMISSION", "submittedBy": "3412394", "runAs": "3412393", "executorId": "rapid-intake", "state": "PENDING", "submissionEntityId": "syn9602628", "submissionVersionNumber": 5, "batchId": "local-08", "attestationTextVersion": "intake-attestation-v1", ...}
```

The files went up with the upload credentials of the `sts` folder `syn9602621`.
The sidecar went up through Synapse, which stored it as version 5 of `syn9602628` in the project's [`submissions`][submissions] folder.
The run acts for the data manager, `runAs` `3412393`, and its [`submittedBy`][submittedby] is the contributor, `3412394`.

[Uploading with other tools](upload-with-other-tools.md) gives the AWS CLI and boto3 commands that upload the data files with the same credentials.

!!! warning "Never upload a data file through the Synapse website"
    Synapse puts a file uploaded through its website into the [`sts`][sts] folder, at a key of its own choosing, and no run registers it.

### What `contribute.py` does { #what-contributepy-does }

| Case | What the script does |
|---|---|
| Every run | Uploads every file in the local folder, whether the sidecar lists it or not, except hidden files and the [`_sidecar.json.bak`][confirm] that [`rddc-sidecar confirm`][confirm] keeps, to the folder that the sidecar's [`url`][rddc-sidecar-fields] names. Then it uploads the sidecar to Synapse and submits it to the [Upload Task][upload-task], with your acceptance of the attestation text. |
| A file already in the bucket | Skips the file, even when your copy differs, since [upload credentials][upload-credentials] never replace a file. Running the script again on the same folder uploads only the files still missing, then submits the same sidecar again, which starts a new run. |
| A file larger than 64 MiB | Uploads the file in parts. |
| No [`*_sidecar.json`][sidecar] at the folder's top, more than one, or one in a subfolder | Stops before it uploads anything. |
| A sidecar that is not a JSON object, has no string [`batchId`][rddc-sidecar-fields], or whose [`url`][rddc-sidecar-fields] is not `s3://<bucket>/<folder>/` | Stops before it uploads anything. |
| A [`url`][rddc-sidecar-fields] in another bucket than the one the [`sts`][sts] folder issues credentials for | Stops before it uploads anything. |
| An upload that outlasts the credentials' 12 hours | Stops with an error before it submits the sidecar, so no run starts. Running the script again carries on where it stopped. |
| A submission that Synapse refuses | Stops with Synapse's error, and no run starts ([Refused at submission](checks.md#refused-at-submission)). |

## 6. Watch the run { #watch-the-run }

Synapse invokes the [`rapid-intake`][executor] executor for the run, and the executor acts for the data manager on that run only ([A run, step by step](../how-it-works/run.md)).
Synapse holds the run's state, its progress, its message and, at the end, its outcome.
A running run reports at least every 5 minutes while one of its stages works, even when its message does not change ([The run's progress](../how-it-works/run.md#the-runs-progress)).

1. Read the run in Synapse with the `taskId` and `runId` that [`contribute.py`][contribute-py] printed, through [Synapse's curation task API][task-api]: `GET /curation/task/<taskId>/run/<runId>`. Synapse shows a task's runs only to a principal that can read its project, which [View access](index.md#preconditions) gives.
2. Wait until the run's state is `COMPLETED`. A larger batch takes longer.
3. Read its outcome, and go on as [After the run](after-the-run.md) says for that outcome.

| Message | What the run is doing |
|---|---|
| `preparing: checking the sidecar and its folder` | [Prepare](../how-it-works/run.md#prepare) is checking the sidecar and its folder. |
| `prepared: <n> files` | Prepare checked the sidecar and its folder, and found `<n>` files to register. |
| `prepared: the sidecar was rejected` | Prepare rejected the batch, and the run goes on to publish the report ([What rejects a batch](checks.md)). |
| `registering <n> files` | [SyncFiles](../how-it-works/run.md#syncfiles) is registering the batch's `<n>` files. |
| `publishing the report` | [Finalize](../how-it-works/run.md#finalize) is publishing the batch's [report][report]. |
| `not run: another run of this batch folder is running` | Another run of the same batch holds its [lock][lock], so this run does nothing, and ends `FAILED` ([Two submissions at once](../how-it-works/run.md#two-submissions-at-once)). |

**Result:** the run is `COMPLETED`, with the outcome [`SUCCEEDED`][succeeded], [`SUCCEEDED_WITH_FINDINGS`][succeeded-with-findings] or [`FAILED`][failed].
The project's [`notify`][notify] lists get a message about the outcome each one is for ([Outcomes](after-the-run.md#outcomes)).

**Example:** run `118`, read each second as the contributor, with the run's `taskId` and `runId`:

```console
$ curl -s -H "Authorization: Bearer $SYNAPSE_AUTH_TOKEN" \
    http://localhost:8080/services-repository-develop-SNAPSHOT/repo/v1/curation/task/1001/run/118 \
    | jq -c '.run | {state, outcome, progress, message}'
```

| Time | State | Outcome | Progress | Message |
|---|---|---|---|---|
| 07:00:34 | `PENDING` |  |  |  |
| 07:00:35 | `RUNNING` |  |  |  |
| 07:00:36 | `RUNNING` |  | 10 | `prepared: 3 files` |
| 07:00:39 | `RUNNING` |  | 90 | `publishing the report` |
| 07:00:41 | `COMPLETED` | `SUCCEEDED` | 90 | `publishing the report` |

The run registered the three files in the project's `data` folder, at `data/example-source-local/local-08/` ([Finding your files](find-your-files.md)).
It published the report `intake-report example-source-local local-08`, which the contributor opened with the [`intake-reports`][intake-reports] folder's `download`, with one row per file:

| [`relativePath`][relativepath] | [`status`][status] | [`message`][message] | [`entityId`][entityid] |
|---|---|---|---|
| `docs/README.txt` | [`REGISTERED`][registered] | [`created`](after-the-run.md#registered-messages) | `syn9603190.1` |
| `fhir/Patient.ndjson` | [`REGISTERED`][registered] | [`created`](after-the-run.md#registered-messages) | `syn9603191.1` |
| `registry/visits.csv` | [`REGISTERED`][registered] | [`created`](after-the-run.md#registered-messages) | `syn9603192.1` |

The project's Upload Task names a [next task](../how-it-works/run.md#the-next-task), so the run's success also made Synapse create task `1137`, `qc:example-source-local:local-08`, whose run `119` completed `SUCCEEDED`.

## Next

- [After the run](after-the-run.md): each outcome, each report status and its fix, and when to send the batch again.
- [Finding your files](find-your-files.md): the registered files and their annotations.
- The RDDC model's [sidecar tutorial](https://sage-bionetworks.github.io/rddc-model/tutorial.html), which builds a sidecar by hand, field by field.

[confirm]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[directidentifiersremoved]: ../reference/schemas.md#fileannotations.directidentifiersremoved
[entityid]: ../reference/schemas.md#reportrow.entityid
[executor]: ../reference/glossary.md#executor
[failed]: ../reference/schemas.md#outcome.failed
[fileannotations]: ../reference/schemas.md#fileannotations
[generate]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[lock]: ../reference/glossary.md#lock
[make-fixtures]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/make_fixtures.py
[message]: ../reference/schemas.md#reportrow.message
[modality]: ../reference/schemas.md#fileannotations.modality
[notify]: ../reference/schemas.md#project.notify
[pat]: ../reference/glossary.md#personal-access-token
[pinned-commit]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py
[rddc-file-fields]: https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract
[rddc-sidecar-fields]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[registered]: ../reference/schemas.md#filestatus.registered
[relativepath]: ../reference/schemas.md#reportrow.relativepath
[report]: ../reference/glossary.md#report
[sidecar]: ../reference/glossary.md#sidecar
[status]: ../reference/schemas.md#reportrow.status
[sts]: ../reference/glossary.md#sts-folder
[submissions]: ../reference/glossary.md#submissions-folder
[submittedby]: ../reference/schemas.md#fileannotations.submittedby
[succeeded]: ../reference/schemas.md#outcome.succeeded
[succeeded-with-findings]: ../reference/schemas.md#outcome.succeeded_with_findings
[synapseconfig]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-synapseconfig
[synthetic]: ../reference/schemas.md#fileannotations.synthetic
[task-api]: https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.CurationTaskController
[token-env]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-environment-variable
[upload-credentials]: ../reference/glossary.md#upload-credentials
[upload-task]: ../reference/glossary.md#upload-task
[validate]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
