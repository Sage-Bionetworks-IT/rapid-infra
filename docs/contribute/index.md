# Before you start

A batch goes straight into your provider's bucket, with [upload credentials][upload-credentials] that Synapse issues from the project's [`sts`][sts] folder.
The batch's [sidecar][sidecar], uploaded last, indexes the batch into the project.
This page lists what you need before the first upload, the values every batch takes from your provider's setup, and the rules that every batch follows.

## Preconditions { #preconditions }

| Precondition | Comes from | How to check it |
|---|---|---|
| Your provider is set up: its bucket, and its Synapse project with the [`sts`][sts] folder | A bucket entry and a project entry in config, deployed as [Adding a provider](../develop/add-a-provider.md) describes | The [`sts`][sts] folder opens in Synapse. |
| Upload access: [`edit_delete`][edit_delete] on the [`sts`][sts] folder | The project's [`sts_acl`][sts_acl] | The [`sts`][sts] folder's sharing settings give you, or a team you are in, **Can edit and delete**: the only level at which Synapse issues [upload credentials][upload-credentials]. |
| A Synapse [personal access token][pat] | Your Synapse account's personal access tokens | [synapseclient][synapseclient] signs in with it, from [`SYNAPSE_AUTH_TOKEN`][token-env]. |
| The tools: Python 3 with [synapseclient][synapseclient], which gets the credentials, and an S3 client, [boto3][boto3] or [AWS CLI v2][aws-cli] | [`tools/requirements.txt`][requirements] | `python -c "import synapseclient, boto3"` prints nothing, or `aws --version` prints a version 2. |
| [rddc-sidecar][rddc-sidecar] v0.1.0, which writes and checks the batch's sidecar | Its [release][rddc-sidecar-release]'s build for your machine | `rddc-sidecar --version` prints `rddc-sidecar 0.1.0`. |

## Your values { #your-values }

[Uploading a batch](upload-with-other-tools.md) takes these values.

| Value | Where it is | In the examples |
|---|---|---|
| The bucket, its [`bucket_name`][bucket_name] | Your bucket's entry in [`config/aws/<env>.yaml`][config-aws] | `rapid-dev-provider-example` |
| The [`sts`][sts] folder's Synapse ID | The folder's page in Synapse | `syn123` |
| Your RDDC source and contributor, which every sidecar names | Your bucket's [`source_id`][source_id] and [`contributor_id`][contributor_id] | `example-source`, `example-contributor` |
| The batch's folder in the bucket, [`<sourceId>/<batchId>/`][rddc-batch] | Your `source_id`, and the batch's `batchId`, which no other batch of the source has | `example-source/batch-01/` |
| The batch's [sidecar][sidecar], `_sidecar.json` | What `rddc-sidecar generate` writes at the root of the batch's local folder, with those values and the bucket's name | `rddc-sidecar generate ./batch-01 --source-id example-source --contributor-id example-contributor --bucket rapid-dev-provider-example --prefix '{sourceId}/{batchId}/' --batch-id batch-01 ...` |

## Rules for every batch { #rules-for-every-batch }

| Rule | Details |
|---|---|
| [Upload credentials][upload-credentials] create objects, and never read, overwrite or delete one. | [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) |
| The [sidecar][sidecar] goes last, since its arrival indexes the files it lists, and the bucket refuses a second sidecar at the same key. | [Write the sidecar last](upload-with-other-tools.md#write-the-sidecar-last) |
| A sidecar with an issue indexes no file: it must pass `rddc-sidecar validate`, name your source and contributor, be in its batch's folder, and give each folder and file a name that Synapse allows. A corrected batch goes up under a new `batchId`. | [What a run does](../how-it-works/sync.md#what-a-run-does) |
| A file that the sidecar does not list, or whose size differs from the sidecar's, is not indexed, and the batch's report says so. | [The report and the message](../how-it-works/sync.md#the-report-and-the-message) |
| Each run's report is the RecordSet `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder, which [`report_acl`](../reference/schemas.md#project.report_acl) can share without the files, and the project's [`notify`](../reference/schemas.md#project.notify) lists get a message about each run. | [The report and the message](../how-it-works/sync.md#the-report-and-the-message) |
| No file but the batch's own sidecar is named `_sidecar.json`, since each `_sidecar.json` that arrives starts a run of its folder. | [Write the sidecar last](upload-with-other-tools.md#write-the-sidecar-last) |
| One upload writes a batch at a time: a file that another upload adds once the sidecar is in the bucket is never indexed. | [Write the sidecar last](upload-with-other-tools.md#write-the-sidecar-last) |
| A file in the bucket never changes, so a corrected file goes up in a new batch, under a new `batchId`. | [What every write needs](upload-with-other-tools.md#what-every-write-needs) |
| Every folder and file name is visible to everyone with upload credentials for the bucket, since the credentials list every key in it. | [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) |
| Every indexed file is visible to everyone who can view the project, and its content to everyone who can download from it. | [Uploading and reading are separate grants](../how-it-works/access.md#uploading-and-reading-are-separate-grants) |
| Sharing comes from config, so a change made in Synapse lasts only until the next deploy. | [Sharing matches config](../how-it-works/access.md#sharing-matches-config) |

## Next

[Uploading a batch](upload-with-other-tools.md): get the credentials, then upload the batch's files and its sidecar with [`tools/contribute.py`][contribute.py], boto3 or the AWS CLI.

[aws-cli]: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
[boto3]: https://boto3.amazonaws.com/v1/documentation/api/latest/index.html
[bucket_name]: ../reference/schemas.md#bucket.bucket_name
[config-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws
[contribute.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[contributor_id]: ../reference/schemas.md#bucket.contributor_id
[edit_delete]: ../reference/schemas.md#acl.edit_delete
[pat]: https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)
[rddc-batch]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[rddc-sidecar]: https://github.com/Sage-Bionetworks/rddc-sidecar
[rddc-sidecar-release]: https://github.com/Sage-Bionetworks/rddc-sidecar/releases/tag/v0.1.0
[requirements]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/requirements.txt
[sidecar]: ../reference/glossary.md#sidecar
[source_id]: ../reference/schemas.md#bucket.source_id
[sts]: ../reference/glossary.md#sts-folder
[sts_acl]: ../reference/schemas.md#project.sts_acl
[synapseclient]: https://python-docs.synapse.org/en/stable/
[token-env]: https://python-docs.synapse.org/en/stable/tutorials/authentication/#use-environment-variable
[upload-credentials]: ../reference/glossary.md#upload-credentials
