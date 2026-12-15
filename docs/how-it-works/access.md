# Storage and access

The data stays in the provider's bucket, and Synapse holds files that point at it.
Access to both is set in config.
`pulumi up` applies the bucket's.
Each apply of the project's template applies the project's, as the bucket's [service account](../reference/glossary.md#service-account) or, in the [executor design](index.md#the-executor-design), its [data manager](../reference/glossary.md#data-manager) ([AWS and Synapse are set up separately](index.md#aws-and-synapse-are-set-up-separately)).

| Guarantee | Mechanism | Set by |
|---|---|---|
| [Uploading, submitting and reading are separate grants](#uploading-submitting-and-reading-are-separate-grants) | [Upload credentials](../reference/glossary.md#upload-credentials) come from the [`sts`](../reference/glossary.md#sts-folder) folder's sharing settings, a submission from the [Upload Task](../reference/glossary.md#upload-task)'s assignee, and reading from the project's sharing settings. | [`sts_acl`](../reference/schemas.md#project.sts_acl), [`assignee`](../reference/schemas.md#project.assignee) and [`project_acl`](../reference/schemas.md#project.project_acl) |
| [Sharing matches config, and nothing else](#sharing-matches-config) | Each apply makes every sharing setting exactly the template's, and removes every principal that config does not list, except the service account or data manager that sets the project up. | [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl), [`report_acl`](../reference/schemas.md#project.report_acl) and [`assignee`](../reference/schemas.md#project.assignee) |
| [An upload never reads, deletes or replaces an object](#what-the-bucket-allows-an-upload) | Three deny statements of the [bucket policy](#what-the-bucket-allows-an-upload) | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| [The bucket's files are reached only through their entities](#protected-storage) | In the executor design, the project's storage location on the bucket requires entity authorization, and the `submissions` and `intake-reports` folders upload to Synapse's own storage. | [`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) |
| [A sidecar submitted again cannot change its batch](#a-sidecar-may-be-submitted-again) | [Prepare](run.md#prepare) compares the [sidecar](../reference/glossary.md#sidecar) with the one that its folder's files were registered from. | the files' provenance in Synapse |
| [The executor acts only for the data manager, on one run](#the-data-manager-is-the-boundary) | Each run's own token, in a secret of that run, and a run accepted only for a project, storage location and sidecar of its data manager's | [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id) |
| [The executors never read a data file](#the-executors-own-access) | No function's role allows the read. | [`intake_functions`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |

## Uploading, submitting and reading are separate grants

| Grant | Set by | Gives |
|---|---|---|
| [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the project's [`sts`](../reference/glossary.md#sts-folder) folder | the project's [`sts_acl`](../reference/schemas.md#project.sts_acl) | [upload credentials](../reference/glossary.md#upload-credentials) for the bucket |
| The [Upload Task](../reference/glossary.md#upload-task)'s assignee | the project's [`assignee`](../reference/schemas.md#project.assignee) | a submission to the task, which starts a run, and READ, CREATE and UPDATE on the [`submissions`](../reference/glossary.md#submissions-folder) folder, where Synapse stores the batch's sidecar as its submitter |
| [`view`](../reference/schemas.md#acl.view) on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the files' names and annotations, the reports' names, and the runs |
| [`download`](../reference/schemas.md#acl.download) or higher on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the files' content and the reports' |
| [`download`](../reference/schemas.md#acl.download) on the [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder | the project's [`report_acl`](../reference/schemas.md#project.report_acl) | the reports, and not the files' content |

A contributor who uploads, submits, watches the run and reads the report needs [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the [`sts`](../reference/glossary.md#sts-folder) folder, to be the Upload Task's assignee, [`view`](../reference/schemas.md#acl.view) on the project, and [`download`](../reference/schemas.md#acl.download) on the reports from [`project_acl`](../reference/schemas.md#project.project_acl) or [`report_acl`](../reference/schemas.md#project.report_acl) ([Preconditions](../contribute/index.md#preconditions)).
No contributor needs more than [`view`](../reference/schemas.md#acl.view) or [`download`](../reference/schemas.md#acl.download) on the project itself.
With no [`sts_acl`](../reference/schemas.md#project.sts_acl), only the project's service account or data manager can get upload credentials.

### Sharing matches config

Each apply makes the project's and its folders' [sharing settings](../reference/glossary.md#sharing-settings) match config exactly, with an exclusive ACL of the project's [synapseformation template](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py).
Each team or user gets exactly its listed level.
Anyone else, whether shared by hand or through public access, is removed, and only the service account or data manager that set the project up keeps the administrator access it created the project with.

Besides the [`sts`](../reference/glossary.md#sts-folder) folder, two folders of a data manager's project, in the executor design, have sharing settings of their own:

- **The [`submissions`](../reference/glossary.md#submissions-folder) folder** has the project's sharing settings unless its [`assignee`](../reference/schemas.md#project.assignee) is someone other than the data manager. Then the folder has its own: [`project_acl`](../reference/schemas.md#project.project_acl)'s, so no one the project is shared with loses access, with READ, CREATE and UPDATE added to whatever the assignee has there. Synapse checks those when it stores a submitted sidecar as its submitter: READ to find the sidecar's file by name and read it back, CREATE for its first submission and UPDATE for each version after. Submitting takes no project-wide grant.
- **The [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder** has the project's sharing settings unless the project has a [`report_acl`](../reference/schemas.md#project.report_acl), or an [`assignee`](../reference/schemas.md#project.assignee) other than the data manager. Then the folder has its own, which hold the project's [`project_acl`](../reference/schemas.md#project.project_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) together, with [`download`](../reference/schemas.md#acl.download) for that assignee, who reads its runs' reports there; a principal at two levels gets the higher.

!!! note "A change in Synapse's sharing dialog does not last"
    Each apply refreshes the project first, so it puts back any sharing change made in Synapse.
    A lasting change goes in [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl), [`report_acl`](../reference/schemas.md#project.report_acl) or [`assignee`](../reference/schemas.md#project.assignee).

## Why there is an `sts` folder

Synapse's rules for [STS credentials](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) shape the project:

- **Only on a folder.** Synapse issues STS credentials for a [storage location](../reference/glossary.md#storage-location) only on a folder, never on a project.
- **An empty folder of its own.** The folder must be empty when STS is turned on, and may have no other storage location.
- **No moving out.** Files in the folder cannot be moved to a folder with another storage location.
- **Read-write needs the edit and delete level.** Synapse issues read-write credentials only to a principal with [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the folder, which is why upload access is that level.

The [`sts`](../reference/glossary.md#sts-folder) folder only issues credentials, and is shared on its own by [`sts_acl`](../reference/schemas.md#project.sts_acl), apart from the project.
The project's only upload destination is a second storage location on the same bucket, without STS.
In the executor design, the files a run registers live in the project's `data` folder, on that location, and each registered file's Synapse path under `data` is its S3 key.

??? note "A file moved in Synapse"
    Outside the [`sts`](../reference/glossary.md#sts-folder) folder, Synapse lets a registered file be moved.
    A run finds each file at its S3 key's path, though, so the next run of the batch does not find a moved file, and registers the object again at that path.

## The bucket's files are reached only through their entities { #protected-storage }

In the executor design, the storage location of a data manager's project on the bucket requires entity authorization from the first apply, so Synapse protects every file on the bucket, the `sts` folder's location's included:

- **Only through its FileEntity.** Synapse serves a file only through the one FileEntity whose data file it is, to a caller that entity lets download it, so the file's creator and Synapse's administrators meet the same access requirements as anyone.
- **Nowhere else.** A file on the bucket can't be a RecordSet's data file, a wiki attachment, a message body or a table cell, can't be copied, and Synapse reads none of it for a caller.
- **Sidecars and reports in Synapse's own storage.** So the [`submissions`](../reference/glossary.md#submissions-folder) and [`intake-reports`](../reference/glossary.md#intake-reports-folder) folders upload to Synapse's own storage, location `1`: Synapse reads each submitted sidecar to check it, and keeps each report as a RecordSet.

## What the bucket allows an upload

Synapse issues [upload credentials](../reference/glossary.md#upload-credentials) for the whole bucket, with read, list, write and delete.
The bucket policy of [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) narrows what those STS sessions may do to what uploading needs.
A Synapse STS session is a principal of one of Synapse's AWS accounts, [`SYNAPSE.aws_account_ids`](../reference/schemas.md#awsconfig.synapse.aws_account_ids), whose [`aws:userid`](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_condition-keys.html#condition-keys-userid) matches [`*:sts-*`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py).

| An upload may | Allowed | Statement |
|---|---|---|
| List the bucket | Yes | [`ReadAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Create an object where no object is, with [`If-None-Match: *`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) | Yes | [`WriteAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Replace an object | No | [`DenyStsOverwrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Read any object, or its metadata | No | [`DenyStsRead`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Delete any object or object version | No | [`DenyStsDelete`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Write or delete an [`owner.txt`](../reference/glossary.md#owner-txt) | No, nor may any of Synapse's AWS accounts | [`DenySynapseOwnerFileWrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |

With [`If-None-Match: *`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), S3 refuses a write to a key that already holds an object.
[`WriteAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), [`DenyStsOverwrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), [`DenyStsRead`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) and [`DenyStsDelete`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) together make upload credentials write-only and append-only ([An accepted batch does not change](run.md#an-accepted-batch-does-not-change)).

??? note "Why every write also carries an ACL"
    Synapse's own STS session policy requires the [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL on every write, and denies a write without it.
    The ACL changes nothing on these buckets, where the bucket owner owns every object, but no bucket setting can supply it on the writer's behalf.
    [Uploading with other tools](../contribute/upload-with-other-tools.md#what-every-write-needs) gives both settings for each tool.

??? note "Why no upload may write an `owner.txt`"
    An STS session that could write `<prefix>/owner.txt` naming its own user could make its own storage location on that prefix, and register, and so download, any key in the bucket.

### A sidecar may be submitted again

A sidecar never goes to the bucket: Synapse stores each submission as a new version of a file in the project's [`submissions`](../reference/glossary.md#submissions-folder) folder.
So the same sidecar can be submitted again to resume its batch ([Sending a batch again](run.md#sending-a-batch-again)).
Each file that a run registers is generated by the run's provenance activity, which used the submitted sidecar's version. [Prepare](run.md#prepare) reads that sidecar's MD5 from the provenance of a file under the batch's folder, and rejects a sidecar with other bytes, so a submission cannot change a batch either. A rejected sidecar registers nothing, so it claims no folder.

## The data manager is the boundary

In the executor design, each bucket names its data manager, [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id): the Synapse user whose consent the executors act on, in the place of a service account.
Synapse invokes an executor for one run, and the executor acts for the data manager on that run only.

- **Certified.** The data manager must be a [certified](../reference/glossary.md#certified-user) Synapse user, since an uncertified user can create a project but not the [`sts`](../reference/glossary.md#sts-folder) folder or any file.
- **The creator of the project.** The apply executor creates each project, its storage locations and its folders acting for the data manager, and [`owner.txt`](../reference/glossary.md#owner-txt) always lists the data manager.
- **The run-as user of the Upload Task.** The data manager saves the project's Upload Task with their own credentials ([`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py)), so every intake run acts for them.
- **Only their own projects.** [Prepare](run.md#the-project-comes-from-the-upload-task) refuses a run whose project the data manager did not create, whose storage location is not theirs, or whose sidecar is outside the task's [`submissions`](../reference/glossary.md#submissions-folder) folder. The apply executor creates a project and never adopts one.
- **One run's token, in one secret.** [Invoke](run.md#what-starts-a-run) writes each run's tokens to a secret of that run, encrypted with the stack's token key. Only that executor's functions, and Cleanup, can read it, and Cleanup deletes it once the run's execution stops.

- **Why.** Only a [storage location](../reference/glossary.md#storage-location)'s creator may create file handles in it, so the user who sets up a project must be the one whose runs register its files.
- **Cost.** Synapse records the data manager as each file's creator. Each file's [`submittedBy`](../reference/schemas.md#fileannotations.submittedby) annotation names the contributor who submitted it.

## The executors' own access

Each Lambda function's role allows only what its stage does ([`intake_functions`, `apply_function`, `front_doors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py)).

| Function | Provider buckets | Run tokens |
|---|---|---|
| [Invoke](run.md#what-starts-a-run) | No permission | Creates each run's secret, and reads its executors' client secrets |
| [Prepare](run.md#prepare) | Lists them and their object versions, and reads no object | Reads its own runs' |
| [ResolveStorage](run.md#resolvestorage), [Sync](run.md#syncfiles), [Finalize](run.md#finalize) | No permission | Read their own runs' |
| [Cleanup](run.md#cleanup) | No permission | Reads and deletes any run's |
| The apply executor | No permission | Reads its own runs', and writes only the Synapse half of the Pulumi state |
| The [run explorer](observability.md#the-dashboard) | No permission | No. The explorer only reads the runs' records in AWS. |

Each file's MD5 comes from the sidecar and its size from Prepare's listing of the folder ([Files that point at the bucket](synapse.md#files-that-point-at-the-bucket)), so Sync registers each file without access to the data.

- **Why.** Reading a file takes time in proportion to its size, and a Lambda invocation has at most 15 minutes ([Limits](index.md#limits)). Without the read, registering a 5 TB file costs the same as registering a 1 KB file, and no role of the executors needs access to the data.
- **Cost.** Nothing compares the bytes with the declared MD5, so every report row's [`checksumVerification`](../reference/schemas.md#reportrow.checksumverification) is [`UNVERIFIED`](../reference/schemas.md#reportrow.checksumverification) ([What no run checks](../contribute/checks.md#what-no-run-checks)). The MD5 stays on each Synapse file handle, where a later check can use it.

## Encryption and transport

Every bucket of the stack, the provider buckets, the [results bucket](../reference/glossary.md#results-bucket) and the replica included:

- **encrypts at rest** with S3-managed keys ([SSE-S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingServerSideEncryption.html));
- **denies any request without TLS;**
- **blocks public access,** and leaves the ownership of every object to the bucket owner;
- **is versioned and replicated** to the replica bucket in another region, but the [audit bucket](../reference/glossary.md#audit-bucket).

The audit bucket is the one exception: S3 replicates an Object Lock bucket only to another Object Lock bucket, so it locks each log file instead ([The audit trail](observability.md#the-audit-trail)).
A compliance check that every bucket replicates, such as Vanta's, may flag it.

The run token secrets are encrypted with the stack's own KMS key, which rotates yearly.
The submitted sidecars and the batch reports are not in the provider bucket at all, but in Synapse's own storage ([The bucket's files are reached only through their entities](#protected-storage)).
