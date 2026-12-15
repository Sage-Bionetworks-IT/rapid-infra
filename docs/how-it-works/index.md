# How RAPID intake works

RAPID intake turns a submitted batch into Synapse files without moving the data.
Each provider has its own S3 bucket, connected to its own Synapse project.
A contributor uploads the files to the bucket, then submits the batch's sidecar to the project's [Upload Task](../reference/glossary.md#upload-task).
Synapse invokes the [`rapid-intake`](../reference/glossary.md#executor) executor for the run, and the executor acts for the bucket's [data manager](../reference/glossary.md#data-manager) on that run only.
Its Step Functions run checks the batch, registers each file that passes as a Synapse file pointing at its S3 object, publishes a report to the project and completes the run in Synapse.

## Intake runs in the executor design { #the-executor-design }

Intake runs only in the executor design: an environment whose [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) registers an executor, which `poc` and `local` do.
An intake run needs the Upload Task, its runs, the submission of a sidecar, the invocation of an executor and storage locations that require entity authorization, which come from [Synapse-Repository-Services #5978](https://github.com/Sage-Bionetworks/Synapse-Repository-Services/pull/5978) and which production Synapse does not have.

- **Against production Synapse.** `dev`, `prod` and `sandbox` register no executor. Each deploys every provider's bucket and sets up its Synapse project as the bucket's [service account](../reference/glossary.md#service-account) ([AWS and Synapse are set up separately](#aws-and-synapse-are-set-up-separately)), and its contributors upload with the project's [`sts`](../reference/glossary.md#sts-folder) folder.
- **In the executor design.** The intake run on this page, in [A run, step by step](run.md) and [What Synapse gets](synapse.md), and in [Contribute data](../contribute/index.md), is the executor design's.

## The parts

The parts of an intake run, in the [executor design](#the-executor-design):

```mermaid
flowchart LR
    subgraph contributor["Contributor"]
        C["contribute.py"]
    end
    subgraph aws["AWS: one Pulumi stack per environment"]
        B[("Provider bucket")]
        I["Invoke<br>function URL"]
        S["intake state machine<br>Prepare, ResolveStorage,<br>SyncFiles, Finalize"]
        K["The run's token secret"]
        R[("Results bucket")]
        X["Cleanup"]
    end
    subgraph synapse["Synapse"]
        T["Upload Task<br>and its run"]
        P["Provider's project:<br>data, submissions,<br>intake-reports"]
    end
    C -- "files, with STS credentials<br>from the sts folder" --> B
    C -- "sidecar, then the submission" --> T
    T -- "invokes the executor" --> I
    I -- "writes" --> K
    I -- "starts" --> S
    S -- "lists the folder" --> B
    S <--> R
    S -- "as the data manager,<br>with the run's token" --> P
    S -- "progress, outcome" --> T
    S -. "stopped" .-> X
    X -. "deletes" .-> K
```

A provider's files never pass through the executor.
The executor reads the sidecar from Synapse and only the bucket's listing from S3, and tells Synapse where each object is ([The executors' own access](access.md#the-executors-own-access)).

## One stack per environment

A Pulumi program, [`infra/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), deploys every AWS resource of an environment as one stack, named after the environment.
The stack reads [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and in the executor design [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) too, and runs with an AWS role, never with a Synapse credential.

| Part of the stack | Holds | Deployed in |
|---|---|---|
| One bucket per provider | The provider's data, its [bucket policy](access.md#what-the-bucket-allows-an-upload) and its [`owner.txt`](../reference/glossary.md#owner-txt) ([`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py)) | every environment |
| The replica bucket | A copy of every other bucket but the audit bucket, in another region ([`Replication`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py)) | every environment |
| The [audit bucket](../reference/glossary.md#audit-bucket) and its trail | CloudTrail's record of every read and write of the objects of the provider buckets, the replica and the results bucket, locked ([The audit trail](observability.md#the-audit-trail)) | every environment with a provider bucket, but `local` |
| The executors | Invoke, the [state machines](run.md) and their functions, Cleanup and the token key ([`token_key`, `intake_functions`, `apply_function`, `state_machines`, `front_doors`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py)) | the [executor design](#the-executor-design) |
| The [results bucket](../reference/glossary.md#results-bucket) | Each run's working files and the batch locks | the executor design |
| Alarms and the dashboard | The [alarms](observability.md#alarms), their topic and the [dashboard](observability.md#the-dashboard) | the executor design |

[Adding a provider](../develop/add-a-provider.md) lists what one deploy makes for a provider, and what each Synapse object connects to.

## AWS and Synapse are set up separately

The Pulumi stack deploys only AWS resources.
Each provider's Synapse project is declared in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and applied with synapseformation as a Pulumi stack of its own, `<env>-<bucket_name>` of the Pulumi project `rapid-synapse` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)), as one Synapse user with that user's token.
The bucket's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry names the user:

| The bucket names | The project is applied by | With |
|---|---|---|
| [`service_account_id`](../reference/schemas.md#bucket.service_account_id), its [service account](../reference/glossary.md#service-account) | [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py), which [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) runs after `pulumi up` on every deploy | the service account's token in [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](../develop/deploy.md#prepare-a-new-account) |
| [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), its [data manager](../reference/glossary.md#data-manager), in the [executor design](#the-executor-design) | the apply executor, [`rapid-infra-apply`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_apply/apply.py), on one run of the bucket's config task | the run's token. The data manager then saves the project's Upload Task with their own credentials ([`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py)). |

A service account's project holds only what production Synapse supports ([`synapseformation_template`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_template.py)):

- **The project**, with a [storage location](../reference/glossary.md#storage-location) on the bucket without STS as its upload destination.
- **The [`sts`](../reference/glossary.md#sts-folder) folder**, with exactly [`sts_acl`](../reference/schemas.md#project.sts_acl)'s sharing settings, and an STS storage location on the bucket as its upload destination.
- **The project's sharing settings**, exactly [`project_acl`](../reference/schemas.md#project.project_acl)'s.

A data manager's project also has the [`submissions`](../reference/glossary.md#submissions-folder), `data` and [`intake-reports`](../reference/glossary.md#intake-reports-folder) folders, and its storage location without STS requires entity authorization ([The bucket's files are reached only through their entities](access.md#protected-storage)).

The order matters.
Synapse checks that a bucket's [`owner.txt`](../reference/glossary.md#owner-txt) lists the user creating a [storage location](../reference/glossary.md#storage-location) on it.
`pulumi up` writes that file at the bucket's root, with the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its service account or data manager, so the project's storage locations can be created once the AWS stack is deployed.
So [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) applies each service account's project only after `pulumi up`.
A project that existed before its upload destination was set would store uploads in Synapse's default storage, so projects are never created by hand.

## Where the state lives

Synapse holds the lasting record: the run and its outcome, the registered files, each batch's report and the provenance.
Each run reads the files' current state from Synapse, never from an earlier run's records, so a run's working files can expire.

The [results bucket](../reference/glossary.md#results-bucket) holds:

- **each run's working files** under [`runs/<runId>/`](run.md), which expire after [`SYNC.runs_retention_days`](../reference/schemas.md#sync.runs_retention_days) (365 by default), their copies in the replica with them, and
- **the batch locks** under [`locks/`](run.md#one-run-per-batch).

## Limits

A batch that outgrows a resource fails or times out.
Each resource below that config sets is a [`SYNC`](../reference/schemas.md#sync) key ([Changing the configuration](../develop/change-config.md)), and a run of the same sidecar registers only what an earlier run did not ([Sending a batch again](run.md#sending-a-batch-again)).

| Limit | Value | Where it comes from |
|---|---|---|
| One file | 5 TB | S3's limit on one object. |
| One sidecar | 1 GiB (2^30 bytes) | Synapse's limit on a submitted sidecar once decoded, which Synapse validates in full before a run starts. |
| Files one sidecar lists | about 2.3 million, in a sidecar of at most about 680 MiB | Prepare's memory, at [`SYNC.prepare_memory_mb`](../reference/schemas.md#sync.prepare_memory_mb)'s most. Prepare rejects a larger sidecar unread ([Prepare's memory](#prepares-memory)). |
| Files in one folder | 10,000 files and subfolders | Synapse's limit on one folder's children. The run mirrors the batch's folders into Synapse, so Prepare rejects a batch that would put more in one ([What rejects a batch](../contribute/checks.md#the-sidecar-and-its-folder)). |
| Files Finalize checks for orphans | not measured: under 900,000 at 50 ms a call to Synapse (*inferred*) | Finalize lists the batch's Synapse folder 50 entities a call, one call after another, within its 15 minutes ([`orphaned_rows`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/report.py)). A batch past it times Finalize out after every file is registered, and the run is [`FAILED`](../reference/schemas.md#outcome.failed) without a report. |
| One invocation of [Prepare](run.md#prepare), [Sync](run.md#syncfiles) or [Finalize](run.md#finalize) | 15 minutes | Lambda's maximum, which no setting raises. |
| Prepare's, Sync's and Finalize's memory | [`SYNC.prepare_memory_mb`](../reference/schemas.md#sync.prepare_memory_mb) (10,240), [`sync_memory_mb`](../reference/schemas.md#sync.sync_memory_mb) (1024), [`finalize_memory_mb`](../reference/schemas.md#sync.finalize_memory_mb) (10,240) | Config, 128 to 10,240 MB. Prepare holds the whole sidecar, Finalize the whole receipt and report, and Sync one [Map batch](../reference/glossary.md#map-batch). |
| Prepare's `/tmp` | 2,048 MB | The downloaded sidecar, which the validator reads where it is ([`PREPARE_TMP_MB`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py)). |
| One run | [`SYNC.run_timeout_hours`](../reference/schemas.md#sync.run_timeout_hours) (24) | Config, at most 24, within the life of the run's access token, which nothing refreshes: the `rapid-intake` client's `accessTokenLifetimeSeconds`, 25 hours ([Register the executors](../develop/deploy.md#register-the-executors)). The [state machine](run.md) times the run out. |
| Throughput | [`SYNC.max_concurrency`](../reference/schemas.md#sync.max_concurrency) (20) Sync invocations at once, across every run | Config: Sync's reserved concurrency, so that runs at the same time share it, and a throttled Map batch waits for a slot. Synapse's request rate is the real limit. |
| Runs starting at once | 5 invocations of Invoke | Its reserved concurrency, so that requests to its public URL cannot take the account's. Synapse tries a throttled invocation again later. |
| Message recipients | 50 distinct team or user IDs per project | Synapse's limit per message, a team counting as one. Config validation enforces it. |
| Messages | 10 a minute from one sender | Synapse's limit. A throttled message is retried for up to 2 minutes, then the run is [`FAILED`](../reference/schemas.md#outcome.failed), with its report already stored. |
| [Upload credentials](../reference/glossary.md#upload-credentials) | 12 hours | Synapse's STS credentials. |

### Prepare's memory

Prepare holds the whole sidecar: its bytes, its parsed JSON, a report row and an item for each file, and the folder's listing.
Before reading the sidecar, Prepare runs the [RDDC validator](../contribute/checks.md#the-rddc-validator) on the downloaded file, which reads the whole document too, so the two never hold memory at the same time.

Measured locally on an x86_64 machine, not in Lambda, with [`make_fixtures.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/make_fixtures.py) sidecars of 10,000, 50,000 and 100,000 files, about 300 bytes a file, every one valid.
Each run timed the validator, then Prepare's work in memory, from reading the sidecar to the JSON of its receipt and items, with the folder's listing built in memory:

| Files | Sidecar | Validator's peak | Prepare's peak | Time |
|---|---|---|---|---|
| 10,000 | 2.8 MiB | 75 MB | 85 MB | 0.5 s |
| 50,000 | 14.1 MiB | 247 MB | 240 MB | 2.2 s |
| 100,000 | 28.2 MiB | 473 MB | 450 MB | 3.4 s |
| 1 million, by a line through those | 282 MiB | 4.4 GB | 4.1 GB | about 35 s |
| 3.6 million, a 1 GiB sidecar, by the same line | 1 GiB | 16 GB | 15 GB | about 2 minutes |

- **Not measured.** The download, the folder's listing from S3, one call per 1,000 objects, Synapse's calls and the writes to S3 add to the time, which is the least Prepare takes.
  A sidecar with a validator finding on every entry was not measured either: the validator holds its findings too, so the validator's figures are for valid sidecars.
- **The limit is about 2.3 million files.** Each file the sidecar lists takes about 4.4 KB at the validator's peak and 4.1 KB at Prepare's, some 15 times its bytes, so 10,240 MB, a Lambda function's most, holds about 2.3 million.
  A sidecar of larger items holds fewer files in the same memory, but is also further from 1 GiB.
- **A larger sidecar is rejected unread.** Prepare checks the downloaded sidecar's size before the validator reads it: more than a fifteenth of its memory, about 680 MiB at 10,240 MB ([`MOST_SIDECAR_BYTES`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/prepare.py)), rejects the batch with that issue, so a 1 GiB sidecar of small items gets a report rather than a crash.
  Checking one would take a validator and a Prepare that stream the sidecar rather than parse it whole.
- **Finalize** loads the run's receipt, about 2.2 KB a file once loaded, then builds the report, which was not measured.

## In this section

- [A run, step by step](run.md): one run through its stages, what every run guarantees, and what sending a batch again changes.
- [Storage and access](access.md): who can upload, submit and read, what the bucket refuses, and what the executors may do.
- [What Synapse gets](synapse.md): the files, annotations, report, message, provenance and run outcome that a run writes.
- [Observability](observability.md): the logs, metrics, traces and alarms, and what they keep out.
