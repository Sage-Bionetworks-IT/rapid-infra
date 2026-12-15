# Storage and access

The data stays in the provider's bucket.
Access to the bucket is its bucket policy, which [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) applies.
Access to the project is its sharing settings, which each apply of the project's template sets, as the bucket's [service account](../reference/glossary.md#service-account) ([AWS and Synapse are set up separately](index.md#aws-and-synapse-are-set-up-separately)).

| Guarantee | Mechanism | Set by |
|---|---|---|
| [Uploading and reading are separate grants](#uploading-and-reading-are-separate-grants) | [Upload credentials](../reference/glossary.md#upload-credentials) come from the [`sts`](../reference/glossary.md#sts-folder) folder's sharing settings, and reading from the project's. | [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`project_acl`](../reference/schemas.md#project.project_acl) |
| [Sharing matches config, and nothing else](#sharing-matches-config) | Each apply makes every sharing setting exactly the template's, and removes every principal that config does not list, except the service account. | [`project_acl`](../reference/schemas.md#project.project_acl) and [`sts_acl`](../reference/schemas.md#project.sts_acl) |
| [An upload never reads, deletes or replaces an object](#what-the-bucket-allows-an-upload) | Three deny statements of the bucket policy | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| [Only the service account registers an object already in the bucket](#the-service-account-sets-the-project-up) | The service account creates both of the bucket's storage locations, and only a location's creator may register an object already in it. | [`service_account_id`](../reference/schemas.md#bucket.service_account_id) |
| [Every read and write is recorded](#the-audit-trail) | A CloudTrail trail of the buckets' S3 data events, in an Object Lock bucket | [`AUDIT`](../reference/schemas.md#awsconfig.audit) |

## Uploading and reading are separate grants

| Grant | Set by | Gives |
|---|---|---|
| [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the project's [`sts`](../reference/glossary.md#sts-folder) folder | the project's [`sts_acl`](../reference/schemas.md#project.sts_acl) | [upload credentials](../reference/glossary.md#upload-credentials) for the bucket |
| [`view`](../reference/schemas.md#acl.view) on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the project, and the names of its folders and files |
| [`download`](../reference/schemas.md#acl.download) or higher on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the content of any file in the project |
| [`edit`](../reference/schemas.md#acl.edit) or higher on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | uploads of new files through Synapse, which stores them in the bucket |

A contributor who only uploads needs [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the [`sts`](../reference/glossary.md#sts-folder) folder, and nothing on the project itself ([Before you start](../contribute/index.md)).
With no [`sts_acl`](../reference/schemas.md#project.sts_acl), only the project's service account can get upload credentials.

### Sharing matches config

Each apply makes the project's and the [`sts`](../reference/glossary.md#sts-folder) folder's [sharing settings](../reference/glossary.md#sharing-settings) match config exactly, with an exclusive ACL of the project's [synapseformation template](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py).
Each team or user gets exactly its listed level.
Anyone else, whether shared by hand or through public access, is removed.
Only the service account keeps the administrator access it created the project with.

!!! note "A change in Synapse's sharing dialog does not last"
    Each apply refreshes the project first, so it puts back any sharing change made in Synapse.
    A lasting change goes in [`project_acl`](../reference/schemas.md#project.project_acl) or [`sts_acl`](../reference/schemas.md#project.sts_acl).

## Why there is an `sts` folder

Synapse's rules for [STS credentials](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) shape the project:

- **Only on a folder.** Synapse issues STS credentials for a [storage location](../reference/glossary.md#storage-location) only on a folder, never on a project.
- **An empty folder of its own.** The folder must be empty when STS is turned on, and may have no other storage location.
- **No moving out.** Files in the folder cannot be moved to a folder with another storage location.
- **Read-write needs the edit and delete level.** Synapse issues read-write credentials only to a principal with [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the folder, which is why upload access is that level.

The [`sts`](../reference/glossary.md#sts-folder) folder only issues credentials, and is shared on its own by [`sts_acl`](../reference/schemas.md#project.sts_acl), apart from the project.
The project's only upload destination is a second storage location on the same bucket, without STS.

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
Together, [`WriteAccess`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), [`DenyStsOverwrite`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), [`DenyStsRead`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) and [`DenyStsDelete`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) make upload credentials write-only and append-only.
An upload session can still list every key in the bucket.

??? note "Why every write also carries an ACL"
    Synapse's own STS session policy requires the [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL on every write, and denies a write without it.
    The ACL changes nothing on these buckets, where the bucket owner owns every object, but no bucket setting can supply it on the writer's behalf.
    [Uploading a batch](../contribute/upload-with-other-tools.md) gives both settings for each tool.

??? note "Why no upload may write an `owner.txt`"
    An STS session that could write `<prefix>/owner.txt` naming its own user could make its own storage location on that prefix, and register, and so download, any key in the bucket.

## The service account sets the project up

Each bucket names its [service account](../reference/glossary.md#service-account), [`service_account_id`](../reference/schemas.md#bucket.service_account_id): the Synapse user that each apply of the project's template acts as.

- **Certified.** The service account must be a [certified](../reference/glossary.md#certified-user) Synapse user, since an uncertified user can create a project but not the [`sts`](../reference/glossary.md#sts-folder) folder or any file.
- **The creator of the project.** Each apply creates the project, its storage locations and the `sts` folder as the service account, and [`owner.txt`](../reference/glossary.md#owner-txt) always lists the service account.
- **The only user who registers an object already in the bucket.** Synapse lets only an external storage location's creator create a file handle for an object already in it. A user with [`edit`](../reference/schemas.md#acl.edit) on the project can still upload a new file through Synapse.
- **Its token stays out of Pulumi.** [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) checks each token against its account before any apply, and masks each token in CI's log. [`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py) gives synapseformation the token for the apply only, never as a Pulumi input, config or output, and fails the deploy if a stack's state holds it.

## Encryption and transport

Every bucket of the stack, the provider buckets and the replica included:

- **encrypts at rest** with S3-managed keys ([SSE-S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingServerSideEncryption.html)), so Synapse's account signs uploads and downloads without a grant on this account's KMS keys;
- **denies any request without TLS;**
- **blocks public access,** and leaves the ownership of every object to the bucket owner;
- **is versioned and replicated** to the replica bucket in another region, except the [audit bucket](../reference/glossary.md#audit-bucket).

The audit bucket is the one exception: S3 replicates an Object Lock bucket only to another Object Lock bucket, so the audit bucket locks each log file instead ([The audit trail](#the-audit-trail)).
A compliance check that every bucket replicates, such as Vanta's, may flag it.

## The audit trail

The trail `rapid-<env>-audit` records every read and write of the objects of the provider buckets and the replica, their S3 data events, as CloudTrail log files in the [audit bucket](../reference/glossary.md#audit-bucket), `rapid-<env>-audit-<account>` ([`audit_trail`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py)).
The replica holds a copy of the provider buckets' objects in another region, so the trail records every region.
Each event names the object, the action, the time, and the principal with its account and source address, whether a contributor's upload credentials, Synapse or anyone else.

> **Note.** The audit bucket is a stand-in in the stack's own account.
> PSI-258 REQ-06 asks for these data events to be delivered to log-central, which IT-5276 tracks.

- **Locked.** Each log file is locked with S3 Object Lock in [`AUDIT.object_lock_mode`](../reference/schemas.md#audit.object_lock_mode) for [`AUDIT.retention_days`](../reference/schemas.md#audit.retention_days): 365 days by default, and 2,555 days, 7 years, in `prod`.
  A log file expires when its retention ends.
- **Only CloudTrail writes it, and no one bypasses its lock.** The audit bucket's policy denies every write but this trail's, under its `aws:SourceArn`, and denies `s3:BypassGovernanceRetention` and `s3:PutObjectRetention` to every principal, the account's administrators and the deploy role included.
  Undoing either takes changing the bucket's policy, which the next deploy puts back.
- **Governance mode, not compliance.** In [`GOVERNANCE`](../reference/schemas.md#audit.object_lock_mode.governance) mode, only that policy stops an early delete.
  [`COMPLIANCE`](../reference/schemas.md#audit.object_lock_mode.compliance) mode would stop even the account's root user, and cannot be undone for a file written in it, so every environment keeps `GOVERNANCE` ([Deploying](../develop/deploy.md#the-audit-trail)).
- **Validated.** CloudTrail writes a digest file each hour, so [`aws cloudtrail validate-logs`](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-cli.html) shows whether any log file was changed or deleted.
- **Data events only.** The trail records no management events, such as a change to a bucket's policy: the AWS organization's own trail is assumed to record those for every account.
- **Kept when the stack drops it.** The trail and its bucket are kept, not deleted, when the stack drops them or is destroyed.
