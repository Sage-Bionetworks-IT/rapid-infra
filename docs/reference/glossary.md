# Glossary

Each term has a short definition and a link to the page that explains it.
The RDDC model's own terms, such as the batch location, are defined in its [reference](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).

<a id="audit-bucket"></a>Audit bucket
:   The bucket `rapid-<env>-audit-<account>` of [`infra/audit.tf`][audit.tf], where CloudTrail writes its record of every read and write of the provider buckets' objects, each log file locked with S3 Object Lock ([The audit trail](../how-it-works/access.md#the-audit-trail)).

<a id="batch"></a>Batch
:   One delivery of files from a contributor: the folder [`<sourceId>/<batchId>/`][rddc] in a [provider](#provider)'s bucket, the RDDC batch location, uploaded with [upload credentials](#upload-credentials) and closed by its [sidecar](#sidecar) ([Uploading a batch](../contribute/upload-with-other-tools.md)).

<a id="certified-user"></a>Certified user
:   A Synapse user who has passed Synapse's certification quiz ([account types](https://help.synapse.org/synapse-docs/synapse-user-account-types)). A [service account](#service-account) must be a certified user, since an uncertified user can create a project but not its [`sts`](#sts-folder) folder ([The service account sets the project up](../how-it-works/access.md#the-service-account-sets-the-project-up)).

<a id="owner-txt"></a>`owner.txt`
:   The file at a provider bucket's root that lists who may create a Synapse [storage location](#storage-location) on the bucket, the bucket's [service account](#service-account) always among them. The `aws_s3_object.owner_txt` resource of [`infra/modules/provider-bucket/bucket.tf`][bucket.tf] writes it from [`synapse_owners`](schemas.md#bucket.synapse_owners). Each principal in it can create a storage location of its own on the bucket, then register, and so download through Synapse, any object in it ([Each bucket and its project](../how-it-works/index.md#each-bucket-and-its-project)).

<a id="personal-access-token"></a>Personal access token
:   A Synapse token that a script signs in with in place of a password ([personal access tokens][pat]). Each [service account](#service-account)'s token is in the [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](../develop/deploy.md#synapse-service-accounts-and-their-tokens) secret of the environment's GitHub environments.

<a id="provider"></a>Provider
:   An organization that sends data, with its own provider bucket and Synapse project ([Adding a provider](../develop/add-a-provider.md)).

<a id="results-bucket"></a>Results bucket
:   The bucket `rapid-<env>-sync-results-<account>`, where each run of the [sync pipeline](#sync-pipeline) writes its receipt and the result of each file under `runs/`, kept [`SYNC.results_retention_days`](schemas.md#awsconfig.sync.results_retention_days), and holds each batch's claim, which names its only run ([The receipt and the outcome](../how-it-works/sync.md#the-receipt-and-the-outcome)).

<a id="service-account"></a>Service account
:   The [certified](#certified-user) Synapse user named by a bucket's [`service_account_id`](schemas.md#bucket.service_account_id). The deploy applies the bucket's Synapse project with its [personal access token](#personal-access-token), so the service account creates the project and its storage locations, and [`owner.txt`](#owner-txt) lists it. The [sync pipeline](#sync-pipeline) signs in as the service account, the only user who may register files in those storage locations ([The service account sets the project up](../how-it-works/access.md#the-service-account-sets-the-project-up)).

<a id="sharing-settings"></a>Sharing settings
:   The permission levels that a Synapse project or folder grants to teams and users ([Sharing settings](https://help.synapse.org/synapse-docs/sharing-settings-permissions-and-conditions-for-use)). A project's [`project_acl`](schemas.md#project.project_acl), [`sts_acl`](schemas.md#project.sts_acl) and [`report_acl`](schemas.md#project.report_acl) set the project's, its `sts` folder's and its `intake-reports` folder's sharing settings ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

<a id="sidecar"></a>Sidecar
:   The batch's RDDC metadata, which lists its files: `<sourceId>/<batchId>/_sidecar.json`, named by [`SYNC.sidecar_filename`](schemas.md#awsconfig.sync.sidecar_filename), written by [rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar) and uploaded after every other file of a [batch](#batch). Its arrival starts the [sync pipeline](#sync-pipeline)'s run for the batch ([RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), [Write the sidecar last](../contribute/upload-with-other-tools.md#write-the-sidecar-last)).

<a id="storage-location"></a>Storage location
:   A Synapse setting that lets a project or folder keep its files in an S3 bucket of its own ([Custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html)). Each provider project has two storage locations on its bucket, one with STS and one without, both created by its [service account](#service-account) ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="sts-folder"></a>`sts` folder
:   The empty folder in a provider's project that issues [upload credentials](#upload-credentials) for the bucket, named by [`sts_folder`](schemas.md#project.sts_folder), and called the STS shim folder in the code ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="sync-pipeline"></a>Sync pipeline
:   The AWS resources of [`infra/modules/sync-pipeline`][sync-pipeline] that index each [batch](#batch) into its bucket's Synapse project when the batch's [sidecar](#sidecar) arrives: two EventBridge rules per bucket, the Step Functions state machine `rapid-<env>-sync`, its five run functions, the run explorer, the dashboard and their alarms ([The sync pipeline](../how-it-works/sync.md)).

<a id="upload-credentials"></a>Upload credentials
:   The read-write [AWS STS](https://docs.aws.amazon.com/STS/latest/APIReference/welcome.html) (Security Token Service) credentials, valid 12 hours, that Synapse issues from the [`sts`](#sts-folder) folder ([Compute directly on data](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)). [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) lists what upload credentials may do.

<a id="vanta"></a>Vanta
:   The compliance tool whose AWS tests read the buckets' [`DATA_STORE_TAGS`](schemas.md#awsconfig.data_store_tags) and check that every Lambda function and SQS queue has an alarm ([The alarms](../how-it-works/sync.md#the-alarms)).

[audit.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/audit.tf
[bucket.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/provider-bucket/bucket.tf
[pat]: https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)
[rddc]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[sync-pipeline]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/main.tf
