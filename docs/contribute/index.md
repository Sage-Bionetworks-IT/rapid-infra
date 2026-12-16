# Before you start

A batch reaches Synapse once your provider is set up and you can upload to its bucket and submit to its Upload Task.
This page lists those preconditions, the values every batch takes from your provider's setup, and the rules that every batch follows.

## Preconditions { #preconditions }

| Precondition | Comes from | How to check it |
|---|---|---|
| Your provider is set up: its bucket, and its Synapse project with the [`sts`][sts], [`submissions`][submissions], `data` and [`intake-reports`][intake-reports] folders and an [Upload Task][upload-task] | A bucket entry and a project entry in config, deployed and applied, as [Adding a provider](../develop/add-a-provider.md) describes | The project opens in Synapse with those four folders. |
| Upload access: [`edit_delete`][edit_delete] on the [`sts`][sts] folder | The project's [`sts_acl`][sts_acl] | The [`sts`][sts] folder's sharing settings give you, or a team you are in, **Can edit and delete**. |
| Submit access: you are the [Upload Task][upload-task]'s assignee | The project's [`assignee`][assignee] | The Upload Task's assignee is you, or a team you are in. Synapse accepts a submission from no one else, and the [`submissions`][submissions] folder's own sharing settings give the assignee READ, CREATE and UPDATE there. |
| View access: [`view`][view] on the project | The project's [`project_acl`][project_acl] | You can open the project, its runs and its files' names: Synapse shows a task's runs only to a principal that can read its project. Upload and submit access do not include view access ([Uploading, submitting and reading are separate grants](../how-it-works/access.md#uploading-submitting-and-reading-are-separate-grants)). |
| Report access: [`download`][download] on the [`intake-reports`][intake-reports] folder | The project's [`assignee`][assignee], whom the folder's own sharing settings give [`download`][download]; or [`report_acl`][report_acl], or [`project_acl`][project_acl] at [`download`][download] | You can open and download your batch's [report][report]. View access shows only the report's name. |
| Optionally, messages about your batches | The project's [`notify`][notify] lists | The project's [`notify`][notify] entry in [`config/synapse/<env>.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse) lists you, or a team you are in, for the [outcomes](after-the-run.md#outcomes) you want messages about. Without a message, the run and its [report][report] hold its results. |
| A Synapse [personal access token][pat] | Your Synapse account's [personal access tokens](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)) | [`contribute.py`][contribute-py] logs in with [`SYNAPSE_AUTH_TOKEN`][token-env], or with [`~/.synapseConfig`](https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-synapseconfig) when the variable is unset. |
| The tools: [rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) at the [commit this pipeline pins][pinned-commit], Python 3 with [synapseclient](https://python-docs.synapse.org/en/stable/) and [boto3](https://boto3.amazonaws.com/v1/documentation/api/latest/index.html), and [`contribute.py`][contribute-py] | `pip install synapseclient boto3`, the [rddc-sidecar README](https://github.com/Sage-Bionetworks/rddc-sidecar#usage) at the pinned commit, and the one file [`contribute.py`][contribute-py], downloaded from GitHub into the folder where you run the commands on these pages | `rddc-sidecar --help` and `python contribute.py --help` both print their usage. |

## Your values { #your-values }

[`rddc-sidecar generate`][generate] and [`contribute.py`][contribute-py] take these values from your provider's setup.
The first three are in your bucket's entry in [`config/aws/<env>.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws).
The examples on these pages use the values of the [local stack](../develop/local.md), where the worked example ran.

| Value | In the examples | Passed as |
|---|---|---|
| Bucket, the bucket's [`bucket_name`][bucket_name] | `rapid-local-provider` | [`--bucket`][generate] of [`rddc-sidecar generate`][generate] |
| [`sourceId`][rddc-sidecar-fields], the bucket's [`source_id`][source_id] | `example-source-local` | [`--source-id`][generate] of [`rddc-sidecar generate`][generate] |
| [`contributorId`][rddc-sidecar-fields], the bucket's [`contributor_id`][contributor_id] | `example-contributor-local` | [`--contributor-id`][generate] of [`rddc-sidecar generate`][generate] |
| The [`sts`][sts] folder's Synapse ID, on the folder's page in Synapse | `syn9602621` | [`--sts-folder`][contribute-py-options] of [`contribute.py`][contribute-py] |
| The [Upload Task][upload-task]'s ID, the project's task whose `dataType` is `upload:<sourceId>` | `1001` | [`--task`][contribute-py-options] of [`contribute.py`][contribute-py] |
| The version of the attestation text you accept, the project's [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version) | `intake-attestation-v1` | [`--attest`][contribute-py-options] of [`contribute.py`][contribute-py] |
| The Synapse stack, when it is not Synapse's production stack | `http://localhost:8080/services-repository-develop-SNAPSHOT` | [`--endpoint`][contribute-py-options] of [`contribute.py`][contribute-py] |

Each batch adds two values of its own: its [`batchId`][rddc-sidecar-fields] ([Choose the batch ID](send-a-batch.md#1-choose-the-batch-id)) and your contact address ([`--contributor-contact`][generate]).

## Rules for every batch { #rules-for-every-batch }

| Rule | Details |
|---|---|
| [Upload credentials][upload-credentials] never read, replace or delete an object in the bucket. | [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) |
| The data files go to the bucket first. The sidecar goes last, to Synapse, and its submission starts the run. | [Upload and submit the batch](send-a-batch.md#upload-and-submit-the-batch) |
| An accepted batch never changes, so a correction goes up as a new batch. | [Send a corrected batch](after-the-run.md#send-a-corrected-batch) |
| Every folder name, file name and [`batchId`][rddc-sidecar-fields] is visible to anyone who can view the project. | [Naming rules](send-a-batch.md#naming-rules) |
| Data files go to S3, never through the Synapse website. | [Upload and submit the batch](send-a-batch.md#upload-and-submit-the-batch) |
| Sharing comes from config, so a change made in Synapse lasts only until the next apply. | [Sharing matches config](../how-it-works/access.md#sharing-matches-config) |

## Next

1. [Sending a batch](send-a-batch.md): lay out the folder, draft and validate the sidecar, upload and submit, and watch the run.
2. [After the run](after-the-run.md): read the outcome and the report, fix each finding, and send the batch again.
3. [Finding your files](find-your-files.md): the registered files and their annotations.

[assignee]: ../reference/schemas.md#project.assignee
[bucket_name]: ../reference/schemas.md#bucket.bucket_name
[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[contribute-py-options]: send-a-batch.md#upload-and-submit-the-batch
[contributor_id]: ../reference/schemas.md#bucket.contributor_id
[download]: ../reference/schemas.md#acl.download
[edit_delete]: ../reference/schemas.md#acl.edit_delete
[generate]: https://github.com/Sage-Bionetworks/rddc-sidecar#usage
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[notify]: ../reference/schemas.md#project.notify
[pat]: ../reference/glossary.md#personal-access-token
[pinned-commit]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py
[project_acl]: ../reference/schemas.md#project.project_acl
[rddc-sidecar-fields]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[report]: ../reference/glossary.md#report
[report_acl]: ../reference/schemas.md#project.report_acl
[source_id]: ../reference/schemas.md#bucket.source_id
[sts]: ../reference/glossary.md#sts-folder
[sts_acl]: ../reference/schemas.md#project.sts_acl
[submissions]: ../reference/glossary.md#submissions-folder
[token-env]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-environment-variable
[upload-credentials]: ../reference/glossary.md#upload-credentials
[upload-task]: ../reference/glossary.md#upload-task
[view]: ../reference/schemas.md#acl.view
