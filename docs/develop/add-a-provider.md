# Adding a provider

A provider is one entry in each of two config files, added in one pull request: a [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry that names the bucket's [service account](../reference/glossary.md#service-account), and a [`projects`](../reference/schemas.md#synapsetemplate.projects) entry.
Merging it deploys the provider's bucket and its [`owner.txt`](../reference/glossary.md#owner-txt), then applies its Synapse project as the service account, which gives the provider's contributors the bucket and the [`sts`](../reference/glossary.md#sts-folder) folder they upload with.

In the [executor design](../how-it-works/index.md#the-executor-design), a bucket names a data manager in the service account's place, and the project also gets an Upload Task ([Adding a provider in the executor design](#adding-a-provider-in-the-executor-design)).

## Before you start

- **A service account.** A [certified](../reference/glossary.md#certified-user) Synapse user, named by the bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id), as whom the deploy creates the bucket's project and storage locations. One account can serve many buckets.
- **The service account's token.** A [personal access token](../reference/glossary.md#personal-access-token) of the service account, under its Synapse user ID in the environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret ([Prepare a new account](deploy.md#prepare-a-new-account)). The deploy checks each token against its account first, and stops when a service account has no token or another user's.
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

The keys that the example marks executor design, [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id), [`assignee`](../reference/schemas.md#project.assignee), [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version), [`next_task_template`](../reference/schemas.md#project.next_task_template), [`report_acl`](../reference/schemas.md#project.report_acl), [`notify`](../reference/schemas.md#project.notify), [`submissions_folder`](../reference/schemas.md#project.submissions_folder) and [`control_project_id`](../reference/schemas.md#synapsetemplate.control_project_id), are read only for a data manager's bucket.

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
    # location's creator can register files in it. One account can serve many buckets
    service_account_id: "3631461"  # rapid-dev-infra-service
    # Synapse teams and users written to owner.txt (the service account is added for you)
    synapse_owners:
      team_ids: [3627882]  # "RAPID Test" team
```

```yaml title="config/synapse/dev.yaml"
projects:
  - name: RAPID dev provider example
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
Merging runs [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) for the environment ([`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml)), with the environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret ([What each deploy runs](deploy.md#what-each-deploy-runs)):

1. [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) of the stack `<env>` creates the bucket, its policy and its [`owner.txt`](../reference/glossary.md#owner-txt), which lists the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its service account.
2. [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) checks that the service account's token is that account's, applies the bucket's project as the service account, as the Pulumi stack `<env>-<bucket_name>` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)), then checks that Synapse matches the project's template.

### What the deploy makes { #what-the-deploy-makes }

| Stack | Makes for the provider | Code |
|---|---|---|
| `<env>` | The provider bucket, named its [`bucket_name`](../reference/schemas.md#bucket.bucket_name), with Block Public Access, owner-enforced objects, SSE-S3 encryption, versioning, CORS for browser uploads from Synapse, and its [`owner.txt`](../reference/glossary.md#owner-txt). | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>` | The bucket's policy, which denies any request without TLS, lets Synapse's AWS accounts list, read and write the bucket, and makes upload sessions write-only ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)). | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>` | A replication rule and role policy, to the environment's replica `rapid-<env>-replica-<account>` in us-west-2, with the role `rapid-<env>-replication`. | [`Replication`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>` | The bucket's place in the audit trail `rapid-<env>-audit`, which records every read and write of its objects ([The audit trail](../how-it-works/observability.md#the-audit-trail)). | [`audit_trail`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| `<env>-<bucket_name>` | The project, its `sts` folder, both storage locations, their upload destinations and both ACLs ([What connects the provider to Synapse](#what-connects-the-provider-to-synapse)). | [`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) |

## What connects the provider to Synapse { #what-connects-the-provider-to-synapse }

Each Synapse object below is one resource of the project's template, which [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies as the bucket's service account.

| Synapse object | Connects to | Synapse's docs |
|---|---|---|
| The project, [`project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | its upload destination | [Project](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Project.html) |
| The project's [storage location](../reference/glossary.md#storage-location) without STS, [`bucket_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | the provider bucket, whose [`owner.txt`](../reference/glossary.md#owner-txt) lists the location's creator, the service account | [ExternalS3StorageLocationSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/ExternalS3StorageLocationSetting.html), [custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html) |
| The project's upload destination, [`project_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | that storage location, the project's only one | [UploadDestinationListSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/UploadDestinationListSetting.html) |
| The folder [`sts_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), and its ACL [`sts_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | exactly [`sts_acl`](../reference/schemas.md#project.sts_acl)'s teams and users | [Folder](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Folder.html), [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html) |
| The `sts` folder's STS storage location and upload destination, [`sts_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`sts_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), the upload destination made after the folder's ACL | the provider bucket, whose policy makes the folder's upload credentials write-only | [STS storage locations](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) |
| The project's ACL, [`project_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | exactly [`project_acl`](../reference/schemas.md#project.project_acl)'s teams and users, which exist in Synapse already | [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html), [teams](https://help.synapse.org/synapse-docs/teams) |

## What the provider's contributors then have

The contributors have the project and its [`sts`](../reference/glossary.md#sts-folder) folder, shared as [`project_acl`](../reference/schemas.md#project.project_acl) and [`sts_acl`](../reference/schemas.md#project.sts_acl) say.
Each principal at [`edit_delete`](../reference/schemas.md#acl.edit_delete) on the `sts` folder gets [upload credentials](../reference/glossary.md#upload-credentials) for the bucket from it, which create objects and never read, replace or delete one ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)).

## Adding a provider in the executor design { #adding-a-provider-in-the-executor-design }

In an environment whose [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) registers the executors ([Intake runs in the executor design](../how-it-works/index.md#the-executor-design)), a bucket names its [data manager](../reference/glossary.md#data-manager) in the service account's place.
The data manager then sets up the project and saves its Upload Task, which gives the provider's contributors everything they need to send a batch.

**The example.** Each step ends with the provider `rapid-local-provider` of the [local stack](local.md), deployed and set up on 2026-12-13.
Its commands and outputs are real, and its IDs are the local Synapse's and LocalStack's.

### What the executor design needs

- **A data manager.** A [certified](../reference/glossary.md#certified-user) Synapse user, named by the bucket's [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), whose consent the executors act on. No long-lived token of theirs is stored: each run's tokens sit in a secret of that run alone, which Cleanup deletes once the run stops ([The data manager is the boundary](../how-it-works/access.md#the-data-manager-is-the-boundary)). The intake executor refuses a project that the data manager did not create.
- **The environment's executors**, deployed and registered in Synapse, each OAuth client with the exchange policy that ACT writes for it: [`rapid-infra-apply` and `rapid-intake`](../reference/glossary.md#executor) ([Register the executors](deploy.md#register-the-executors)).
- **A sidecar schema**, registered in Synapse as a [JSON schema](https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.JsonSchemaController), whose `$id` the project's [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id) names.
  Synapse validates a submitted sidecar against it whole, except each top-level array that the schema declares with `items` and nothing else that sees the array as a whole, which it validates an entry at a time.
  Only such arrays may take a sidecar past 1 MiB, so declare `distribution` and `subjects` that way.

### 1. Declare a data manager's provider

1. Copy the example's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry into [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), with [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id) in the place of [`service_account_id`](../reference/schemas.md#bucket.service_account_id), and set:
    - [`bucket_name`](../reference/schemas.md#bucket.bucket_name), a name no other S3 bucket has;
    - [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), the data manager's Synapse user ID;
    - [`source_id`](../reference/schemas.md#bucket.source_id) and [`contributor_id`](../reference/schemas.md#bucket.contributor_id), the values every sidecar for the bucket must carry;
    - optionally [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners), the other principals that may create a [storage location](../reference/glossary.md#storage-location) on the bucket.
2. Copy the example's [`projects`](../reference/schemas.md#synapsetemplate.projects) entry into [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and set:
    - [`name`](../reference/schemas.md#project.name), a project name that no other Synapse project has;
    - [`bucket`](../reference/schemas.md#project.bucket), `$ref.BucketName.<bucket_name>`;
    - [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id);
    - [`assignee`](../reference/schemas.md#project.assignee), the user or team that submits batches. When the assignee is not the data manager, the [`submissions`](../reference/glossary.md#submissions-folder) folder gets sharing settings of its own, `project_acl`'s with READ, CREATE and UPDATE added for the assignee, the access Synapse checks when it stores a submitted sidecar as its submitter; and the [`intake-reports`](../reference/glossary.md#intake-reports-folder) folder adds [`download`](../reference/schemas.md#acl.download) for the assignee, who reads its runs' reports there;
    - [`sts_acl`](../reference/schemas.md#project.sts_acl), the uploaders at [`edit_delete`](../reference/schemas.md#acl.edit_delete), the only level at which Synapse issues [upload credentials](../reference/glossary.md#upload-credentials);
    - [`project_acl`](../reference/schemas.md#project.project_acl), the contributors at [`view`](../reference/schemas.md#acl.view) or [`download`](../reference/schemas.md#acl.download), since Synapse shows a task's runs only to a principal that can read its project, and anyone else who reads the project;
    - optionally [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version), the attestation text version that the contributors accept with each submission;
    - optionally [`report_acl`](../reference/schemas.md#project.report_acl), [`notify`](../reference/schemas.md#project.notify) and [`next_task_template`](../reference/schemas.md#project.next_task_template).

**Example:** the local stack's two files, as [`tools/local_stack.py setup`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) writes them, with a comment on every value.
The provider's own entries are the one under [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) and the one under [`projects`](../reference/schemas.md#synapsetemplate.projects).
The other keys are the environment's.

```yaml title="config/aws/local.yaml"
# yaml-language-server: $schema=../../schema/rapid-config.schema.json#/definitions/AwsEnvConfig
# Written by tools/local_stack.py setup for this machine's local stack (docs/develop/local.md)
AWS_ACCOUNT: '000000000000'  # the AWS account the stack deploys to: LocalStack's
SYNAPSE:  # the Synapse stack that the executors work with
  endpoint: http://localhost:8080/services-repository-develop-SNAPSHOT  # the local Synapse's base URL
  api_url: http://backend:8080/services-repository-develop-SNAPSHOT  # where the functions call the local Synapse, on its Docker network
  web_url: http://localhost:8888  # the local Synapse's web client, where each message's link goes
  aws_account_ids:  # the AWS accounts that Synapse reads and writes the provider bucket from
  - '000000000000'  # LocalStack's account, the only one in the local stack
  executors:  # the OAuth client of each executor that the stack runs
    rapid-intake:  # the intake executor, which registers each submitted batch
      client_id: '100001'  # the intake executor's OAuth client ID in the local Synapse
    cirro-qc-stub:  # the QC stand-in, which runs after each intake run that succeeded
      client_id: '100002'  # the QC stand-in's OAuth client ID in the local Synapse
SYNC:  # how each intake run registers its files
  files_per_batch: 1  # one file per Sync invocation, since LocalStack runs no ItemBatcher
TELEMETRY:  # the executors' traces
  enabled: false  # the functions export no traces
BUCKETS:  # the provider buckets
- bucket_name: rapid-local-provider  # the provider bucket's name, unique across S3
  data_manager_id: '3412393'  # the Synapse user the executors act for: local-data-manager
  source_id: example-source-local  # the sourceId that every sidecar for this bucket carries
  contributor_id: example-contributor-local  # the contributorId that every sidecar for this bucket carries
```

```yaml title="config/synapse/local.yaml"
# yaml-language-server: $schema=../../schema/rapid-config.schema.json#/definitions/SynapseTemplate
# Written by tools/local_stack.py setup for this machine's local stack (docs/develop/local.md)
projects:  # one Synapse project per provider bucket
- name: RAPID local provider 3412393  # the Synapse project's name, unique across Synapse
  bucket: $ref.BucketName.rapid-local-provider  # the BUCKETS entry whose bucket_name is rapid-local-provider
  sidecar_schema_id: rapid.local-Sidecar-1.1.0  # the Synapse JSON schema that each submitted sidecar must match
  assignee: '3412394'  # the user who may submit to the Upload Task, local-contributor: the submissions folder's own sharing gives them READ, CREATE and UPDATE, and the reports folder's download
  attestation_text_version: intake-attestation-v1  # the attestation text version that the contributor accepts
  next_task_template:  # the task that Synapse creates after each batch whose run SUCCEEDED
    data_type: qc:${sourceId}:${batchId}  # the next task's dataType, with the batch's sourceId and batchId filled in
    executor_id: cirro-qc-stub  # the executor that runs the next task
  project_acl:  # the project's exact sharing settings
    view:  # Can view, which shows the contributor the Upload Task's runs
      user_ids:  # the Synapse users at that level
      - 3412394  # local-contributor
  sts_acl:  # the sts folder's exact sharing settings
    edit_delete:  # Can edit and delete, the level at which Synapse issues upload credentials
      user_ids:  # the Synapse users at that level
      - 3412394  # local-contributor
```

### 2. Deploy the AWS resources

Deploy the environment from a laptop with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) ([Deploy from a laptop](deploy.md#deploy-from-a-laptop)), or the local stack with [`tools/local_stack.py up`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) ([Running the local stack](local.md)).

**Result:** [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) creates the bucket, its policy and its [`owner.txt`](../reference/glossary.md#owner-txt), which lists the data manager, and gives the state machines the project's settings.
[`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies no project of a data manager's bucket: the apply executor does ([Set up the Synapse project](#3-set-up-the-synapse-project)).

**Example:** the local stack, deployed again with [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/), changes nothing.

```console
$ cd infra && pulumi up --stack local --yes
Outputs:
    cirroStubUrl   : "http://uquc2yqeotjbsic8ylbfl6xyrfeo3xvt.lambda-url.us-east-1.localhost.localstack.cloud:4566/"
    dashboard      : "https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1#dashboards/dashboard/rapid-local"
    invokeFunction : "rapid-local-invoke"
    invokeUrl      : "http://p3bp2rz2zox60sxahbnvhsuyul4itrbf.lambda-url.us-east-1.localhost.localstack.cloud:4566/"
    providerBuckets: ["rapid-local-provider"]
    replicaBucket  : "rapid-local-replica-000000000000"
    resultsBucket  : "rapid-local-results-000000000000"
    stateMachines  : {intake: "arn:aws:states:us-east-1:000000000000:stateMachine:rapid-local-intake"}
Resources:
    95 unchanged
```

#### What the executor design deploys { #what-the-executor-design-deploys }

The stack's 95 resources, and the stack itself, grouped by kind.
Every name starts with the environment's prefix, `rapid-local`, but a provider bucket's, which is its [`bucket_name`](../reference/schemas.md#bucket.bucket_name), and the run explorer's, `customWidget-rapid-local-explorer`.

| Kind | In the example | Code |
|---|---|---|
| Buckets | The provider's `rapid-local-provider`, the [results bucket](../reference/glossary.md#results-bucket) `rapid-local-results-000000000000` and the replica `rapid-local-replica-000000000000`, each with Block Public Access, owner-enforced objects, SSE-S3 encryption and versioning. The provider's bucket also has CORS for browser uploads from Synapse and its [`owner.txt`](../reference/glossary.md#owner-txt), `3412393`; the results bucket and the replica each have a lifecycle rule for `runs/`. | [`provider_bucket`, `secure_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), [`infra/__main__.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |
| Bucket policies | One per bucket, each denying any request without TLS. The provider's also lets Synapse's AWS accounts list, read and write it, and makes upload sessions write-only ([What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload)). | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| Replication | The role `rapid-local-replication`, and a replication rule and role policy for each of the provider, results and Pulumi state buckets, to the replica in us-west-2. | [`Replication`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| KMS key | `token-key`, with the alias `alias/rapid-local-tokens`: the key of every run's token secret, rotated yearly. | [`token_key`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Functions | `rapid-local-invoke`, `-prepare`, `-resolve-storage`, `-sync`, `-finalize`, `-cleanup`, `-cirro-qc-stub` and `customWidget-rapid-local-explorer`, each with its own role and role policy, a 365-day log group and an errors alarm. | [`function`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py), [`intake_functions`, `front_doors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py), [`explorer`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/dashboard.py) |
| Function URLs | `invoke-url`, Invoke's, which is the stack output [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), and `cirro-qc-stub-url`, the output [`cirroStubUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py). Each has two permissions that let any caller reach it, since the subject token in each call authenticates it. | [`_public_url`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| State machine | `rapid-local-intake`, with its role `rapid-local-states`, and a 365-day log group for each of the intake and apply state machines. | [`state_machines`, `intake_definition`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| EventBridge | `rapid-local-run-stopped`, which invokes Cleanup for every stopped execution, and `rapid-local-run-failed`, which emails each failed one to the alarm topic, with their targets. | [`front_doors`, `failed_runs`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Queue | `rapid-local-cleanup-dlq`, Cleanup's dead-letter queue and on-failure destination, with its policy. | [`front_doors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |
| Alarms | Ten: each function's errors alarm, and the queue's depth and age alarms. They notify the topic `rapid-local-alarms`, which has its own policy. The dashboard `rapid-local` shows them. | [`function`, `queue_age_alarm`, `alarm_topic`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/functions.py), [`dashboard`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/dashboard.py) |
| Secrets | None in the stack. Each executor's client secret, `rapid-local/executor/<executorId>`, is made outside it ([Register the executors](deploy.md#register-the-executors)), and Invoke makes each run's token secret, `rapid-local/run/<executorId>/<run ID>`, for that run alone. | [`front_doors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) |

A stack whose [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) has `rapid-infra-apply` also has the apply executor: its ECR repository and image, its function and its state machine.

??? example "Every resource of the example, by kind"
    The resources of `pulumi stack export --stack local`, each as its Pulumi type, its name and its ID.

    ```text title="Buckets (25)"
    bucket  bucket-rapid-local-provider  rapid-local-provider
    bucket  replica  rapid-local-replica-000000000000
    bucket  results  rapid-local-results-000000000000
    bucketCorsConfiguration  bucket-rapid-local-provider-cors  rapid-local-provider
    bucketLifecycleConfiguration  replica-lifecycle  rapid-local-replica-000000000000
    bucketLifecycleConfiguration  results-lifecycle  rapid-local-results-000000000000
    bucketObjectv2  bucket-rapid-local-provider-owner-txt  rapid-local-provider/owner.txt
    bucketOwnershipControls  bucket-rapid-local-provider-ownership  rapid-local-provider
    bucketOwnershipControls  replica-ownership  rapid-local-replica-000000000000
    bucketOwnershipControls  results-ownership  rapid-local-results-000000000000
    bucketPolicy  bucket-rapid-local-provider-policy  rapid-local-provider
    bucketPolicy  replica-policy  rapid-local-replica-000000000000
    bucketPolicy  results-policy  rapid-local-results-000000000000
    bucketPublicAccessBlock  bucket-rapid-local-provider-public-access-block  rapid-local-provider
    bucketPublicAccessBlock  replica-public-access-block  rapid-local-replica-000000000000
    bucketPublicAccessBlock  results-public-access-block  rapid-local-results-000000000000
    bucketReplicationConfig  bucket-rapid-local-provider-replication  rapid-local-provider
    bucketReplicationConfig  results-replication  rapid-local-results-000000000000
    bucketReplicationConfig  state-replication  rapid-local-pulumi-state-000000000000
    bucketServerSideEncryptionConfiguration  bucket-rapid-local-provider-encryption  rapid-local-provider
    bucketServerSideEncryptionConfiguration  replica-encryption  rapid-local-replica-000000000000
    bucketServerSideEncryptionConfiguration  results-encryption  rapid-local-results-000000000000
    bucketVersioning  bucket-rapid-local-provider-versioning  rapid-local-provider
    bucketVersioning  replica-versioning  rapid-local-replica-000000000000
    bucketVersioning  results-versioning  rapid-local-results-000000000000
    ```

    ```text title="Policies and roles (29)"
    permission  cirro-qc-stub-url-invoke-permission  cirro-qc-stub-url-invoke-permission-730e30b
    permission  cirro-qc-stub-url-permission  cirro-qc-stub-url-permission-5a706cc
    permission  cleanup-from-events  cleanup-from-events-10f53f2
    permission  invoke-url-invoke-permission  invoke-url-invoke-permission-c79163f
    permission  invoke-url-permission  invoke-url-permission-df58965
    queuePolicy  cleanup-dlq-policy  http://sqs.us-east-1.localhost.localstack.cloud:4566/000000000000/rapid-local-cleanup-dlq
    role  cirro-qc-stub-role  rapid-local-cirro-qc-stub-role
    role  cleanup-role  rapid-local-cleanup-role
    role  explorer-role  customWidget-rapid-local-explorer-role
    role  finalize-role  rapid-local-finalize-role
    role  invoke-role  rapid-local-invoke-role
    role  prepare-role  rapid-local-prepare-role
    role  replication-role  rapid-local-replication
    role  resolve-storage-role  rapid-local-resolve-storage-role
    role  states-role  rapid-local-states
    role  sync-role  rapid-local-sync-role
    rolePolicy  bucket-rapid-local-provider-replication-policy  rapid-local-replication:bucket-rapid-local-provider-replication-policy-bfee92b
    rolePolicy  cirro-qc-stub-policy  rapid-local-cirro-qc-stub-role:cirro-qc-stub-policy-be33e2a
    rolePolicy  cleanup-policy  rapid-local-cleanup-role:cleanup-policy-91d24e4
    rolePolicy  explorer-policy  customWidget-rapid-local-explorer-role:explorer-policy-79e51fe
    rolePolicy  finalize-policy  rapid-local-finalize-role:finalize-policy-3083c52
    rolePolicy  invoke-policy  rapid-local-invoke-role:invoke-policy-aabb8f2
    rolePolicy  prepare-policy  rapid-local-prepare-role:prepare-policy-ecbd392
    rolePolicy  resolve-storage-policy  rapid-local-resolve-storage-role:resolve-storage-policy-154293f
    rolePolicy  results-replication-policy  rapid-local-replication:results-replication-policy-91da313
    rolePolicy  state-replication-policy  rapid-local-replication:state-replication-policy-2cef61b
    rolePolicy  states-policy  rapid-local-states:states-policy-24fea8e
    rolePolicy  sync-policy  rapid-local-sync-role:sync-policy-eda96cf
    topicPolicy  alarms-policy  arn:aws:sns:us-east-1:000000000000:rapid-local-alarms
    ```

    ```text title="KMS (2)"
    alias  token-key-alias  alias/rapid-local-tokens
    key  token-key  f1f70504-cba5-4143-bb65-5c544f71c7c7
    ```

    ```text title="Functions, function URLs and an invoke config (11)"
    function  cirro-qc-stub  rapid-local-cirro-qc-stub
    function  cleanup  rapid-local-cleanup
    function  explorer  customWidget-rapid-local-explorer
    function  finalize  rapid-local-finalize
    function  invoke  rapid-local-invoke
    function  prepare  rapid-local-prepare
    function  resolve-storage  rapid-local-resolve-storage
    function  sync  rapid-local-sync
    functionEventInvokeConfig  cleanup-on-failure  rapid-local-cleanup
    functionUrl  cirro-qc-stub-url  rapid-local-cirro-qc-stub
    functionUrl  invoke-url  rapid-local-invoke
    ```

    ```text title="Queues, topics, EventBridge and state machines (7)"
    eventRule  failed-rule  rapid-local-run-failed
    eventRule  stopped-rule  rapid-local-run-stopped
    eventTarget  failed-target  rapid-local-run-failed-failed-target-c0a3b23
    eventTarget  stopped-target  rapid-local-run-stopped-stopped-target-df742d9
    queue  cleanup-dlq  http://sqs.us-east-1.localhost.localstack.cloud:4566/000000000000/rapid-local-cleanup-dlq
    stateMachine  intake  arn:aws:states:us-east-1:000000000000:stateMachine:rapid-local-intake
    topic  alarms  arn:aws:sns:us-east-1:000000000000:rapid-local-alarms
    ```

    ```text title="Alarms, the dashboard and log groups (21)"
    dashboard  dashboard  rapid-local
    logGroup  cirro-qc-stub-logs  /aws/lambda/rapid-local-cirro-qc-stub
    logGroup  cleanup-logs  /aws/lambda/rapid-local-cleanup
    logGroup  explorer-logs  /aws/lambda/customWidget-rapid-local-explorer
    logGroup  finalize-logs  /aws/lambda/rapid-local-finalize
    logGroup  invoke-logs  /aws/lambda/rapid-local-invoke
    logGroup  prepare-logs  /aws/lambda/rapid-local-prepare
    logGroup  rapid-local-apply-logs  /aws/vendedlogs/states/rapid-local-apply
    logGroup  rapid-local-intake-logs  /aws/vendedlogs/states/rapid-local-intake
    logGroup  resolve-storage-logs  /aws/lambda/rapid-local-resolve-storage
    logGroup  sync-logs  /aws/lambda/rapid-local-sync
    metricAlarm  cirro-qc-stub-errors  rapid-local-cirro-qc-stub-errors
    metricAlarm  cleanup-dlq-age  rapid-local-cleanup-dlq-age
    metricAlarm  cleanup-dlq-depth  rapid-local-cleanup-dlq-depth
    metricAlarm  cleanup-errors  rapid-local-cleanup-errors
    metricAlarm  explorer-errors  customWidget-rapid-local-explorer-errors
    metricAlarm  finalize-errors  rapid-local-finalize-errors
    metricAlarm  invoke-errors  rapid-local-invoke-errors
    metricAlarm  prepare-errors  rapid-local-prepare-errors
    metricAlarm  resolve-storage-errors  rapid-local-resolve-storage-errors
    metricAlarm  sync-errors  rapid-local-sync-errors
    ```

### 3. Set up the Synapse project

As the bucket's data manager, with a token of theirs in `SYNAPSE_AUTH_TOKEN`, run [`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py) `apply`:

```console
python tools/data_manager.py --env <env> --bucket <bucket_name> apply
```

**Result:** the script saves the bucket's config task in the environment's [`control_project_id`](../reference/schemas.md#synapsetemplate.control_project_id), with the `dataType` `config:<bucket_name>`, starts a run of it, and prints the run.
Synapse invokes the apply executor, [`rapid-infra-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_apply/apply.py), for that run, and the executor acts for the data manager on that run only.
It applies the project's synapseformation template ([`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py)) as the Pulumi stack `<env>-<bucket_name>` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)), then checks that Synapse matches it.
Run it again after each change to the project's config.

**Example:** the local stack has no apply executor, so [`tools/local_stack.py project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) applies the same template as the data manager.
Here it applies a change of the project's config to a project set up already: the contributor's `view` in `project_acl`, and the `intake-reports` folder's own sharing settings for the assignee.

```console
$ python tools/local_stack.py project
 ~  pulumi-python:dynamic:Resource project_acl updating (0s) [diff: ~grants]
 +  pulumi-python:dynamic:Resource report_folder_acl creating (0s)
 +  pulumi-python:dynamic:Resource report_folder_acl created (0.19s)
 ~  pulumi-python:dynamic:Resource project_acl updated (0.23s) [diff: ~grants]
...
Resources:
    + 1 created
    ~ 1 updated
    2 changes. 12 unchanged
project syn9602620, folders {'data': 'syn9602624', 'submissions': 'syn9602622', 'reports': 'syn9602623', 'sts': 'syn9602621'}: {'create': 1, 'same': 12, 'update': 1}
```

### 4. Save the Upload Task

Once the apply run has completed, save the project's [Upload Task](../reference/glossary.md#upload-task) as the data manager, with `upload-task`:

```console
python tools/data_manager.py --env <env> --bucket <bucket_name> upload-task
```

**Result:** the script prints the task, whose `taskId` each contributor submits to.
The task names the project's storage location and its folders, found by their names, the sidecar schema, the intake executor, the data manager as its run-as user, and the project's [`assignee`](../reference/schemas.md#project.assignee) and [`next_task_template`](../reference/schemas.md#project.next_task_template).
It also sets `heartbeatSeconds` to 2,700 ([The run's progress](../how-it-works/run.md#the-runs-progress)), and `onErrorNotifyPrincipalId` to the first principal of the project's [`notify.failure`](../reference/schemas.md#notify.failure), when it lists one.
Synapse saves a task's run-as user only from that user's own credentials, so no executor saves it.

**Example:**

```console
$ SYNAPSE_AUTH_TOKEN=<the data manager's token> python tools/data_manager.py --env local --bucket rapid-local-provider upload-task
{"taskId": 1001, "dataType": "upload:example-source-local", "projectId": "syn9602620", "assigneePrincipalId": "3412394",
 "taskProperties": {"concreteType": "org.sagebionetworks.repo.model.curation.execution.UploadTaskProperties",
  "sourceId": "example-source-local", "dataStorageLocationId": 3, "dataFolderId": "syn9602624",
  "submissionsFolderId": "syn9602622", "reportFolderId": "syn9602623", "sidecarSchemaId": "rapid.local-Sidecar-1.1.0",
  "executorId": "rapid-intake", "runAsPrincipalId": 3412393, "heartbeatSeconds": 2700,
  "nextTaskTemplate": {"dataType": "qc:${sourceId}:${batchId}", "executorId": "cirro-qc-stub"}}, ...}
```

### What connects a data manager's provider to Synapse { #what-connects-in-the-executor-design }

Each Synapse object below is one resource of the project's template, or one object that the data manager or the executors' registration saves, and each one points at an AWS resource of the stack.

| Synapse object | In the example | Connects to | Made by | Synapse's docs |
|---|---|---|---|---|
| The project's [storage location](../reference/glossary.md#storage-location) without STS, [`bucket_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), which requires entity authorization | location `3` on `rapid-local-provider` | the provider bucket, whose [`owner.txt`](../reference/glossary.md#owner-txt) lists the location's creator, the data manager, and whose every file Synapse serves only through its FileEntity | the apply executor ([`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py)) | [ExternalS3StorageLocationSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/ExternalS3StorageLocationSetting.html), [custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html) |
| The project's upload destination, [`project_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | location `3`, the project's only one | that storage location, so every registered file is on the bucket | the apply executor | [UploadDestinationListSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/UploadDestinationListSetting.html) |
| The `submissions` and `intake-reports` folders' upload destinations, [`submissions_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`report_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | location `1`, Synapse's own storage | Synapse's own bucket, so no sidecar or report is on the provider bucket | the apply executor | [UploadDestinationListSetting](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/project/UploadDestinationListSetting.html) |
| The project, [`project`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `syn9602620`, `RAPID local provider 3412393` | its upload destination | the apply executor | [Project](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Project.html) |
| The folders [`sts_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), [`submissions_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), [`data_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`report_folder`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `sts` `syn9602621`, `submissions` `syn9602622`, `data` `syn9602624` and `intake-reports` `syn9602623` | the bucket's keys, which `data` mirrors | the apply executor | [Folder](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/Folder.html) |
| The `sts` folder's STS storage location and upload destination, [`sts_location`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and [`sts_uploads`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | an STS location on `rapid-local-provider` | the provider bucket, whose policy makes the folder's upload credentials write-only | the apply executor | [STS storage locations](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3) |
| The ACLs [`project_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py), [`sts_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) and, with a [`report_acl`](../reference/schemas.md#project.report_acl) or an [`assignee`](../reference/schemas.md#project.assignee) other than the data manager, [`report_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `3412394` at [`edit_delete`](../reference/schemas.md#acl.edit_delete) on `sts`, at [`view`](../reference/schemas.md#acl.view) on the project and at [`download`](../reference/schemas.md#acl.download) on `intake-reports` | the teams and users that config lists, which exist in Synapse already | the apply executor | [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html), [teams](https://help.synapse.org/synapse-docs/teams) |
| The `submissions` folder's ACL, [`submissions_folder_acl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py) | `3412394`, the [`assignee`](../reference/schemas.md#project.assignee), with READ, CREATE and UPDATE | the Upload Task's assignee, beside [`project_acl`](../reference/schemas.md#project.project_acl)'s grants | the apply executor, from [`assignee`](../reference/schemas.md#project.assignee), when the assignee is not the data manager | [AccessControlList](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/AccessControlList.html) |
| The [Upload Task](../reference/glossary.md#upload-task) | `1001`, `upload:example-source-local` | the storage location, the folders, the sidecar schema, the intake executor and its run-as user | [`tools/data_manager.py upload-task`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py), as the data manager | [CurationTask](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/curation/CurationTask.html) |
| The config task | none locally | the apply executor, whose run applies the project | [`tools/data_manager.py apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py), as the data manager | [CurationTask](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/curation/CurationTask.html) |
| The executor registrations `rapid-intake` and `cirro-qc-stub` | endpoint `http://localhost:8082/lambda-url/p3bp2rz2zox60sxahbnvhsuyul4itrbf/` and launch URL `http://localhost:8082/lambda-url/uquc2yqeotjbsic8ylbfl6xyrfeo3xvt/` | Invoke's function URL, [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), and the stub's, [`cirroStubUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) | registered in Synapse ([Register the executors](deploy.md#register-the-executors)); locally [`tools/local_stack.py register`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) | [curation task API](https://rest-docs.synapse.org/rest/#org.sagebionetworks.repo.web.controller.CurationTaskController) |
| Each executor's OAuth client | clients `100001` and `100002` | the client's secret, `rapid-local/executor/<executorId>` in Secrets Manager, which only that executor's front door reads | made in Synapse ([Register the executors](deploy.md#register-the-executors)); locally [`tools/local_stack.py setup`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) | [OAuthClient](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/oauth/OAuthClient.html) |

```mermaid
flowchart LR
    subgraph aws["AWS: the stack, by pulumi up"]
        bucket[("Provider bucket<br>rapid-local-provider")]
        owner["owner.txt<br>the data manager"]
        policy["Bucket policy<br>upload sessions write-only"]
        invoke["Invoke function URL<br>invokeUrl"]
        stub["cirro-qc-stub function URL<br>cirroStubUrl"]
        secret["Client secrets<br>rapid-local/executor/*"]
        sm["intake state machine"]
    end
    subgraph synapse["Synapse: the project, by the apply executor"]
        loc["Storage location<br>without STS, protected"]
        stsloc["STS storage location"]
        synstore[("Synapse's own storage<br>location 1")]
        project["Project"]
        sts["sts folder"]
        subm["submissions folder"]
        data["data folder"]
        reports["intake-reports folder"]
        acl["ACLs from config<br>teams and users"]
        subacl["submissions ACL<br>the assignee"]
    end
    subgraph registered["Synapse: saved by the data manager, or registered"]
        task["Upload Task"]
        reg["Executor registrations<br>rapid-intake, cirro-qc-stub"]
        client["OAuth clients"]
    end
    owner --- bucket
    policy --- bucket
    loc -- "on" --> bucket
    stsloc -- "on" --> bucket
    project -- "upload destination" --> loc
    sts -- "upload destination" --> stsloc
    subm -- "upload destination" --> synstore
    reports -- "upload destination" --> synstore
    project --> sts
    project --> subm
    project --> data
    project --> reports
    acl -.-> project
    acl -.-> sts
    subacl -.-> subm
    task -. "assignee" .-> subacl
    task -- "storage location" --> loc
    task -- "folders" --> subm
    task -- "folders" --> data
    task -- "folders" --> reports
    task -- "executor" --> reg
    reg -- "endpointUrl" --> invoke
    reg -- "launchUrl" --> stub
    reg --- client
    client -. "secret" .-> secret
    invoke -- "starts" --> sm
```

### What the contributors then have

The contributors have the project, its [`sts`](../reference/glossary.md#sts-folder), [`submissions`](../reference/glossary.md#submissions-folder), `data` and [`intake-reports`](../reference/glossary.md#intake-reports-folder) folders, and its Upload Task, shared as [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl), [`report_acl`](../reference/schemas.md#project.report_acl) and [`assignee`](../reference/schemas.md#project.assignee) say.
Each contributor needs the `sts` folder's ID and the Upload Task's ID ([Your values](../contribute/index.md#your-values)).
[Before you start](../contribute/index.md#preconditions) lists what each contributor needs, and [Uploading, submitting and reading are separate grants](../how-it-works/access.md#uploading-submitting-and-reading-are-separate-grants) what each grant gives.

### Run it locally

[Running the local stack](local.md) deploys this example's stack on LocalStack, sets up its project in a local Synapse, and sends a batch through it, with one command.
