# RAPID intake

<!-- Written by tools/make_schema_docs.py from schema/src/: edit those, then run it. -->

The config files of rapid-infra (AwsConfig, SynapseTemplate) and the objects its pipeline writes. Each object is in definitions, by name.

Every schema, as one draft-07 document: [rapid-config.schema.json](rapid-config.schema.json); as OpenAPI 3.1 components: [openapi.json](openapi.json).

- Configuration: [AwsConfig](#awsconfig), [Sync](#sync), [Bucket](#bucket), [Principals](#principals), [SynapseTemplate](#synapsetemplate), [Project](#project), [Acl](#acl)

## Adding a provider

A provider needs one entry in each config file, added in one pull request into the environment's branch (`dev` or `prod`); merging the pull request deploys the provider. Each comment says what its key does; the AwsConfig and SynapseTemplate tables below describe every key.

```yaml
# An example of a provider's BUCKETS entry in config/aws/{env}.yaml, with every key of a bucket,
# example names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what
# its key does; the Bucket table of schema/README.md describes each key in full
BUCKETS:
  - bucket_name: rapid-dev-provider-example  # the S3 bucket's name, globally unique; it also ends the stack's name
    service_account_id: "2000003"    # the Synapse user the pipeline runs as for this bucket
    source_id: example-source-dev    # a sidecar's sourceId must equal it
    contributor_id: example-contributor-dev  # a sidecar's contributorId must equal it
    synapse_owners:                  # the principals in owner.txt, plus the service account
      team_ids: [1000006]            # Synapse team IDs
```

```yaml
# An example of config/synapse/{env}.yaml with every key: one provider's project, with example
# names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what its key
# does; the SynapseTemplate table of schema/README.md describes each key in full
projects:
  - name: RAPID dev provider example # Synapse project names are global
    bucket: $ref.BucketName.rapid-dev-provider-example  # the BucketName output of its stack
    sts_folder: sts                  # optional: the STS shim folder's name in the project
    project_acl:                     # optional: the project's sharing settings, exactly
      edit:                          # view, download, edit, edit_delete or admin
        team_ids: [1000001]          # Synapse team IDs
        user_ids: [2000001]          # Synapse user IDs
```

## AwsConfig

**AWS config.** The CDK app's config: `config/aws/base.yaml` deep-merged with `config/aws/{env}.yaml`. The env file wins, nested mappings merge key by key, and lists are replaced. Synth validates the merged config. Each default is the value in `base.yaml`.

| Field | Type | Default | Description |
|---|---|---|---|
| `PROJECT_NAME` (required) | string<br>matches `^[A-Za-z][A-Za-z0-9-]*$` | `"rapid"` | **Project name.** The first part of every stack's name: `{PROJECT_NAME}-{env}-pipeline` and `{PROJECT_NAME}-{env}-bucket-{bucket_name}`. |
| `AWS_ACCOUNT` | string<br>matches `^[0-9]{12}$` |  | **AWS account.** The AWS account ID the environment deploys to: a deploy with credentials for any other account fails. Unset, the deploy's credentials choose the account. Example: `"631692904429"`. |
| `TAGS` | map of string<br>each value at most 256 characters | `{"CostCenter": "RAPID - ARPA-H - BP01 / 126500"}` | **Tags.** Tags added to every resource of every stack. |
| `DATA_STORE_TAGS` | map of string<br>each value matches `^[A-Za-z0-9 +=._:/@-]*$`<br>each value at most 256 characters | `{"VantaContainsUserData": "true", "VantaUserDataStored": "Data provider contributions that can contain controlled access data"}` | **Data store tags.** Tags added to the provider buckets only, where contributed data is stored. The compliance tool Vanta reads them to classify the data. |
| `SYNAPSE` (required) | object |  | **Synapse.** Synapse's own AWS resources. |
| `SYNAPSE.aws_account_id` (required) | string<br>matches `^[0-9]{12}$` | `"325565585839"` | **Synapse's AWS account.** Synapse's AWS account ID, which reads and writes the buckets for Synapse uploads and downloads: https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html |
| `SYNC` (required) | [Sync](#sync) |  | **Sync.** How the pipeline syncs a folder. |
| `ALARM_EMAIL` | string<br>matches `^([^@\s]+@[^@\s]+)?$` | `""` | **Alarm email.** The address every alarm emails (README "Alarms"). SNS first sends the address a subscription confirmation, and emails no alarm until it is confirmed. Empty: no email. Example: `"aws-rapid-dev@sagebase.org"`. |
| `LAMBDA_ERROR_ALARMS` | object |  | **Lambda error alarms.** The `Errors` alarm every Lambda function gets, which emails `ALARM_EMAIL`. |
| `LAMBDA_ERROR_ALARMS.errors_per_5_minutes` | integer<br>at least 1 | `1` | **Errors per 5 minutes.** The number of errors in 5 minutes at which a function's alarm fires. |
| `BUCKETS` | array of [Bucket](#bucket) | `[]` | **Buckets.** The Synapse-connected provider buckets, one stack each. With no buckets, no pipeline stack is deployed. |

## Sync

**Sync.** `SYNC`: how the pipeline syncs a folder once its sidecar lands.

| Field | Type | Default | Description |
|---|---|---|---|
| `max_concurrency` | integer<br>at least 1 | `10` | **Concurrent sync Lambdas.** Per-file sync Lambdas running at once for one sidecar: the Distributed Map's `MaxConcurrency`. The Synapse API's rate is the limit. |
| `tolerated_failure_percentage` | number<br>0 to 100 | `0` | **Tolerated failure percentage.** The percentage of a folder's files allowed to fail before the execution fails. 0: any failure fails it. |
| `results_retention_days` | integer<br>at least 1 | `90` | **Results retention.** Days the per-run result files are kept in the results bucket. |

## Bucket

**Bucket.** A `BUCKETS` entry: a provider's S3 bucket, deployed by its own stack, `{PROJECT_NAME}-{env}-bucket-{bucket_name}`. Its Synapse project is in `config/synapse/{env}.yaml`.

| Field | Type | Default | Description |
|---|---|---|---|
| `bucket_name` (required) | string<br>matches `^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` |  | **Bucket name.** The globally unique S3 bucket name, unique in `BUCKETS`. It follows S3's naming rules without dots, since it also names the bucket's stack. `config/synapse/{env}.yaml` refers to the bucket by this name. Example: `"rapid-dev-provider-example"`. |
| `service_account_id` (required) | string<br>matches `^[0-9]+$` |  | **Service account.** The Synapse user ID the pipeline logs in as for this bucket, with the personal access token (PAT) in the GitHub secret `SYNAPSE_AUTH_TOKEN_<id>`; one account can serve many buckets. It is added to `owner.txt`, must be certified, and sets up the bucket's project, since only a storage location's creator can index into it. Example: `"2000003"`. |
| `source_id` (required) | string<br>matches `^[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Source.** The source the bucket is registered for. Every sidecar's `sourceId` must equal it, so it must also match the pinned RDDC sidecar schema's `sourceId` pattern (synth checks it). It labels every file, and names each batch's report. A batch's `batchId` is unique within its source. Example: `"example-source-dev"`. |
| `contributor_id` (required) | string |  | **Contributor.** The contributor the bucket is registered for. Every sidecar's `contributorId` must equal it, so it must also match the pinned RDDC sidecar schema's `contributorId` pattern (synth checks it). It labels every file. Example: `"example-contributor-dev"`. |
| `synapse_owners` | [Principals](#principals) |  | **owner.txt.** The principals written to the bucket's `owner.txt`, which lists who may create a Synapse storage location on the bucket; the service account is always added. Synapse matches a user, or any team the user is in. |

## Principals

**Principals.** Synapse principals, by kind. Team IDs and user IDs share one ID space, so the kind is stated here: `tools/setup_synapse_projects.py` checks each ID against Synapse before it changes anything, and synth rejects an ID that a project lists as a team in one place and as a user in another. Either list may be left out.

| Field | Type | Default | Description |
|---|---|---|---|
| `team_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **Team IDs.** Synapse team IDs: every member of a team gets what the team is given. The setup script checks each is a team with `POST /teamList`. Example: `[1000001]`. |
| `user_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **User IDs.** Synapse user IDs. The setup script checks each is a user with `GET /userGroupHeaders/batch`. Example: `[2000001]`. |

Example:

```yaml
team_ids: [1000001]
user_ids: [2000001]
```

## SynapseTemplate

**Synapse template.** `config/synapse/{env}.yaml`: the Synapse resources of an environment, as `config/aws/{env}.yaml` declares its AWS resources. `tools/setup_synapse_projects.py` sets them up after every deploy, from the deploy's CDK outputs. An empty file has no projects.

| Field | Type | Default | Description |
|---|---|---|---|
| `projects` (required) | array of [Project](#project) | `[]` | **Projects.** One project per `BUCKETS` entry of the AWS config: synth fails for a bucket with none. |

## Project

**Project.** A provider's Synapse project, whose only upload destination is its bucket. `tools/setup_synapse_projects.py` sets it up after every deploy, logged in as the bucket's service account; a project made by hand would store uploads in Synapse's default storage until then.

| Field | Type | Default | Description |
|---|---|---|---|
| `name` (required) | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Name.** The Synapse project's name, unique in the template. Project names are global in Synapse: renaming one here makes a new project, so rename it in Synapse first. Example: `"RAPID dev provider example"`. |
| `bucket` (required) | string<br>matches `^\$ref\.BucketName\.[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` |  | **Bucket.** The project's bucket, as the `BucketName` output of its stack: `$ref.BucketName.<bucket_name>`, with a `BUCKETS` `bucket_name` of the environment's AWS config. The setup script resolves it from the deploy's CDK outputs. A bucket has one project. Example: `"$ref.BucketName.rapid-dev-provider-example"`. |
| `sts_folder` | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` | `"sts"` | **STS folder.** The empty folder at the project's root with an STS storage location on the whole bucket, from which those with edit and delete access to it get read-write STS credentials to upload. Files are indexed at the project root, mirroring S3. |
| `project_acl` | [Acl](#acl) |  | **Project sharing settings.** The project's sharing settings, made to match exactly. None: only the service account has access. |

## Acl

**Sharing settings.** Synapse sharing settings, by permission level: the levels of Synapse's sharing dialog, each with the principals that get it. The setup script makes the project's or sts folder's own sharing settings exactly these, as CloudFormation makes a stack match its template: each principal gets exactly its level's access types, and every other principal (anyone shared by hand, public access) is removed, except the service account, whose access is never changed. A principal is under one level only, and the service account under none.

| Field | Type | Default | Description |
|---|---|---|---|
| `view` | [Principals](#principals) |  | **Can view.** Access types: READ. |
| `download` | [Principals](#principals) |  | **Can download.** Access types: READ, DOWNLOAD. |
| `edit` | [Principals](#principals) |  | **Can edit.** Access types: READ, DOWNLOAD, CREATE, UPDATE. |
| `edit_delete` | [Principals](#principals) |  | **Can edit and delete.** Access types: READ, DOWNLOAD, CREATE, UPDATE, DELETE. |
| `admin` | [Principals](#principals) |  | **Administrator.** Access types: READ, DOWNLOAD, CREATE, UPDATE, DELETE, CHANGE_PERMISSIONS, CHANGE_SETTINGS, MODERATE. |

Example:

```yaml
edit:
  team_ids: [1000001]
edit_delete:
  team_ids: [1000007]
```
