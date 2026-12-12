# Configuration and records { #configuration-and-record-schemas }

<!-- Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it. -->

Every key of the two config files, and every record the pipeline writes. The same schemas are in [rapid-config.schema.json](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/rapid-config.schema.json) (one draft-07 document) and [openapi.json](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/openapi.json) (OpenAPI 3.1 components).

## Adding a provider

A provider needs one entry in each config file, added in one pull request into the environment's branch, [`dev`](../develop/deploy.md#environments) or [`prod`](../develop/deploy.md#environments). Merging the pull request deploys the provider. Each comment says what its key does, and the [AwsConfig](#awsconfig) and [SynapseTemplate](#synapsetemplate) tables describe every key. [Adding a provider](../develop/add-a-provider.md) gives the steps, with the checks to run first.

```yaml
# An example of a provider's BUCKETS entry in config/aws/{env}.yaml, with every key of a bucket,
# example names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what
# its key does; the Bucket table of docs/reference/schemas.md describes each key in full
BUCKETS:
  - bucket_name: rapid-dev-provider-example  # the S3 bucket's name, globally unique
    data_manager_id: "2000003"    # the Synapse user the pipeline runs as for this bucket
    source_id: example-source-dev    # a sidecar's sourceId must equal it
    contributor_id: example-contributor-dev  # a sidecar's contributorId must equal it
    synapse_owners:                  # the principals in owner.txt, plus the data manager
      team_ids: [1000006]            # Synapse team IDs
```

