# What Synapse gets

Each deploy applies each bucket's project to Synapse, as the bucket's [service account](../reference/glossary.md#service-account).
[`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) compiles the bucket's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry to a synapseformation template, and [`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py) applies it as the Pulumi stack `<env>-<bucket_name>`.

## The project's resources

| Resource | Template key | What it is | Set by |
|---|---|---|---|
| The project | [`project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | The provider's Synapse project | [`name`](../reference/schemas.md#project.name) |
| A [storage location](../reference/glossary.md#storage-location) without STS | [`bucket_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | The bucket, as the storage location that the project uploads to | [`bucket`](../reference/schemas.md#project.bucket) |
| The project's upload destination | [`project_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | Sends every upload to the project to the bucket | the template |
| The [`sts`](../reference/glossary.md#sts-folder) folder | [`sts_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | An empty folder at the project's root that issues [upload credentials](../reference/glossary.md#upload-credentials) | [`sts_folder`](../reference/schemas.md#project.sts_folder) |
| The `sts` folder's sharing settings | [`sts_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | Exactly [`sts_acl`](../reference/schemas.md#project.sts_acl), set after the project's upload destination and before the folder's | [`sts_acl`](../reference/schemas.md#project.sts_acl) |
| An STS storage location | [`sts_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | The bucket, as the STS-enabled storage location that the `sts` folder uploads to | [`bucket`](../reference/schemas.md#project.bucket) |
| The `sts` folder's upload destination | [`sts_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | Sends every upload through the `sts` folder to the bucket | the template |
| The project's sharing settings | [`project_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | Exactly [`project_acl`](../reference/schemas.md#project.project_acl), set after the project's upload destination | [`project_acl`](../reference/schemas.md#project.project_acl) |

- **Only its own project.** Every reference in the template is a reference to a resource of the same template, never a Synapse ID, so no template reaches another project.
- **Every sharing setting is exclusive.** The next apply removes any principal shared by hand ([Sharing matches config](access.md#sharing-matches-config)).
- **The sharing settings wait for the upload destination.** Both sharing settings are set only once the bucket is the project's upload destination, so no upload through Synapse lands outside the bucket.
- **The upload credentials wait for the sharing settings.** The `sts` folder gets its upload destination only after its sharing settings are exactly [`sts_acl`](../reference/schemas.md#project.sts_acl), so no one else ever gets upload credentials from it.

## Each apply puts back what changed by hand

[`synapse_stack.apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py) runs three steps on each project's stack:

1. **Refresh, then update.** `pulumi up` refreshes the stack from Synapse first, then creates, updates or deletes whatever differs from the template, so a change made by hand to a resource the template declares is put back.
2. **Check.** A refresh and a preview then expect no change, so a template that Synapse cannot hold fails the deploy.
3. **Check the state.** The deploy fails if the stack's state holds the service account's token anywhere.

A new [`name`](../reference/schemas.md#project.name) renames the project in place.
Project names are global in Synapse, so the apply fails when another project already has the name.

## The files

Files uploaded with upload credentials stay objects in the bucket, and are not registered in Synapse.
A user with [`edit`](../reference/schemas.md#acl.edit) on the project can upload a new file through Synapse, which stores it in the bucket through the project's storage location ([Uploading and reading are separate grants](access.md#uploading-and-reading-are-separate-grants)).
