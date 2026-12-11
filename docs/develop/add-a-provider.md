# Adding a provider

A provider is one entry in each of two config files, added in one pull request. Merging the pull request deploys the provider's bucket and sets up its Synapse project, which gives the provider's contributors everything they need to send a batch.

## Before you start

- [Adding a provider](../reference/schemas.md#adding-a-provider) in the configuration reference, the example that steps 2 and 3 copy from. A comment on each of its keys says what the key does.

!!! warning "Never create the provider's Synapse project by hand"
    A project made by hand stores uploads in Synapse's default storage until the [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) makes the bucket its only upload destination. The setup script also refuses to set up a project that the bucket's [service account](../reference/glossary.md#service-account) did not create.

## 1. Choose the service account

Each bucket names the Synapse user the pipeline acts as for it, its [`service_account_id`](../reference/schemas.md#bucket.service_account_id). Reuse an existing account's ID, or set up a new account:

1. Create the Synapse user and [certify](../reference/glossary.md#certified-user) it. An uncertified user can create a project, but not the [`sts`](../reference/glossary.md#sts-folder) folder or any file.
2. Create a [personal access token](../reference/glossary.md#personal-access-token) for the user, with the view, download and modify scopes.
3. Store the token as the [`SYNAPSE_AUTH_TOKEN_<id>`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) secret of the [`dev`](deploy.md#environments) or [`prod`](deploy.md#environments) GitHub environment, where `<id>` is the account's Synapse user ID.

**Result:** each deploy copies the token into the pipeline's [secret for that account](deploy.md#rotate-a-service-accounts-token), and the [`synapse-setup`](deploy.md#ship-a-change) job logs in with it.

## 2. Add the bucket

1. Copy the example's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry into [`config/aws/{env}.yaml`](../reference/schemas.md#awsconfig).
2. Set [`bucket_name`](../reference/schemas.md#bucket.bucket_name) to a name no other S3 bucket has.
3. Set [`service_account_id`](../reference/schemas.md#bucket.service_account_id) to the account of step 1.
4. Set [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id), the values every sidecar for the bucket must carry.
5. List under [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) the principals that may create a [storage location](../reference/glossary.md#storage-location) on the bucket. The bucket's uploaders need not be listed.

## 3. Add the project

1. Copy the example's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry into [`config/synapse/{env}.yaml`](../reference/schemas.md#synapsetemplate).
2. Set [`name`](../reference/schemas.md#project.name) to a project name that no other Synapse project has.
3. Set [`bucket`](../reference/schemas.md#project.bucket) to `$ref.BucketName.<bucket_name>`, with the `bucket_name` of step 2.
4. List the uploaders under [`sts_acl`](../reference/schemas.md#project.sts_acl), at [`edit_delete`](../reference/schemas.md#acl.edit_delete). Synapse issues [upload credentials](../reference/glossary.md#upload-credentials) only at that level.
5. List the uploaders under [`project_acl`](../reference/schemas.md#project.project_acl), at [`view`](../reference/schemas.md#acl.view), so that they can open the project and see the files' names and annotations.
6. List under [`report_acl`](../reference/schemas.md#project.report_acl), at [`download`](../reference/schemas.md#acl.download), the uploaders and everyone else who reads the reports without the files' content.
7. Set [`notify`](../reference/schemas.md#project.notify), or delete it if the project messages no one.

Write each principal under [`team_ids`](../reference/schemas.md#principals.team_ids) or [`user_ids`](../reference/schemas.md#principals.user_ids). A team ID and a user ID look alike, so the setup script checks each one's kind in Synapse before it changes anything.

## 4. Open the pull request

=== "dev"

    Open the pull request into [`dev`](deploy.md#environments).

=== "prod"

    Add the entries to the [`prod`](deploy.md#environments) files in a pull request into `dev`. The entries reach prod with the next `dev` → `prod` pull request ([Ship a change](deploy.md#ship-a-change)).

**Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the tests and a synth of [`dev`](deploy.md#environments). The tests load every environment's config, and fail when a [`$ref`](../reference/schemas.md#project.bucket) names no bucket in the environment's AWS config. Synth stops and names the key that fails a check ([What synth checks](change-config.md#what-synth-checks)).

## 5. Merge

Merge the pull request once its checks pass.

**Result:** CI deploys the new [bucket stack](../reference/glossary.md#bucket-stack), then the [`synapse-setup`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) job sets up the project. The job's summary lists the project's ID and its [`sts`](../reference/glossary.md#sts-folder) folder's ID, which each contributor passes to [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) ([Your values](../contribute/index.md#your-values)).

A project whose setup fails does not stop the others. The job then fails, and re-running it retries the project.

## What the provider's contributors then have

The contributors have the project, its [`sts`](../reference/glossary.md#sts-folder) folder and its [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder, shared as [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) say. [Before you start](../contribute/index.md#preconditions) lists what each contributor needs from them, and [Uploading and reading are separate grants](../how-it-works/access.md#uploading-and-reading-are-separate-grants) what each grant gives.
