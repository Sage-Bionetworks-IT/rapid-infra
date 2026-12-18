# Adding a provider

A provider is one entry in each of two config files, added in one pull request: a [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry that names the bucket's [service account](../reference/glossary.md#service-account), and a [`projects`](../reference/schemas.md#synapsetemplate.projects) entry.
Merging it plans the provider's bucket, its [`owner.txt`](../reference/glossary.md#owner-txt) and its Synapse project, and the approved apply makes them, which gives the provider's contributors the bucket and the [`sts`](../reference/glossary.md#sts-folder) folder they upload with.

## Before you start

- **A service account.** A [certified](../reference/glossary.md#certified-user) Synapse user, named by the bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id), as whom the deploy creates the bucket's project and storage locations, and the sync pipeline indexes the bucket's batches. One account can serve many buckets, all of one environment.
- **The service account's token.** A [personal access token](../reference/glossary.md#personal-access-token) of the service account, with the view, download and modify scopes, under its Synapse user ID in the environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](deploy.md#synapse-service-accounts-and-their-tokens) secret. The plan stops when a service account has no token, or another user's.
- **The example to copy from**, [Adding a provider](../reference/schemas.md#adding-a-provider) in the configuration reference, with a comment on each key.

!!! warning "Never create the provider's Synapse project by hand"
    A project made by hand stores uploads in Synapse's default storage until an apply makes the bucket its only upload destination.
    An apply creates a project and never adopts one.

## 1. Declare the provider

1. Copy the example's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry into [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and set:
    - [`bucket_name`](../reference/schemas.md#bucket.bucket_name), a name no other S3 bucket has;
    - [`service_account_id`](../reference/schemas.md#bucket.service_account_id), the service account's Synapse user ID;
    - [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id), the RDDC source and contributor the bucket is registered for, which every sidecar of the bucket names;
    - optionally [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners), the other principals that may create a [storage location](../reference/glossary.md#storage-location) on the bucket.
2. Copy the example's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry into [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and set:
    - [`name`](../reference/schemas.md#project.name), a project name that no other Synapse project has;
    - [`bucket`](../reference/schemas.md#project.bucket), `$ref.BucketName.<bucket_name>`;
    - [`sts_acl`](../reference/schemas.md#project.sts_acl), the uploaders at [`edit_delete`](../reference/schemas.md#acl.edit_delete), the only level at which Synapse issues [upload credentials](../reference/glossary.md#upload-credentials);
    - [`project_acl`](../reference/schemas.md#project.project_acl), the principals that read the project and its indexed files;
    - optionally [`report_acl`](../reference/schemas.md#project.report_acl), more principals that read the batches' reports only, and [`notify`](../reference/schemas.md#project.notify), who is messaged about each run.

Write each principal under [`team_ids`](../reference/schemas.md#principals.team_ids) or [`user_ids`](../reference/schemas.md#principals.user_ids).
rapid-infra creates no team: an ACL names teams that exist in Synapse.

!!! warning "`synapse_owners` can read the whole bucket through Synapse"
    A principal in a bucket's [`owner.txt`](../reference/glossary.md#owner-txt) can create a storage location of its own on the bucket, then register, and so download through Synapse, any object in it.
    Contributors need no place in `owner.txt`: uploading takes [`sts_acl`](../reference/schemas.md#project.sts_acl), and reading takes [`project_acl`](../reference/schemas.md#project.project_acl).

**Example:** `dev`'s provider, the entries under [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) and [`projects`](../reference/schemas.md#synapsetemplate.projects) of [`config/aws/dev.yaml`][dev-aws] and [`config/synapse/dev.yaml`][dev-synapse].

```yaml title="config/aws/dev.yaml"
BUCKETS:
  # Globally unique S3 bucket name (lowercase, digits, dashes), and how config/synapse/dev.yaml
  # refers to it
  - bucket_name: rapid-dev-provider-example
    # The bucket's service account: the certified Synapse user that sets up the bucket's project
    # and that the sync pipeline signs in as. It is added to owner.txt, and creates the bucket's
    # storage locations, since only a storage location's creator can register files in it. One
    # account can serve many buckets, all of one environment
    service_account_id: "3631461"  # rapid-dev-infra-service
    # The RDDC source and contributor the bucket is registered for (placeholders here). Every
    # sidecar's sourceId and contributorId must be these, and each batch's folder is
    # <source_id>/<batchId>/
    source_id: example-source-dev
    contributor_id: example-contributor-dev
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

**Result:** [`pr-check.yaml`][pr-check] runs the pre-commit hooks, `tofu validate` and `tofu test` of [`infra/`][infra], and the unit tests, which check every environment's config.
A [`$ref`](../reference/schemas.md#project.bucket) that names no bucket of the environment fails them, and so does a key that fails a check ([What the checks catch](change-config.md#what-the-checks-catch)).
Merging runs [`aws-deploy.yaml`][aws-deploy] for the environment ([What each deploy runs](deploy.md#what-each-deploy-runs)):

1. The plan job runs `infra/deploy.sh plan <env>`, which plans the bucket and its Synapse project, and the bucket's place in the audit trail and the sync pipeline, then writes the plan to the job summary. The service account's Synapse provider refuses its token unless Synapse says it is that account's.
2. Once the GitHub environment's required reviewers approve the plan, the apply job applies it. It makes the bucket, its policy and its [`owner.txt`](../reference/glossary.md#owner-txt), then the project, as the service account, and adds the bucket to the audit trail and the sync pipeline.
3. The apply job puts the service account's token into its secret, and checks that a new plan shows no change. The job summary lists the project's and the `sts` folder's Synapse IDs.

### What the deploy makes { #what-the-deploy-makes }

| Module | Makes for the provider | Code |
|---|---|---|
| [`modules/provider-bucket`][provider-bucket] | The provider bucket, named its [`bucket_name`](../reference/schemas.md#bucket.bucket_name), with Block Public Access, owner-enforced objects, SSE-S3 encryption, versioning, CORS for browser uploads from Synapse, its [`owner.txt`](../reference/glossary.md#owner-txt), and its S3 events to EventBridge. | [`bucket.tf`][bucket.tf], [`modules/hardened-bucket`][hardened-bucket] |
| [`modules/provider-bucket`][provider-bucket] | The bucket's policy, which denies any request without TLS, lets Synapse's AWS accounts list, read and write the bucket, makes upload sessions write-only ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)), and gives each role of the sync pipeline what its step needs. | [`bucket.tf`][bucket.tf] |
| [`modules/provider-bucket`][provider-bucket] | The project, its `sts` folder, both storage locations, their upload destinations and both sharing settings, made only once the bucket, its policy and `owner.txt` are ([What Synapse gets](../how-it-works/synapse.md)). | [`main.tf`][bucket-main.tf] |
| [`infra/`][infra] | The bucket's place in the audit trail `rapid-<env>-audit`, which records every read and write of its objects ([The audit trail](../how-it-works/access.md#the-audit-trail)). | [`audit.tf`][audit.tf] |
| [`infra/`][infra] | The bucket's place in the sync pipeline: its two sidecar rules, its parameter, and its service account's token secret, `rapid-<env>-synapse-pat-<user ID>`, for a new service account ([The sync pipeline](../how-it-works/sync.md)). | [`modules/sync-pipeline`][sync-pipeline] |

## 3. Give contributors the `sts` folder

Each contributor in [`sts_acl`](../reference/schemas.md#project.sts_acl) uploads with the `sts` folder's Synapse ID: the folder's page in Synapse shows it, and so does the job summary of the deploy's apply job, from the [`projects`][outputs.tf] output.
[Before you start](../contribute/index.md) lists what a contributor needs, and [Uploading a batch](../contribute/upload-with-other-tools.md) gives the [`tools/contribute.py`][contribute.py] command.

## Removing a provider { #removing-a-provider }

Removing a provider's two entries, in one pull request, retires it: every resource but the bucket's sidecar rules, targets and parameter is kept, and no later deploy changes what OpenTofu forgets.

| Part | After the deploy |
|---|---|
| The bucket | OpenTofu forgets it, and AWS keeps it as it is, with its data, its policy, its hardening, its CORS, its [`owner.txt`](../reference/glossary.md#owner-txt) and its S3 events to EventBridge. |
| The audit trail | Leaves the bucket out, unless the bucket is the environment's last: OpenTofu then forgets the trail and its bucket, and the trail keeps recording as it is. |
| The sync pipeline | Destroys the bucket's sidecar rules, their targets and its parameter, so a new sidecar in the bucket starts no run. When the bucket is the environment's last, OpenTofu also forgets the rest of the pipeline, which stays in AWS as it is. |
| The Synapse project | OpenTofu forgets it, and Synapse keeps it as it is, with its files, storage locations, `sts` folder and sharing settings. |

!!! warning "A retired provider's contributors can still upload"
    The `sts` folder keeps its sharing settings and its STS storage location, so its principals still get upload credentials for the bucket.
    To stop the uploads, first deploy the project with no [`sts_acl`](../reference/schemas.md#project.sts_acl), then remove the two entries.

!!! warning "A service account's last bucket needs a step first"
    When the bucket is its service account's last, take the bucket's resources out of the state before the deploy ([Drop a service account's last bucket](deploy.md#drop-a-service-accounts-last-bucket)).

Adding a retired bucket back needs an `import` block for each resource of the bucket and its project that AWS or Synapse still holds, and the deploy makes its sidecar rules, targets and parameter again.
When the bucket was the environment's last, the audit trail and the sync pipeline need an `import` block for each resource too ([Add a retained resource back](deploy.md#add-a-retained-resource-back)).

[audit.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/audit.tf
[aws-deploy]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml
[contribute.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[dev-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/dev.yaml
[dev-synapse]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/synapse/dev.yaml
[hardened-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/hardened-bucket/main.tf
[infra]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra
[outputs.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/outputs.tf
[provider-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/modules/provider-bucket
[bucket.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/bucket.tf
[bucket-main.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/main.tf
[pr-check]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml
[sync-pipeline]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/main.tf
