# Configuration and record schemas

<!-- Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it. -->

The config files of rapid-infra (AwsConfig, SynapseTemplate) and the objects its pipeline writes. Each object is in definitions, by name.

Every schema, as one draft-07 document: [rapid-config.schema.json](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/rapid-config.schema.json); as OpenAPI 3.1 components: [openapi.json](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/openapi.json).

- Configuration: [AwsConfig](#awsconfig), [Sync](#sync), [Telemetry](#telemetry), [Bucket](#bucket), [Principals](#principals), [SynapseTemplate](#synapsetemplate), [Project](#project), [Acl](#acl), [Notify](#notify)
- Pipeline objects: [FileAnnotations](#fileannotations), [FileStatus](#filestatus), [Outcome](#outcome), [OutcomeRow](#outcomerow), [ReportRow](#reportrow), [RunContext](#runcontext), [RunOutcome](#runoutcome)

## Adding a provider

A provider needs one entry in each config file, added in one pull request into the environment's branch (`dev` or `prod`); merging the pull request deploys the provider. Each comment says what its key does; the AwsConfig and SynapseTemplate tables below describe every key.

```yaml
# An example of a provider's BUCKETS entry in config/aws/{env}.yaml, with every key of a bucket,
# example names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what
# its key does; the Bucket table of docs/reference/schemas.md describes each key in full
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
# does; the SynapseTemplate table of docs/reference/schemas.md describes each key in full
projects:
  - name: RAPID dev provider example # the Synapse project's name, unique across Synapse
    bucket: $ref.BucketName.rapid-dev-provider-example  # the BucketName output of the bucket's stack
    sts_folder: sts                  # optional: the name of the folder that issues upload credentials
    project_acl:                     # optional: the project's exact sharing settings
      view:                          # a permission level: view, download, edit, edit_delete or admin
        team_ids: [1000001]          # Synapse team IDs
        user_ids: [2000001]          # Synapse user IDs
    sts_acl:                         # optional: the sts folder's exact sharing settings
      edit_delete:                   # the level Synapse requires for upload credentials
        team_ids: [1000001]          # Synapse team IDs
    report_acl:                      # optional: more principals with access to the reports only
      download:                      # the level that opens and downloads a report
        team_ids: [1000002]          # Synapse team IDs
    notify:                          # optional: who is messaged after each run, 50 distinct IDs at most
      contributors:                  # messaged when a batch has findings
        user_ids: [2000001]          # Synapse user IDs
      failure:                       # messaged when a batch has findings or a run fails
        team_ids: [1000005]          # Synapse team IDs
      success:                       # messaged when a batch has findings or a run registers every file
        user_ids: [2000002]          # Synapse user IDs
```

## AwsConfig

**AWS config.** The CDK app's config: `config/aws/base.yaml` deep-merged with `config/aws/{env}.yaml`. The env file wins, nested mappings merge key by key, and lists are replaced. Synth validates the merged config. Each default is the value in `base.yaml`.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="awsconfig.project_name"></a>`PROJECT_NAME` (required) | string<br>matches `^[A-Za-z][A-Za-z0-9-]*$` | `"rapid"` | **Project name.** The first part of every stack's name: `{PROJECT_NAME}-{env}-pipeline` and `{PROJECT_NAME}-{env}-bucket-{bucket_name}`. |
| <a id="awsconfig.aws_account"></a>`AWS_ACCOUNT` | string<br>matches `^[0-9]{12}$` |  | **AWS account.** The AWS account ID the environment deploys to: a deploy with credentials for any other account fails. Unset, the deploy's credentials choose the account. Example: `"631692904429"`. |
| <a id="awsconfig.tags"></a>`TAGS` | map of string<br>each value at most 256 characters | `{"CostCenter": "RAPID - ARPA-H - BP01 / 126500"}` | **Tags.** Tags added to every resource of every stack. |
| <a id="awsconfig.data_store_tags"></a>`DATA_STORE_TAGS` | map of string<br>each value matches `^[A-Za-z0-9 +=._:/@-]*$`<br>each value at most 256 characters | `{"VantaContainsUserData": "true", "VantaUserDataStored": "Data provider contributions that can contain controlled access data"}` | **Data store tags.** Tags added to the provider buckets only, where contributed data is stored. The compliance tool Vanta reads them to classify the data. |
| <a id="awsconfig.synapse"></a>`SYNAPSE` (required) | object |  | **Synapse.** Synapse's own AWS resources. |
| <a id="awsconfig.synapse.aws_account_id"></a>`SYNAPSE.aws_account_id` (required) | string<br>matches `^[0-9]{12}$` | `"325565585839"` | **Synapse's AWS account.** Synapse's AWS account ID, which reads and writes the buckets for Synapse uploads and downloads: https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html |
| <a id="awsconfig.sync"></a>`SYNC` (required) | [Sync](#sync) |  | **Sync.** How the pipeline syncs a folder. |
| <a id="awsconfig.alarm_email"></a>`ALARM_EMAIL` | string<br>matches `^([^@\s]+@[^@\s]+)?$` | `""` | **Alarm email.** The address every alarm emails (README "Alarms"). SNS first sends the address a subscription confirmation, and emails no alarm until it is confirmed. Empty: no email. Example: `"aws-rapid-dev@sagebase.org"`. |
| <a id="awsconfig.lambda_error_alarms"></a>`LAMBDA_ERROR_ALARMS` | object |  | **Lambda error alarms.** The `Errors` alarm every Lambda function gets, which emails `ALARM_EMAIL`. |
| <a id="awsconfig.lambda_error_alarms.errors_per_5_minutes"></a>`LAMBDA_ERROR_ALARMS.errors_per_5_minutes` | integer<br>at least 1 | `1` | **Errors per 5 minutes.** The number of errors in 5 minutes at which a function's alarm fires. |
| <a id="awsconfig.telemetry"></a>`TELEMETRY` | [Telemetry](#telemetry) |  | **Telemetry.** The pipeline's traces. None: off. |
| <a id="awsconfig.buckets"></a>`BUCKETS` | array of [Bucket](#bucket) | `[]` | **Buckets.** The Synapse-connected provider buckets, one stack each. With no buckets, no pipeline stack is deployed. |

## Sync

**Sync.** `SYNC`: how the pipeline syncs a folder once its sidecar lands.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="sync.files_per_batch"></a>`files_per_batch` (required) | integer<br>at least 1 | `25` | **Files per Map batch.** Files each sync Lambda invocation indexes, a batch of the Distributed Map; 1: one file per invocation. Tune `files_per_batch` and `max_concurrency` together by measuring a large batch. |
| <a id="sync.max_concurrency"></a>`max_concurrency` (required) | integer<br>at least 1 | `20` | **Concurrent sync Lambdas.** Sync Lambdas running at once for one sidecar: the Distributed Map's `MaxConcurrency`. The Synapse API's rate is the limit. |
| <a id="sync.tolerated_failure_percentage"></a>`tolerated_failure_percentage` (required) | number<br>0 to 100 | `0` | **Tolerated failure percentage.** The percentage of the Map's files whose batches may fail before the Map stops starting the rest: the Distributed Map's `ToleratedFailurePercentage`. Any failed file still makes the run `FAILED`. 0: the first failed batch stops the Map. |
| <a id="sync.prepare_memory_mb"></a>`prepare_memory_mb` (required) | integer<br>128 to 10240 | `2048` | **Prepare memory.** Memory (MB) of the Prepare Lambda, which parses the whole sidecar, within Lambda's range. A run whose sidecar needs more fails. |
| <a id="sync.sync_memory_mb"></a>`sync_memory_mb` (required) | integer<br>128 to 10240 | `1024` | **Sync memory.** Memory (MB) of the sync Lambda, within Lambda's range. Each invocation indexes a batch of `files_per_batch` files. |
| <a id="sync.finalize_memory_mb"></a>`finalize_memory_mb` (required) | integer<br>128 to 10240 | `2048` | **Finalize memory.** Memory (MB) of the Finalize Lambda, which builds the whole report, within Lambda's range. |
| <a id="sync.run_timeout_hours"></a>`run_timeout_hours` (required) | integer<br>1 to 8760 | `24` | **Run timeout.** Hours a run may take before the state machine times it out: up to a year. |
| <a id="sync.runs_retention_days"></a>`runs_retention_days` (required) | integer<br>at least 1 | `365` | **Run files retention.** Days each run's files (`runs/<runId>/`: its receipt, items, Map results and outcome) are kept in the results bucket. The run's report, in Synapse, is kept for good. |
| <a id="sync.submitter_wait_seconds"></a>`submitter_wait_seconds` (required) | integer<br>0 to 840 | `300` | **Submitter wait.** Seconds a run waits for CloudTrail's record of who uploaded its sidecar (`submittedBy`) before it goes on without it, and the sidecar's report row is `METADATA_MISSING`. CloudTrail usually delivers within 5 minutes. At most 840: the waiting Lambda's timeout is a minute more, within Lambda's 15 minutes. |
| <a id="sync.trail_retention_days"></a>`trail_retention_days` (required) | integer<br>at least 1 | `365` | **Trail retention.** Days the CloudTrail logs of sidecar writes are kept. |

## Telemetry

**Telemetry.** `TELEMETRY`: OpenTelemetry traces of every pipeline Lambda, exported to CloudWatch (README "Telemetry"). Enabled, the pipeline stack also turns on X-Ray Transaction Search, a setting of the whole account and region.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="telemetry.enabled"></a>`enabled` | boolean | `false` | **Enabled.** Whether the pipeline's Lambdas export traces. |
| <a id="telemetry.redact_attributes"></a>`redact_attributes` | array of string<br>each matches `^[^,]+$` | `[]` | **Redacted attributes.** Span and event attributes whose values are replaced with `[REDACTED]` before export, e.g. the ones that can identify someone: `rapid.file.path`, `rapid.file.name`, `rapid.sidecar.key`, `exception.message`. Listing `span.name` cuts every span name at its first `: `. Example: `["rapid.file.path", "rapid.file.name", "rapid.sidecar.key"]`. |

## Bucket

**Bucket.** A `BUCKETS` entry: a provider's S3 bucket, deployed by its own stack, `{PROJECT_NAME}-{env}-bucket-{bucket_name}`. Its Synapse project is in `config/synapse/{env}.yaml`.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="bucket.bucket_name"></a>`bucket_name` (required) | string<br>matches `^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` |  | **Bucket name.** The globally unique S3 bucket name, unique in `BUCKETS`. It follows S3's naming rules without dots, since it also names the bucket's stack. `config/synapse/{env}.yaml` refers to the bucket by this name. Example: `"rapid-dev-provider-example"`. |
| <a id="bucket.service_account_id"></a>`service_account_id` (required) | string<br>matches `^[0-9]+$` |  | **Service account.** The Synapse user ID the pipeline logs in as for this bucket, with the personal access token (PAT) in the GitHub secret `SYNAPSE_AUTH_TOKEN_<id>`; one account can serve many buckets. It is added to `owner.txt`, must be certified, and sets up the bucket's project, since only a storage location's creator can index into it. Example: `"2000003"`. |
| <a id="bucket.source_id"></a>`source_id` (required) | string<br>matches `^[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Source.** The source the bucket is registered for. Every sidecar's `sourceId` must equal it, so it must also match the pinned RDDC sidecar schema's `sourceId` pattern (synth checks it). It labels every file, and names each batch's report. A batch's `batchId` is unique within its source. Example: `"example-source-dev"`. |
| <a id="bucket.contributor_id"></a>`contributor_id` (required) | string |  | **Contributor.** The contributor the bucket is registered for. Every sidecar's `contributorId` must equal it, so it must also match the pinned RDDC sidecar schema's `contributorId` pattern (synth checks it). It labels every file. Example: `"example-contributor-dev"`. |
| <a id="bucket.synapse_owners"></a>`synapse_owners` | [Principals](#principals) |  | **owner.txt.** The principals written to the bucket's `owner.txt`, which lists who may create a Synapse storage location on the bucket; the service account is always added. Synapse matches a user, or any team the user is in. |

## Principals

**Principals.** Synapse principals, by kind. Team IDs and user IDs share one ID space, so the kind is stated here: `tools/setup_synapse_projects.py` checks each ID against Synapse before it changes anything, and synth rejects an ID that a project lists as a team in one place and as a user in another. Either list may be left out.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="principals.team_ids"></a>`team_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **Team IDs.** Synapse team IDs: every member of a team gets what the team is given. The setup script checks each is a team with `POST /teamList`. Example: `[1000001]`. |
| <a id="principals.user_ids"></a>`user_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **User IDs.** Synapse user IDs. The setup script checks each is a user with `GET /userGroupHeaders/batch`. Example: `[2000001]`. |

Example:

```yaml
team_ids: [1000001]
user_ids: [2000001]
```

## SynapseTemplate

**Synapse template.** `config/synapse/{env}.yaml`: the Synapse resources of an environment, as `config/aws/{env}.yaml` declares its AWS resources. `tools/setup_synapse_projects.py` sets them up after every deploy, from the deploy's CDK outputs. An empty file has no projects.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="synapsetemplate.projects"></a>`projects` (required) | array of [Project](#project) | `[]` | **Projects.** One project per `BUCKETS` entry of the AWS config: synth fails for a bucket with none. |

## Project

**Project.** A provider's Synapse project, whose only upload destination is its bucket. `tools/setup_synapse_projects.py` sets it up after every deploy, logged in as the bucket's service account; a project made by hand would store uploads in Synapse's default storage until then.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="project.name"></a>`name` (required) | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Name.** The Synapse project's name, unique in the template. Project names are global in Synapse: renaming one here makes a new project, so rename it in Synapse first. Example: `"RAPID dev provider example"`. |
| <a id="project.bucket"></a>`bucket` (required) | string<br>matches `^\$ref\.BucketName\.[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` |  | **Bucket.** The project's bucket, as the `BucketName` output of its stack: `$ref.BucketName.<bucket_name>`, with a `BUCKETS` `bucket_name` of the environment's AWS config. The setup script resolves it from the deploy's CDK outputs. A bucket has one project. Example: `"$ref.BucketName.rapid-dev-provider-example"`. |
| <a id="project.sts_folder"></a>`sts_folder` | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` | `"sts"` | **STS folder.** The name of the empty folder at the project's root with an STS storage location on the whole bucket, from which the principals that `sts_acl` gives `edit_delete` get read-write STS (temporary AWS) credentials to upload. Files are indexed at the project root, mirroring S3. |
| <a id="project.project_acl"></a>`project_acl` | [Acl](#acl) |  | **Project sharing settings.** The project's sharing settings, which the setup script makes Synapse match exactly. `view` lets a principal see the files' metadata. None: only the service account has access. |
| <a id="project.sts_acl"></a>`sts_acl` | [Acl](#acl) |  | **STS folder sharing settings.** The sts folder's own sharing settings, not the project's, which the setup script makes Synapse match exactly before it sets the folder's STS location. Only the principals in `sts_acl` get upload (read-write STS) credentials, which Synapse issues only with `edit_delete`. None: only the service account can upload. |
| <a id="project.report_acl"></a>`report_acl` | [Acl](#acl) |  | **Report folder sharing settings.** Principals who get access to the `intake-reports` folder (its reports) and not to the files a run registers. The setup script gives the folder its own sharing settings, which hold the project's `project_acl` and `report_acl` together: a principal in both gets the higher level. Opening and downloading a report takes `download`. None: the folder has the project's sharing settings. |
| <a id="project.notify"></a>`notify` | [Notify](#notify) |  | **Run notifications.** Who is messaged after each run. None: no one. |

## Acl

**Sharing settings.** Synapse sharing settings, by permission level: the levels of Synapse's sharing dialog, each with the principals that get it. The setup script makes the project's or sts folder's own sharing settings exactly these, as CloudFormation makes a stack match its template: each principal gets exactly its level's access types, and every other principal (anyone shared by hand, public access) is removed, except the service account, whose access is never changed. A principal is under one level only, and the service account under none.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="acl.view"></a>`view` | [Principals](#principals) |  | **Can view.** Access types: READ. |
| <a id="acl.download"></a>`download` | [Principals](#principals) |  | **Can download.** Access types: READ, DOWNLOAD. |
| <a id="acl.edit"></a>`edit` | [Principals](#principals) |  | **Can edit.** Access types: READ, DOWNLOAD, CREATE, UPDATE. |
| <a id="acl.edit_delete"></a>`edit_delete` | [Principals](#principals) |  | **Can edit and delete.** Access types: READ, DOWNLOAD, CREATE, UPDATE, DELETE. |
| <a id="acl.admin"></a>`admin` | [Principals](#principals) |  | **Administrator.** Access types: READ, DOWNLOAD, CREATE, UPDATE, DELETE, CHANGE_PERMISSIONS, CHANGE_SETTINGS, MODERATE. |

Example:

```yaml
edit:
  team_ids: [1000001]
edit_delete:
  team_ids: [1000007]
```

## Notify

**Run notifications.** Who is messaged after each run (`POST /message`), by outcome: one Synapse message per run, which Synapse delivers by email, with a notice, the report's link and the run ID, never a path or a finding. Each principal gets it once, and each member of a team gets it. A message goes to at most 50 recipients, counted before a team is expanded, so the lists hold at most 50 distinct IDs together. The setup script checks the service account may message each team. No message is sent when the lists are empty.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="notify.contributors"></a>`contributors` | [Principals](#principals) |  | **Contributors.** Messaged about a batch with findings (`SUCCEEDED_WITH_FINDINGS`, a rejected batch too): fixing the batch and uploading a new sidecar runs intake again. |
| <a id="notify.failure"></a>`failure` | [Principals](#principals) |  | **Failure.** Messaged about a batch with findings, and a failed run (`FAILED`): uploading the same sidecar again once the cause is fixed starts a run that registers what the failed run did not. |
| <a id="notify.success"></a>`success` | [Principals](#principals) |  | **Success.** Messaged about a batch with findings, and a run that registered every file (`SUCCEEDED`). |

Example:

```yaml
contributors:
  user_ids: [2000001]
failure:
  team_ids: [1000005]
```

## FileAnnotations

**File annotations.** The Synapse annotations the pipeline sets on each file it registers, the same as the file's row's `annotations` in the receipt. Besides these, each field of the file's class in the pinned sidecar schema that holds a string, number, boolean or list of strings is an annotation of the same name, except `description`, `subjectIds` and the fields the file's Synapse file handle holds (such as `contentSize` and `md5`). Each `additionalProperty` extension `ext:<namespace>:<key>` is the annotation `ext.<namespace>.<key>`, a list when the file gives it more than once. A key with no value is left out. Only the pipeline's keys are compared and replaced (the run context's `annotationKeys`, the run's attribution annotations `sourceId` to `submittedBy` below, and every key that starts with `ext.`): any other annotation on a file, added in Synapse, is kept. A file's Synapse file handle also gets `contentType`, the file's `encodingFormat`.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="fileannotations.modality"></a>`modality` | string |  | **Modality.** The file's class's modality, from `rddc_classes.json` (not a sidecar field). |
| <a id="fileannotations.resourcetype"></a>`resourceType` | string |  | **Resource type.** The sidecar's `resourceType`, for a `FhirNdjsonFile` or `FhirResourceFile`. |
| <a id="fileannotations.recordcount"></a>`recordCount` | integer |  | **Record count.** The sidecar's `recordCount`, when given. |
| <a id="fileannotations.rddcfileid"></a>`rddcFileId` | string |  | **RDDC file.** The file's `@id` in the sidecar. |
| <a id="fileannotations.rddcclass"></a>`rddcClass` | string |  | **RDDC class.** The file's `additionalType`, without `rddc:`. |
| <a id="fileannotations.filesetid"></a>`fileSetId` | string or array |  | **File set.** The `@id` of each file set the file is a member of (its `hasPart` lists the file, or its `includes` globs match the file's `contentUrl` and no `excludes` glob does); a list when several. |
| <a id="fileannotations.conformsto"></a>`conformsTo` | string or array |  | **Conforms to.** The `conformsTo` of each file set the file is a member of (see `fileSetId`); a list when several. |
| <a id="fileannotations.directidentifiersremoved"></a>`directIdentifiersRemoved` | boolean |  | **Direct identifiers removed.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `false`. |
| <a id="fileannotations.synthetic"></a>`synthetic` | boolean |  | **Synthetic.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `false`. |
| <a id="fileannotations.containsdates"></a>`containsDates` | boolean |  | **Contains dates.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.containssubstategeography"></a>`containsSubStateGeography` | boolean |  | **Contains sub-state geography.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.containsfreetext"></a>`containsFreeText` | boolean |  | **Contains free text.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.containsbiometricidentifiers"></a>`containsBiometricIdentifiers` | boolean |  | **Contains biometric identifiers.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.sourceid"></a>`sourceId` | string |  | **Source.** The batch's `sourceId`. |
| <a id="fileannotations.batchid"></a>`batchId` | string |  | **Batch.** The batch's `batchId`. |
| <a id="fileannotations.contributorid"></a>`contributorId` | string |  | **Contributor.** The batch's `contributorId`. |
| <a id="fileannotations.sidecarid"></a>`sidecarId` | string |  | **Sidecar.** The sidecar's `@id`. |
| <a id="fileannotations.sidecarversion"></a>`sidecarVersion` | string |  | **Sidecar version.** The sidecar's RDDC version, `0.1.0`. |
| <a id="fileannotations.submittedby"></a>`submittedBy` | string |  | **Submitted by.** The Synapse user who uploaded the sidecar with Synapse STS credentials, from the upload's CloudTrail record (the STS session name), when known. Set once: a file keeps the first one it gets, so whoever sends the same sidecar again does not replace it. |

## FileStatus

**File status.** A report row's `status`: what its file is after the run.

| Value | Description |
|---|---|
| <a id="filestatus.null"></a>`null` | **Qualifies.** In the receipt only: the file has no finding, so it is listed for registering. |
| <a id="filestatus.registered"></a>`REGISTERED` | **Registered.** The file is in Synapse: `message` is `created`, `new version`, `metadata updated`, `annotations updated`, `provenance linked` or `unchanged`. |
| <a id="filestatus.missing"></a>`MISSING` | **Missing.** The file is in the sidecar, not in S3. Not registered. |
| <a id="filestatus.size_mismatch"></a>`SIZE_MISMATCH` | **Size mismatch.** The file has an S3 size other than its `contentSize`, or a `contentSize` that is not `<n> B`. Not registered. |
| <a id="filestatus.checksum_missing"></a>`CHECKSUM_MISSING` | **Checksum missing.** The file has no `md5`, or one that is not 32 lowercase hex digits. Not registered. |
| <a id="filestatus.unexpected"></a>`UNEXPECTED` | **Unexpected.** The file is in S3, not in the sidecar, or is another sidecar. Not registered. |
| <a id="filestatus.metadata_missing"></a>`METADATA_MISSING` | **Metadata missing.** The sidecar's row when no `submittedBy` is known: `missingMetadata` is `["submittedBy"]`, and the row does not stop the batch's files from being registered. |
| <a id="filestatus.error"></a>`ERROR` | **Error.** The sidecar's row of a rejected batch, with every issue in `message`; a file not registered because its batch was rejected; or a file that failed (`indexing failed`) or got no result because its Map batch, or the whole Map, never ran (`not processed`). |
| <a id="filestatus.orphaned"></a>`ORPHANED` | **Orphaned.** A file under the batch's Synapse folder that is in neither the sidecar nor S3. It is not deleted. |

## Outcome

**Outcome.** A run's outcome, Finalize's `outcome`.

| Value | Description |
|---|---|
| <a id="outcome.succeeded"></a>`SUCCEEDED` | **Succeeded.** Every row qualified or is `REGISTERED`. |
| <a id="outcome.succeeded_with_findings"></a>`SUCCEEDED_WITH_FINDINGS` | **Succeeded with findings.** The batch was rejected, or a row's status is neither `REGISTERED` nor null (qualified). The execution succeeds. |
| <a id="outcome.failed"></a>`FAILED` | **Failed.** A step failed, a file is `ERROR` in a batch that was not rejected, or the report could not be published. The execution fails, which emails `ALARM_EMAIL`. |

## OutcomeRow

**Outcome row.** One of a run outcome's `rows`: a report row (ReportRow), with its annotations in `annotations`, and `error`, which the report leaves out.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="outcomerow.error"></a>`error` (required) | string or null |  | **Error.** A failed file's error (an `ERROR` row whose message is `indexing failed (<type>)`): its exception's type and message, at most 500 characters, as Sync's `file_sync` line logs it. The report, which every principal with `download` on it can read, leaves it out. Null for any other row, and for each file of a failed Map batch (`cause` has the first failed batch's error). |

## ReportRow

**Report row.** One row of a run's report: in its receipt's `rows`, and as a record of the batch's RecordSet, `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder, keyed by `batchId` and `relativePath`. The report has one row per file in the sidecar, in S3 or under the batch's Synapse folder, plus the sidecar's own row when the batch is rejected or its uploader is unknown. The report's columns are the fields below, in order, then one column per annotation key a row has (FileAnnotations), sorted. In the RecordSet's CSV, a list is JSON, a boolean `true` or `false`, and a missing value an empty cell.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="reportrow.batchid"></a>`batchId` (required) | string |  | **Batch.** The run context's `batchId`. |
| <a id="reportrow.relativepath"></a>`relativePath` (required) | string |  | **Relative path.** The file's path, relative to the batch folder. |
| <a id="reportrow.status"></a>`status` (required) | [FileStatus](#filestatus) |  | **Status.** What the file is after the run. |
| <a id="reportrow.expectedsize"></a>`expectedSize` (required) | integer or null |  | **Expected size.** The sidecar's `contentSize`, in bytes. |
| <a id="reportrow.observedsize"></a>`observedSize` (required) | integer or null |  | **Observed size.** The size S3 lists, in bytes. |
| <a id="reportrow.expectedmd5"></a>`expectedMd5` (required) | string or null |  | **Expected MD5.** The sidecar's `md5`. |
| <a id="reportrow.checksumverification"></a>`checksumVerification` (required) | string<br>always "UNVERIFIED" |  | **Checksum verification.** Always `UNVERIFIED`: no MD5 is ever verified. |
| <a id="reportrow.missingmetadata"></a>`missingMetadata` (required) | array of string |  | **Missing metadata.** The metadata keys the row lacks: `["submittedBy"]` on the sidecar's `METADATA_MISSING` row, and empty on every other row. |
| <a id="reportrow.s3versionid"></a>`s3VersionId` (required) | string or null |  | **S3 version.** The S3 version ID of the file's latest version. |
| <a id="reportrow.filehandleid"></a>`fileHandleId` (required) | string or null |  | **File handle.** The file's Synapse file handle ID. |
| <a id="reportrow.entityid"></a>`entityId` (required) | string or null |  | **Entity.** The file's Synapse entity and version, `syn<id>.<version>`. |
| <a id="reportrow.message"></a>`message` (required) | string or null |  | **Message.** Why the file has its status: every finding, or every issue on a rejected sidecar's row. |
| <a id="reportrow.*"></a>`*` | any |  | **Annotation.** One column per annotation key a row has (FileAnnotations); in the receipt, the row's `annotations`. |

## RunContext

**Run context.** Prepare's output, the only thing the run's later states read; also the `runContext` of the run's receipt, `runs/<runId>/receipt.json` in the results bucket. The project, account and IDs come from config, never from the sidecar.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="runcontext.runid"></a>`runId` (required) | string |  | **Run ID.** The Step Functions execution's name. |
| <a id="runcontext.executionarn"></a>`executionArn` (required) | string |  | **Execution ARN.** The Step Functions execution's ARN. |
| <a id="runcontext.starttime"></a>`startTime` (required) | string<br>format date-time |  | **Start time.** When the execution started (ISO 8601), for Finalize's run duration. |
| <a id="runcontext.bucket"></a>`bucket` (required) | string |  | **Bucket.** The sidecar's bucket, a `BUCKETS` `bucket_name`. |
| <a id="runcontext.prefix"></a>`prefix` (required) | string |  | **Batch folder.** The sidecar's folder, which is the batch, ending in `/`; empty for a sidecar at the bucket's root, which is rejected. |
| <a id="runcontext.sidecarkey"></a>`sidecarKey` (required) | string |  | **Sidecar key.** The sidecar's S3 key. |
| <a id="runcontext.sidecarversionid"></a>`sidecarVersionId` (required) | string |  | **Sidecar version.** The sidecar's S3 version ID. |
| <a id="runcontext.sidecarrequestid"></a>`sidecarRequestId` (required) | string |  | **Sidecar upload request.** The S3 request ID of the sidecar's upload, which its CloudTrail record has too: WaitForSubmitter finds the uploader by it. |
| <a id="runcontext.sourceid"></a>`sourceId` (required) | string |  | **Source.** The bucket's `source_id`. |
| <a id="runcontext.contributorid"></a>`contributorId` (required) | string |  | **Contributor.** The bucket's `contributor_id`. |
| <a id="runcontext.batchid"></a>`batchId` (required) | string |  | **Batch.** The name of the batch's report: the sidecar's `batchId`, or, for a rejected sidecar, a name made from its folder (`_root` for the bucket's root). |
| <a id="runcontext.sidecarid"></a>`sidecarId` (required) | string or null |  | **Sidecar.** The sidecar's `@id`, which every file the run indexes is annotated with; null for a rejected batch. |
| <a id="runcontext.sidecarversion"></a>`sidecarVersion` (required) | string or null |  | **Sidecar version.** The sidecar's RDDC version, which every file the run indexes is annotated with; null for a rejected batch. |
| <a id="runcontext.projectname"></a>`projectName` (required) | string |  | **Project.** The name of the bucket's Synapse project. |
| <a id="runcontext.runasprincipalid"></a>`runAsPrincipalId` (required) | string |  | **Service account.** The bucket's `service_account_id`, which every Synapse call is made as. |
| <a id="runcontext.patsecretarn"></a>`patSecretArn` (required) | string |  | **PAT secret.** The ARN of the pipeline's secret holding the service account's Synapse personal access token (PAT). |
| <a id="runcontext.notify"></a>`notify` (required) | map of array of string |  | **Notify.** The project's `notify`, every list with its principals' IDs, teams and users alike. |
| <a id="runcontext.annotationkeys"></a>`annotationKeys` (required) | array of string |  | **Annotation keys.** The file annotations (FileAnnotations) the run owns, sorted: every one that `receipt.file_metadata` can set from a file's sidecar entry and class. Sync compares and replaces only these, those under `ext.` and the run's own attribution annotations. |
| <a id="runcontext.receiptkey"></a>`receiptKey` (required) | string |  | **Receipt.** The run's receipt in the results bucket: `runs/<runId>/receipt.json`, with the run context, the issues and the report rows. |
| <a id="runcontext.itemskey"></a>`itemsKey` (required) | string |  | **Items.** The files to register, in the results bucket: `runs/<runId>/items.json`; empty when the batch is rejected. |
| <a id="runcontext.mapresultsprefix"></a>`mapResultsPrefix` (required) | string |  | **Map results.** Where the Distributed Map writes its results, for Finalize: `runs/<runId>/map` in the results bucket. |
| <a id="runcontext.itemcount"></a>`itemCount` (required) | integer<br>at least 0 |  | **Item count.** How many files are listed for registering. |
| <a id="runcontext.rejected"></a>`rejected` (required) | boolean |  | **Rejected.** Whether the batch is rejected: then no file is registered. |
| <a id="runcontext.busy"></a>`busy` (required) | boolean |  | **Busy.** Whether another execution holds the batch folder's lock: then this one ends at once, as `BatchBusy`, and does nothing else. |
| <a id="runcontext.traceparent"></a>`traceparent` (required) | string |  | **Trace parent.** The W3C traceparent of Prepare's span, the root of the run's trace, so that each later state's span is its child; empty when tracing is off. |

## RunOutcome

**Run outcome.** Finalize's record of a run, `runs/<runId>/outcome.json` in the results bucket: written by every run that reaches Finalize, rejected and failed runs too, and kept `SYNC.runs_retention_days`. The dashboard's run explorer reads it.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="runoutcome.runid"></a>`runId` (required) | string |  | **Run ID.** The Step Functions execution's name. |
| <a id="runoutcome.bucket"></a>`bucket` (required) | string |  | **Bucket.** The sidecar's bucket, a `BUCKETS` `bucket_name`. |
| <a id="runoutcome.prefix"></a>`prefix` (required) | string |  | **Batch folder.** The sidecar's folder, which is the batch, ending in `/`; empty for a sidecar at the bucket's root. |
| <a id="runoutcome.sidecarkey"></a>`sidecarKey` (required) | string |  | **Sidecar key.** The sidecar's S3 key: the row whose `relativePath` is this key relative to `prefix` is the sidecar's own row, not a data file's. |
| <a id="runoutcome.batchid"></a>`batchId` (required) | string |  | **Batch.** The name of the batch's report: the run context's `batchId`. |
| <a id="runoutcome.outcome"></a>`outcome` (required) | [Outcome](#outcome) |  | **Outcome.** The run's outcome, Finalize's `outcome`. |
| <a id="runoutcome.cause"></a>`cause` (required) | string or null |  | **Cause.** Why a `FAILED` run failed, the Fail state's cause: the caught step's error, the failed Map batches and the first one's error, the `ERROR` rows and their 3 most common messages, the failed files' 3 most common errors, and why the report was not published, each at most 300 characters. Null for any other outcome. |
| <a id="runoutcome.rejected"></a>`rejected` (required) | boolean |  | **Rejected.** Whether the batch was rejected, by Prepare's checks or because another folder holds its `batchId`: then no file was registered, and the sidecar's row has every issue in `message`. |
| <a id="runoutcome.submittedby"></a>`submittedBy` (required) | string or null |  | **Submitted by.** The Synapse user whose STS credentials uploaded the sidecar; null when it is unknown (`submitter` says why). |
| <a id="runoutcome.submitter"></a>`submitter` (required) | one of "SYNAPSE_STS", "OTHER_CREDENTIALS", "NO_RECORD", "NOT_CHECKED" |  | **Uploader.** How `submittedBy` was decided, from the CloudTrail record of the sidecar's upload (WaitForSubmitter). |
| <a id="runoutcome.activityid"></a>`activityId` (required) | string or null |  | **Provenance activity.** The run's own provenance activity, which each file the run wrote is linked to (a file left `unchanged` keeps its own); Finalize deletes the activity when no file is linked to it. Null for a rejected batch, or for a run whose ResolveStorage failed. |
| <a id="runoutcome.published"></a>`published` (required) | object or null |  | **Published.** What Finalize published to the project; null when it published nothing: the run had no storage (ResolveStorage failed), or publishing failed. |
| <a id="runoutcome.published.recordsetid"></a>`published.recordSetId` (required) | string |  | **Report.** The batch's RecordSet, `intake-report <sourceId> <batchId>` in the project's `intake-reports` folder. |
| <a id="runoutcome.published.recordsetversion"></a>`published.recordSetVersion` (required) | integer |  | **Report version.** The RecordSet's version this run stored. |
| <a id="runoutcome.published.batchfolderid"></a>`published.batchFolderId` (required) | string or null |  | **Synapse folder.** The Synapse folder at the batch's S3 folder, where its files are registered; null when there is none. |
| <a id="runoutcome.rows"></a>`rows` (required) | array of [OutcomeRow](#outcomerow) |  | **Rows.** The report's rows as Finalize published them, each with its annotations in `annotations`, as in the receipt, and a failed file's `error`. |
