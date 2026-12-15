# Glossary

Each term has a short definition and a link to the page that explains it.
The RDDC model's own terms, such as the batch location, are defined in its [reference](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).

<a id="audit-bucket"></a>Audit bucket
:   The bucket [`rapid-<env>-audit-<account>`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py), where CloudTrail writes its record of every read and write of the objects of the provider buckets and the replica, each log file locked with S3 Object Lock and never replicated ([The audit trail](../how-it-works/access.md#the-audit-trail)).

<a id="batch"></a>Batch
:   One delivery of files from a contributor: the folder [`<sourceId>/<batchId>/`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) in a [provider](#provider)'s bucket, the [RDDC batch location](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), uploaded with [upload credentials](#upload-credentials) ([Uploading a batch](../contribute/upload-with-other-tools.md)).

<a id="certified-user"></a>Certified user
:   A Synapse user who has passed Synapse's certification quiz ([account types](https://help.synapse.org/synapse-docs/synapse-user-account-types)). A [service account](#service-account) must be a certified user, since an uncertified user can create a project but not its [`sts`](#sts-folder) folder ([The service account sets the project up](../how-it-works/access.md#the-service-account-sets-the-project-up)).

<a id="owner-txt"></a>`owner.txt`
:   The file at a provider bucket's root that lists who may create a Synapse [storage location](#storage-location) on the bucket, the bucket's [service account](#service-account) always among them ([AWS and Synapse are set up separately](../how-it-works/index.md#aws-and-synapse-are-set-up-separately)).

<a id="personal-access-token"></a>Personal access token
:   A Synapse token that a script logs in with in place of a password ([personal access tokens](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs))). Each [service account](#service-account)'s token is in the GitHub environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) secret ([Deploying](../develop/deploy.md)).

<a id="provider"></a>Provider
:   An organization that sends data, with its own provider bucket and Synapse project ([Adding a provider](../develop/add-a-provider.md)).

<a id="replica"></a>Replica
:   The bucket `rapid-<env>-replica-<account>`, in another region, that holds a copy of every provider bucket and of the Pulumi state bucket ([One stack per environment](../how-it-works/index.md#one-stack-per-environment)).

<a id="service-account"></a>Service account
:   The [certified](#certified-user) Synapse user named by a bucket's [`service_account_id`](schemas.md#bucket.service_account_id), as whom [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies the bucket's project on each deploy, with its [personal access token](#personal-access-token). It is the creator of the project and its storage locations, and is listed in the bucket's [`owner.txt`](#owner-txt) ([The service account sets the project up](../how-it-works/access.md#the-service-account-sets-the-project-up)).

<a id="sharing-settings"></a>Sharing settings
:   The permission levels that a Synapse project or folder grants to teams and users ([Sharing settings](https://help.synapse.org/synapse-docs/sharing-settings-permissions-and-conditions-for-use)). A project's [`project_acl`](schemas.md#project.project_acl) and [`sts_acl`](schemas.md#project.sts_acl) set a project's sharing settings ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

<a id="storage-location"></a>Storage location
:   A Synapse setting that lets a project or folder keep its files in an S3 bucket of its own ([Custom storage locations](https://help.synapse.org/docs/Custom-Storage-Locations.2048327803.html)). Each provider project has two storage locations on its bucket, one with STS and one without, both created by its [service account](#service-account) ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="sts-folder"></a>`sts` folder
:   The empty folder in a provider's project that issues [upload credentials](#upload-credentials) for the bucket, named by [`sts_folder`](schemas.md#project.sts_folder), and called the STS shim folder in the code ([Why there is an `sts` folder](../how-it-works/access.md#why-there-is-an-sts-folder)).

<a id="upload-credentials"></a>Upload credentials
:   The read-write [AWS STS](https://docs.aws.amazon.com/STS/latest/APIReference/welcome.html) (Security Token Service) credentials, valid 12 hours, that Synapse issues from the [`sts`](#sts-folder) folder ([Compute directly on data](https://help.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)). [What the bucket allows an upload](../how-it-works/access.md#what-the-bucket-allows-an-upload) lists what upload credentials may do.
