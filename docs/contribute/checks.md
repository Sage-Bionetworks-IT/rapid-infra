# What rejects a batch

A run checks the sidecar and its folder before any file. Any issue there rejects the whole batch, and no file is registered. A finding about one file leaves only that file unregistered ([Statuses](after-the-run.md#statuses)).

The sidecar's row in the report lists every issue, separated by `;` ([Statuses](after-the-run.md#statuses)). Fix each issue as its row below says, then send a [corrected batch](after-the-run.md#send-a-corrected-batch).

## The sidecar and its folder

| Issue in the message | Cause | Fix |
|---|---|---|
| `not valid JSON: …`, `not a JSON object` | The sidecar cannot be read as a JSON object. | Draft the sidecar again with [`rddc-sidecar generate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage). [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) refuses such a sidecar before it uploads anything. |
| ``the sidecar is at the bucket's root …`` | The sidecar is at the top of the bucket. A batch is a folder. | Upload the batch to `<sourceId>/<batchId>/`. |
| ``the folder `…` has `…`, which cannot name a Synapse folder …`` | A segment of the folder's path holds a character that a Synapse name does not allow. | Choose a [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) that follows the [naming rules](send-a-batch.md#naming-rules). |
| ``another sidecar is in this folder or below it: `…` `` | The batch's folder or one of its subfolders holds a second [`*_sidecar.json`](../reference/glossary.md#sidecar). | Send a [corrected batch](after-the-run.md#send-a-corrected-batch), whose new folder holds one sidecar. |
| `the sidecar differs from the one first received in this folder …` | A sidecar was sent again with other bytes than the first version the bucket kept. A received sidecar cannot change. | Send the changed sidecar as a [corrected batch](after-the-run.md#send-a-corrected-batch). |

## Rules this pipeline adds

These are this pipeline's rules, not the RDDC model's, so [`rddc-sidecar validate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) does not check them. The [naming rules](send-a-batch.md#naming-rules) list the characters that a Synapse name allows.

| Issue in the message | Rule | Fix |
|---|---|---|
| ``the sidecar is in `…`, not `s3://<bucket>/<sourceId>/<batchId>/` …`` | The sidecar's folder is `<sourceId>/<batchId>/`. | Draft the sidecar with [`--prefix '{sourceId}/{batchId}/'`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), and upload it with [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py), which writes to the folder that the sidecar's [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names. |
| ``` `url` `…` is not the sidecar's folder `…` ``` | [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) is `s3://<bucket>/<folder>/`, the sidecar's own folder, ending in `/`. | Upload the sidecar to the folder that its [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names, as [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) does. |
| ``` `sourceId` `…` is not the bucket's `…` ``` | [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) and [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) are the bucket's [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id). | Use the [`--source-id`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) and [`--contributor-id`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) with your bucket's values ([Your values](index.md#your-values)). |
| ``` `batchId` `…` is not a valid ID ```, ``` `batchId` `…` cannot be in a Synapse name … ``` | [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) is an RDDC ID that a Synapse name can hold, so it has no `:`. | Choose a [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) that follows the [naming rules](send-a-batch.md#naming-rules). |
| ``` `conformsTo` must name one RDDC sidecar version, not … ```, `unsupported sidecar version …` | [`conformsTo`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names exactly one RDDC sidecar version, `https://w3id.org/rddc/sidecar/0.1.0`. | Draft the sidecar with the [`rddc-sidecar`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) commit that [this pipeline pins](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py). |
| ``` `interaction` `…` is not supported ``` | [`interaction`](https://sage-bionetworks.github.io/rddc-model/concepts.html#interactions) is left out, or is `add`. | Leave [`interaction`](https://sage-bionetworks.github.io/rddc-model/vocabularies.html#interactionenum) out. A run cannot withdraw, restrict or record consent. |
| ``` `contentUrl` `…` is a sidecar, not a data file ``` | No [`contentUrl`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) names a [`*_sidecar.json`](../reference/glossary.md#sidecar). | Remove that file's entry from the sidecar. |
| ``` `contentUrl` `…` cannot name a Synapse file or folder … ``` | Each folder and file name in every [`contentUrl`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) is a Synapse name. The message lists at most 50 of them. | Rename the file or folder by the [naming rules](send-a-batch.md#naming-rules), and draft the sidecar again. |

## The RDDC validator

Each run checks the sidecar with the RDDC model's own validator, [`rddc-sidecar validate --no-data`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), at the [commit this pipeline pins](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py). With [`--no-data`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage), the validator checks the sidecar without reading the data files. Each error it finds is an issue, written `<rule> at <JSON pointer>: <message>`, and its warnings reject nothing. The message lists at most 50 validator errors, then how many more there are.

The validator checks the [sidecar schema](https://sage-bionetworks.github.io/rddc-model/reference.html) and the [rules beyond JSON Schema](https://sage-bionetworks.github.io/rddc-model/reference.html#rules-beyond-json-schema), such as unique [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar)s, a non-empty subjects table and every inferred value confirmed.

To fix validator errors, run [`rddc-sidecar validate`](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) on your machine, which finds the same errors. The model's [common mistakes](https://sage-bionetworks.github.io/rddc-model/mistakes.html) shows frequent errors, each with a corrected example.

## What no run checks

No run reads a data file. The [`md5`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) is recorded on the Synapse file and never compared with the bytes, and a file's content is never inspected.
