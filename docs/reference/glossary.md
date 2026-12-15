# Glossary

Each term has a short definition and a link to the page that explains it.
The RDDC model's own terms, such as [data class](https://sage-bionetworks.github.io/rddc-model/data-overview.html), file set and subject, are defined in its [core concepts](https://sage-bionetworks.github.io/rddc-model/concepts.html).

<a id="annotation"></a>Annotation
:   A key and value on a Synapse file ([Annotating data](https://help.synapse.org/synapse-docs/annotating-data-with-metadata)). [FileAnnotations](schemas.md#fileannotations) lists the ones a run sets.

<a id="audit-bucket"></a>Audit bucket
:   The bucket `rapid-<env>-audit-<account>`, where CloudTrail writes its record of every read and write of the objects of the provider buckets, the replica and the results bucket, each log file locked with S3 Object Lock and never replicated ([The audit trail](../how-it-works/observability.md#the-audit-trail)).

<a id="batch"></a>Batch
:   One delivery of files for a [source](#source): the folder `<sourceId>/<batchId>/` in a [provider bucket](#provider), and the [sidecar](#sidecar) that lists its files, submitted to the project's [Upload Task](#upload-task). [Sending a batch](../contribute/send-a-batch.md) prepares and sends one.

<a id="batchid"></a>`batchId`
:   The batch's ID in its [sidecar](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), unique within its source. The `batchId` names the batch's folder, [report](#report) and [provenance activity](#provenance-activity) ([Naming rules](../contribute/send-a-batch.md#naming-rules)).

<a id="batchbusy"></a>`BatchBusy`
:   The intake [state machine](../how-it-works/run.md)'s end state for a run that finds another run of the same batch holding the batch's [lock](#lock). A busy run reports nothing, sends no message, and is completed `FAILED` ([Two submissions at once](../how-it-works/run.md#two-submissions-at-once)).

<a id="certified-user"></a>Certified user
:   A Synapse user who has passed Synapse's certification quiz ([account types](https://help.synapse.org/synapse-docs/synapse-user-account-types)). A [service account](#service-account) and a [data manager](#data-manager) must each be a certified user, since an uncertified user can create a project but not its [`sts`](#sts-folder) folder ([The data manager is the boundary](../how-it-works/access.md#the-data-manager-is-the-boundary)).

<a id="data-manager"></a>Data manager
:   In the [executor design](#executor-design), the Synapse user named by a bucket's [`data_manager_id`](schemas.md#bucket.data_manager_id), who takes the [service account](#service-account)'s place and whose consent the executors act on: the creator of the bucket's project and storage locations, and the run-as user of its [Upload Task](#upload-task) ([The data manager is the boundary](../how-it-works/access.md#the-data-manager-is-the-boundary)).

<a id="distributed-map"></a>Distributed Map
:   The Step Functions state that runs one child workflow per group of items ([Distributed Map](https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html)). The intake state machine's SyncFiles state is a Distributed Map, with one [Sync](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) invocation per [Map batch](#map-batch) ([SyncFiles](../how-it-works/run.md#syncfiles)).

<a id="executor"></a>Executor
:   A program registered in Synapse that Synapse invokes for a run of a curation task, and that acts for the task's run-as user on that run only. In the [executor design](#executor-design), rapid-infra deploys three: `rapid-intake`, which registers each submitted batch ([A run, step by step](../how-it-works/run.md)), `rapid-infra-apply`, which sets up a provider's project ([Set up the Synapse project](../develop/add-a-provider.md#3-set-up-the-synapse-project)), and `cirro-qc-stub`, a stand-in for a Cirro QC pipeline ([The next task](../how-it-works/run.md#the-next-task)).

<a id="executor-design"></a>Executor design
:   An environment whose [`SYNAPSE.executors`](schemas.md#awsconfig.synapse.executors) registers an executor, as `poc` and `local` do. Only the executor design runs intake, which needs Synapse's [Upload Task](#upload-task) from [Synapse-Repository-Services #5978](https://github.com/Sage-Bionetworks/Synapse-Repository-Services/pull/5978) ([Intake runs in the executor design](../how-it-works/index.md#the-executor-design)).

<a id="finding"></a>Finding
:   A report row whose [status](schemas.md#filestatus) is not [`REGISTERED`](schemas.md#filestatus.registered). [Statuses](../contribute/after-the-run.md#statuses) gives each status's fix.

<a id="intake-reports-folder"></a>`intake-reports` folder
:   The folder at a provider project's root that holds each batch's [report](#report), apart from the data. The apply executor creates the folder ([The report](../how-it-works/synapse.md#the-report)).

<a id="lock"></a>Lock
:   The object [`locks/<bucket>/<folder>/lock.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) in the [results bucket](#results-bucket), which lets one run at a time work on a batch ([One run per batch](../how-it-works/run.md#one-run-per-batch)).

<a id="map-batch"></a>Map batch
:   A group of up to [`SYNC.files_per_batch`](schemas.md#sync.files_per_batch) files that one [Sync](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/sync.py) invocation registers. Each Map batch's results go to [`runs/<runId>/map/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) in the [results bucket](#results-bucket) ([SyncFiles](../how-it-works/run.md#syncfiles)).

<a id="outcome"></a>Outcome
:   How a run ended: [`SUCCEEDED`](schemas.md#outcome.succeeded), [`SUCCEEDED_WITH_FINDINGS`](schemas.md#outcome.succeeded_with_findings) or [`FAILED`](schemas.md#outcome.failed). [Finalize](../how-it-works/run.md#finalize) completes the run in Synapse with it and records it in [`runs/<runId>/outcome.json`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/finalize.py), and [Outcomes](../contribute/after-the-run.md#outcomes) gives each outcome's message.

<a id="owner-txt"></a>`owner.txt`
:   The file at a provider bucket's root that lists who may create a Synapse [storage location](#storage-location) on the bucket, the bucket's [service account](#service-account) or [data manager](#data-manager) always among them ([AWS and Synapse are set up separately](../how-it-works/index.md#aws-and-synapse-are-set-up-separately)).

<a id="personal-access-token"></a>Personal access token
:   A Synapse token that a script logs in with in place of a password ([personal access tokens](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs))). [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) and [`data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py) log in with their user's own.

<a id="provenance-activity"></a>Provenance activity
:   A Synapse record of what produced a file version and from what ([Provenance](https://help.synapse.org/synapse-docs/provenance)). [Provenance](../how-it-works/synapse.md#provenance) says when a run creates and deletes a provenance activity.

<a id="provider"></a>Provider
:   An organization that sends data, with its own provider bucket and Synapse project ([Adding a provider](../develop/add-a-provider.md)).

<a id="receipt"></a>Receipt
:   The file [`runs/<runId>/receipt.json`](../how-it-works/run.md#prepare) in the [results bucket](#results-bucket), with every issue that [Prepare](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py) found and every file's row.

<a id="recordset"></a>RecordSet
:   A versioned Synapse table of records stored as a CSV file ([RecordSet](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/RecordSet.html)). Each batch's [report](#report) is a RecordSet.

<a id="rejected-batch"></a>Rejected batch
:   A batch whose sidecar or folder failed a check, so that no file of it is registered ([What rejects a batch](../contribute/checks.md)). A rejected batch's report is named after its folder ([`batch_name`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/receipt.py)).

<a id="report"></a>Report
:   A batch's [RecordSet](#recordset), `intake-report <sourceId> <batchId>`, in the project's [`intake-reports`](#intake-reports-folder) folder, with one [row](schemas.md#reportrow) per file. Its CSV is also the run's result in Synapse ([The report](../contribute/after-the-run.md#the-report)).

<a id="results-bucket"></a>Results bucket
:   The stack's S3 bucket for each run's working files and the batch locks ([Where the state lives](../how-it-works/index.md#where-the-state-lives)).

<a id="run"></a>Run
:   One run of a project's [Upload Task](#upload-task), started by one submission of a sidecar, and done by one execution of the intake [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py) ([A run, step by step](../how-it-works/run.md)).

<a id="run-context"></a>Run context
:   The object that [Prepare](../how-it-works/run.md#prepare) returns, which every later state reads ([RunContext](schemas.md#runcontext)).

<a id="run-id"></a>Run ID
:   The name of a run's Step Functions execution, [`runId`](schemas.md#runcontext.runid): Synapse's run ID, a hyphen and 8 hexadecimal digits, such as `118-7990af7c`. The run's message and every log line about the run carry the run ID.

<a id="service-account"></a>Service account
:   The [certified](#certified-user) Synapse user named by a bucket's [`service_account_id`](schemas.md#bucket.service_account_id), as whom [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies the bucket's project on each deploy, with its token in the environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret: the creator of the project and its storage locations, and listed in the bucket's [`owner.txt`](#owner-txt). In the [executor design](#executor-design), a [data manager](#data-manager) takes its place ([AWS and Synapse are set up separately](../how-it-works/index.md#aws-and-synapse-are-set-up-separately)).

<a id="sharing-settings"></a>Sharing settings
:   The permission levels that a Synapse project or folder grants to teams and users ([Sharing settings](https://help.synapse.org/synapse-docs/sharing-settings-permissions-and-conditions-for-use)). A project's [`project_acl`](schemas.md#project.project_acl), [`sts_acl`](schemas.md#project.sts_acl), [`report_acl`](schemas.md#project.report_acl) and [`assignee`](schemas.md#project.assignee) set a project's sharing settings ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

<a id="sidecar"></a>Sidecar
:   A batch's `*_sidecar.json`, an [RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html) that lists every file of the batch. A sidecar's submission to the project's [Upload Task](#upload-task) starts a [run](#run).

<a id="source"></a>Source
:   What a bucket is registered for, named by its [`source_id`](schemas.md#bucket.source_id). Every sidecar for the bucket carries the source's ID as [`sourceId`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).

<a id="stage"></a>Stage
:   One Lambda step of a [run](../how-it-works/run.md): [Prepare](../how-it-works/run.md#prepare), [ResolveStorage](../how-it-works/run.md#resolvestorage), [Sync](../how-it-works/run.md#syncfiles) or [Finalize](../how-it-works/run.md#finalize), or Invoke and Cleanup outside the [state machine](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py). Each stage's handler runs in a [stage span](../how-it-works/observability.md#one-trace-per-run).

<a id="storage-location"></a>Storage location
:   A Synapse setting that lets a project or folder keep its files in an S3 bucket of its own ([Custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html)). Each provider project has two storage locations on its bucket, created by its [service account](#service-account) or [data manager](#data-manager) ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)). In the [executor design](#executor-design), Synapse serves their files only through their entities, and the project's `submissions` and `intake-reports` folders use Synapse's own storage ([The bucket's files are reached only through their entities](../how-it-works/access.md#protected-storage)).

<a id="sts-folder"></a>`sts` folder
:   The empty folder in a provider's project that issues [upload credentials](#upload-credentials) for the bucket, named by [`sts_folder`](schemas.md#project.sts_folder), and called the STS shim folder in the code ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="submissions-folder"></a>`submissions` folder
:   The folder at a provider project's root where Synapse stores each submitted sidecar, as a new version of the sidecar's file, named by [`submissions_folder`](schemas.md#project.submissions_folder). When the project's [`assignee`](schemas.md#project.assignee) is not its data manager, the folder's own sharing settings give the assignee READ, CREATE and UPDATE ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

<a id="submittedby"></a>`submittedBy`
:   The Synapse user who submitted the sidecar, as the run records it, annotated on each file ([`submittedBy`](schemas.md#fileannotations.submittedby)).

<a id="upload-credentials"></a>Upload credentials
:   The read-write [AWS STS](https://docs.aws.amazon.com/STS/latest/APIReference/welcome.html) (Security Token Service) credentials, valid 12 hours, that Synapse issues from the [`sts`](#sts-folder) folder ([Compute directly on data](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)). [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) lists what upload credentials may do.

<a id="upload-task"></a>Upload Task
:   In the [executor design](#executor-design), a project's Synapse [curation task](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/curation/CurationTask.html) that its assignee submits batches to, run by the `rapid-intake` [executor](#executor) as the [data manager](#data-manager). Its `dataType` is `upload:<sourceId>`, and [`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py) saves it ([Save the Upload Task](../develop/add-a-provider.md#4-save-the-upload-task)).
