# Before you start

A batch reaches Synapse only once your provider is set up and you have upload access. This page lists those preconditions, the values every batch takes from your provider's setup, and the rules that every batch follows.

## Preconditions { #preconditions }

| Precondition | Comes from | How to check it |
|---|---|---|
| Your provider is set up: its bucket, and its Synapse project with the [`sts`][sts] folder and the [`intake-reports`][intake-reports] folder | A bucket entry and a project entry in config, merged and deployed, as [Adding a provider](../develop/add-a-provider.md) describes | The project opens in Synapse, with its [`sts`][sts] and [`intake-reports`][intake-reports] folders. |
| Upload access: [`edit_delete`][edit_delete] on the [`sts`][sts] folder | The project's [`sts_acl`][sts_acl] | The [`sts`][sts] folder's sharing settings give you, or a team you are in, **Can edit and delete**. |
| View access: [`view`][view] on the project | The project's [`project_acl`][project_acl] | You can open the project. Upload access does not include view access ([Uploading and reading are separate grants](../how-it-works/access.md#uploading-and-reading-are-separate-grants)). |
| Report access: [`download`][download] on the [`intake-reports`][intake-reports] folder | The project's [`report_acl`][report_acl], or [`project_acl`][project_acl] at [`download`][download] | You can open and download your batch's [report][report]. View access shows only the report's name. |
| Optionally, messages about your batches | The project's [`notify`][notify] lists | The project's [`notify`][notify] entry in [`config/synapse/<env>.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse) lists you, or a team you are in, for the [outcomes](after-the-run.md#outcomes) you want messages about. Without a message, the batch's [report][report] holds a run's results. |
| A Synapse [personal access token][pat] | Your Synapse account's [personal access tokens](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)) | [`contribute.py`][contribute-py] logs in with [`SYNAPSE_AUTH_TOKEN`][token-env], or with [`~/.synapseConfig`](https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-synapseconfig) when the variable is unset. |
| The tools: [rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) at the [commit this pipeline pins][pinned-commit], Python 3 with [synapseclient](https://python-docs.synapse.org/en/stable/) and [boto3](https://boto3.amazonaws.com/v1/documentation/api/latest/index.html), and [`contribute.py`][contribute-py] | `pip install synapseclient boto3`, the [rddc-sidecar README](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) at the pinned commit, and the one file [`contribute.py`][contribute-py], downloaded from GitHub into the folder where you run the commands on these pages | `rddc-sidecar --help` and `python contribute.py --help` both print their usage, and a sidecar that [`rddc-sidecar generate`][generate] writes has the [`conformsTo`][rddc-sidecar-fields] `https://w3id.org/rddc/sidecar/0.1.0`, the one version a run accepts. |

## Your values { #your-values }

[`rddc-sidecar generate`][generate] and [`contribute.py`][contribute-py] take four values from your provider's setup. The first three are in your bucket's entry in [`config/aws/<env>.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws). The [`sts`][sts] folder's Synapse ID is on the folder's page in Synapse, and in the summary of each deploy's [`synapse-setup`](../develop/add-a-provider.md#5-merge) job. The examples on these pages use the dev example bucket's values:

| Value | In the examples | Passed as |
|---|---|---|
| Bucket, the bucket's [`bucket_name`][bucket_name] | `rapid-dev-provider-example` | [`--bucket`][generate-bucket] of [`rddc-sidecar generate`][generate] |
| [`sourceId`][rddc-sidecar-fields], the bucket's [`source_id`][source_id] | `example-source-dev` | [`--source-id`][generate-source-id] of [`rddc-sidecar generate`][generate] |
| [`contributorId`][rddc-sidecar-fields], the bucket's [`contributor_id`][contributor_id] | `example-contributor-dev` | [`--contributor-id`][generate-contributor-id] of [`rddc-sidecar generate`][generate] |
| The [`sts`][sts] folder's Synapse ID | `syn123` | [`--sts-folder`][contribute-py-sts-folder] of [`contribute.py`][contribute-py] |

Each batch adds two values of its own: its [`batchId`][rddc-sidecar-fields] ([Choose the batch ID](send-a-batch.md#1-choose-the-batch-id)) and your contact address ([`--contributor-contact`][generate-contact]).

## Rules for every batch { #rules-for-every-batch }

| Rule | Details |
|---|---|
| [Upload credentials][upload-credentials] never read, replace or delete a data file. A sidecar can go up again, and a run rejects one whose bytes differ from the first one received. | [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) |
| The sidecar goes up last, since its arrival starts the run. | [Upload the batch](send-a-batch.md#upload-the-batch) |
| A received batch never changes, so a correction goes up as a new batch. | [Send a corrected batch](after-the-run.md#send-a-corrected-batch) |
| Every folder name, file name and [`batchId`][rddc-sidecar-fields] is visible to anyone who can view the project. | [Naming rules](send-a-batch.md#naming-rules) |
| Uploads go to S3, never through the Synapse website. | [Upload the batch](send-a-batch.md#upload-the-batch) |
| Sharing comes from config, so a change made in Synapse lasts only until the next deploy. | [Sharing matches config](../how-it-works/access.md#sharing-matches-config) |

## Next

1. [Sending a batch](send-a-batch.md): prepare the folder, draft and validate the sidecar, upload, and wait for the message.
2. [After the run](after-the-run.md): read the outcome and the report, fix each finding, and send the batch again.
3. [Finding your files](find-your-files.md): the registered files and their annotations.

[bucket_name]: ../reference/schemas.md#bucket.bucket_name
[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[contribute-py-sts-folder]: send-a-batch.md#upload-the-batch
[contributor_id]: ../reference/schemas.md#bucket.contributor_id
[download]: ../reference/schemas.md#acl.download
[edit_delete]: ../reference/schemas.md#acl.edit_delete
[generate]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-bucket]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-contact]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-contributor-id]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[generate-source-id]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[missing]: ../reference/schemas.md#filestatus.missing
[notify]: ../reference/schemas.md#project.notify
[pat]: ../reference/glossary.md#personal-access-token
[project_acl]: ../reference/schemas.md#project.project_acl
[pinned-commit]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py
[rddc-sidecar-fields]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[report]: ../reference/glossary.md#report
[report_acl]: ../reference/schemas.md#project.report_acl
[source_id]: ../reference/schemas.md#bucket.source_id
[sts]: ../reference/glossary.md#sts-folder
[sts_acl]: ../reference/schemas.md#project.sts_acl
[upload-credentials]: ../reference/glossary.md#upload-credentials
[token-env]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-environment-variable
[view]: ../reference/schemas.md#acl.view
