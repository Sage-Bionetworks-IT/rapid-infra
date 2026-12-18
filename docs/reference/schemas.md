# Configuration

<!-- Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it. -->

Every key of the two config files. The same schemas are in [rapid-config.schema.json](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/rapid-config.schema.json), one draft-07 document.

## Adding a provider

A provider needs one entry in each config file, added in one pull request into the environment's branch, [`dev`](../develop/deploy.md#environments) or [`prod`](../develop/deploy.md#environments). Each comment says what its key does, and the [AwsConfig](#awsconfig) and [SynapseTemplate](#synapsetemplate) tables describe every key. [Adding a provider](../develop/add-a-provider.md) gives the steps, with the checks to run first.

```yaml
# An example of a provider's BUCKETS entry in config/aws/{env}.yaml, with every key of a bucket,
# example names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what
# its key does; the Bucket table of the configuration reference describes each key in full
BUCKETS:
  - bucket_name: rapid-dev-provider-example  # the S3 bucket's name, globally unique
    service_account_id: "2000003"  # the Synapse service account that sets up the bucket's project
    source_id: example-source      # the RDDC source: each batch's folder is <source_id>/<batchId>/
    contributor_id: example-contributor  # the RDDC contributor every sidecar must name
    synapse_owners:                  # the principals in owner.txt, plus the service account
      team_ids: [1000006]            # Synapse team IDs
      user_ids: [2000004]            # Synapse user IDs
```