```yaml
# An example of config/synapse/{env}.yaml with every key: one provider's project, with example
# names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what its key
# does; the SynapseTemplate table of docs/reference/schemas.md describes each key in full
control_project_id: syn1000007         # optional: where each bucket's config task is
projects:
  - name: RAPID dev provider example # the Synapse project's name, unique across Synapse
    bucket: $ref.BucketName.rapid-dev-provider-example  # the BUCKETS entry with this bucket_name
    sidecar_schema_id: example.org-Sidecar-1.0.0  # the Synapse JSON schema every sidecar must pass
    assignee: "2000001"              # optional: the user or team that submits batches
    next_task_template:              # optional: the task Synapse runs after each batch whose run SUCCEEDED
      data_type: "qc:${sourceId}:${batchId}"  # its dataType, filled in per batch
      executor_id: cirro-qc-stub     # the executor that runs it
      assignee: "1000002"            # optional: the user or team it is assigned to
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

## Configuration

The keys of [`config/aws/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) ([AwsConfig](#awsconfig)) and [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse) ([SynapseTemplate](#synapsetemplate)), and the objects they use.

### AwsConfig

**AWS config.** The Pulumi program's config (`infra/`): [`config/aws/base.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws/base.yaml) deep-merged with [`config/aws/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws).

- The env file wins, nested mappings merge key by key, and lists are replaced.
- The program validates the merged config.
- Each default is the value in [`base.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws/base.yaml).

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="awsconfig.project_name"></a>`PROJECT_NAME` (required) | string<br>matches `^[A-Za-z][A-Za-z0-9-]*$` | `"rapid"` | **Project name.** Part of every resource name, `{PROJECT_NAME}-{env}`, except a provider bucket's, which is its [`bucket_name`](#bucket.bucket_name). |
| <a id="awsconfig.aws_account"></a>`AWS_ACCOUNT` | string<br>matches `^[0-9]{12}$` |  | **AWS account.** The AWS account ID the environment deploys to: a deploy with credentials for any other account fails. Unset, the deploy's credentials choose the account. Example: `"123456789012"`. |
| <a id="awsconfig.tags"></a>`TAGS` | map of string<br>each value at most 256 characters | `{"CostCenter": "RAPID - ARPA-H - BP01 / 126500"}` | **Tags.** Tags added to every resource. |
| <a id="awsconfig.data_store_tags"></a>`DATA_STORE_TAGS` | map of string<br>each value matches `^[A-Za-z0-9 +=._:/@-]*$`<br>each value at most 256 characters | `{"VantaContainsUserData": "true", "VantaUserDataStored": "Data provider contributions that can contain controlled access data"}` | **Data store tags.** Tags added to the provider buckets only, where contributed data is stored. The compliance tool Vanta reads them to classify the data. |
| <a id="awsconfig.synapse"></a>`SYNAPSE` (required) | object |  | **Synapse.** The Synapse stack the executors work with: its endpoint, its AWS accounts and the executors' OAuth clients. |
| <a id="awsconfig.synapse.endpoint"></a>`SYNAPSE.endpoint` (required) | string<br>matches `^https://[^/?#]+$` | `"https://repo-prod.prod.sagebase.org"` | **Endpoint.** The Synapse stack's base URL: its REST API is at `/repo/v1`, and its OAuth server at `/auth/v1`, which issues each run's tokens (their `iss`) and publishes its signing keys at `/auth/v1/oauth2/jwks`. Example: `"https://repo-prod.dev.sagebase.org"`. |
| <a id="awsconfig.synapse.aws_account_ids"></a>`SYNAPSE.aws_account_ids` (required) | array of string<br>at least 1 items<br>no duplicates<br>each matches `^[0-9]{12}$` | `["325565585839"]` | **Synapse's AWS accounts.** The AWS account IDs of the Synapse stacks that read and write the provider buckets for Synapse uploads and downloads: <https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html> |
| <a id="awsconfig.synapse.executors"></a>`SYNAPSE.executors` | object | `{}` | **Executors.** The OAuth client of each executor this environment runs, by its `executorId` in Synapse. |
| <a id="awsconfig.synapse.executors.rapid-intake"></a>`SYNAPSE.executors.rapid-intake` | [Executor](#executor) |  | **rapid-intake.** The intake executor, which registers each batch submitted to an Upload Task. |
| <a id="awsconfig.synapse.executors.rapid-infra-apply"></a>`SYNAPSE.executors.rapid-infra-apply` | [Executor](#executor) |  | **rapid-infra-apply.** The apply executor, which sets up a provider's project. |
| <a id="awsconfig.synapse.executors.cirro-qc-stub"></a>`SYNAPSE.executors.cirro-qc-stub` | [Executor](#executor) |  | **cirro-qc-stub.** A stand-in for a Cirro QC pipeline, run on each batch whose intake run succeeded when the Upload Task's [`next_task_template`](#project.next_task_template) names it. |
| <a id="awsconfig.sync"></a>`SYNC` (required) | [Sync](#sync) |  | **Sync.** How the pipeline syncs a folder. |
| <a id="awsconfig.alarm_email"></a>`ALARM_EMAIL` | string<br>matches `^([^@\s]+@[^@\s]+)?$` | `""` | **Alarm email.** The address every alarm emails. SNS first sends the address a subscription confirmation, and emails no alarm until it is confirmed. Empty: no email. Example: `"rapid-alarms@example.org"`. |
| <a id="awsconfig.lambda_error_alarms"></a>`LAMBDA_ERROR_ALARMS` | object |  | **Lambda error alarms.** The [`Errors`](../how-it-works/observability.md#alarms) alarm every Lambda function gets, which emails [`ALARM_EMAIL`](#awsconfig.alarm_email). |
| <a id="awsconfig.lambda_error_alarms.errors_per_5_minutes"></a>`LAMBDA_ERROR_ALARMS.errors_per_5_minutes` | integer<br>at least 1 | `1` | **Errors per 5 minutes.** The number of errors in 5 minutes at which a function's alarm fires. |
| <a id="awsconfig.telemetry"></a>`TELEMETRY` | [Telemetry](#telemetry) |  | **Telemetry.** The pipeline's traces. None: off. |
| <a id="awsconfig.buckets"></a>`BUCKETS` | array of [Bucket](#bucket) | `[]` | **Buckets.** The Synapse-connected provider buckets. |

???+ note "Details"

    [`SYNAPSE.executors`](#awsconfig.synapse.executors)
    :   Invoke accepts a run only for `rapid-intake` or `rapid-infra-apply` when listed, and `cirro-qc-stub` is deployed only when listed. None: no executor.

### Executor

**Executor.** An executor's OAuth client, verified by ACT and registered with Synapse as a `TaskExecutorRegistration`. Its client secret is the Secrets Manager secret `{PROJECT_NAME}-{env}/executor/<executorId>`, created by hand and never in config.

| Field | Type | Description |
|---|---|---|
| <a id="executor.client_id"></a>`client_id` (required) | string<br>matches `^[0-9]+$` | **Client ID.** The executor's OAuth client ID: the `aud` of each subject token Synapse sends it, and the user of its Basic client authentication in the token exchange. Example: `"100001"`. |

### Sync

**Sync.** [`SYNC`](#awsconfig.sync): how the pipeline syncs a folder once its [sidecar](glossary.md#sidecar) lands.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="sync.files_per_batch"></a>`files_per_batch` (required) | integer<br>at least 1 | `25` | **Files per Map batch.** Files each [sync Lambda](../how-it-works/run.md#syncfiles) invocation indexes, a batch of the [Distributed Map](glossary.md#distributed-map); 1: one file per invocation. Tune `files_per_batch` and [`max_concurrency`](#sync.max_concurrency) together by measuring a large batch. |
| <a id="sync.max_concurrency"></a>`max_concurrency` (required) | integer<br>at least 1 | `20` | **Concurrent sync Lambdas.** Sync Lambdas running at once for one sidecar: the Distributed Map's [`MaxConcurrency`](https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html#map-state-distributed-additional-fields). The Synapse API's rate is the limit. |
| <a id="sync.tolerated_failure_percentage"></a>`tolerated_failure_percentage` (required) | number<br>0 to 100 | `0` | **Tolerated failure percentage.** The percentage of the Map's files whose batches may fail before the Map stops starting the rest: the Distributed Map's [`ToleratedFailurePercentage`](https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html#map-state-distributed-additional-fields). |
| <a id="sync.prepare_memory_mb"></a>`prepare_memory_mb` (required) | integer<br>128 to 10240 | `2048` | **Prepare memory.** Memory (MB) of the [Prepare](../how-it-works/run.md#prepare) Lambda, which parses the whole sidecar, within Lambda's range. A run whose sidecar needs more fails. |
| <a id="sync.sync_memory_mb"></a>`sync_memory_mb` (required) | integer<br>128 to 10240 | `1024` | **Sync memory.** Memory (MB) of the sync Lambda, within Lambda's range. Each invocation indexes a batch of [`files_per_batch`](#sync.files_per_batch) files. |
| <a id="sync.finalize_memory_mb"></a>`finalize_memory_mb` (required) | integer<br>128 to 10240 | `2048` | **Finalize memory.** Memory (MB) of the [Finalize](../how-it-works/run.md#finalize) Lambda, which builds the whole report, within Lambda's range. |
| <a id="sync.run_timeout_hours"></a>`run_timeout_hours` (required) | integer<br>1 to 71 | `24` | **Run timeout.** Hours a run may take before the [state machine](../how-it-works/run.md) times it out: at most 71, within the 72 hours that the run's access token lasts, since nothing refreshes it. |
| <a id="sync.runs_retention_days"></a>`runs_retention_days` (required) | integer<br>at least 1 | `365` | **Run files retention.** Days each run's files ([`runs/<runId>/`](glossary.md#results-bucket): its [receipt](glossary.md#receipt), items, Map results and outcome) are kept in the results bucket. The run's report, in Synapse, is kept for good. |

???+ note "Details"

    [`tolerated_failure_percentage`](#sync.tolerated_failure_percentage)
    :   Any failed file still makes the run [`FAILED`](#outcome.failed). 0: the first failed batch stops the Map.

### Telemetry

**Telemetry.** [`TELEMETRY`](#awsconfig.telemetry): [OpenTelemetry traces](../how-it-works/observability.md#one-trace-per-run) of every pipeline Lambda, exported to CloudWatch through [X-Ray Transaction Search](../how-it-works/observability.md#a-setting-of-the-whole-account), a setting of the whole account and region that `infra/bootstrap.sh` checks is on.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="telemetry.enabled"></a>`enabled` | boolean | `false` | **Enabled.** Whether the pipeline's Lambdas export traces. |
| <a id="telemetry.redact_attributes"></a>`redact_attributes` | array of string<br>each matches `^[^,]+$` | `[]` | **Redacted attributes.** Span and event attributes whose values are replaced with `[REDACTED]` before export. Example: `["rapid.file.path", "rapid.file.name", "rapid.sidecar.key"]`. |

???+ note "Details"

    [`redact_attributes`](#telemetry.redact_attributes)
    :   The pipeline's attributes that can identify someone are [`rapid.file.path`](../how-it-works/observability.md#identifying-attributes), [`rapid.file.name`](../how-it-works/observability.md#identifying-attributes), [`rapid.sidecar.key`](../how-it-works/observability.md#identifying-attributes) and [`exception.message`](../how-it-works/observability.md#identifying-attributes). Listing [`span.name`](../how-it-works/observability.md#keeping-identifying-values-out) cuts every span name at its first `: `.

### Bucket

**Bucket.** A [`BUCKETS`](#awsconfig.buckets) entry: a provider's S3 bucket, created by the Pulumi program (`infra/`). The bucket's Synapse project is in [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse).

| Field | Type | Description |
|---|---|---|
| <a id="bucket.bucket_name"></a>`bucket_name` (required) | string<br>matches `^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` | **Bucket name.** The S3 bucket's name, unique across S3, following S3's naming rules without dots. [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse) refers to the bucket by this name. Example: `"rapid-dev-provider-example"`. |
| <a id="bucket.data_manager_id"></a>`data_manager_id` (required) | string<br>matches `^[0-9]+$` | **Data manager.** The Synapse user ID of the bucket's data manager, written to [`owner.txt`](glossary.md#owner-txt): the user who creates the bucket's storage locations, and so the only one who can register file handles in them. Example: `"2000003"`. |
| <a id="bucket.source_id"></a>`source_id` (required) | string<br>matches `^[A-Za-z0-9 _.+'()-]{1,256}$` | **Source.** The source the bucket is registered for: every [sidecar](glossary.md#sidecar)'s [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) must equal it. Example: `"example-source-dev"`. |
| <a id="bucket.contributor_id"></a>`contributor_id` (required) | string | **Contributor.** The contributor the bucket is registered for: every sidecar's [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) must equal it. Example: `"example-contributor-dev"`. |
| <a id="bucket.synapse_owners"></a>`synapse_owners` | [Principals](#principals) | **owner.txt.** The principals in the bucket's [`owner.txt`](glossary.md#owner-txt), who may create a Synapse [storage location](glossary.md#storage-location) on the bucket. |

???+ note "Details"

    [`data_manager_id`](#bucket.data_manager_id)
    :   The apply executor sets up the bucket's project only with a run of this user, who then saves its Upload Task as its [`runAsPrincipalId`](#runcontext.runasprincipalid) with their own credentials (`tools/data_manager.py`), and so is the user the intake executor acts as. Never a [service account](glossary.md#service-account).

    [`source_id`](#bucket.source_id)
    :   The Pulumi program checks the ID matches the pinned RDDC sidecar schema's [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) pattern. The source ID labels every file, and names each batch's report. A batch's [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) is unique within its source.

    [`contributor_id`](#bucket.contributor_id)
    :   The Pulumi program checks the ID matches the pinned RDDC sidecar schema's [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) pattern. The contributor ID labels every file.

    [`synapse_owners`](#bucket.synapse_owners)
    :   The data manager is always added. Synapse matches a user, or any team the user is in.

### Principals

**Principals.** Synapse principals, by kind: teams and users.

- Team IDs and user IDs share one ID space, so each ID's kind is stated.
- The Pulumi program rejects an ID that a project lists as a team in one place and as a user in another, and Synapse's public groups (273948 all signed-in users, 273949 the public): RAPID data is never shared with them.
- Either list may be left out.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="principals.team_ids"></a>`team_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **Team IDs.** Synapse team IDs: every member of a team gets what the team is given. Example: `[1000001]`. |
| <a id="principals.user_ids"></a>`user_ids` | array of integer<br>no duplicates<br>each at least 1 | `[]` | **User IDs.** Synapse user IDs. Example: `[2000001]`. |

Example:

```yaml
team_ids: [1000001]
user_ids: [2000001]
```

### SynapseTemplate

**Synapse template.** [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse): the Synapse resources of an environment, as [`config/aws/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) declares its AWS resources.

- The apply executor sets up each project, acting as its bucket's data manager.
- An empty file has no projects.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="synapsetemplate.control_project_id"></a>`control_project_id` | string<br>matches `^syn[0-9]+$` |  | **Control project.** The Synapse ID of the project that holds each bucket's config task, an External Execution task of `rapid-infra-apply` whose `dataType` is `config:<bucket_name>`: a run of it applies the bucket's project. Example: `"syn1000007"`. |
| <a id="synapsetemplate.projects"></a>`projects` (required) | array of [Project](#project) | `[]` | **Projects.** One project per [`BUCKETS`](#awsconfig.buckets) entry of the AWS config: the Pulumi program fails for a bucket with none. |

???+ note "Details"

    [`control_project_id`](#synapsetemplate.control_project_id)
    :   A project's own task cannot exist before the project. `tools/data_manager.py` saves the task and starts its run, as the bucket's data manager.

### Project

**Project.** A provider's Synapse project, whose only upload destination is its bucket.

- The apply executor (`rapid-infra-apply`) sets the project up with synapseformation, acting as the bucket's data manager with the token of one run.
- A project made by hand stores uploads in Synapse's default storage until an apply runs, and the executor refuses a project its data manager did not create.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="project.name"></a>`name` (required) | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Name.** The Synapse project's name, unique in the template. Project names are global in Synapse: renaming one here makes a new project, so rename it in Synapse first. Example: `"RAPID dev provider example"`. |
| <a id="project.bucket"></a>`bucket` (required) | string |  | **Bucket.** The project's bucket, `$ref.BucketName.<bucket_name>`: the environment's [`BUCKETS`](#awsconfig.buckets) entry with that [`bucket_name`](#bucket.bucket_name). A bucket has one project. Example: `"$ref.BucketName.rapid-dev-provider-example"`. |
| <a id="project.sts_folder"></a>`sts_folder` | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` | `"sts"` | **STS folder.** The name of the folder that issues [upload credentials](glossary.md#upload-credentials). |
| <a id="project.submissions_folder"></a>`submissions_folder` | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` | `"submissions"` | **Submissions folder.** The name of the folder, at the project's root, that a batch's [sidecar](glossary.md#sidecar) is uploaded to through Synapse (INTAKE 08's `submissionsFolderId`). |
| <a id="project.sidecar_schema_id"></a>`sidecar_schema_id` (required) | string |  | **Sidecar schema.** The `$id` of the JSON schema registered in Synapse that every submitted sidecar must validate against: the Upload Task's `sidecarSchemaId`. Synapse refuses a submission whose sidecar does not. Example: `"example.org-Sidecar-1.0.0"`. |
| <a id="project.assignee"></a>`assignee` | string<br>matches `^[0-9]+$` |  | **Assignee.** The Synapse user or team ID that submits batches: the Upload Task's assignee. Example: `"2000001"`. |
| <a id="project.next_task_template"></a>`next_task_template` | object |  | **Next task.** The task Synapse creates and runs, as the data manager, each time an intake run completes [`SUCCEEDED`](#outcome.succeeded): the Upload Task's `nextTaskTemplate`. |
| <a id="project.next_task_template.data_type"></a>`next_task_template.data_type` (required) | string |  | **Data type.** The next task's `dataType`, unique in the project: Synapse replaces `${sourceId}` with the bucket's source and `${batchId}` with the run's batch. Example: `"qc:${sourceId}:${batchId}"`. |
| <a id="project.next_task_template.executor_id"></a>`next_task_template.executor_id` (required) | string |  | **Executor.** The `executorId` of the executor that runs the next task. Example: `"cirro-qc-stub"`. |
| <a id="project.next_task_template.assignee"></a>`next_task_template.assignee` | string<br>matches `^[0-9]+$` |  | **Assignee.** The Synapse user or team ID the next task is assigned to. None: unassigned. |
| <a id="project.project_acl"></a>`project_acl` | [Acl](#acl) |  | **Project sharing settings.** The project's sharing settings, which the apply executor makes Synapse match exactly (an exclusive ACL). [`view`](#acl.view) lets a principal see the files' metadata. None: only the data manager has access. |
| <a id="project.sts_acl"></a>`sts_acl` | [Acl](#acl) |  | **STS folder sharing settings.** The [`sts`](glossary.md#sts-folder) folder's own sharing settings, which the apply executor makes Synapse match exactly before it sets the folder's STS location. |
| <a id="project.report_acl"></a>`report_acl` | [Acl](#acl) |  | **Report folder sharing settings.** Principals who get access to the [`intake-reports`](glossary.md#intake-reports-folder) folder (its reports) and not to the files a run registers. |
| <a id="project.notify"></a>`notify` | [Notify](#notify) |  | **Run notifications.** Who is messaged after each run. None: no one. |

???+ note "Details"

    [`bucket`](#project.bucket)
    :   Matches `^\$ref\.BucketName\.[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$`.

    [`sts_folder`](#project.sts_folder)
    :   The folder is empty, at the project's root, with an STS [storage location](glossary.md#storage-location) on the whole bucket. The principals that [`sts_acl`](#project.sts_acl) gives [`edit_delete`](#acl.edit_delete) get read-write STS (temporary AWS) credentials from the folder. Files are registered in the project's `data` folder, mirroring S3.

    [`submissions_folder`](#project.submissions_folder)
    :   The intake executor reads the sidecar from there with the run's token, never from the bucket, and refuses a sidecar in any other folder. The folder has the project's [sharing settings](glossary.md#sharing-settings).

    [`assignee`](#project.assignee)
    :   Synapse accepts a submission only from the assignee, or from a member of the assignee team. None: no one can submit.

    [`next_task_template`](#project.next_task_template)
    :   A run with findings, or one that failed, starts none, so the chain stops until the batch is submitted again and its run succeeds. None: no next task.

    [`sts_acl`](#project.sts_acl)
    :   Only the principals in `sts_acl` get upload (read-write STS) credentials, which Synapse issues only with [`edit_delete`](#acl.edit_delete). None: only the data manager can upload.

    [`report_acl`](#project.report_acl)
    :   The apply executor gives the folder its own sharing settings, which hold the project's [`project_acl`](#project.project_acl) and `report_acl` together: a principal in both gets the higher level. Opening and downloading a report takes [`download`](#acl.download). None: the folder has the project's sharing settings.

### Acl

**Sharing settings.** Synapse [sharing settings](glossary.md#sharing-settings), by permission level: the levels of Synapse's sharing dialog, each with the principals that get it.

- The apply executor makes the project's or [`sts`](glossary.md#sts-folder) folder's own sharing settings match these exactly (an exclusive ACL).
- Each principal gets exactly its level's access types.
- Every other principal, such as anyone shared by hand or public access, is removed, except the data manager, who keeps the administrator access it created the project with.
- A principal is under one level only, and the data manager under none.

| Field | Type | Description |
|---|---|---|
| <a id="acl.view"></a>`view` | [Principals](#principals) | **Can view.** Access types: READ. |
| <a id="acl.download"></a>`download` | [Principals](#principals) | **Can download.** Access types: READ, DOWNLOAD. |
| <a id="acl.edit"></a>`edit` | [Principals](#principals) | **Can edit.** Access types: READ, DOWNLOAD, CREATE, UPDATE. |
| <a id="acl.edit_delete"></a>`edit_delete` | [Principals](#principals) | **Can edit and delete.** Access types: READ, DOWNLOAD, CREATE, UPDATE, DELETE. |
| <a id="acl.admin"></a>`admin` | [Principals](#principals) | **Administrator.** Access types: READ, DOWNLOAD, CREATE, UPDATE, DELETE, CHANGE_PERMISSIONS, CHANGE_SETTINGS, MODERATE. |

Example:

```yaml
edit:
  team_ids: [1000001]
edit_delete:
  team_ids: [1000007]
```

### Notify

**Run notifications.** Who is messaged after each run, by outcome.

- A run sends one Synapse message ([`POST /message`](https://rest-docs.synapse.org/rest/POST/message.html)), which Synapse delivers by email, with a notice, the report's link and the run ID, never a path or a finding.
- Each principal gets the message once, and so does each member of a team.
- A message goes to at most 50 recipients, counted before a team is expanded, so the lists hold at most 50 distinct IDs together.
- No message is sent when the lists are empty.

| Field | Type | Description |
|---|---|---|
| <a id="notify.contributors"></a>`contributors` | [Principals](#principals) | **Contributors.** Messaged about a batch with findings ([`SUCCEEDED_WITH_FINDINGS`](#outcome.succeeded_with_findings)), a rejected batch included. |
| <a id="notify.failure"></a>`failure` | [Principals](#principals) | **Failure.** Messaged about a failed run ([`FAILED`](#outcome.failed)), and a batch with findings. |
| <a id="notify.success"></a>`success` | [Principals](#principals) | **Success.** Messaged about a run that registered every file ([`SUCCEEDED`](#outcome.succeeded)), and a batch with findings. |

Example:

```yaml
contributors:
  user_ids: [2000001]
failure:
  team_ids: [1000005]
```

## Pipeline objects

The records a run writes to the [results bucket](glossary.md#results-bucket) and to Synapse, and the values they hold.

### FileAnnotations

**File annotations.** The Synapse annotations the pipeline sets on each file it registers, the same as the file's row's [`annotations`](#reportrow.*) in the [receipt](glossary.md#receipt).

- Besides the keys below, each field of the file's class in the pinned [sidecar](glossary.md#sidecar) schema that holds a string, number, boolean or list of strings is an annotation of the same name.
- The class fields that are not annotations are [`description`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract), [`subjectIds`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#datafile-abstract) and the fields the file's Synapse file handle holds, such as [`contentSize`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) and [`md5`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract).
- Each [`additionalProperty`](https://sage-bionetworks.github.io/rddc-model/concepts.html#extensions-and-hints) extension [`ext:<namespace>:<key>`](https://sage-bionetworks.github.io/rddc-model/concepts.html#extensions-and-hints) is the annotation `ext.<namespace>.<key>`, a list when the file gives it more than once.
- A key with no value is left out.
- Only the pipeline's keys are compared and replaced: the [run context](#runcontext)'s [`annotationKeys`](#runcontext.annotationkeys), the run's attribution annotations [`sourceId`](#fileannotations.sourceid) to [`submittedBy`](#fileannotations.submittedby), and every key that starts with `ext.`.
- Any other annotation on a file, added in Synapse, is kept.
- A file's Synapse file handle also gets [`contentType`](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/file/FileHandle.html), the file's [`encodingFormat`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract).

| Field | Type | Description |
|---|---|---|
| <a id="fileannotations.modality"></a>`modality` | string | **Modality.** The file's class's [modality](https://sage-bionetworks.github.io/rddc-model/data-overview.html#the-modalities), from [`rddc_classes.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/rddc_sidecar.py) (not a sidecar field). |
| <a id="fileannotations.resourcetype"></a>`resourceType` | string | **Resource type.** The sidecar's [`resourceType`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#fhirsingletypefile-abstract), for a [`FhirNdjsonFile`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#fhirndjsonfile) or [`FhirResourceFile`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#fhirresourcefile). |
| <a id="fileannotations.recordcount"></a>`recordCount` | integer | **Record count.** The sidecar's [`recordCount`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#datafile-abstract), when given. |
| <a id="fileannotations.rddcfileid"></a>`rddcFileId` | string | **RDDC file.** The file's [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) in the sidecar. |
| <a id="fileannotations.rddcclass"></a>`rddcClass` | string | **RDDC class.** The file's [`additionalType`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract), without `rddc:`. |
| <a id="fileannotations.filesetid"></a>`fileSetId` | string or array | **File set.** The [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileset-abstract) of each file set the file is a member of (its [`hasPart`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileset-abstract) lists the file, or its [`includes`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileset-abstract) globs match the file's [`contentUrl`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) and no [`excludes`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileset-abstract) glob does); a list when several. |
| <a id="fileannotations.conformsto"></a>`conformsTo` | string or array | **Conforms to.** The [`conformsTo`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileset-abstract) of each file set the file is a member of (see [`fileSetId`](#fileannotations.filesetid)); a list when several. |
| <a id="fileannotations.directidentifiersremoved"></a>`directIdentifiersRemoved` | boolean | **Direct identifiers removed.** [Sensitivity flag](https://sage-bionetworks.github.io/rddc-model/data-overview.html#sensitivity-flags-by-class): the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `false`. |
| <a id="fileannotations.synthetic"></a>`synthetic` | boolean | **Synthetic.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `false`. |
| <a id="fileannotations.containsdates"></a>`containsDates` | boolean | **Contains dates.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.containssubstategeography"></a>`containsSubStateGeography` | boolean | **Contains sub-state geography.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.containsfreetext"></a>`containsFreeText` | boolean | **Contains free text.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.containsbiometricidentifiers"></a>`containsBiometricIdentifiers` | boolean | **Contains biometric identifiers.** Sensitivity flag: the value the file's class fixes, else the file's own, else the batch's, else the class's default, else `true`. |
| <a id="fileannotations.sourceid"></a>`sourceId` | string | **Source.** The batch's [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). |
| <a id="fileannotations.batchid"></a>`batchId` | string | **Batch.** The batch's [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). |
| <a id="fileannotations.contributorid"></a>`contributorId` | string | **Contributor.** The batch's [`contributorId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). |
| <a id="fileannotations.sidecarid"></a>`sidecarId` | string | **Sidecar.** The sidecar's [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). |
| <a id="fileannotations.sidecarversion"></a>`sidecarVersion` | string | **Sidecar version.** The sidecar's RDDC version, `0.1.0`. |
| <a id="fileannotations.submittedby"></a>`submittedBy` | string | **Submitted by.** The Synapse user who uploaded the sidecar's version to the project's submissions folder, as Synapse records it (the version's `modifiedBy`). |

??? note "Details"

    [`submittedBy`](#fileannotations.submittedby)
    :   A file keeps the first [`submittedBy`](glossary.md#submittedby) it gets, so whoever sends the same sidecar again does not replace it.

### FileStatus

**File status.** A report row's [`status`](#reportrow.status): what its file is after the run.

| Value | Description |
|---|---|
| <a id="filestatus.null"></a>`null` | **Qualifies.** In the [receipt](glossary.md#receipt) only: the file has no finding, so it is listed for registering. |
| <a id="filestatus.registered"></a>`REGISTERED` | **Registered.** The file is in Synapse: [`message`](#reportrow.message) is `created`, `new version`, `metadata updated`, `annotations updated`, `provenance linked` or `unchanged`. |
| <a id="filestatus.missing"></a>`MISSING` | **Missing.** The file is in the [sidecar](glossary.md#sidecar), not in S3. Not registered. |
| <a id="filestatus.size_mismatch"></a>`SIZE_MISMATCH` | **Size mismatch.** The file has an S3 size other than its [`contentSize`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract), or a [`contentSize`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract) that is not `<n> B`. Not registered. |
| <a id="filestatus.checksum_missing"></a>`CHECKSUM_MISSING` | **Checksum missing.** The file has no [`md5`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract), or one that is not 32 lowercase hex digits. Not registered. |
| <a id="filestatus.unexpected"></a>`UNEXPECTED` | **Unexpected.** The file is in S3, not in the sidecar, or is another sidecar. Not registered. |
| <a id="filestatus.metadata_missing"></a>`METADATA_MISSING` | **Metadata missing.** The sidecar's row when no [`submittedBy`](glossary.md#submittedby) is known: [`missingMetadata`](#reportrow.missingmetadata) is `["submittedBy"]`, and the row does not stop the batch's files from being registered. |
| <a id="filestatus.error"></a>`ERROR` | **Error.** A row of a rejected batch, or a file the run failed to register. |
| <a id="filestatus.orphaned"></a>`ORPHANED` | **Orphaned.** A file under the batch's Synapse folder that is in neither the sidecar nor S3. It is not deleted. |

??? note "Details"

    [`ERROR`](#filestatus.error)
    :   The sidecar's row of a rejected batch has every issue in [`message`](#reportrow.message), and each file of the batch is not registered. A file that failed has the message `indexing failed`, and one that got no result because its [Map batch](glossary.md#map-batch), or the whole Map, never ran has `not processed`.

### Outcome

**Outcome.** A run's outcome, [Finalize](../how-it-works/run.md#finalize)'s [`outcome`](#runoutcome.outcome).

| Value | Description |
|---|---|
| <a id="outcome.succeeded"></a>`SUCCEEDED` | **Succeeded.** Every row qualified or is [`REGISTERED`](#filestatus.registered). |
| <a id="outcome.succeeded_with_findings"></a>`SUCCEEDED_WITH_FINDINGS` | **Succeeded with findings.** The batch was rejected, or a row's status is neither [`REGISTERED`](#filestatus.registered) nor null (qualified). The execution succeeds. |
| <a id="outcome.failed"></a>`FAILED` | **Failed.** A step failed, a file is [`ERROR`](#filestatus.error) in a batch that was not rejected, or the report could not be published. The execution fails, which emails [`ALARM_EMAIL`](#awsconfig.alarm_email). |

### OutcomeRow

**Outcome row.** One of a run outcome's [`rows`](#runoutcome.rows): a report row ([ReportRow](#reportrow)), with its annotations in [`annotations`](#reportrow.*), and [`error`](#outcomerow.error), which the report leaves out.

| Field | Type | Description |
|---|---|---|
| <a id="outcomerow.error"></a>`error` (required) | string or null | **Error.** A failed file's exception, its type and message, at most 500 characters, as [Sync](../how-it-works/run.md#syncfiles)'s [`file_sync`](../how-it-works/observability.md#one-trace-per-run) line logs it. |

??? note "Details"

    [`error`](#outcomerow.error)
    :   The file's row is [`ERROR`](#filestatus.error), with the message `indexing failed (<type>)`. The report, which every principal with [`download`](#acl.download) on it can read, leaves the error out. Null for any other row, and for each file of a failed [Map batch](glossary.md#map-batch), whose error is the run's [`cause`](#runoutcome.cause).

### ReportRow

**Report row.** One row of a run's report, keyed by [`batchId`](#reportrow.batchid) and [`relativePath`](#reportrow.relativepath).

- The report is the batch's [RecordSet](glossary.md#recordset), [`intake-report <sourceId> <batchId>`](glossary.md#report) in the project's [`intake-reports`](glossary.md#intake-reports-folder) folder, and each of its rows is also in the [receipt](glossary.md#receipt)'s [`rows`](glossary.md#receipt).
- The report has one row per file in the [sidecar](glossary.md#sidecar), in S3 or under the batch's Synapse folder, plus the sidecar's own row when the batch is rejected or its uploader is unknown.
- The report's columns are the fields below, in order, then one column per annotation key a row has ([FileAnnotations](#fileannotations)), sorted.
- In the RecordSet's CSV, a list is JSON, a boolean `true` or `false`, and a missing value an empty cell.

| Field | Type | Description |
|---|---|---|
| <a id="reportrow.batchid"></a>`batchId` (required) | string | **Batch.** The [run context](#runcontext)'s [`batchId`](#runcontext.batchid). |
| <a id="reportrow.relativepath"></a>`relativePath` (required) | string | **Relative path.** The file's path, relative to the batch folder. |
| <a id="reportrow.status"></a>`status` (required) | [FileStatus](#filestatus) | **Status.** What the file is after the run. |
| <a id="reportrow.expectedsize"></a>`expectedSize` (required) | integer or null | **Expected size.** The sidecar's [`contentSize`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract), in bytes. |
| <a id="reportrow.observedsize"></a>`observedSize` (required) | integer or null | **Observed size.** The size S3 lists, in bytes. |
| <a id="reportrow.expectedmd5"></a>`expectedMd5` (required) | string or null | **Expected MD5.** The sidecar's [`md5`](https://sage-bionetworks.github.io/rddc-model/reference.html#fileobject-abstract). |
| <a id="reportrow.checksumverification"></a>`checksumVerification` (required) | string<br>always "UNVERIFIED" | **Checksum verification.** Always `UNVERIFIED`: no MD5 is ever verified. |
| <a id="reportrow.missingmetadata"></a>`missingMetadata` (required) | array of string | **Missing metadata.** The metadata keys the row lacks: `["submittedBy"]` on the sidecar's [`METADATA_MISSING`](#filestatus.metadata_missing) row, and empty on every other row. |
| <a id="reportrow.s3versionid"></a>`s3VersionId` (required) | string or null | **S3 version.** The S3 version ID of the file's latest version. |
| <a id="reportrow.filehandleid"></a>`fileHandleId` (required) | string or null | **File handle.** The file's Synapse file handle ID. |
| <a id="reportrow.entityid"></a>`entityId` (required) | string or null | **Entity.** The file's Synapse entity and version, `syn<id>.<version>`. |
| <a id="reportrow.message"></a>`message` (required) | string or null | **Message.** Why the file has its status: every finding, or every issue on a rejected sidecar's row. |
| <a id="reportrow.*"></a>`*` | any | **Annotation.** One column per annotation key a row has (FileAnnotations); in the receipt, the row's `annotations`. |

### RunContext

**Run context.** [Prepare](../how-it-works/run.md#prepare)'s output, the only input the run's later states read.

- The run context is also the [`runContext`](glossary.md#receipt) of the run's receipt, [`runs/<runId>/receipt.json`](glossary.md#receipt) in the [results bucket](glossary.md#results-bucket).
- The project, bucket and IDs come from the run's Upload Task in Synapse, never from the [sidecar](glossary.md#sidecar) or the invocation.

| Field | Type | Description |
|---|---|---|
| <a id="runcontext.runid"></a>`runId` (required) | string | **Run ID.** The Step Functions execution's name. |
| <a id="runcontext.executionarn"></a>`executionArn` (required) | string | **Execution ARN.** The Step Functions execution's ARN. |
| <a id="runcontext.starttime"></a>`startTime` (required) | string<br>format date-time | **Start time.** When the execution started (ISO 8601), for [Finalize](../how-it-works/run.md#finalize)'s run duration. |
| <a id="runcontext.taskid"></a>`taskId` (required) | integer | **Task.** The ID of the Upload Task in Synapse whose run this is, and whose properties the run uses. |
| <a id="runcontext.taskrunid"></a>`taskRunId` (required) | integer | **Task run.** The ID of the Synapse task run that invoked the executor, which the run reports its progress and outcome to. |
| <a id="runcontext.bucket"></a>`bucket` (required) | string | **Bucket.** The bucket of the Upload Task's [storage location](glossary.md#storage-location), a [`BUCKETS`](#awsconfig.buckets) [`bucket_name`](#bucket.bucket_name). |
| <a id="runcontext.prefix"></a>`prefix` (required) | string | **Batch folder.** The sidecar's folder, which is the batch, ending in `/`; empty for a sidecar at the bucket's root, which is rejected. |
| <a id="runcontext.sidecarkey"></a>`sidecarKey` (required) | string | **Sidecar key.** Where the sidecar would be in its folder: the folder, then the submitted sidecar file's name. The sidecar itself is only in Synapse. |
| <a id="runcontext.sidecarentityid"></a>`sidecarEntityId` (required) | string | **Sidecar entity.** The run's `submissionEntityId`: the file in the Upload Task's submissions folder that Synapse stored the submitted sidecar as. |
| <a id="runcontext.sidecarentityversion"></a>`sidecarEntityVersion` (required) | integer | **Sidecar entity version.** The run's `submissionVersionNumber`: the version of that file the run read, which the run's [provenance activity](glossary.md#provenance-activity) used. |
| <a id="runcontext.sidecarversionid"></a>`sidecarVersionId` (required) | null | **Sidecar S3 version.** Always null: the sidecar is not an S3 object. |
| <a id="runcontext.sourceid"></a>`sourceId` (required) | string | **Source.** The Upload Task's [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar). |
| <a id="runcontext.contributorid"></a>`contributorId` (required) | string | **Contributor.** The bucket's [`contributor_id`](#bucket.contributor_id). |
| <a id="runcontext.batchid"></a>`batchId` (required) | string | **Batch.** The name of the batch's report: the sidecar's [`batchId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), or, for a rejected sidecar, a name made from its folder (`_root` for the bucket's root). |
| <a id="runcontext.sidecarid"></a>`sidecarId` (required) | string or null | **Sidecar.** The sidecar's [`@id`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), which every file the run indexes is annotated with; null for a rejected batch. |
| <a id="runcontext.sidecarversion"></a>`sidecarVersion` (required) | string or null | **Sidecar version.** The sidecar's RDDC version, which every file the run indexes is annotated with; null for a rejected batch. |
| <a id="runcontext.runasprincipalid"></a>`runAsPrincipalId` (required) | string | **Data manager.** The Upload Task's `runAsPrincipalId`, the user every Synapse call is made as. |
| <a id="runcontext.tokenref"></a>`tokenRef` (required) | string | **Token reference.** The ARN of the run's own Secrets Manager secret, which holds the token the run acts with. |
| <a id="runcontext.submitter"></a>`submitter` (required) | object | **Submitter.** Who submitted the sidecar: the run's [`submittedBy`](glossary.md#submittedby) in Synapse. |
| <a id="runcontext.submitter.submittedby"></a>`submitter.submittedBy` (required) | string or null | **Submitted by.** The Synapse user ID of who submitted the sidecar the run read. |
| <a id="runcontext.storage"></a>`storage` (required) | object | **Storage.** Where the run registers the batch and its report: the Upload Task's project, storage location and folders, then the run's provenance activity, which [ResolveStorage](../how-it-works/run.md#resolvestorage) adds. |
| <a id="runcontext.storage.projectid"></a>`storage.projectId` (required) | string | **Project.** The Upload Task's project, which the data manager created. |
| <a id="runcontext.storage.datastoragelocationid"></a>`storage.dataStorageLocationId` (required) | integer | **Storage location.** The Upload Task's `dataStorageLocationId`: the data manager's storage location on the bucket, without STS, in which each file handle is created. |
| <a id="runcontext.storage.datafolderid"></a>`storage.dataFolderId` (required) | string | **Data folder.** The Upload Task's `dataFolderId`: the folder under which each file is registered at its S3 key. |
| <a id="runcontext.storage.reportfolderid"></a>`storage.reportFolderId` (required) | string | **Report folder.** The Upload Task's `reportFolderId`: the folder that receives the batch's report. |
| <a id="runcontext.storage.activityid"></a>`storage.activityId` | string or null | **Provenance activity.** The run's own provenance activity, which used the sidecar's version; null for a rejected batch. Set by ResolveStorage. |
| <a id="runcontext.notify"></a>`notify` (required) | map of array of string | **Notify.** The project's [`notify`](#project.notify), every list with its principals' IDs, teams and users alike. |
| <a id="runcontext.annotationkeys"></a>`annotationKeys` (required) | array of string | **Annotation keys.** The file annotations ([FileAnnotations](#fileannotations)) the run owns, sorted: every one that [`receipt.file_metadata`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/receipt.py) can set from a file's sidecar entry and class. |
| <a id="runcontext.receiptkey"></a>`receiptKey` (required) | string | **Receipt.** The run's receipt in the results bucket: [`runs/<runId>/receipt.json`](glossary.md#receipt), with the run context, the issues and the report rows. |
| <a id="runcontext.itemskey"></a>`itemsKey` (required) | string | **Items.** The files to register, in the results bucket: [`runs/<runId>/items.json`](../how-it-works/run.md#prepare); empty when the batch is rejected. |
| <a id="runcontext.mapresultsprefix"></a>`mapResultsPrefix` (required) | string | **Map results.** Where the [Distributed Map](glossary.md#distributed-map) writes its results, for Finalize: [`runs/<runId>/map`](glossary.md#map-batch) in the results bucket. |
| <a id="runcontext.itemcount"></a>`itemCount` (required) | integer<br>at least 0 | **Item count.** How many files are listed for registering. |
| <a id="runcontext.rejected"></a>`rejected` (required) | boolean | **Rejected.** Whether the batch is rejected: then no file is registered. |
| <a id="runcontext.busy"></a>`busy` (required) | boolean | **Busy.** Whether another execution holds the batch folder's lock: then this one ends at once, as [`BatchBusy`](glossary.md#batchbusy), and does nothing else. |
| <a id="runcontext.traceparent"></a>`traceparent` (required) | string | **Trace parent.** The [W3C traceparent](https://www.w3.org/TR/trace-context/#traceparent-header) of Prepare's span, the root of the run's trace, so that each later state's span is its child; empty when tracing is off. |

??? note "Details"

    [`tokenRef`](#runcontext.tokenref)
    :   The executor's Invoke function writes it; the cleanup function deletes it when the execution stops. Never the token itself.

    [`annotationKeys`](#runcontext.annotationkeys)
    :   [Sync](../how-it-works/run.md#syncfiles) compares and replaces only these keys, the keys under `ext.` and the run's own attribution annotations.

### RunOutcome

**Run outcome.** [Finalize](../how-it-works/run.md#finalize)'s record of a run, [`runs/<runId>/outcome.json`](glossary.md#outcome) in the [results bucket](glossary.md#results-bucket).

- Every run that reaches Finalize writes one, rejected and failed runs too, and it is kept for [`SYNC.runs_retention_days`](#sync.runs_retention_days).
- The dashboard's [run explorer](../how-it-works/observability.md#the-dashboard) reads it.

| Field | Type | Description |
|---|---|---|
| <a id="runoutcome.runid"></a>`runId` (required) | string | **Run ID.** The Step Functions execution's name. |
| <a id="runoutcome.bucket"></a>`bucket` (required) | string | **Bucket.** The [sidecar](glossary.md#sidecar)'s bucket, a [`BUCKETS`](#awsconfig.buckets) [`bucket_name`](#bucket.bucket_name). |
| <a id="runoutcome.prefix"></a>`prefix` (required) | string | **Batch folder.** The sidecar's folder, which is the batch, ending in `/`; empty for a sidecar at the bucket's root. |
| <a id="runoutcome.sidecarkey"></a>`sidecarKey` (required) | string | **Sidecar key.** The sidecar's S3 key: the row whose [`relativePath`](#reportrow.relativepath) is this key relative to [`prefix`](#runoutcome.prefix) is the sidecar's own row, not a data file's. |
| <a id="runoutcome.batchid"></a>`batchId` (required) | string | **Batch.** The name of the batch's report: the [run context](#runcontext)'s [`batchId`](#runcontext.batchid). |
| <a id="runoutcome.outcome"></a>`outcome` (required) | [Outcome](#outcome) | **Outcome.** The run's outcome, Finalize's `outcome`. |
| <a id="runoutcome.cause"></a>`cause` (required) | string or null | **Cause.** Why a [`FAILED`](#outcome.failed) run failed, the Fail state's cause. |
| <a id="runoutcome.rejected"></a>`rejected` (required) | boolean | **Rejected.** Whether the batch was rejected, by [Prepare](../how-it-works/run.md#prepare)'s checks or because another folder holds its [`batchId`](#runoutcome.batchid): then no file was registered, and the sidecar's row has every issue in [`message`](#reportrow.message). |
| <a id="runoutcome.submittedby"></a>`submittedBy` (required) | string or null | **Submitted by.** The Synapse user who uploaded the sidecar's version; null when it is unknown ([`submitter`](#runoutcome.submitter) says why). |
| <a id="runoutcome.submitter"></a>`submitter` (required) | one of [`SYNAPSE_SUBMISSION`](#runoutcome.submitter.synapse_submission), [`NOT_CHECKED`](#runoutcome.submitter.not_checked) | **Uploader.** How [`submittedBy`](#runoutcome.submittedby) was decided. |
| <a id="runoutcome.activityid"></a>`activityId` (required) | string or null | **Provenance activity.** The run's own [provenance activity](glossary.md#provenance-activity), which each file the run wrote is linked to. |
| <a id="runoutcome.published"></a>`published` (required) | object or null | **Published.** What Finalize published to the project; null when publishing failed. |
| <a id="runoutcome.published.recordsetid"></a>`published.recordSetId` (required) | string | **Report.** The batch's [RecordSet](glossary.md#recordset), [`intake-report <sourceId> <batchId>`](glossary.md#report) in the project's [`intake-reports`](glossary.md#intake-reports-folder) folder. |
| <a id="runoutcome.published.recordsetversion"></a>`published.recordSetVersion` (required) | integer | **Report version.** The RecordSet's version this run stored. |
| <a id="runoutcome.published.filehandleid"></a>`published.fileHandleId` (required) | string | **Report file.** The file handle of the report's CSV, the run's `resultFileHandleId` in Synapse. |
| <a id="runoutcome.published.batchfolderid"></a>`published.batchFolderId` (required) | string or null | **Synapse folder.** The Synapse folder at the batch's S3 folder, where its files are registered; null when there is none. |
| <a id="runoutcome.rows"></a>`rows` (required) | array of [OutcomeRow](#outcomerow) | **Rows.** The report's rows as Finalize published them, each with its annotations in [`annotations`](#reportrow.*), as in the [receipt](glossary.md#receipt), and a failed file's [`error`](#outcomerow.error). |

Values of [`submitter`](#runoutcome.submitter):

| Value | Description |
|---|---|
| <a id="runoutcome.submitter.synapse_submission"></a>`SYNAPSE_SUBMISSION` | **Synapse submission.** [`submittedBy`](#runoutcome.submittedby) is the user who submitted the sidecar to the Upload Task, as Synapse records it (the run's [`submittedBy`](#runoutcome.submittedby)). |
| <a id="runoutcome.submitter.not_checked"></a>`NOT_CHECKED` | **Not checked.** Prepare did not read the sidecar: a step before it failed. |

??? note "Details"

    [`cause`](#runoutcome.cause)
    :   The cause lists the caught step's error, the failed Map batches and the first one's error, the [`ERROR`](#filestatus.error) rows and their 3 most common messages, the failed files' 3 most common errors, and why the report was not published, each at most 300 characters. Null for any other outcome.

    [`activityId`](#runoutcome.activityid)
    :   A file left `unchanged` keeps the provenance it had. Finalize deletes the activity when no file is linked to it. Null for a rejected batch, or for a run whose [ResolveStorage](../how-it-works/run.md#resolvestorage) failed.
