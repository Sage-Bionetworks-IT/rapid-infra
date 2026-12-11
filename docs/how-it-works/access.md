# Storage and access

The data stays in the provider's bucket, and Synapse holds files that point at it. Access to both is set in config, and applied by the deploy and the [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py).

| Guarantee | Mechanism | Set by |
|---|---|---|
| [Uploading and reading are separate grants](#uploading-and-reading-are-separate-grants) | [Upload credentials](../reference/glossary.md#upload-credentials) come from the [`sts`](../reference/glossary.md#sts-folder) folder's sharing settings, and reading from the project's. | [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`project_acl`](../reference/schemas.md#project.project_acl) |
| [Sharing matches config, and nothing else](#sharing-matches-config) | The [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) removes every principal that config does not list, except the [service account](../reference/glossary.md#service-account). | [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) |
| [An upload never reads, deletes or replaces a data file](#what-the-bucket-allows-an-upload) | Three deny statements of the [bucket policy](#what-the-bucket-allows-an-upload) | the [bucket stack](../reference/glossary.md#bucket-stack) |
| [A sidecar sent again cannot change its batch](#a-sidecar-may-be-sent-again) | [Prepare](run.md#prepare) compares the [sidecar](../reference/glossary.md#sidecar) with the first version S3 kept. | the [bucket stack](../reference/glossary.md#bucket-stack), which turns on versioning |
| [The pipeline writes only to its service account's projects](#the-service-account-is-the-boundary) | The setup script and the pipeline act only on projects that the bucket's service account created. | [`service_account_id`](../reference/schemas.md#bucket.service_account_id) |
| [The pipeline never reads a data file](#the-pipelines-own-access) | No function's role allows the read. | the [pipeline stack](../reference/glossary.md#pipeline-stack) |

## Uploading and reading are separate grants

| Grant | Set by | Gives |
|---|---|---|
| [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the project's [`sts`](../reference/glossary.md#sts-folder) folder | the project's [`sts_acl`](../reference/schemas.md#project.sts_acl) | [upload credentials](../reference/glossary.md#upload-credentials) for the bucket |
| [`view`](../reference/schemas.md#acl.view) on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the files' names and annotations, and the reports' names |
| [`download`](../reference/schemas.md#acl.download) or higher on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the files' content and the reports' |
| [`download`](../reference/schemas.md#acl.download) on the [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder | the project's [`report_acl`](../reference/schemas.md#project.report_acl) | the reports, and not the files' content |

An uploader who also opens the project and reads the reports needs [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the [`sts`](../reference/glossary.md#sts-folder) folder, [`view`](../reference/schemas.md#acl.view) on the project, and [`download`](../reference/schemas.md#acl.download) on the reports from [`project_acl`](../reference/schemas.md#project.project_acl) or [`report_acl`](../reference/schemas.md#project.report_acl). With no [`sts_acl`](../reference/schemas.md#project.sts_acl), only the [service account](../reference/glossary.md#service-account) can get upload credentials.

### Sharing matches config

The [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) makes each [sharing settings](../reference/glossary.md#sharing-settings) match config exactly ([`ensure_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py)). Each team or user gets exactly its listed level. Anyone else, whether shared by hand or through public access, is removed, and only the service account's own access is left alone.

The [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder has the project's sharing settings unless the project has a [`report_acl`](../reference/schemas.md#project.report_acl). With one, the folder has its own, which hold the project's [`project_acl`](../reference/schemas.md#project.project_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) together, a principal in both at the higher level ([`report_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py)). Without one, the setup removes any sharing settings of the folder's own.

!!! note "A change in Synapse's sharing dialog does not last"
    The next setup, which runs after every deploy, undoes any sharing change made in Synapse. A lasting change goes in [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) or [`report_acl`](../reference/schemas.md#project.report_acl).

## Why there is an `sts` folder

Synapse's rules for [STS credentials](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) shape the project:

- **Only on a folder.** Synapse issues STS credentials for a [storage location](../reference/glossary.md#storage-location) only on a folder, never on a project.
- **An empty folder of its own.** The folder must be empty when STS is turned on, and may have no other storage location.
- **No moving out.** Files in the folder cannot be moved to a folder with another storage location.
- **Read-write needs the edit and delete level.** Synapse issues read-write credentials only to a principal with [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the folder, which is why upload access is that level.

The [`sts`](../reference/glossary.md#sts-folder) folder only issues credentials, and is shared on its own by [`sts_acl`](../reference/schemas.md#project.sts_acl), apart from the project. The files a run registers live elsewhere in the project, on a second storage location on the same bucket without STS ([`resolve_storage_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)). Each registered file's Synapse path is its S3 key.

??? note "A file moved in Synapse"
    Outside the [`sts`](../reference/glossary.md#sts-folder) folder, Synapse lets a registered file be moved. A run finds each file at its S3 key's path, though, so the next run of the batch does not find a moved file, and registers the object again at that path.

## What the bucket allows an upload

Synapse issues [upload credentials](../reference/glossary.md#upload-credentials) for the whole bucket, with read, list, write and delete. The [bucket policy](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) narrows what those STS sessions may do to what uploading needs ([`SynapseBucketStack`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py)). A Synapse STS session is a principal of Synapse's AWS account whose [`aws:userid`](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_condition-keys.html#condition-keys-userid) matches [`*:sts-*`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py).

| An upload may | Allowed | Statement |
|---|---|---|
| List the bucket | Yes | [`ReadAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) |
| Create an object where no object is, with [`If-None-Match: *`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) | Yes | [`WriteAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) |
| Replace an object | Only a key ending in [`_sidecar.json`](../reference/glossary.md#sidecar) | [`DenyStsOverwrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) |
| Read any object, or its metadata | No | [`DenyStsRead`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) |
| Delete any object or object version | No | [`DenyStsDelete`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) |
| Write or delete an [`owner.txt`](../reference/glossary.md#owner-txt) | No, nor may any of Synapse's AWS account | [`DenySynapseOwnerFileWrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) |

With [`If-None-Match: *`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), S3 refuses a write to a key that already holds an object. [`WriteAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py), [`DenyStsOverwrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py), [`DenyStsRead`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) and [`DenyStsDelete`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) together make upload credentials write-only and append-only for data files ([A received batch does not change](run.md#a-received-batch-does-not-change)).

??? note "Why every write also carries an ACL"
    Synapse's own STS session policy requires the [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL on every write, and denies a write without it. The ACL changes nothing on these buckets, where the bucket owner owns every object, but no bucket setting can supply it on the writer's behalf. [Uploading with other tools](../contribute/upload-with-other-tools.md#what-every-write-needs) gives both settings for each tool.

### A sidecar may be sent again

A sidecar is exempt from [`DenyStsOverwrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) so that the same sidecar can be sent again to resume its batch ([Sending a batch again](run.md#sending-a-batch-again)). [Prepare](run.md#prepare) rejects a sidecar whose bytes differ from the first version S3 kept at its key, so the exemption cannot change a batch either.

## The service account is the boundary

Each bucket names the Synapse user that the pipeline acts as for it, its [`service_account_id`](../reference/schemas.md#bucket.service_account_id).

- **Certified.** The account must be a [certified](../reference/glossary.md#certified-user) Synapse user, since an uncertified user can create a project but not the [`sts`](../reference/glossary.md#sts-folder) folder or any file.
- **The creator of the project.** The [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) creates each project, its storage locations and its folders as the [service account](../reference/glossary.md#service-account), and the pipeline logs in as the same account.
- **Only its own projects.** A project of the configured name that the service account did not create is neither set up nor written to ([`ensure_project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py), [`resolve_storage`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/indexer.py)).
- **A token three functions can read.** The account's [personal access token](../reference/glossary.md#personal-access-token) is in a [Secrets Manager secret](../develop/deploy.md#rotate-a-service-accounts-token) of the [pipeline stack](../reference/glossary.md#pipeline-stack), which the deploy sets from the CI environment's secret. Only the [ResolveStorage](run.md#resolvestorage), [Sync](run.md#syncfiles) and [Finalize](run.md#finalize) functions may read it.

One account can serve many buckets, and the buckets that share an account form a data group.

- **Why.** Only a [storage location](../reference/glossary.md#storage-location)'s creator may create file handles in it, so the account that sets up a project must be the one that registers its files. Refusing every other project keeps an account's runs inside its own data group's projects.
- **Cost.** Synapse records the account, not a person, as each file's creator. Each file's [`submittedBy`](../reference/schemas.md#fileannotations.submittedby) annotation names the uploader.

## The pipeline's own access

Each Lambda function's role allows only what its stage does ([`src/sync_pipeline_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py)).

| Function | Provider buckets | Synapse token |
|---|---|---|
| [Prepare](run.md#prepare) | Lists them, and reads only keys ending in [`_sidecar.json`](../reference/glossary.md#sidecar). | No |
| [ResolveStorage](run.md#resolvestorage), [Sync](run.md#syncfiles), [Finalize](run.md#finalize) | No permission | Yes |
| [WaitForSubmitter](run.md#waitforsubmitter), the [recorder](run.md#waitforsubmitter) | No permission | No |
| The [run explorer](observability.md#the-dashboard) | No permission | No. The explorer only reads the run's records in AWS. |

Each file's MD5 comes from the sidecar and its size from Prepare's listing of the folder ([Files that point at the bucket](synapse.md#files-that-point-at-the-bucket)), so Sync registers each file without access to the data.

- **Why.** Reading a file takes time in proportion to its size, and a Lambda invocation has at most 15 minutes ([Limits](index.md#limits)). Without the read, registering a 5 TB file costs the same as registering a 1 KB file, and no role of the pipeline needs access to the data.
- **Cost.** Nothing compares the bytes with the declared MD5, so every report row's [`checksumVerification`](../reference/schemas.md#reportrow.checksumverification) is [`UNVERIFIED`](../reference/schemas.md#reportrow.checksumverification) ([What no run checks](../contribute/checks.md#what-no-run-checks)). The MD5 stays on each Synapse file handle, where a later check can use it.

## Encryption and transport

Every bucket of both stacks, the [provider buckets](../reference/glossary.md#provider) and the [results bucket](../reference/glossary.md#results-bucket) included:

- **encrypts at rest** with S3-managed keys ([SSE-S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingServerSideEncryption.html));
- **denies any request without TLS;**
- **blocks public access,** and leaves the ownership of every object to the bucket owner.

The batch reports are not in the provider bucket at all, but in Synapse's own storage ([The report](synapse.md#the-report)).
