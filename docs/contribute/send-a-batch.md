# Sending a batch

Prepare a local folder, draft and validate its [sidecar][sidecar], and upload the folder with the sidecar last. The steps are the same for every batch. Each step ends with the worked example: a batch `first-batch-01` of one made-up CSV file, with the example values from [Your values](index.md#your-values).

**Before starting:** every row of the [preconditions](index.md#preconditions) holds.

!!! note "A test batch stays"
    [Upload credentials][upload-credentials] delete nothing, so the example's file stays in your bucket and your project. Send test data to a project meant for it, if you have one.

## 1. Choose the batch ID

1. Choose a [`batchId`][rddc-sidecar-fields] that no other batch of your source has used, by the [naming rules](#naming-rules).
2. Your batch's folder in the bucket is `<sourceId>/<batchId>/`. A sidecar in any other folder rejects the batch.

**Example:** the batch ID `first-batch-01` gives the folder `example-source-dev/first-batch-01/`. If your project already has a batch `first-batch-01`, use `first-batch-02` in this step and in every later one.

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

**Example:** a folder `my-first-batch` with one CSV file in a `registry` subfolder.

```console
mkdir -p my-first-batch/registry
printf 'subject_id,visit_year,diagnosis\nP001,2024,example\nP002,2025,example\nP003,2025,example\n' \
  > my-first-batch/registry/visits.csv
```

## 3. Draft the sidecar { #draft-the-sidecar }

1. Start the [`rddc-sidecar generate`][generate] command with your bucket's [`--source-id`][generate-source-id], [`--contributor-id`][generate-contributor-id] and [`--bucket`][generate-bucket] ([Your values](index.md#your-values)), and [`--prefix '{sourceId}/{batchId}/'`][generate-prefix]. That prefix makes the sidecar's [`url`][rddc-sidecar-fields] the batch's folder.
2. Fill in [`--batch-id`][generate-batch-id] with the batch ID from [step 1](#1-choose-the-batch-id), and [`--contributor-contact`][generate-contact] with the contact address the sidecar records.
3. Add [`--attest-direct-identifiers-removed`][generate-attest] once direct identifiers are removed from the data, and [`--synthetic`][generate-synthetic] for made-up data.
4. Give the tool what it cannot detect, such as a file's subjects or class, in a file table ([`--files`][generate-files]). The [rddc-sidecar README](https://github.com/Sage-Bionetworks/rddc-sidecar#file-tables) lists the table's columns. Keep the table outside the batch folder, since every file in the folder is uploaded.
5. Run the command on the local folder.
6. Check each file's class, [`additionalType`][rddc-file-fields], against the RDDC model's [guide to choosing a class](https://sage-bionetworks.github.io/rddc-model/data-overview.html#choosing-a-class). The class sets the file's [`modality`][modality] annotation.
7. Check the batch's sensitivity flags, and each file's own flags, against the [sensitivity flags by class](https://sage-bionetworks.github.io/rddc-model/data-overview.html#sensitivity-flags-by-class). A flag that neither the file, its class nor the batch sets takes the value that claims less: `false` for [`directIdentifiersRemoved`][directidentifiersremoved] and [`synthetic`][synthetic], and `true` for each [`contains*`][fileannotations] flag.

**Result:** the last line that [`rddc-sidecar generate`][generate] prints says the sidecar is `ok`. The note and the warning about a source descriptor are expected: a run checks the sidecar's [`sourceId`][rddc-sidecar-fields] and [`contributorId`][rddc-sidecar-fields] against your bucket's values instead.

**Example:** a file table that names the CSV's three [subjects](https://sage-bionetworks.github.io/rddc-model/concepts.html#subjects), then the [`rddc-sidecar generate`][generate] command with the example values, the batch's values and the two flags for made-up data.

```console
printf 'key,subject_id\nregistry/visits.csv,P001\nregistry/visits.csv,P002\nregistry/visits.csv,P003\n' \
  > files.csv
rddc-sidecar generate my-first-batch --files files.csv \
  --source-id example-source-dev --contributor-id example-contributor-dev \
  --bucket rapid-dev-provider-example --prefix '{sourceId}/{batchId}/' \
  --batch-id first-batch-01 --contributor-contact you@example.org \
  --synthetic --attest-direct-identifiers-removed
```

```text
note: no source descriptor: register checks are deferred to receipt (FR-29)
wrote my-first-batch/_sidecar.json
sidecar
  warning register.descriptor_absent    no source descriptor; register checks are deferred to receipt
my-first-batch/_sidecar.json: ok (0 errors, 1 warnings, 0 info)
```

The RDDC model's [sidecar overview](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html) and [schema reference](https://sage-bionetworks.github.io/rddc-model/reference.html) describe every field of a sidecar.

## 4. Confirm and validate the sidecar { #confirm-and-validate-the-sidecar }

1. Accept or correct each value the tool inferred with [`rddc-sidecar confirm`][confirm]. A value left unconfirmed rejects the batch.
2. Validate the sidecar against the schema and your files with [`rddc-sidecar validate`][validate], and fix every error. Warnings reject nothing.
3. Check the [rules this pipeline adds](checks.md#rules-this-pipeline-adds), which [`rddc-sidecar validate`][validate] does not check. With the pinned rddc-sidecar, a sidecar that the command of [Draft the sidecar](#draft-the-sidecar) writes meets every rule this pipeline adds but the [naming rules](#naming-rules).

Each run validates the sidecar again with the [same validator](checks.md#the-rddc-validator), at the [commit this pipeline pins][pinned-commit]. A sidecar that passes [`rddc-sidecar validate`][validate] at that commit passes the RDDC model's rules when the run receives it.

**Result:** [`rddc-sidecar validate`][validate] prints `ok (0 errors, …)`. The sidecar's [`url`][rddc-sidecar-fields] is the batch's folder, `s3://<bucket>/<sourceId>/<batchId>/`.

**Example:**

```console
rddc-sidecar confirm my-first-batch/_sidecar.json --all-inferred
rddc-sidecar validate my-first-batch/_sidecar.json
```

```text
confirmed 0, rejected 0; previous version kept as my-first-batch/_sidecar.json.bak
sidecar
  warning register.descriptor_absent    no source descriptor; register checks are deferred to receipt
my-first-batch/_sidecar.json: ok (0 errors, 1 warnings, 0 info)
```

The sidecar `my-first-batch/_sidecar.json` names the batch's folder and the file:

```json
"url": "s3://rapid-dev-provider-example/example-source-dev/first-batch-01/",
"sourceId": "example-source-dev",
"batchId": "first-batch-01",
```

```json
"additionalType": "rddc:TabularFile",
"contentUrl": "registry/visits.csv",
"contentSize": "86 B",
"md5": "ce38f06c52ba9361c7c80601fcd0b940",
```

The file's entry gives its RDDC class ([`additionalType`][rddc-file-fields]), its path inside the batch's folder ([`contentUrl`][rddc-file-fields]), its size ([`contentSize`][rddc-file-fields]) and its [`md5`][rddc-file-fields].

??? example "The whole sidecar"
    The sidecar's long [`@context`](https://sage-bionetworks.github.io/rddc-model/foundations.html#json-ld-json-with-meaning-attached) is shortened here to `"…"`. Your sidecar's [`@id`][rddc-sidecar-fields] and [`dateCreated`][rddc-sidecar-fields] differ.

    ```json
    {
      "@context": "…",
      "@id": "urn:uuid:1b9e7874-cc57-4f76-9a93-145c63e829a3",
      "@type": "sc:Dataset",
      "conformsTo": [
        "http://mlcommons.org/croissant/1.1",
        "https://w3id.org/rddc/sidecar/0.1.0"
      ],
      "name": "example-source-dev/first-batch-01",
      "url": "s3://rapid-dev-provider-example/example-source-dev/first-batch-01/",
      "dateCreated": "2026-12-11T07:01:09Z",
      "wasAttributedTo": {
        "@type": "sc:SoftwareApplication",
        "name": "rddc-sidecar",
        "softwareVersion": "0.1.0"
      },
      "contributorId": "example-contributor-dev",
      "contributorContact": "you@example.org",
      "sourceId": "example-source-dev",
      "batchId": "first-batch-01",
      "interaction": "add",
      "sensitivity": {
        "directIdentifiersRemoved": true,
        "synthetic": true
      },
      "subjects": [
        {
          "subjectId": "P001",
          "idSystem": "contributor"
        },
        {
          "subjectId": "P002",
          "idSystem": "contributor"
        },
        {
          "subjectId": "P003",
          "idSystem": "contributor"
        }
      ],
      "distribution": [
        {
          "@id": "urn:uuid:b8304403-1027-5b66-8563-b5ac09e8fa6c",
          "@type": "cr:FileObject",
          "additionalType": "rddc:TabularFile",
          "name": "registry/visits.csv",
          "contentUrl": "registry/visits.csv",
          "contentSize": "86 B",
          "encodingFormat": "text/csv",
          "md5": "ce38f06c52ba9361c7c80601fcd0b940",
          "sha256": "f868b4de14cf15adf6084fc65153847d9b331bce9f1aa797a51f2d23d9a28221",
          "subjectIds": [
            "P001",
            "P002",
            "P003"
          ],
          "recordCount": 3,
          "valueOrigins": [
            {
              "fieldPath": "/subjectIds",
              "origin": "declared",
              "method": "manifest"
            },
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
        {
          "fieldPath": "/contributorId",
          "origin": "declared",
          "method": "option"
        },
        {
          "fieldPath": "/contributorContact",
          "origin": "declared",
          "method": "option"
        },
        {
          "fieldPath": "/sourceId",
          "origin": "declared",
          "method": "option"
        },
        {
          "fieldPath": "/url",
          "origin": "declared",
          "method": "option"
        },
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

## 5. Upload the batch { #upload-the-batch }

1. Export your [personal access token][pat] as [`SYNAPSE_AUTH_TOKEN`][token-env]. When the variable is unset, [`contribute.py`][contribute-py] logs in with [`~/.synapseConfig`][synapseconfig].
2. Find your [`sts`][sts] folder's Synapse ID ([Your values](index.md#your-values)). That folder issues the [upload credentials][upload-credentials].
3. In the folder where you saved [`contribute.py`][contribute-py], run `python contribute.py --sts-folder <sts folder ID> <local folder>`. `<local folder>` is the folder you laid out in [step 2](#2-lay-out-the-local-folder).

**Result:** the script prints a line for each file it uploads or skips. Its last line, for the sidecar, ends with `indexing into <folder>/ has started`. The sidecar's arrival in the bucket starts a run of your batch.

**Example:**

```console
export SYNAPSE_AUTH_TOKEN=<your personal access token>
python contribute.py --sts-folder syn123 my-first-batch
```

```text
uploaded s3://rapid-dev-provider-example/example-source-dev/first-batch-01/registry/visits.csv
uploaded s3://rapid-dev-provider-example/example-source-dev/first-batch-01/_sidecar.json; indexing into example-source-dev/first-batch-01/ has started
```

[Uploading with other tools](upload-with-other-tools.md) gives the AWS CLI and boto3 commands that work with the same credentials.

!!! warning "Never upload through the Synapse website"
    Synapse puts a file uploaded through its website into the [`sts`][sts] folder, at a key of its own choosing, and no run registers it.

### What `contribute.py` does { #what-contributepy-does }

| Case | What the script does |
|---|---|
| Every run | Uploads every file in the local folder, whether the sidecar lists it or not, except hidden files and the [`_sidecar.json.bak`][confirm] that [`rddc-sidecar confirm`][confirm] keeps. It uploads the sidecar last, under its own name, to the folder that the sidecar's [`url`][rddc-sidecar-fields] names. |
| A file already in the bucket | Skips the file, even when your copy differs, since [upload credentials][upload-credentials] never replace a file. Running the script again on the same folder uploads only the files still missing, then sends the same sidecar again. |
| A file larger than 64 MiB | Uploads the file in parts. |
| No [`*_sidecar.json`][sidecar] at the folder's top, more than one, or one in a subfolder | Stops before it uploads anything. |
| A sidecar that is not a JSON object, or whose [`url`][rddc-sidecar-fields] is not `s3://<bucket>/<folder>/` | Stops before it uploads anything. |
| A [`url`][rddc-sidecar-fields] in another bucket than the one the [`sts`][sts] folder issues credentials for | Stops before it uploads anything. |
| An upload that outlasts the credentials' 12 hours | Stops with an error before the sidecar goes up, so no run starts. Running the script again carries on where it stopped. |

## 6. Wait for the message { #wait-for-the-message }

1. Wait for the run. It first waits up to [`SYNC.submitter_wait_seconds`][submitter-wait] (300 by default) for CloudTrail's record of who uploaded the sidecar, then registers the files. A larger batch takes longer.
2. Read the message that Synapse emails to the project's [`notify`][notify] lists for the run's outcome. Its subject names the outcome, and its body links to the batch's [report][report].
3. If you are on none of the outcome's lists, open the report in the project's [`intake-reports`][intake-reports] folder instead.

**Result:** the message's subject is `RAPID intake: succeeded`, `RAPID intake: succeeded with findings` or `RAPID intake: failed`. [After the run](after-the-run.md) says what each outcome means and what to do next.

**Example:** after a few minutes, the subject is `RAPID intake: succeeded`, and the report `intake-report example-source-dev first-batch-01` has one row:

| [`relativePath`][relativepath] | [`status`][status] | [`message`][message] |
|---|---|---|
| `registry/visits.csv` | [`REGISTERED`][registered] | [`created`](after-the-run.md#registered-messages) |

The run registered the file as a Synapse file at `example-source-dev/first-batch-01/registry/visits.csv` in the project ([Finding your files](find-your-files.md#open-one-file)).

## Next

- [After the run](after-the-run.md): each outcome, each report status and its fix, and when to send the batch again.
- [Finding your files](find-your-files.md): the registered files and their annotations.
- The RDDC model's [sidecar tutorial](https://sage-bionetworks.github.io/rddc-model/tutorial.html), which builds a sidecar by hand, field by field.

[confirm]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[directidentifiersremoved]: ../reference/schemas.md#fileannotations.directidentifiersremoved
[fileannotations]: ../reference/schemas.md#fileannotations
[generate]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-attest]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-batch-id]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-bucket]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-contact]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-contributor-id]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-files]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-prefix]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-source-id]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-synthetic]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[intake-reports]: ../reference/glossary.md#intake-reports-folder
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
[submitter-wait]: ../reference/schemas.md#sync.submitter_wait_seconds
[synapseconfig]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-synapseconfig
[synthetic]: ../reference/schemas.md#fileannotations.synthetic
[upload-credentials]: ../reference/glossary.md#upload-credentials
[token-env]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-environment-variable
[validate]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
