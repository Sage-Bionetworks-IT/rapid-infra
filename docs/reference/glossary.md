# Glossary

Each term has a short definition and a link to the page that explains it. The RDDC model's own terms, such as [data class](https://sage-bionetworks.github.io/rddc-model/data-overview.html), file set and subject, are defined in its [core concepts](https://sage-bionetworks.github.io/rddc-model/concepts.html).

<a id="annotation"></a>Annotation
:   A key and value on a Synapse file ([Annotating data](https://help.synapse.org/synapse-docs/annotating-data-with-metadata)). [FileAnnotations](schemas.md#fileannotations) lists the ones a run sets.

<a id="batch"></a>Batch
:   One delivery of files for a [source](#source): the folder `<sourceId>/<batchId>/` in a [provider bucket](#provider), with the data files and one [sidecar](#sidecar) at its top. [Sending a batch](../contribute/send-a-batch.md) prepares and uploads one.

<a id="batchid"></a>`batchId`
:   The batch's ID in its [sidecar](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), unique within its source. The `batchId` names the batch's folder, [report](#report) and [provenance activity](#provenance-activity) ([Naming rules](../contribute/send-a-batch.md#naming-rules)).

<a id="batchbusy"></a>`BatchBusy`
:   The [state machine](../how-it-works/run.md)'s end state for a run that finds another run of the same batch holding the batch's [lock](#lock). A busy run reports nothing and sends no message ([One run per batch](../how-it-works/run.md#one-run-per-batch)).

<a id="bucket-stack"></a>Bucket stack
:   The CloudFormation stack of one provider bucket, [`rapid-{env}-bucket-<bucket_name>`](../how-it-works/index.md#two-kinds-of-stack).

<a id="certified-user"></a>Certified user
:   A Synapse user who has passed Synapse's certification quiz ([account types](https://help.synapse.org/synapse-docs/synapse-user-account-types)). A [service account](#service-account) must be a certified user ([The service account is the boundary](../how-it-works/access.md#the-service-account-is-the-boundary)).

<a id="distributed-map"></a>Distributed Map
:   The Step Functions state that runs one child workflow per group of items ([Distributed Map](https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html)). The state machine's SyncFiles state is a Distributed Map, with one [Sync](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) invocation per [Map batch](#map-batch) ([SyncFiles](../how-it-works/run.md#syncfiles)).

<a id="finding"></a>Finding
:   A report row whose [status](schemas.md#filestatus) is not [`REGISTERED`](schemas.md#filestatus.registered). [Statuses](../contribute/after-the-run.md#statuses) gives each status's fix.

<a id="intake-reports-folder"></a>`intake-reports` folder
:   The folder at a provider project's root that holds each batch's [report](#report), apart from the data. The [setup script](../how-it-works/index.md#aws-and-synapse-are-set-up-separately) creates the folder ([The report](../how-it-works/synapse.md#the-report)).

<a id="lock"></a>Lock
:   The object [`locks/<bucket>/<folder>/lock.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) in the [results bucket](#results-bucket), which lets one run at a time work on a batch ([One run per batch](../how-it-works/run.md#one-run-per-batch)).

<a id="map-batch"></a>Map batch
:   A group of up to [`SYNC.files_per_batch`](schemas.md#sync.files_per_batch) files that one [Sync](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) invocation registers. Each Map batch's results go to [`runs/<runId>/map/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) in the [results bucket](#results-bucket) ([SyncFiles](../how-it-works/run.md#syncfiles)).

<a id="outcome"></a>Outcome
:   How a run ended: [`SUCCEEDED`](schemas.md#outcome.succeeded), [`SUCCEEDED_WITH_FINDINGS`](schemas.md#outcome.succeeded_with_findings) or [`FAILED`](schemas.md#outcome.failed). [Finalize](../how-it-works/run.md#finalize) records it in [`runs/<runId>/outcome.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), and [Outcomes](../contribute/after-the-run.md#outcomes) gives each outcome's message.

<a id="owner-txt"></a>`owner.txt`
:   The file at a provider bucket's root that lists who may create a Synapse [storage location](#storage-location) on the bucket ([AWS and Synapse are set up separately](../how-it-works/index.md#aws-and-synapse-are-set-up-separately)).

<a id="personal-access-token"></a>Personal access token
:   A Synapse token that a script logs in with in place of a password ([personal access tokens](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs))).

<a id="pipeline-stack"></a>Pipeline stack
:   The CloudFormation stack, [`rapid-{env}-pipeline`](../how-it-works/index.md#two-kinds-of-stack), that holds the [state machine](../how-it-works/run.md) and every other resource that the runs of an environment share.

<a id="provenance-activity"></a>Provenance activity
:   A Synapse record of what produced a file version and from what ([Provenance](https://help.synapse.org/synapse-docs/provenance)). [Provenance](../how-it-works/synapse.md#provenance) says when a run creates and deletes a provenance activity.

<a id="provider"></a>Provider
:   An organization that sends data, with its own [provider bucket](../how-it-works/index.md#two-kinds-of-stack) and Synapse project ([Adding a provider](../develop/add-a-provider.md)).

<a id="receipt"></a>Receipt
:   The file [`runs/<runId>/receipt.json`](../how-it-works/run.md#prepare) in the [results bucket](#results-bucket), with every issue that [Prepare](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) found and every file's row.

<a id="recordset"></a>RecordSet
:   A versioned Synapse table of records stored as a CSV file ([Record and file-based metadata](https://help.synapse.org/synapse-docs/test-your-knowledge-on-record-vs-file-based-metadata)). Each batch's [report](#report) is a RecordSet.

<a id="rejected-batch"></a>Rejected batch
:   A batch whose sidecar or folder failed a check, so that no file of it is registered ([What rejects a batch](../contribute/checks.md)). A rejected batch's report is named after its folder ([`batch_name`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/receipt.py)).

<a id="report"></a>Report
:   A batch's [RecordSet](#recordset), `intake-report <sourceId> <batchId>`, in the project's [`intake-reports`](#intake-reports-folder) folder, with one [row](schemas.md#reportrow) per file ([The report](../contribute/after-the-run.md#the-report)).

<a id="results-bucket"></a>Results bucket
:   The [pipeline stack](#pipeline-stack)'s S3 bucket for each run's working files, the batch locks and the uploader records ([Where the state lives](../how-it-works/index.md#where-the-state-lives)).

<a id="run"></a>Run
:   One execution of the pipeline's [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), started by one sidecar upload ([A run, step by step](../how-it-works/run.md)).

<a id="run-context"></a>Run context
:   The object that [Prepare](../how-it-works/run.md#prepare) returns, which every later state reads ([RunContext](schemas.md#runcontext)).

<a id="run-id"></a>Run ID
:   The name of a run's Step Functions execution, [`runId`](schemas.md#runcontext.runid). The run's message and every log line about the run carry the run ID.

<a id="service-account"></a>Service account
:   The Synapse user that the [setup script](../how-it-works/index.md#aws-and-synapse-are-set-up-separately) and the pipeline act as for a bucket, named by the bucket's [`service_account_id`](schemas.md#bucket.service_account_id) ([The service account is the boundary](../how-it-works/access.md#the-service-account-is-the-boundary)).

<a id="sharing-settings"></a>Sharing settings
:   The permission levels that a Synapse project or folder grants to teams and users ([Sharing settings](https://help.synapse.org/synapse-docs/sharing-settings-permissions-and-conditions-for-use)). A project's [`project_acl`](schemas.md#project.project_acl), [`sts_acl`](schemas.md#project.sts_acl) and [`report_acl`](schemas.md#project.report_acl) set a project's sharing settings ([Uploading and reading are separate grants](../how-it-works/access.md#uploading-and-reading-are-separate-grants)).

<a id="sidecar"></a>Sidecar
:   A batch's `*_sidecar.json`, an [RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html) that lists every file of the batch. A sidecar's arrival in the bucket starts a [run](#run).

<a id="source"></a>Source
:   What a bucket is registered for, named by its [`source_id`](schemas.md#bucket.source_id). Every sidecar in the bucket carries the source's ID as [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).

<a id="stage"></a>Stage
:   One Lambda step of a [run](../how-it-works/run.md): [Prepare](../how-it-works/run.md#prepare), [ResolveStorage](../how-it-works/run.md#resolvestorage), [WaitForSubmitter](../how-it-works/run.md#waitforsubmitter), [Sync](../how-it-works/run.md#syncfiles) or [Finalize](../how-it-works/run.md#finalize), or the [recorder](../how-it-works/run.md#waitforsubmitter) outside the [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py). Each stage's handler runs in a [stage span](../how-it-works/observability.md#one-trace-per-run).

<a id="storage-location"></a>Storage location
:   A Synapse setting that lets a project or folder keep its files in an S3 bucket of its own ([Custom storage locations](https://help.synapse.org/synapse-docs/custom-storage-locations)). Each provider project has two storage locations on its bucket ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="sts-folder"></a>`sts` folder
:   The empty folder in a provider's project that issues [upload credentials](#upload-credentials) for the bucket, named by [`sts_folder`](schemas.md#project.sts_folder), and called the STS shim folder in the code ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="submittedby"></a>`submittedBy`
:   The Synapse user who uploaded the sidecar, annotated on each file ([`submittedBy`](schemas.md#fileannotations.submittedby)). [WaitForSubmitter](../how-it-works/run.md#waitforsubmitter) finds the user in CloudTrail's record of the upload.

<a id="upload-credentials"></a>Upload credentials
:   The read-write [AWS STS](https://docs.aws.amazon.com/STS/latest/APIReference/welcome.html) (Security Token Service) credentials, valid 12 hours, that Synapse issues from the [`sts`](#sts-folder) folder ([Compute directly on data](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)). [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) lists what upload credentials may do.