```yaml
# An example of config/synapse/{env}.yaml with every key: one provider's project, with example
# names and fake IDs (100000N is a Synapse team, 200000N a user). Each comment says what its key
# does; the Project table of the configuration reference describes each key in full
projects:
  - name: RAPID dev provider example # the Synapse project's name, unique across Synapse
    bucket: $ref.BucketName.rapid-dev-provider-example  # the BUCKETS entry with this bucket_name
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

**AWS config.** The config of an environment's AWS resources ([`infra`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra)): [`config/aws/base.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/base.yaml) merged with [`config/aws/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws).

- The env file wins, each top-level mapping merges key by key, and anything else is replaced.
- The tests of each pull request check every config file.
- Each default is the value in [`base.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/base.yaml).

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="awsconfig.aws_account"></a>`AWS_ACCOUNT` (required) | string<br>matches `^[0-9]{12}$` |  | **AWS account.** The AWS account ID the environment deploys to: a deploy with credentials for any other account fails. Example: `"123456789012"`. |
| <a id="awsconfig.tags"></a>`TAGS` (required) | map of string<br>each value at most 256 characters | `{"CostCenter": "RAPID - ARPA-H - BP01 / 126500"}` | **Tags.** Tags added to every resource. |
| <a id="awsconfig.data_store_tags"></a>`DATA_STORE_TAGS` (required) | map of string<br>each value matches `^[A-Za-z0-9 +=._:/@-]*$`<br>each value at most 256 characters | `{"VantaContainsUserData": "true", "VantaUserDataStored": "Data provider contributions that can contain controlled access data"}` | **Data store tags.** Tags added to every bucket the deploy makes, and to the [audit trail](../how-it-works/access.md#the-audit-trail): the provider buckets hold contributed data, and the audit trail's log files list its file paths. |
| <a id="awsconfig.synapse"></a>`SYNAPSE` (required) | object |  | **Synapse.** The Synapse stack the environment works with: its endpoint and its AWS accounts. |
| <a id="awsconfig.synapse.endpoint"></a>`SYNAPSE.endpoint` (required) | string<br>matches `^https://[^/?#]+$` | `"https://repo-prod.prod.sagebase.org"` | **Endpoint.** The Synapse stack's base URL: its REST API is at `/repo/v1`. Each deploy checks the service accounts' tokens and sets up each project there, and the [sync pipeline](../how-it-works/sync.md) indexes there. Example: `"https://repo-prod.dev.sagebase.org"`. |
| <a id="awsconfig.synapse.aws_account_ids"></a>`SYNAPSE.aws_account_ids` (required) | array of string<br>at least 1 items<br>no duplicates<br>each matches `^[0-9]{12}$` | `["325565585839"]` | **Synapse's AWS accounts.** The AWS account IDs of the Synapse stacks that read and write the provider buckets for Synapse uploads and downloads: <https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html> |
| <a id="awsconfig.sync"></a>`SYNC` (required) | object |  | **Sync.** The sync pipeline, which indexes a batch into its bucket's Synapse project when the batch's [sidecar](glossary.md#sidecar) arrives. |
| <a id="awsconfig.sync.sidecar_filename"></a>`SYNC.sidecar_filename` (required) | string<br>matches `^[^/]+$` | `"_sidecar.json"` | **Sidecar file name.** The name of a batch's RDDC sidecar, which the batch's folder gets last: its arrival indexes the files it lists. |
| <a id="awsconfig.sync.files_per_batch"></a>`SYNC.files_per_batch` (required) | integer<br>1 to 1000 | `25` | **Files per batch.** The files each sync Lambda indexes, one after another, in one invocation: a batch of the run's Distributed Map. 1 indexes each file in an invocation of its own. |
| <a id="awsconfig.sync.max_concurrency"></a>`SYNC.max_concurrency` (required) | integer<br>1 to 1000 | `10` | **Batches at once.** The sync Lambdas running at once for one sidecar, each on a batch of `files_per_batch` files. Synapse's request rate is the limit. |
| <a id="awsconfig.sync.tolerated_failure_percentage"></a>`SYNC.tolerated_failure_percentage` (required) | number<br>0 to 100 | `0` | **Tolerated failures.** The percentage of the run's batches of files that may fail before SyncFiles stops starting the rest: a batch fails when its sync Lambda cannot sign in or times out. |
| <a id="awsconfig.sync.results_retention_days"></a>`SYNC.results_retention_days` (required) | integer<br>at least 1 | `90` | **Results retention.** Days each run's receipt and per-file results are kept in the [results bucket](glossary.md#results-bucket). |
| <a id="awsconfig.alarm_email"></a>`ALARM_EMAIL` (required) | string<br>matches `^([^@\s]+@[^@\s]+)?$` | `""` | **Alarm email.** Where the alarms are emailed: a failed sync run, a sidecar event the pipeline could not start a run for, and a Lambda error. Example: `"aws-rapid-dev@sagebase.org"`. |
| <a id="awsconfig.lambda_error_alarms"></a>`LAMBDA_ERROR_ALARMS` (required) | object |  | **Lambda error alarms.** Every Lambda function has an [`Errors`](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics-types.html) alarm, which Vanta requires. |
| <a id="awsconfig.lambda_error_alarms.errors_per_5_minutes"></a>`LAMBDA_ERROR_ALARMS.errors_per_5_minutes` (required) | integer<br>at least 1 | `1` | **Errors per 5 minutes.** The alarm goes off when a function has at least this many errors in 5 minutes. |
| <a id="awsconfig.audit"></a>`AUDIT` (required) | [Audit](#audit) |  | **Audit.** The audit trail of the buckets that hold controlled data. |
| <a id="awsconfig.buckets"></a>`BUCKETS` (required) | array of [Bucket](#bucket) | `[]` | **Buckets.** The Synapse-connected provider buckets. |

???+ note "Details"

    [`DATA_STORE_TAGS`](#awsconfig.data_store_tags)
    :   The compliance tool [Vanta](glossary.md#vanta) reads them to classify the data.

    [`SYNC`](#awsconfig.sync)
    :   Each file the sidecar lists becomes a Synapse file at the same path as its S3 key, pointing at the S3 object: no data is copied. The pipeline signs in to Synapse as the bucket's [service account](glossary.md#service-account).

    [`SYNC.sidecar_filename`](#awsconfig.sync.sidecar_filename)
    :   A sidecar at the bucket's root is ignored. `_sidecar.json` is the name rddc-sidecar writes.

    [`SYNC.tolerated_failure_percentage`](#awsconfig.sync.tolerated_failure_percentage)
    :   A file that fails on its own is an `ERROR` row of the receipt, and fails the run, whatever this is.

    [`ALARM_EMAIL`](#awsconfig.alarm_email)
    :   Confirm the SNS subscription email once. Empty: no email.

### Audit

**Audit.** [`AUDIT`](#awsconfig.audit): the [audit trail](../how-it-works/access.md#the-audit-trail) of the buckets that hold controlled data.

- CloudTrail records every read and write of the objects of the provider buckets, their S3 data events, in the environment's [audit bucket](glossary.md#audit-bucket), which S3 Object Lock keeps from any change or delete for [`retention_days`](#audit.retention_days).
- The audit bucket is a stand-in for delivering these events to log-central, which IT-5276 tracks (PSI-258 REQ-06).

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="audit.object_lock_mode"></a>`object_lock_mode` (required) | one of [`GOVERNANCE`](#audit.object_lock_mode.governance), [`COMPLIANCE`](#audit.object_lock_mode.compliance) | `"GOVERNANCE"` | **Object Lock mode.** The audit bucket's default Object Lock mode, for each log file CloudTrail writes. |
| <a id="audit.retention_days"></a>`retention_days` (required) | integer<br>90 to 36500 | `365` | **Retention.** Days each log file is locked; it expires when the lock ends. |

Values of [`object_lock_mode`](#audit.object_lock_mode):

| Value | Description |
|---|---|
| <a id="audit.object_lock_mode.governance"></a>`GOVERNANCE` | **Governance.** No one can change or delete a log file before its retention ends without `s3:BypassGovernanceRetention`, which the audit bucket's policy denies to everyone: only a principal who may first change that policy can. |
| <a id="audit.object_lock_mode.compliance"></a>`COMPLIANCE` | **Compliance.** No one, the account's root user included, can change or delete a log file, or shorten its retention, before its retention ends. A log file written in this mode cannot be taken back. |

???+ note "Details"

    [`retention_days`](#audit.retention_days)
    :   At least 90, the least that Synapse's System Security Plan keeps audit records (AU-11), and at most 36500, the longest default retention S3 allows. Lowering it hides each log file older than the new value from listings, under a delete marker: the file stays locked, and readable by its version ID, until its own retention ends.

### Bucket

**Bucket.** A [`BUCKETS`](#awsconfig.buckets) entry: a provider's S3 bucket, made by the OpenTofu root module ([`infra`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra)). The bucket's Synapse project is in [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse).

| Field | Type | Description |
|---|---|---|
| <a id="bucket.bucket_name"></a>`bucket_name` (required) | string<br>matches `^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$` | **Bucket name.** The S3 bucket's name, unique across S3, following S3's naming rules without dots. [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse) refers to the bucket by this name. Example: `"rapid-dev-provider-example"`. |
| <a id="bucket.service_account_id"></a>`service_account_id` (required) | string<br>matches `^[0-9]+$` | **Service account.** The Synapse user ID of the [service account](glossary.md#service-account) that each deploy sets up the bucket's Synapse project as, and that the [sync pipeline](../how-it-works/sync.md) signs in as. Example: `"3631461"`. |
| <a id="bucket.source_id"></a>`source_id` (required) | string<br>matches `^(?!\.{1,2}$)[A-Za-z0-9._-]{1,256}$` | **Source.** The RDDC source the bucket is registered for. Example: `"example-source-dev"`. |
| <a id="bucket.contributor_id"></a>`contributor_id` (required) | string<br>matches `^[A-Za-z0-9._:-]+$` | **Contributor.** The RDDC contributor the bucket is registered for. Every sidecar's `contributorId` must be it. It follows the RDDC sidecar schema's `contributorId` pattern. Example: `"example-contributor-dev"`. |
| <a id="bucket.synapse_owners"></a>`synapse_owners` | [Principals](#principals) | **owner.txt.** The principals in the bucket's [`owner.txt`](glossary.md#owner-txt), who may create a Synapse [storage location](glossary.md#storage-location) on the bucket, and so register and download through Synapse any object in it. |

???+ note "Details"

    [`service_account_id`](#bucket.service_account_id)
    :   It is written to [`owner.txt`](glossary.md#owner-txt). The account creates the bucket's storage locations, so only it can register file handles in them. One account can serve many buckets, all of one environment.

    [`source_id`](#bucket.source_id)
    :   Every [sidecar](glossary.md#sidecar)'s `sourceId` must be it, and each batch's folder is `<source_id>/<batchId>/`, the RDDC batch location. It follows the RDDC sidecar schema's `sourceId` pattern without `:`, which no Synapse folder name holds.

    [`synapse_owners`](#bucket.synapse_owners)
    :   The service account is always added. Synapse matches a user, or any team the user is in.

### Principals

**Principals.** Synapse principals, by kind: teams and users.

- Team IDs and user IDs share one ID space, so each ID's kind is stated.
- The config check rejects an ID that a project lists as a team in one place and as a user in another, and the schema rejects Synapse's public groups (273948 all signed-in users, 273949 the public): RAPID data is never shared with them.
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

- Each deploy sets up each project after its bucket, as the bucket's [service account](glossary.md#service-account).
- An empty file has no projects.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="synapsetemplate.projects"></a>`projects` | array of [Project](#project) | `[]` | **Projects.** One project per [`BUCKETS`](#awsconfig.buckets) entry of the AWS config: the deploy fails for a bucket with none. |

### Project

**Project.** A provider's Synapse project, whose only upload destination is its bucket.

- Each deploy sets the project up, as the bucket's [service account](glossary.md#service-account), once the bucket, its policy and its owner.txt are in place.
- A project made by hand stores uploads in Synapse's default storage.

| Field | Type | Default | Description |
|---|---|---|---|
| <a id="project.name"></a>`name` (required) | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` |  | **Name.** The Synapse project's name, unique in the template. Example: `"RAPID dev provider example"`. |
| <a id="project.bucket"></a>`bucket` (required) | string |  | **Bucket.** The project's bucket, `$ref.BucketName.<bucket_name>`: the environment's [`BUCKETS`](#awsconfig.buckets) entry with that [`bucket_name`](#bucket.bucket_name). A bucket has one project. Example: `"$ref.BucketName.rapid-dev-provider-example"`. |
| <a id="project.sts_folder"></a>`sts_folder` | string<br>matches `^(?! *$)[A-Za-z0-9 _.+'()-]{1,256}$` | `"sts"` | **STS folder.** The name of the folder that issues [upload credentials](glossary.md#upload-credentials). |
| <a id="project.project_acl"></a>`project_acl` | [Acl](#acl) |  | **Project sharing settings.** The project's [sharing settings](glossary.md#sharing-settings), which each apply makes Synapse match exactly (an exclusive ACL). |
| <a id="project.sts_acl"></a>`sts_acl` | [Acl](#acl) |  | **STS folder sharing settings.** The [`sts`](glossary.md#sts-folder) folder's own sharing settings, which each apply makes Synapse match exactly before it sets the folder's STS location. |
| <a id="project.report_acl"></a>`report_acl` | [Acl](#acl) |  | **Report folder sharing settings.** More principals with access to the `intake-reports` folder, which holds each batch's report, and not to the files a run registers. |
| <a id="project.notify"></a>`notify` | [Notify](#notify) |  | **Run notifications.** Who is messaged after each run. None: no one. |

???+ note "Details"

    [`name`](#project.name)
    :   A new name renames the project in place. Project names are global in Synapse, so the apply fails when another project already has the name.

    [`bucket`](#project.bucket)
    :   Matches `^\$ref\.BucketName\.[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$`.

    [`sts_folder`](#project.sts_folder)
    :   The folder is empty, at the project's root, with an STS [storage location](glossary.md#storage-location) on the whole bucket. The principals that [`sts_acl`](#project.sts_acl) gives [`edit_delete`](#acl.edit_delete) get read-write STS (temporary AWS) credentials from the folder.

    [`project_acl`](#project.project_acl)
    :   [`view`](#acl.view) lets a principal see the project and its folders. None: only the service account has access.

    [`sts_acl`](#project.sts_acl)
    :   Only the principals in `sts_acl` get upload (read-write STS) credentials, which Synapse issues only with [`edit_delete`](#acl.edit_delete). None: only the service account can upload.

    [`report_acl`](#project.report_acl)
    :   Each apply makes the folder's own sharing settings exactly [`project_acl`](#project.project_acl) and `report_acl` together: a principal in both gets the higher level. Opening and downloading a report takes [`download`](#acl.download). None: the folder has the project's sharing settings.

### Acl

**Sharing settings.** Synapse [sharing settings](glossary.md#sharing-settings), by permission level: the levels of Synapse's sharing dialog, each with the principals that get it.

- Each apply makes the project's or [`sts`](glossary.md#sts-folder) folder's own sharing settings match these exactly (an exclusive ACL).
- Each principal gets exactly its level's access types.
- Every other principal, such as anyone shared by hand or public access, is removed, except the [service account](glossary.md#service-account), which keeps the administrator access it created the project with.
- A principal is under one level only, and the service account under none.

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

**Run notifications.** Who is messaged after each run, by its outcome: one Synapse message per run, which Synapse delivers by email, with a notice, the report's link and the run ID, never a path or a finding.

- Each principal gets it once.
- Each member of a team gets it only when the bucket's [service account](glossary.md#service-account) has the team's SEND_MESSAGE permission, as a team manager does: Synapse drops any other team's copy without an error.
- A message goes to at most 50 recipients, a team counted as one, so the lists hold at most 50 distinct IDs together.
- No message is sent when the lists are empty.

| Field | Type | Description |
|---|---|---|
| <a id="notify.contributors"></a>`contributors` | [Principals](#principals) | **Contributors.** Messaged about a batch with findings (`SUCCEEDED_WITH_FINDINGS`), a rejected batch too: the corrected batch goes up under a new `batchId`. |
| <a id="notify.failure"></a>`failure` | [Principals](#principals) | **Failure.** Messaged about a batch with findings, and a failed run (`FAILED`). |
| <a id="notify.success"></a>`success` | [Principals](#principals) | **Success.** Messaged about a batch with findings, and a run that registered every file (`SUCCEEDED`). |

Example:

```yaml
contributors:
  user_ids: [2000001]
failure:
  team_ids: [1000005]
```
