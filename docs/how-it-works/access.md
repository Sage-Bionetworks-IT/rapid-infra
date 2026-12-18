# Storage and access

The data stays in the provider's bucket, and Synapse indexes each file there without copying it.
Access to the bucket is its bucket policy, which each apply sets ([`infra/modules/provider-bucket/bucket.tf`][bucket.tf]).
Access to the project is its sharing settings, which each apply of the bucket's Synapse project sets, as the bucket's [service account](../reference/glossary.md#service-account) ([Each bucket and its project](index.md#each-bucket-and-its-project)).

| Guarantee | Mechanism | Set by |
|---|---|---|
| [Uploading and reading are separate grants](#uploading-and-reading-are-separate-grants) | [Upload credentials](../reference/glossary.md#upload-credentials) come from the [`sts`](../reference/glossary.md#sts-folder) folder's sharing settings, and reading from the project's. | [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`project_acl`](../reference/schemas.md#project.project_acl) |
| [Sharing matches config, and nothing else](#sharing-matches-config) | Each apply makes every sharing setting exactly the config's, and removes every principal that config does not list, except the service account. | [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) |
| [An upload never reads, deletes or replaces an object](#what-the-bucket-allows-an-upload) | Three deny statements of the bucket policy | [`infra/modules/provider-bucket/bucket.tf`][bucket.tf] |
| [Only `owner.txt`'s principals register an object already in the bucket](#the-service-account-sets-the-project-up) | Only a principal in [`owner.txt`](../reference/glossary.md#owner-txt) may create a storage location on the bucket, only a location's creator may register an object already in it, and the sync pipeline signs in as the service account, the creator of both of the project's locations. | [`service_account_id`](../reference/schemas.md#bucket.service_account_id) and [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) |
| [Every read and write is recorded](#the-audit-trail) | A CloudTrail trail of the buckets' S3 data events, in an Object Lock bucket | [`AUDIT`](../reference/schemas.md#awsconfig.audit) |

## Uploading and reading are separate grants { #uploading-and-reading-are-separate-grants }

| Grant | Set by | Gives |
|---|---|---|
| [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the project's [`sts`](../reference/glossary.md#sts-folder) folder | the project's [`sts_acl`](../reference/schemas.md#project.sts_acl) | [upload credentials](../reference/glossary.md#upload-credentials) for the bucket |
| [`view`](../reference/schemas.md#acl.view) on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the project, and the names of its folders and files, every indexed batch's files among them |
| [`download`](../reference/schemas.md#acl.download) or higher on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | the content of any file in the project, every indexed batch's files among them |
| [`edit`](../reference/schemas.md#acl.edit) or higher on the project | the project's [`project_acl`](../reference/schemas.md#project.project_acl) | uploads of new files through Synapse, which stores them in the bucket |
| [`download`](../reference/schemas.md#acl.download) on the `intake-reports` folder | the project's [`project_acl`](../reference/schemas.md#project.project_acl) or [`report_acl`](../reference/schemas.md#project.report_acl) | each batch's [report](sync.md#the-report-and-the-message), and no indexed file when the grant is `report_acl`'s only |

A contributor who only uploads needs [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the [`sts`](../reference/glossary.md#sts-folder) folder, and nothing on the project itself ([Before you start](../contribute/index.md)).
With no [`sts_acl`](../reference/schemas.md#project.sts_acl), only the project's service account can get upload credentials.

### Sharing matches config { #sharing-matches-config }

Each apply makes the project's, the [`sts`](../reference/glossary.md#sts-folder) folder's and the `intake-reports` folder's [sharing settings](../reference/glossary.md#sharing-settings) match config exactly, with a `synapse_acl` resource each ([`infra/modules/provider-bucket/main.tf`][bucket-main.tf]).
A `synapse_acl` is the entity's whole access control list:

- each team or user gets exactly its listed level;
- anyone else, whether shared by hand or through public access, is removed;
- the service account is always in the list, as administrator, the access that every apply needs.

!!! note "A change in Synapse's sharing dialog does not last"
    Each plan reads every sharing setting from Synapse first, so a sharing change made in Synapse shows up in the next deploy's plan, and its apply puts the config back.
    A lasting change goes in [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) or [`report_acl`](../reference/schemas.md#project.report_acl).

## Why there is an `sts` folder { #why-there-is-an-sts-folder }

Synapse's rules for [STS credentials](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) shape the project:

- **Only on a folder.** Synapse issues STS credentials for a [storage location](../reference/glossary.md#storage-location) only on a folder, never on a project (`400 Can only enable STS on a folder`).
- **An empty folder of its own.** The folder must be empty when STS is turned on, and may have no other storage location.
- **No moving out.** Files in the folder cannot be moved to a folder with another storage location.
- **Read-write needs the edit and delete level.** Synapse issues read-write credentials only to a principal with [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the folder, which is why upload access is that level.

The [`sts`](../reference/glossary.md#sts-folder) folder only issues credentials, and is shared on its own by [`sts_acl`](../reference/schemas.md#project.sts_acl), apart from the project.
The project's only upload destination is a second storage location on the same bucket, without STS.
The sync pipeline indexes each file on that second location, so a file's Synapse path is its S3 key, and an indexed file can move to any folder of the project.

## What the bucket allows an upload { #what-the-bucket-allows-an-upload }

Synapse issues [upload credentials](../reference/glossary.md#upload-credentials) for the whole bucket, with read, list, write and delete.
The bucket policy of [`infra/modules/provider-bucket/bucket.tf`][bucket.tf] narrows what those STS sessions may do to what uploading needs.
A Synapse STS session is a principal of one of Synapse's AWS accounts, [`SYNAPSE.aws_account_ids`](../reference/schemas.md#awsconfig.synapse.aws_account_ids), whose [`aws:userid`](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_condition-keys.html#condition-keys-userid) matches `*:sts-*`.

| An upload may | Allowed | Statement |
|---|---|---|
| List the bucket | Yes | `ReadAccess` |
| Create an object where no object is, with [`If-None-Match: *`][conditional] | Yes | `WriteAccess` |
| Replace an object | No | `DenyStsOverwrite` |
| Read any object, or its metadata | No | `DenyStsRead` |
| Delete any object or object version | No | `DenyStsDelete` |
| Write or delete an [`owner.txt`](../reference/glossary.md#owner-txt) | No, nor may any of Synapse's AWS accounts | `DenySynapseOwnerFileWrite` |

Each statement is in the bucket policy of [`infra/modules/provider-bucket/bucket.tf`][bucket.tf].
With [`If-None-Match: *`][conditional], S3 refuses a write to a key that already holds an object.
Together, `WriteAccess`, `DenyStsOverwrite`, `DenyStsRead` and `DenyStsDelete` make upload credentials write-only and append-only.
An upload session can still list every key in the bucket.

??? note "Why every write also carries an ACL"
    Synapse's own STS session policy requires the [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL on every write, and denies a write without it.
    The ACL changes nothing on these buckets, where the bucket owner owns every object, but no bucket setting can supply it on the writer's behalf.
    [Uploading a batch](../contribute/upload-with-other-tools.md) gives both settings for each tool.

??? note "Why no upload may write an `owner.txt`"
    An STS session that could write `<prefix>/owner.txt` naming its own user could make its own storage location on that prefix, and register, and so download, any key in the bucket.

## The service account sets the project up { #the-service-account-sets-the-project-up }

Each bucket names its [service account](../reference/glossary.md#service-account), [`service_account_id`](../reference/schemas.md#bucket.service_account_id): the Synapse user that each apply of the bucket's project acts as, and that the [sync pipeline](sync.md) signs in as.

- **Certified.** The service account must be a [certified](../reference/glossary.md#certified-user) Synapse user, since an uncertified user can create a project but not the [`sts`](../reference/glossary.md#sts-folder) folder or any file.
- **The creator of the project.** Each apply creates the project, its storage locations and the `sts` folder as the service account, and [`owner.txt`](../reference/glossary.md#owner-txt) always lists the service account.
- **The creator of the project's storage locations.** Synapse lets only an external storage location's creator create a file handle for an object already in it, so the deploy fails when either storage location is another user's. A user with [`edit`](../reference/schemas.md#acl.edit) on the project can still upload a new file through Synapse.
- **Not alone in `owner.txt` when [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) lists others.** Each principal in `owner.txt` can create a storage location of its own on the bucket, then register, and so download through Synapse, any object in it.
- **Its own token only.** The service account's Synapse provider instance gets its token only, and refuses it, at every plan and apply, unless Synapse says it is the service account's ([`infra/providers.tf`][providers.tf]). [`infra/deploy.sh`][deploy.sh] also asks Synapse whose a token is before it puts the token into the sync pipeline's secret. It masks each token in CI's log.
- **Its token stays out of the state.** [`infra/deploy.sh`][deploy.sh] gives `tofu` the tokens on a pipe, as an ephemeral variable, so no process's environment, no state and no plan file holds a token. It fails the deploy if the state holds a token anyway.

## Encryption and transport { #encryption-and-transport }

Every bucket of [`infra/`][infra], made by [`modules/hardened-bucket`][hardened-bucket]:

- **encrypts at rest** with S3-managed keys ([SSE-S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingServerSideEncryption.html)), so Synapse's account signs uploads and downloads without a grant on this account's KMS keys;
- **denies any request without TLS;**
- **blocks public access,** and leaves the ownership of every object to the bucket owner;
- **is versioned.**

## The audit trail { #the-audit-trail }

The trail `rapid-<env>-audit` records every read and write of the provider buckets' objects, their S3 data events, as CloudTrail log files in the [audit bucket](../reference/glossary.md#audit-bucket), `rapid-<env>-audit-<account>` ([`infra/audit.tf`][audit.tf]).
Each event names the object, the action, the time, and the principal with its account and source address, whether a contributor's upload credentials, Synapse, the sync pipeline or anyone else.
A new bucket is in the trail's selector before the deploy makes it, so the trail records its first object.
EventBridge gets each of the trail's events too, and the sync pipeline keeps the event of each sidecar write, which names the sidecar's uploader ([Who uploaded the sidecar](sync.md#who-uploaded-the-sidecar)).

> **Note.** Jira issue IT-5276 tracks delivering these data events to log-central, as requirement REQ-06 of PSI-258 asks.
> The audit bucket, in the environment's own account, is a stand-in until then.

- **Locked.** Each log file is locked with S3 Object Lock in [`AUDIT.object_lock_mode`](../reference/schemas.md#audit.object_lock_mode) for [`AUDIT.retention_days`](../reference/schemas.md#audit.retention_days): 365 days by default, and 2,555 days, 7 years, in `prod`.
  A log file expires when its retention ends.
- **Only CloudTrail writes it, and no one bypasses its lock.** The audit bucket's policy denies every write but this trail's, under its `aws:SourceArn`, and denies `s3:BypassGovernanceRetention`, `s3:PutObjectRetention`, `s3:DeleteObject` and `s3:DeleteObjectVersion` to every principal, the account's administrators and the deploy role included, so no one hides a log file under a delete marker either.
  Undoing either takes changing the bucket's policy, which the next deploy puts back.
- **Governance mode, not compliance.** In [`GOVERNANCE`](../reference/schemas.md#audit.object_lock_mode.governance) mode, only that policy stops an early delete.
  [`COMPLIANCE`](../reference/schemas.md#audit.object_lock_mode.compliance) mode would stop even the account's root user, and cannot be undone for a file written in it, so every environment keeps `GOVERNANCE`.
- **Validated.** CloudTrail writes a digest file each hour, so [`aws cloudtrail validate-logs`](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-cli.html) shows whether any log file was changed or deleted.
- **Data events only.** The trail records no management events, such as a change to a bucket's policy: the AWS organization's own trail records those for every account.
- **Every configured bucket.** The trail records each bucket of [`BUCKETS`](../reference/schemas.md#awsconfig.buckets). A bucket that config drops leaves the trail at the next deploy, unless it is the environment's last bucket: OpenTofu then forgets the trail, which keeps recording as it is.
- **Kept when config drops it.** The trail, its bucket, and the bucket's policy, lock and lifecycle are kept in AWS when config drops them.

[audit.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/audit.tf
[conditional]: https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html
[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[hardened-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/hardened-bucket/main.tf
[infra]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra
[bucket.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/bucket.tf
[bucket-main.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/main.tf
[providers.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/providers.tf
