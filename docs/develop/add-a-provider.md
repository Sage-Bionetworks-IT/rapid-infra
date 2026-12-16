# Adding a provider

A provider is one entry in each of two config files, added in one pull request: a [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry that names the bucket's [service account](../reference/glossary.md#service-account), and a [`projects`](../reference/schemas.md#synapsetemplate.projects) entry.
Merging it deploys the provider's bucket and its [`owner.txt`](../reference/glossary.md#owner-txt), then applies its Synapse project as the service account, which gives the provider's contributors the bucket and the [`sts`](../reference/glossary.md#sts-folder) folder they upload with.

## Before you start

- **A service account.** A [certified](../reference/glossary.md#certified-user) Synapse user, named by the bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id), as whom the deploy creates the bucket's project and storage locations. One account can serve many buckets, all of one environment.
- **The service account's token.** A [personal access token](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)) of the service account, under its Synapse user ID in the environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](deploy.md#prepare-a-new-account) secret. The deploy checks each token against its account first, and stops when a service account has no token or another user's.
- **The example to copy from**, [Adding a provider](../reference/schemas.md#adding-a-provider) in the configuration reference, with a comment on each key.

!!! warning "Never create the provider's Synapse project by hand"
    A project made by hand stores uploads in Synapse's default storage until an apply makes the bucket its only upload destination.
    An apply creates a project and never adopts one.

## 1. Declare the provider

1. Copy the example's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry into [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and set:
    - [`bucket_name`](../reference/schemas.md#bucket.bucket_name), a name no other S3 bucket has;
    - [`service_account_id`](../reference/schemas.md#bucket.service_account_id), the service account's Synapse user ID;
    - optionally [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners), the other principals that may create a [storage location](../reference/glossary.md#storage-location) on the bucket.
2. Copy the example's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry into [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and set:
    - [`name`](../reference/schemas.md#project.name), a project name that no other Synapse project has;
    - [`bucket`](../reference/schemas.md#project.bucket), `$ref.BucketName.<bucket_name>`;
    - [`sts_acl`](../reference/schemas.md#project.sts_acl), the uploaders at [`edit_delete`](../reference/schemas.md#acl.edit_delete), the only level at which Synapse issues [upload credentials](../reference/glossary.md#upload-credentials);
    - [`project_acl`](../reference/schemas.md#project.project_acl), the principals that read the project.

Write each principal under [`team_ids`](../reference/schemas.md#principals.team_ids) or [`user_ids`](../reference/schemas.md#principals.user_ids).
rapid-infra creates no team: an ACL names teams that exist in Synapse.

**Example:** `dev`'s provider, the entries under [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) and [`projects`](../reference/schemas.md#synapsetemplate.projects) of [`config/aws/dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/dev.yaml) and [`config/synapse/dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/synapse/dev.yaml).

```yaml title="config/aws/dev.yaml"
BUCKETS:
  # Globally unique S3 bucket name (lowercase, digits, dashes), and how config/synapse/dev.yaml
  # refers to it
  - bucket_name: rapid-dev-provider-example
    # The bucket's service account: the certified Synapse user that CI sets up this bucket's
    # project as, with its token from the dev environment's SYNAPSE_SERVICE_ACCOUNT_TOKENS secret.
    # It is added to owner.txt, and creates the bucket's storage locations, since only a storage
    # location's creator can register files in it. One account can serve many buckets, all of
    # one environment
    service_account_id: "3631461"  # rapid-dev-infra-service
    # Synapse teams and users written to owner.txt (the service account is added for you)
    synapse_owners:
      team_ids: [3627882]  # "RAPID Test" team
```

```yaml title="config/synapse/dev.yaml"
projects:
  - name: RAPID dev provider examples
    bucket: $ref.BucketName.rapid-dev-provider-example
    sts_folder: sts
    project_acl:
      edit:
        team_ids: [3629180]  # ARPA-H RAPID FDNA mock data admins
      edit_delete:
        team_ids: [3453016]  # DPE (Sage Bionetworks Data Processing & Engineering)
    sts_acl:
      edit_delete:
        team_ids: [3453016]  # DPE (Sage Bionetworks Data Processing & Engineering)
```

## 2. Deploy the bucket and its project

=== "dev"

    Open the pull request into [`dev`](deploy.md#environments), and merge it once its checks pass.

=== "prod"

    Add the entries to the [`prod`](deploy.md#environments) files in a pull request into `dev`.
    The entries reach prod with the next `dev` → `prod` pull request ([Ship a change](deploy.md#ship-a-change)).

**Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the pre-commit hooks and the tests, which load every environment's config and test the Pulumi program with Pulumi's mocks ([`tests/unit/test_infra.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tests/unit/test_infra.py)).
A [`$ref`](../reference/schemas.md#project.bucket) that names no bucket of the environment fails them, and so does a key that fails a check ([What the checks catch](change-config.md#what-the-checks-catch)).
Merging runs [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) for the environment ([`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml)), with the environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](deploy.md#prepare-a-new-account) secret ([What each deploy runs](deploy.md#what-each-deploy-runs)):

1. [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) of the stack `<env>` creates the bucket, its policy and its [`owner.txt`](../reference/glossary.md#owner-txt), which lists the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its service account.
2. [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) checks that the service account's token is that account's, applies the bucket's project as the service account, as the Pulumi stack `<env>-<bucket_name>` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)), then checks that Synapse matches the project's template.

### What the deploy makes { #what-the-deploy-makes }

| Stack | Makes for the provider | Code |
|---|---|---|
| `<env>` | The provider bucket, named its [`bucket_name`](../reference/schemas.md#bucket.bucket_name), with Block Public Access, owner-enforced objects, SSE-S3 encryption, versioning, CORS for browser uploads from Synapse, and its [`owner.txt`](../reference/glossary.md#owner-txt). | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>` | The bucket's policy, which denies any request without TLS, lets Synapse's AWS accounts list, read and write the bucket, and makes upload sessions write-only ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)). | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>` | The bucket's place in the audit trail `rapid-<env>-audit`, which records every read and write of its objects ([The audit trail](../how-it-works/access.md#the-audit-trail)). | [`audit_trail`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>-<bucket_name>` | The project, its `sts` folder, both storage locations, their upload destinations and both ACLs ([What connects the provider to Synapse](#what-connects-the-provider-to-synapse)). | [`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) |

Removing a provider's entries leaves its bucket, the bucket's policy, settings and [`owner.txt`](../reference/glossary.md#owner-txt), and its Synapse project as they are, and no later deploy changes them.
Synapse can still read and write the bucket through the project's storage locations.
The next deploy takes the bucket out of the audit trail, unless it is the environment's last bucket: the trail then stays as it is, and keeps recording it.

## What connects the provider to Synapse { #what-connects-the-provider-to-synapse }

Each Synapse object below is one resource of the project's template, which [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies as the bucket's service account.

| Synapse object | Connects to | Synapse's docs |
|---|---|---|
| The project, [`project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | its upload destination | [Project](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Project.html) |
| The project's [storage location](../reference/glossary.md#storage-location) without STS, [`bucket_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | the provider bucket, whose [`owner.txt`](../reference/glossary.md#owner-txt) lists the location's creator, the service account | [ExternalS3StorageLocationSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/ExternalS3StorageLocationSetting.html), [custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html) |
| The project's upload destination, [`project_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | that storage location, the project's only one | [UploadDestinationListSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/UploadDestinationListSetting.html) |
| The folder [`sts_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), and its ACL [`sts_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), made after the project's upload destination | exactly [`sts_acl`](../reference/schemas.md#project.sts_acl)'s teams and users | [Folder](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Folder.html), [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html) |
| The `sts` folder's STS storage location and upload destination, [`sts_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`sts_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), the upload destination made after the folder's ACL | the provider bucket, whose policy makes the folder's upload credentials write-only | [STS storage locations](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) |
| The project's ACL, [`project_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), made after the project's upload destination | exactly [`project_acl`](../reference/schemas.md#project.project_acl)'s teams and users, which exist in Synapse already | [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html), [teams](https://help.synapse.org/synapse-docs/teams) |

## What the provider's contributors then have

The contributors have the project and its [`sts`](../reference/glossary.md#sts-folder) folder, shared as [`project_acl`](../reference/schemas.md#project.project_acl) and [`sts_acl`](../reference/schemas.md#project.sts_acl) say.
Each principal at [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the `sts` folder gets [upload credentials](../reference/glossary.md#upload-credentials) for the bucket from it, which create objects and never read, overwrite or delete one ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)).
