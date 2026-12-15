# Before you start

A batch goes straight into your provider's bucket, with [upload credentials][upload-credentials] that Synapse issues from the project's [`sts`][sts] folder.
This page lists what you need before the first upload, the values every batch takes from your provider's setup, and the rules that every batch follows.

## Preconditions { #preconditions }

| Precondition | Comes from | How to check it |
|---|---|---|
| Your provider is set up: its bucket, and its Synapse project with the [`sts`][sts] folder | A bucket entry and a project entry in config, deployed and applied, as [Adding a provider](../develop/add-a-provider.md) describes | The project opens in Synapse, with the [`sts`][sts] folder at its root. |
| Upload access: [`edit_delete`][edit_delete] on the [`sts`][sts] folder | The project's [`sts_acl`][sts_acl] | The [`sts`][sts] folder's sharing settings give you, or a team you are in, **Can edit and delete**: the only level at which Synapse issues [upload credentials][upload-credentials]. |
| A Synapse [personal access token][pat] | Your Synapse account's personal access tokens | [synapseclient](https://python-docs.synapse.org/en/stable/) logs in with it, from [`SYNAPSE_AUTH_TOKEN`][token-env]. |
| The tools: Python 3 with [synapseclient](https://python-docs.synapse.org/en/stable/), which gets the credentials, and an S3 client, [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) or [boto3](https://boto3.amazonaws.com/v1/documentation/api/latest/index.html) | `pip install synapseclient boto3` | `python -c "import synapseclient, boto3"` prints nothing, or `aws --version` prints a version 2. |

## Your values { #your-values }

[Uploading a batch](upload-with-other-tools.md) takes these values.

| Value | Where it is | In the examples |
|---|---|---|
| The bucket, its [`bucket_name`][bucket_name] | Your bucket's entry in [`config/aws/<env>.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) | `rapid-dev-provider-example` |
| The [`sts`][sts] folder's Synapse ID | The folder's page in Synapse | `syn123` |
| The batch's folder in the bucket, [`<sourceId>/<batchId>/`][rddc-batch] | The batch's RDDC `sourceId` and `batchId` | `example-source/batch-01/` |

## Rules for every batch { #rules-for-every-batch }

| Rule | Details |
|---|---|
| [Upload credentials][upload-credentials] create objects, and never read, overwrite or delete one. | [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) |
| A file in the bucket never changes, so a corrected file goes up in a new batch, under a new `batchId`. | [What every write needs](upload-with-other-tools.md#what-every-write-needs) |
| Every folder and file name is visible to everyone with upload credentials for the bucket, since the credentials list every key in it. | [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) |
| Sharing comes from config, so a change made in Synapse lasts only until the next apply. | [Sharing matches config](../how-it-works/access.md#sharing-matches-config) |

## Next

[Uploading a batch](upload-with-other-tools.md): get the credentials, then upload the batch's files with [`tools/contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py), the AWS CLI or boto3.

[bucket_name]: ../reference/schemas.md#bucket.bucket_name
[edit_delete]: ../reference/schemas.md#acl.edit_delete
[pat]: https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)
[rddc-batch]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[sts]: ../reference/glossary.md#sts-folder
[sts_acl]: ../reference/schemas.md#project.sts_acl
[token-env]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-environment-variable
[upload-credentials]: ../reference/glossary.md#upload-credentials
