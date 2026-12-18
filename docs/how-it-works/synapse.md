# What Synapse gets

Each deploy applies each bucket's Synapse project, as the bucket's [service account](../reference/glossary.md#service-account), in the same module as the bucket.
[`infra/modules/config`][config-module] compiles the bucket's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry into the variables of the bucket's instance of [`infra/modules/provider-bucket`][provider-bucket].
Every bucket's instance is in the environment's state, `<env>.tfstate`.
The project waits for its bucket: both storage locations `depends_on` the bucket, its policy and [`owner.txt`](../reference/glossary.md#owner-txt), and the project `depends_on` both locations ([Each bucket and its project](index.md#each-bucket-and-its-project)).
The [sync pipeline](sync.md) then indexes each batch's files into the project.

## The project's resources

Every resource below is in [`infra/modules/provider-bucket/main.tf`][main.tf], made by [terraform-provider-synapse][provider].

| Resource | What it is | Set by |
|---|---|---|
| `synapse_project.this` | The provider's Synapse project | [`name`](../reference/schemas.md#project.name) |
| `synapse_storage_location.bucket` | A [storage location](../reference/glossary.md#storage-location) on the bucket, without STS | [`bucket`](../reference/schemas.md#project.bucket) |
| `synapse_upload_setting.project` | The project's upload destination: that storage location, the project's only one | the module |
| `synapse_folder.sts` | The [`sts`](../reference/glossary.md#sts-folder) folder, empty, at the project's root | [`sts_folder`](../reference/schemas.md#project.sts_folder) |
| `synapse_acl.sts_folder` | The `sts` folder's own sharing settings: exactly [`sts_acl`](../reference/schemas.md#project.sts_acl), plus the service account as administrator | [`sts_acl`](../reference/schemas.md#project.sts_acl) |
| `synapse_storage_location.sts` | A storage location on the whole bucket, with STS | [`bucket`](../reference/schemas.md#project.bucket) |
| `synapse_upload_setting.sts` | The `sts` folder's upload destination: the STS storage location, the folder's only one, which issues [upload credentials](../reference/glossary.md#upload-credentials) | the module |
| `synapse_folder.intake_reports` | The `intake-reports` folder at the project's root, where each run puts its batch's [report](sync.md#the-report-and-the-message) | the module |
| `synapse_acl.intake_reports` | The `intake-reports` folder's own sharing settings: exactly [`project_acl`](../reference/schemas.md#project.project_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) together, each principal at the higher of its levels, plus the service account as administrator | [`project_acl`](../reference/schemas.md#project.project_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) |
| `synapse_acl.project` | The project's sharing settings: exactly [`project_acl`](../reference/schemas.md#project.project_acl), plus the service account as administrator | [`project_acl`](../reference/schemas.md#project.project_acl) |

The resources are made in an order that keeps every upload in the bucket, and every upload credential with `sts_acl`'s principals:

- **The sharing settings wait for the upload destination.** Every sharing setting is set only once the bucket is the project's upload destination, so no upload through Synapse lands outside the bucket.
- **The project's sharing settings wait for the folders'.** The `sts` and `intake-reports` folders have sharing settings of their own before the project has any, so `project_acl`'s principals never inherit access to either folder.
- **The upload credentials wait for the `sts` folder's sharing settings.** The `sts` folder gets its STS upload destination only after its sharing settings are exactly [`sts_acl`](../reference/schemas.md#project.sts_acl)'s, so no one else ever gets upload credentials from it.
- **Every sharing setting is exclusive.** The next apply removes any principal shared by hand ([Sharing matches config](access.md#sharing-matches-config)).
- **Only its own project.** Every reference in the module is to a resource of the same module instance, never a Synapse ID, so no bucket's resources reach another project.

## Each deploy checks Synapse first

Each deploy checks Synapse before and after the change ([`infra/deploy.sh`][deploy.sh]):

1. **The token's user.** Each service account's provider instance asks Synapse whose its token is, at every plan and apply, and stops when the user is not the service account, before any change ([`infra/providers.tf`][providers.tf]).
2. **Refresh, then change.** Each plan reads every resource from Synapse first, so a change made by hand to a resource of the module shows up in the plan, and the apply puts it back. The provider retries a request that Synapse throttles.
3. **Check what the apply leaves.** After the apply, a new plan must show no change, and the state must not hold a token.

A new [`name`](../reference/schemas.md#project.name) renames the project in place.
Project names are global in Synapse, so the apply fails when another project already has the name.

## The files { #the-files }

The sync pipeline indexes each file that a batch's sidecar lists at the same path in the project as its key in the bucket: Synapse folders for each part of the key's path, then a Synapse file that points at the S3 object, through an external S3 file handle in the project's storage location without STS ([The sync pipeline](sync.md)).
No data is copied.

- **An unchanged file is left alone.** A file whose sidecar MD5 and size are the Synapse file's already stays as it is.
- **A changed file is a new version.** A file whose sidecar MD5 or size differs from its Synapse file's becomes a new version of that file.
- **Deleting from S3 deletes nothing in Synapse.** Upload credentials cannot delete an object, and no run removes a Synapse file.

### Annotations and provenance { #annotations-and-provenance }

Each file gets the sidecar's metadata as annotations ([`src/lambda_prepare/prepare.py`][prepare.py]).
An annotation with no value is left out, and any other annotation on the file, such as one added in Synapse after the run, is kept.

| Annotation | Value |
|---|---|
| `sourceId`, `contributorId`, `batchId` | The batch's, from the sidecar |
| `sidecarId`, `sidecarVersion` | The sidecar's `@id`, and the RDDC sidecar version it conforms to |
| `submittedBy` | The Synapse user who uploaded the sidecar, when CloudTrail names one ([Who uploaded the sidecar](sync.md#who-uploaded-the-sidecar)) |
| `rddcFileId`, `rddcClass` | The file's `@id`, and its RDDC class without `rddc:` |
| `modality`, and each sensitivity flag, such as `containsDates` | As rddc-sidecar's `inspect --files` resolves them from the file's class, the file and the batch |
| `fileSetId`, `conformsTo` | The file sets the file is in, and the standards they conform to |
| Each other field of the file that holds a string, a number, a boolean or a list of strings | The field's value, under its own name, such as `recordCount` |
| `ext.<namespace>.<key>` | Each extension `ext:<namespace>:<key>` of the file's `additionalProperty`, since Synapse allows only letters, digits, `_` and `.` in an annotation's name |

The file's `name`, `description`, `subjectIds`, checksums and size are no annotation.

Each run that registers a file creates one provenance activity, `RAPID intake of <sourceId>/<batchId>`, which used the sidecar's S3 URL, and links each file it writes to it.
A file left unchanged keeps the activity it has.

A user with [`edit`](../reference/schemas.md#acl.edit) on the project can also upload a new file through Synapse, which stores it in the bucket through the project's storage location ([Uploading and reading are separate grants](access.md#uploading-and-reading-are-separate-grants)).

## Kept when config drops it

Every resource of [`infra/modules/provider-bucket`][provider-bucket] has `lifecycle { destroy = false }`, so a retired provider's project keeps its files.
When config drops a bucket, OpenTofu forgets its project, storage locations, `sts` folder and sharing settings, and Synapse keeps them as they are ([Removing a provider](../develop/add-a-provider.md#removing-a-provider)).

[config-module]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/config/main.tf
[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[main.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/main.tf
[provider]: https://github.com/Sage-Bionetworks/terraform-provider-synapse
[prepare.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py
[provider-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/modules/provider-bucket
[providers.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/providers.tf
