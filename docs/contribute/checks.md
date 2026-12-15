# What rejects a batch

A batch can be turned away twice: by Synapse when you submit it, and by the run.

- **At submission.** Synapse refuses the submission, and no run starts ([Refused at submission](#refused-at-submission)).
- **In the run.** The run checks the sidecar and its folder before any file. Any issue there rejects the whole batch, and no file is registered. A finding about one file leaves only that file unregistered ([Statuses](after-the-run.md#statuses)).

A rejected batch's run still completes, with the outcome [`SUCCEEDED_WITH_FINDINGS`](../reference/schemas.md#outcome.succeeded_with_findings).
The sidecar's row in the report lists every issue, separated by `;` ([Statuses](after-the-run.md#statuses)).
Fix each issue as its row below says, then send a [corrected batch](after-the-run.md#send-a-corrected-batch).

## Refused at submission { #refused-at-submission }

[`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) stops with Synapse's error, after it uploads the data files and before any run starts.

| Synapse refuses a submission | Fix |
|---|---|
| from anyone but the [Upload Task](../reference/glossary.md#upload-task)'s assignee, or a member of the assignee team | Submit as the task's [`assignee`](../reference/schemas.md#project.assignee). |
| without an accepted attestation text version, or with another version than the project's | Pass the project's [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version) as [`--attest`](send-a-batch.md#upload-and-submit-the-batch). |
| whose sidecar is larger than 1 GiB once decoded | Split the batch into batches whose sidecars are smaller. A sidecar of more than about 680 MiB, or listing more than about 2.3 million files, is too large for the run as well ([Limits](../how-it-works/index.md#limits)). |
| whose sidecar does not match the project's [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id), or has no [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) of the letters, digits and `. _ : -` that RDDC allows | Synapse's error names the first invalid entry by its JSON pointer, such as `#/distribution/1`. Validate the sidecar with [`rddc-sidecar validate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), and fix every error. |
| whose [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) differs only in case from an earlier batch's, when the project has a [`next_task_template`](../reference/schemas.md#project.next_task_template) | Choose a `batchId` that differs from every earlier one in more than case. |

Running [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) again after the fix skips the files already uploaded, and submits the sidecar.
A `contribute.py` that stopped because Synapse was still checking the sidecar has submitted it: read its job as its error says, rather than run it again, which would start a second run.

## The sidecar and its folder

The batch's folder is the one that the sidecar's [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names in the project's bucket.

| Issue in the message | Cause | Fix |
|---|---|---|
| `not valid JSON: …`, `not a JSON object` | The sidecar cannot be read as a JSON object. | Draft the sidecar again with [`rddc-sidecar generate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage). [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) refuses such a sidecar before it uploads anything. |
| ``the sidecar is at the bucket's root …`` | The sidecar's [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names no folder in the project's bucket: another bucket, or the bucket's root. A batch is a folder. | Draft the sidecar with your bucket's [`--bucket`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) and [`--prefix '{sourceId}/{batchId}/'`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage). |
| ``the folder `…` has `…`, which cannot name a Synapse folder …`` | A segment of the folder's path holds a character that a Synapse name does not allow. | Choose a [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) that follows the [naming rules](send-a-batch.md#naming-rules). |
| ``another sidecar is in this folder or below it: `…` `` | The batch's folder in the bucket, or one of its subfolders, holds an object whose name ends in [`_sidecar.json`](../reference/glossary.md#sidecar). | Send a [corrected batch](after-the-run.md#send-a-corrected-batch), whose new folder holds no sidecar. |
| `the sidecar differs from the one first accepted for this folder …` | A sidecar was submitted with other bytes than the one that the folder's files were registered from. An accepted sidecar cannot change. | Send the changed sidecar as a [corrected batch](after-the-run.md#send-a-corrected-batch). |
| `the sidecar is … bytes, more than the … that Prepare's memory can check …` | The sidecar is larger than the run can check: about 680 MiB ([Limits](../how-it-works/index.md#limits)). | Split the batch into batches with smaller sidecars. |
| ``the folder `…` would hold … files and folders, more than the 10000 that Synapse allows in one folder …`` | Synapse holds at most 10,000 files and subfolders in one folder, and the run mirrors each folder of the batch into Synapse. | Spread the folder's files across subfolders of at most 10,000 each. |

## Rules this pipeline adds

These are this pipeline's rules, not the RDDC model's, so [`rddc-sidecar validate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) does not check them.
The [naming rules](send-a-batch.md#naming-rules) list the characters that a Synapse name allows.

| Issue in the message | Rule | Fix |
|---|---|---|
| ``the sidecar is in `…`, not `s3://<bucket>/<sourceId>/<batchId>/` …`` | The sidecar's folder is `<sourceId>/<batchId>/`. | Draft the sidecar with [`--prefix '{sourceId}/{batchId}/'`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage). |
| ``` `url` `…` is not the sidecar's folder `…` ``` | [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) is `s3://<bucket>/<folder>/`, ending in `/`. | Draft the sidecar with [`--prefix '{sourceId}/{batchId}/'`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), which ends the [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) in `/`. |
| ``` `sourceId` `…` is not the bucket's `…` ``` | [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) and [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) are the bucket's [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id). | Use the [`--source-id`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) and [`--contributor-id`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) with your bucket's values ([Your values](index.md#your-values)). |
| ``` `batchId` `…` is not a valid ID ```, ``` `batchId` `…` cannot be in a Synapse name … ``` | [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) is an RDDC ID that a Synapse name can hold, so it has no `:`. | Choose a [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) that follows the [naming rules](send-a-batch.md#naming-rules). |
| ``` `conformsTo` must name one RDDC sidecar version, not … ```, `unsupported sidecar version …` | [`conformsTo`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names exactly one RDDC sidecar version, `https://w3id.org/rddc/sidecar/0.1.0`. | Draft the sidecar with the [`rddc-sidecar`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) commit that [this pipeline pins](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py). |
| ``` `interaction` `…` is not supported ``` | [`interaction`](https://sage-bionetworks.github.io/rddc-model/concepts.html#interactions) is left out, or is `add`. | Leave [`interaction`](https://sage-bionetworks.github.io/rddc-model/vocabularies.html#interactionenum) out. A run cannot withdraw, restrict or record consent. |
| ``` `contentUrl` `…` is a sidecar, not a data file ``` | No [`contentUrl`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) names a [`*_sidecar.json`](../reference/glossary.md#sidecar). | Remove that file's entry from the sidecar. |
| ``` `contentUrl` `…` cannot name a Synapse file or folder … ``` | Each folder and file name in every [`contentUrl`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) is a Synapse name. The message lists at most 50 of them. | Rename the file or folder by the [naming rules](send-a-batch.md#naming-rules), and draft the sidecar again. |

## The RDDC validator

Each run checks the sidecar with the RDDC model's own validator, [`rddc-sidecar validate --no-data`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), at the [commit this pipeline pins](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py).
With [`--no-data`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), the validator checks the sidecar without reading the data files.
Each error it finds is an issue, written `<rule> at <JSON pointer>: <message>`, and its warnings reject nothing.
The message lists at most 50 validator errors, then how many more there are.

The validator checks the [sidecar schema](https://sage-bionetworks.github.io/rddc-model/reference.html) and the [rules beyond JSON Schema](https://sage-bionetworks.github.io/rddc-model/reference.html#rules-beyond-json-schema), such as unique [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar)s, a non-empty subjects table and every inferred value confirmed.

To fix validator errors, run [`rddc-sidecar validate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) on your machine, which finds the same errors.
The model's [common mistakes](https://sage-bionetworks.github.io/rddc-model/mistakes.html) shows frequent errors, each with a corrected example.

## What no run checks

No run reads a data file.
The [`md5`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) is recorded on the Synapse file and never compared with the bytes, and a file's content is never inspected.
