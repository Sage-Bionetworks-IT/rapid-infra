# RAPID intake

<!-- Written by tools/make_schema_docs.py from schema/src/: edit those, then run it. -->

The config files of rapid-infra (AwsConfig, SynapseTemplate) and the objects its pipeline writes. Each object is in definitions, by name.

The same, as one draft-07 document: [rapid-config.schema.json](rapid-config.schema.json); as OpenAPI 3.1 components: [openapi.json](openapi.json); as a page: [index.html](index.html). How intake is used, step by step: [USING.md](USING.md).

- Configuration: [AwsConfig](#awsconfig), [Sync](#sync), [Telemetry](#telemetry), [Bucket](#bucket), [Principals](#principals), [SynapseTemplate](#synapsetemplate), [Project](#project), [Acl](#acl), [Assignees](#assignees), [Notify](#notify)
- Pipeline objects: [FileAnnotations](#fileannotations), [FileStatus](#filestatus), [Outcome](#outcome), [OutcomeRow](#outcomerow), [ReportRow](#reportrow), [RunContext](#runcontext), [RunOutcome](#runoutcome)

## Adding a provider

A provider takes one entry in each config file, added in one pull request into the environment's branch (`dev` or `prod`), which deploys it. Each comment says what its key does; the AwsConfig and SynapseTemplate tables below describe every key.

```yaml
# config/aws/dev.yaml
BUCKETS:
  - bucket_name: rapid-dev-provider-example  # globally unique; also the stack name suffix
    service_account_id: "3631461"    # the Synapse user the pipeline runs as for this bucket
    source_id: example-source-dev    # a sidecar's sourceId must equal it
    contributor_id: example-contributor-dev  # and its contributorId this
    synapse_owners:                  # owner.txt; the service account is always added
      team_ids: [3627882]
    s3_user_arns: []                 # optional: IAM principals with read/write (not needed with STS)
    s3_admin_arns: []
    deny_delete_arns: []
    versioned: false                 # optional, default false
```

```yaml
# config/synapse/dev.yaml
projects:
  - name: RAPID dev provider example # Synapse project names are global
    bucket: $ref.BucketName.rapid-dev-provider-example  # the BucketName output of its stack
    sts_folder: sts                  # optional: the STS shim folder's name in the project
    acl:                             # optional: the project's sharing settings, exactly
      view:                          # view, download, edit, edit_delete or admin
        team_ids: [3629180]          # Synapse team IDs
        user_ids: [7000001]          # Synapse user IDs
    sts_acl:                         # optional: the sts folder's, exactly: who can upload
      edit_delete:                   # (none: only the service account)
        team_ids: [3629180]
    assignees:                       # optional: one team or user each
      upload:                        # assigned the project's upload task
        team_ids: [3629181]
      files:                         # assigned each batch's files task
        team_ids: [3629182]
    metadata_schema: org.example-intake.files-0.1.0  # optional: a Synapse JSON Schema $id
                                     # each file's annotations follow
    report_schema: org.example-intake.report-0.1.0   # optional: one each report row follows
    notify:                          # optional: messaged after each run, at most 50
      contributors:                  # distinct IDs in all
        user_ids: [7000001]
      failure:
        team_ids: [3412395]
      success:
        user_ids: [3412396]
```

## AwsConfig

**AWS config.** The CDK app's config: `config/aws/base.yaml` deep-merged with `config/aws/{env}.yaml`. The env file wins, nested mappings merge key by key, and lists are replaced. Synth validates the merged config. Each default is the value in `base.yaml`.

| Field | Type | Default | Description |
|---|---|---|---|
| `PROJECT_NAME` (required) | string<br>matches `^[A-Za-z][A-Za-z0-9-]*$` | `"rapid"` | **Project name.** The first part of every stack's name: `{PROJECT_NAME}-{env}-pipeline` and `{PROJECT_NAME}-{env}-bucket-{bucket_name}`. |
| `AWS_ACCOUNT` | string<br>matches `^[0-9]{12}$` |  | **AWS account.** The AWS account ID the environment deploys to: a deploy with credentials for any other account fails. Unset, the deploy's credentials choose the account. Example: `"631692904429"`. |
| `TAGS` | map of string<br>each value at most 256 characters | `{"CostCenter": "RAPID - ARPA-H - BP01 / 126500"}` | **Tags.** Tags added to every resource of every stack. |
| `DATA_STORE_TAGS` | map of string<br>each value matches `^[A-Za-z0-9 +=._:/@-]*$`<br>each value at most 256 characters | `{"VantaContainsUserData": "true", "VantaUserDataStored": "Data provider contributions that can contain controlled access data"}` | **Data store tags.** Tags added to the provider buckets only, where contributed data is stored. Vanta reads them to classify the data. |
| `SYNAPSE` (required) | object |  | **Synapse.** Synapse's own AWS resources. |
| `SYNAPSE.aws_account_id` (required) | string<br>matches `^[0-9]{12}$` | `"325565585839"` | **Synapse's AWS account.** Synapse's AWS account ID, which reads and writes the buckets for Synapse uploads and downloads: https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html |
| `SYNC` (required) | [Sync](#sync) |  | **Sync.** How the pipeline syncs a folder. |
| `ALARM_EMAIL` | string<br>matches `^([^@\s]+@[^@\s]+)?$` | `""` | **Alarm email.** The address every alarm emails (failed syncs, the sidecar DLQ, Lambda errors). Confirm the SNS subscription email once. Empty: no email. Example: `"aws-rapid-dev@sagebase.org"`. |
| `LAMBDA_ERROR_ALARMS` | object |  | **Lambda error alarms.** The `Errors` alarm every Lambda function gets, which emails `ALARM_EMAIL`. |
| `LAMBDA_ERROR_ALARMS.errors_per_5_minutes` | integer<br>at least 1 | `1` | **Errors per 5 minutes.** The errors in 5 minutes at which a function's alarm fires. |
| `TELEMETRY` | [Telemetry](#telemetry) |  | **Telemetry.** The pipeline's traces. None: off. |
| `BUCKETS` | array of [Bucket](#bucket) | `[]` | **Buckets.** The Synapse-connected provider buckets, one stack each. No buckets: no pipeline stack either. |

## Sync

**Sync.** `SYNC`: how the pipeline syncs a folder once its sidecar lands.

| Field | Type | Default | Description |
|---|---|---|---|
| `files_per_batch` (required) | integer<br>at least 1 | `25` | **Files per sync run.** Files each sync Lambda run indexes, a batch of the Distributed Map; 1: one file per run. Set with `max_concurrency` from a measurement of a large batch. |
| `max_concurrency` | integer<br>at least 1 | `20` | **Concurrent sync Lambdas.** Sync Lambdas running at once for one sidecar: the Distributed Map's `MaxConcurrency`. The Synapse API's rate is the limit. |
| `tolerated_failure_percentage` | number<br>0 to 100 | `0` | **Tolerated failure percentage.** The percentage of a folder's files allowed to fail before the execution fails. 0: any failure fails it. |
| `prepare_memory_mb` (required) | integer<br>128 to 10240 | `2048` | **Prepare memory.** Memory (MB) of the Prepare Lambda, which parses the whole sidecar: Lambda's range. A batch that outgrows it fails. |
| `sync_memory_mb` (required) | integer<br>128 to 10240 | `1024` | **Sync memory.** Memory (MB) of the sync Lambda, each run a batch of `files_per_batch` files: Lambda's range. |
| `finalize_memory_mb` (required) | integer<br>128 to 10240 | `2048` | **Finalize memory.** Memory (MB) of the Finalize Lambda, which builds the whole report: Lambda's range. |
| `run_timeout_hours` (required) | integer<br>1 to 8760 | `24` | **Run timeout.** Hours a run may take before the state machine times it out: up to a year. |
| `runs_retention_days` | integer<br>at least 1 | `365` | **Run files retention.** Days each run's files (`runs/<runId>/`: its receipt, items and Map results) are kept in the results bucket. The run's report, in Synapse, is kept for good. |
| `submitter_wait_seconds` (required) | integer<br>0 to 840 | `300` | **Submitter wait.** Seconds a run waits for CloudTrail's record of who uploaded its sidecar (`submittedBy`) before it goes on without it, with a warning. CloudTrail usually delivers within 5 minutes. At most 840: the waiting Lambda's timeout is a minute more, within Lambda's 15 minutes. |
| `trail_retention_days` | integer<br>at least 1 | `365` | **Trail retention.** Days the sidecar trail's CloudTrail logs are kept. |

## Telemetry

**Telemetry.** `TELEMETRY`: OpenTelemetry traces of every pipeline Lambda, exported to CloudWatch (README "Telemetry"). Enabled, the pipeline stack also turns on X-Ray Transaction Search, a setting of the whole account and Region.

| Field | Type | Default | Description |
|---|---|---|---|
| `enabled` | boolean | `false` | **Enabled.** Whether the pipeline's Lambdas export traces. |
| `redact_attributes` | array of string<br>each matches `^[^,]+$` | `[]` | **Redacted attributes.** Span and event attributes whose values are replaced with `[REDACTED]` before export, e.g. the ones that can identify someone: `rapid.file.path`, `rapid.file.name`, `rapid.sidecar.key`, `exception.message`. `span.name` cuts every span name at its first `: `. Example: `["rapid.file.path", "rapid.file.name", "rapid.sidecar.key"]`. |

## Bucket

**Bucket.** A `BUCKETS` entry: a provider's S3 bucket, deployed by its own stack, `{PROJECT_NAME}-{env}-bucket-{bucket_name}`. Its Synapse project is in `config/synapse/{env}.yaml`.

| Field | Type | Default | Description |
|---|---|---|---|
| `bucket_name` (required) | string<br>matches `^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` |  | **Bucket name.** The globally unique S3 bucket name, unique in `BUCKETS`: S3's naming rules, without dots, since it also names the bucket's stack. `config/synapse/{env}.yaml` refers to the bucket by it. Example: `"rapid-dev-provider-example"`. |
| `service_account_id` (required) | string<br>matches `^[0-9]+$` |  | **Service account.** The Synapse user ID the pipeline logs in as for this bucket, with the PAT in the GitHub secret `SYNAPSE_AUTH_TOKEN_<id>`; one account can serve many buckets. It is added to `owner.txt`, must be certified, and sets up the bucket's project, since only a storage location's creator can index into it. Example: `"3631461"`. |
| `source_id` (required) | string<br>matches `^[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Source.** The source the bucket is registered for. Every sidecar's `sourceId` must equal it, so it must also match the pinned RDDC sidecar schema's `sourceId` pattern (synth checks). It labels every file, and names each batch's report and tasks. A batch's `batchId` is unique within its source. Example: `"example-source-dev"`. |
| `contributor_id` (required) | string |  | **Contributor.** The contributor the bucket is registered for. Every sidecar's `contributorId` must equal it, so it must also match the pinned RDDC sidecar schema's `contributorId` pattern (synth checks). It labels every file. Example: `"example-contributor-dev"`. |
| `synapse_owners` | [Principals](#principals) |  | **owner.txt.** The principals written to the bucket's `owner.txt`, which lists who may create a Synapse storage location on the bucket; the service account is always added. Synapse matches a user, or any team the user is in. |
| `s3_user_arns` | array of string<br>each matches `^arn:aws[a-z-]*:(iam\|sts)::[0-9]{12}:.+$` | `[]` | **S3 users.** IAM principals with read and write access to the bucket's objects. Not needed for Synapse STS uploads. |
| `s3_admin_arns` | array of string<br>each matches `^arn:aws[a-z-]*:(iam\|sts)::[0-9]{12}:.+$` | `[]` | **S3 administrators.** IAM principals with every S3 action on the bucket and its objects. |
| `deny_delete_arns` | array of string<br>each matches `^arn:aws[a-z-]*:(iam\|sts)::[0-9]{12}:.+$` | `[]` | **Denied deletes.** IAM principals denied every `s3:*Delete*` action on the bucket's objects. |
| `versioned` | boolean | `false` | **Versioned.** Whether S3 versioning is on for the bucket. |

## Principals

**Principals.** Synapse principals, by kind. Team IDs and user IDs share one ID space, so the kind is stated here: `tools/setup_synapse_projects.py` checks each ID against Synapse before it changes anything, and synth rejects an ID that a project lists as a team in one place and as a user in another. Either list may be left out.

| Field | Type | Default | Description |
|---|---|---|---|
| `team_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **Team IDs.** Synapse team IDs: every member of a team gets what the team is given. The setup script checks each is a team with `POST /teamList`. Example: `[3629180]`. |
| `user_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **User IDs.** Synapse user IDs. The setup script checks each is a user with `GET /userGroupHeaders/batch`. Example: `[7000001]`. |

Example:

```yaml
team_ids: [3629180]
user_ids: [7000001]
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
| `sts_folder` | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` | `"sts"` | **STS folder.** The empty folder at the project's root with an STS storage location on the whole bucket, from which those that `sts_acl` gives `edit_delete` get read-write STS credentials to upload. Files are indexed at the project root, mirroring S3. |
| `acl` | [Acl](#acl) |  | **Project sharing settings.** The project's sharing settings, made to match exactly. `view` shows the files' metadata. None: only the service account has access. |
| `sts_acl` | [Acl](#acl) |  | **STS folder sharing settings.** The sts folder's own sharing settings, not the project's, made to match the same way before its STS location is set. Synapse issues read-write STS credentials only with `edit_delete`, so only those it gives `edit_delete` can upload: list them only once the project's access requirement is set. None: only the service account, so no one can upload. |
| `assignees` | [Assignees](#assignees) |  | **Curation task assignees.** The principal each of the project's curation tasks is assigned to. None: the tasks are unassigned. |
| `metadata_schema` | string<br>matches `^[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*-[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*-[0-9]+\.[0-9]+\.[0-9]+$` |  | **Metadata schema.** A registered Synapse JSON Schema `$id` with its version, `<organization>-<schema>-<x.y.z>`. Before it writes a file, the sync Lambda checks the file's annotations from its sidecar item (FileAnnotations, without the run's own) against it: a file that does not follow it is `METADATA_MISSING` and not registered. It is bound to no entity, so it may reject other properties. The setup script checks it is registered. None: nothing is checked. Example: `"org.example-intake.files-0.1.0"`. |
| `report_schema` | string<br>matches `^[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*-[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*-[0-9]+\.[0-9]+\.[0-9]+$` |  | **Report schema.** A registered Synapse JSON Schema `$id` with its version, which Finalize binds to each batch's RecordSet when it publishes the report, so that a grid opened on the RecordSet validates every row (ReportRow: the report's columns, then one per annotation key). The setup script checks it is registered. None: nothing is bound. Example: `"org.example-intake.report-0.1.0"`. |
| `notify` | [Notify](#notify) |  | **Run notifications.** Who is messaged after each run. None: no one. |

## Acl

**Sharing settings.** Synapse sharing settings, by permission level: the levels of Synapse's sharing dialog, each with the principals that get it. The setup script makes the entity's own sharing settings exactly these, as CloudFormation makes a stack match its template: each principal gets exactly its level's access types, and every other principal (anyone shared by hand, public access) is removed, except the service account, whose access is never changed. A principal is under one level only, and the service account under none.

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
  team_ids: [3629180]
edit_delete:
  team_ids: [3453016]
```

## Assignees

**Curation task assignees.** The principal each curation task is assigned to (`POST /curation/task` `assigneePrincipalId`): exactly one team or user each, since Synapse assigns a task to one principal; every member of a team can work it. A task left out is unassigned.

| Field | Type | Default | Description |
|---|---|---|---|
| `upload` | [Principals](#principals) |  | **Upload task.** Assigned the project's file-based `upload` task, on the sts folder and the project's `files` file view, which the setup script creates. |
| `files` | [Principals](#principals) |  | **Files task.** Assigned each batch's file-based `files:<sourceId>:<batchId>` task, on the batch's file view, which the sample-sheet generator takes. |

Example:

```yaml
upload:
  team_ids: [3629181]
files:
  team_ids: [3629182]
```

## Notify

**Run notifications.** Who is messaged after each run (`POST /message`), by outcome: one Synapse message per run, which Synapse delivers by email, with a notice, the report's link and the run ID, never a path or a finding. Each principal gets it once, and each member of a team gets it. A message goes to at most 50 recipients, counted before a team is expanded, so the lists hold at most 50 distinct IDs together. The setup script checks the service account may message each team. No message when the lists are empty.

| Field | Type | Default | Description |
|---|---|---|---|
| `contributors` | [Principals](#principals) |  | **Contributors.** Messaged about a batch with findings (`SUCCEEDED_WITH_FINDINGS`, a rejected batch too): fixing the batch and uploading a new sidecar runs intake again. |
| `failure` | [Principals](#principals) |  | **Failure.** Messaged about a batch with findings, and a failed run (`FAILED`): uploading the same sidecar again once the cause is fixed resumes it. |
| `success` | [Principals](#principals) |  | **Success.** Messaged about a batch with findings, and a run that registered every file (`SUCCEEDED`). |

Example:

```yaml
contributors:
  user_ids: [7000001]
failure:
  team_ids: [3412395]
```

## FileAnnotations

**File annotations.** The Synapse annotations the pipeline sets on each file it registers, the same as the file's row's `annotations` in the receipt. Besides these, each field of the file's class in the pinned sidecar schema that holds a string, number, boolean or list of strings is an annotation of the same name, but its file handle's fields, `description` and `subjectIds`. Each `additionalProperty` extension `ext:<namespace>:<key>` is the annotation `ext.<namespace>.<key>`, a list when the file gives it more than once. A key with no value is left out. Only the pipeline's keys are compared and replaced (the run context's `annotationKeys`, the run's own below, and every key that starts with `ext.`): an annotation a curator adds to a file is kept. A file's Synapse file handle also gets `contentType`, the file's `encodingFormat`.

| Field | Type | Default | Description |
|---|---|---|---|
| `modality` | string |  | **Modality.** The file's class's modality, from `rddc_classes.json` (not a sidecar field). |
| `resourceType` | string |  | **Resource type.** The sidecar's `resourceType`, for a `FhirNdjsonFile` or `FhirResourceFile`. |
| `recordCount` | integer |  | **Record count.** The sidecar's `recordCount`, when given. |
| `rddcFileId` | string |  | **RDDC file.** The file's `@id` in the sidecar. |
| `rddcClass` | string |  | **RDDC class.** The file's `additionalType`, without `rddc:`. |
| `fileSetId` | string or array |  | **File set.** The `@id` of each file set whose `hasPart` lists the file (globs do not count); a list when several. |
| `conformsTo` | string or array |  | **Conforms to.** Those file sets' `conformsTo`; a list when several. |
| `directIdentifiersRemoved` | boolean |  | **Direct identifiers removed.** Sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `false`. |
| `synthetic` | boolean |  | **Synthetic.** Sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `false`. |
| `containsDates` | boolean |  | **Contains dates.** Sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `true`. |
| `containsSubStateGeography` | boolean |  | **Contains sub-state geography.** Sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `true`. |
| `containsFreeText` | boolean |  | **Contains free text.** Sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `true`. |
| `containsBiometricIdentifiers` | boolean |  | **Contains biometric identifiers.** Sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `true`. |
| `sourceId` | string |  | **Source.** The batch's `sourceId`. |
| `batchId` | string |  | **Batch.** The batch's `batchId`. |
| `contributorId` | string |  | **Contributor.** The batch's `contributorId`. |
| `sidecarId` | string |  | **Sidecar.** The sidecar's `@id`. |
| `sidecarVersion` | string |  | **Sidecar version.** The sidecar's RDDC version, `0.1.0`. |
| `submittedBy` | string |  | **Submitted by.** The Synapse user who uploaded the sidecar with Synapse STS credentials, from the upload's CloudTrail record (the STS session name), when known. |

## FileStatus

**File status.** A report row's `status`: what its file is after the run.

| Value | Description |
|---|---|
| `null` | **Qualifies.** In the receipt only: the file has no finding, so it is listed for registering. |
| `REGISTERED` | **Registered.** The file is in Synapse: `message` is `created`, `new version`, `metadata updated`, `annotations updated`, `provenance linked` or `unchanged`. |
| `MISSING` | **Missing.** The file is in the sidecar, not in S3. Not registered. |
| `SIZE_MISMATCH` | **Size mismatch.** The file has an S3 size other than its `contentSize`, or a `contentSize` that is not `<n> B`. Not registered. |
| `CHECKSUM_MISSING` | **Checksum missing.** The file has no `md5`, or one that is not 32 lowercase hex digits. Not registered. |
| `UNEXPECTED` | **Unexpected.** The file is in S3, not in the sidecar, or is another sidecar. Not registered. |
| `METADATA_MISSING` | **Metadata missing.** The sidecar's row when no `submittedBy` is known (`missingMetadata` is `["submittedBy"]`), or a file whose annotations do not follow the project's `metadata_schema`: `missingMetadata` lists the keys that fail, and `message` the errors. Not registered. |
| `ERROR` | **Error.** The sidecar's row of a rejected batch, with every issue in `message`, a file not registered because of it, or a file that failed (`indexing failed`) or was not processed (`not processed`). |
| `ORPHANED` | **Orphaned.** A file under the batch's Synapse folder that is in neither the sidecar nor S3. It is not deleted. |

## Outcome

**Outcome.** A run's outcome, Finalize's `outcome`.

| Value | Description |
|---|---|
| `SUCCEEDED` | **Succeeded.** Every row qualified or is `REGISTERED`. |
| `SUCCEEDED_WITH_FINDINGS` | **Succeeded with findings.** The batch was rejected, or a row has another status. The execution succeeds. |
| `FAILED` | **Failed.** A step failed, a file is `ERROR` in a batch that was not rejected, or the report could not be published. The execution fails, which emails `ALARM_EMAIL`. |

## OutcomeRow

**Outcome row.** One of a run outcome's `rows`: a report row (ReportRow), with its annotations in `annotations`, and `error`, which the report leaves out.

| Field | Type | Default | Description |
|---|---|---|---|
| `error` (required) | string or null |  | **Error.** A failed file's error (an `ERROR` row whose message is `indexing failed (<type>)`): its exception's type and message, at most 500 characters, as Sync's `file_sync` line logs it. The report, which anyone who can view the project can read, leaves it out. Null for any other row, and for each file of a failed Map batch (`cause` has the first failed batch's error). |

## ReportRow

**Report row.** One row of a run's report: in its receipt's `rows`, and as a record of the batch's RecordSet, `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder, keyed by `batchId` and `relativePath`. One per file in the sidecar, in S3 or under the batch's Synapse folder, plus the sidecar's own row when it has an issue or a warning. Its columns are in this order, then one column per annotation key a row has (FileAnnotations), sorted. In the CSV, a list is JSON, a boolean `true` or `false`, and a missing value an empty cell.

| Field | Type | Default | Description |
|---|---|---|---|
| `batchId` (required) | string |  | **Batch.** The run context's `batchId`. |
| `relativePath` (required) | string |  | **Relative path.** The file's path, relative to the batch folder. |
| `status` (required) | [FileStatus](#filestatus) |  | **Status.** What the file is after the run. |
| `expectedSize` (required) | integer or null |  | **Expected size.** The sidecar's `contentSize`, in bytes. |
| `observedSize` (required) | integer or null |  | **Observed size.** The size S3 lists, in bytes. |
| `expectedMd5` (required) | string or null |  | **Expected MD5.** The sidecar's `md5`. |
| `checksumVerification` (required) | string<br>always "UNVERIFIED" |  | **Checksum verification.** Always `UNVERIFIED`: no MD5 is ever verified. |
| `missingMetadata` (required) | array of string |  | **Missing metadata.** The metadata keys the file lacks. |
| `s3VersionId` (required) | string or null |  | **S3 version.** The S3 version ID of the file's latest version. |
| `fileHandleId` (required) | string or null |  | **File handle.** The file's Synapse file handle ID. |
| `entityId` (required) | string or null |  | **Entity.** The file's Synapse entity and version, `syn<id>.<version>`. |
| `message` (required) | string or null |  | **Message.** Why the file has its status: every finding, or every issue on a rejected sidecar's row. |
| `*` | any |  | **Annotation.** One column per annotation key a row has (FileAnnotations); in the receipt, the row's `annotations`. |

## RunContext

**Run context.** Prepare's output, the only thing the run's later states read; also the `runContext` of the run's receipt, `runs/<runId>/receipt.json` in the results bucket. The project, account and IDs come from config, never from the sidecar.

| Field | Type | Default | Description |
|---|---|---|---|
| `runId` (required) | string |  | **Run ID.** The Step Functions execution's name. |
| `executionArn` (required) | string |  | **Execution ARN.** The Step Functions execution's ARN. |
| `startTime` (required) | string<br>format date-time |  | **Start time.** When the execution started (ISO 8601), for Finalize's run duration. |
| `bucket` (required) | string |  | **Bucket.** The sidecar's bucket, a `BUCKETS` `bucket_name`. |
| `prefix` (required) | string |  | **Batch folder.** The sidecar's folder, which is the batch, ending in `/`; empty for a sidecar at the bucket's root, which is rejected. |
| `sidecarKey` (required) | string |  | **Sidecar key.** The sidecar's S3 key. |
| `sidecarVersionId` (required) | string or null |  | **Sidecar version.** The sidecar's S3 version ID; null when the bucket is not versioned. |
| `sidecarRequestId` (required) | string |  | **Sidecar upload request.** The S3 request ID of the sidecar's upload, which its CloudTrail record has too: WaitForSubmitter finds the uploader by it. |
| `sourceId` (required) | string |  | **Source.** The bucket's `source_id`. |
| `contributorId` (required) | string |  | **Contributor.** The bucket's `contributor_id`. |
| `batchId` (required) | string |  | **Batch.** The name of the batch's report and tasks: the sidecar's `batchId` if its `url` is its own folder, else a name made from the folder (`_root` for the bucket's root). |
| `folderBatchId` (required) | string |  | **Folder batch.** The name made from the batch's folder, which names its report, tasks and message instead of `batchId` when another folder holds that `batchId` (Finalize). |
| `sidecarId` (required) | string or null |  | **Sidecar.** The sidecar's `@id`, which every file the run indexes is annotated with; null for a rejected batch. |
| `sidecarVersion` (required) | string or null |  | **Sidecar version.** The sidecar's RDDC version, which every file the run indexes is annotated with; null for a rejected batch. |
| `projectName` (required) | string |  | **Project.** The name of the bucket's Synapse project. |
| `runAsPrincipalId` (required) | string |  | **Service account.** The bucket's `service_account_id`, which every Synapse call is made as. |
| `patSecretArn` (required) | string |  | **PAT secret.** The ARN of the pipeline's secret holding the service account's Synapse PAT. |
| `filesAssigneeId` (required) | string or null |  | **Files assignee.** The principal the batch's files task is assigned to: the project's `assignees.files`; null: unassigned. |
| `metadataSchema` (required) | string or null |  | **Metadata schema.** The project's `metadata_schema`, which each file's annotations must follow; null: none. |
| `reportSchema` (required) | string or null |  | **Report schema.** The project's `report_schema`, which Finalize binds to the batch's RecordSet; null: none. |
| `notify` (required) | map of array of string |  | **Notify.** The project's `notify`, every list with its principals' IDs, teams and users alike. |
| `annotationKeys` (required) | array of string |  | **Annotation keys.** The file annotations (FileAnnotations) the run owns, sorted: every one that `receipt.file_metadata` can set from a file's sidecar entry and class. Sync compares and replaces only these, those under `ext.` and the run's own attribution annotations. |
| `receiptKey` (required) | string |  | **Receipt.** The run's receipt in the results bucket: `runs/<runId>/receipt.json`, with the run context, the issues and the report rows. |
| `itemsKey` (required) | string |  | **Items.** The files to register, in the results bucket: `runs/<runId>/items.json`; empty when the batch is rejected. |
| `mapResultsPrefix` (required) | string |  | **Map results.** Where the Distributed Map writes its results, for Finalize: `runs/<runId>/map` in the results bucket. |
| `itemCount` (required) | integer<br>at least 0 |  | **Item count.** How many files are listed for registering. |
| `rejected` (required) | boolean |  | **Rejected.** Whether the batch is rejected: then no file is registered. |
| `busy` (required) | boolean |  | **Busy.** Whether another execution holds the batch folder's lock: then this one ends at once, as `BatchBusy`, and does nothing else. |
| `traceparent` (required) | string |  | **Trace parent.** The W3C traceparent of Prepare's span, the root of the run's trace, so that each later state's span is its child; empty when tracing is off. |

## RunOutcome

**Run outcome.** Finalize's record of a run, `runs/<runId>/outcome.json` in the results bucket: written by every run that reaches Finalize, rejected and failed runs too, and kept `SYNC.runs_retention_days`. The dashboard's run explorer reads it.

| Field | Type | Default | Description |
|---|---|---|---|
| `runId` (required) | string |  | **Run ID.** The Step Functions execution's name. |
| `bucket` (required) | string |  | **Bucket.** The sidecar's bucket, a `BUCKETS` `bucket_name`. |
| `prefix` (required) | string |  | **Batch folder.** The sidecar's folder, which is the batch, ending in `/`; empty for a sidecar at the bucket's root. |
| `sidecarKey` (required) | string |  | **Sidecar key.** The sidecar's S3 key: the row whose `relativePath` is this key in `prefix` is the sidecar's own, not a data file's. |
| `batchId` (required) | string |  | **Batch.** The name of the batch's report and tasks: the run context's `batchId`, or its `folderBatchId` when another folder holds that `batchId`. |
| `outcome` (required) | [Outcome](#outcome) |  | **Outcome.** The run's outcome, Finalize's `outcome`. |
| `cause` (required) | string or null |  | **Cause.** Why a `FAILED` run failed, the Fail state's cause: the caught step's error, the failed Map batches and the first one's error, the `ERROR` rows and their 3 most common messages, the failed files' 3 most common errors, and why the report was not published, each at most 300 characters. Null for any other outcome. |
| `rejected` (required) | boolean |  | **Rejected.** Whether the batch was rejected, by Prepare's checks or because another folder holds its `batchId`: then no file was registered, and the sidecar's row has every issue in `message`. |
| `submittedBy` (required) | string or null |  | **Submitted by.** The Synapse user whose STS credentials uploaded the sidecar; null when it is unknown (`submitter` says why). |
| `submitter` (required) | one of "SYNAPSE_STS", "OTHER_CREDENTIALS", "NO_RECORD", "NOT_CHECKED" |  | **Uploader.** How `submittedBy` was decided, from the CloudTrail record of the sidecar's upload (WaitForSubmitter). |
| `activityId` (required) | string or null |  | **Provenance activity.** The run's own provenance activity, which each file the run wrote is linked to (a file left `unchanged` keeps its own); Finalize deletes it when no file is. Null for a rejected batch or a run without storage. |
| `published` (required) | object or null |  | **Published.** What Finalize published to the project; null when it published nothing: the run had no storage (ResolveStorage failed), or publishing failed. |
| `published.recordSetId` (required) | string |  | **Report.** The batch's RecordSet, `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder. |
| `published.recordSetVersion` (required) | integer |  | **Report version.** The RecordSet's version this run stored. |
| `published.filesTaskId` (required) | integer or null |  | **Files task.** The batch's file-based curation task, `files:<sourceId>:<batchId>`, on the FileView; null until a run registers a file. |
| `published.fileViewId` (required) | string or null |  | **File view.** The batch's FileView, `files <sourceId> <batchId>`, of every file under its Synapse folder; null until a run registers a file. |
| `published.batchFolderId` (required) | string or null |  | **Synapse folder.** The Synapse folder at the batch's S3 folder, where its files are registered; null when there is none. |
| `rows` (required) | array of [OutcomeRow](#outcomerow) |  | **Rows.** The report's rows as Finalize published them, each with its annotations in `annotations`, as in the receipt, and a failed file's `error`. |
