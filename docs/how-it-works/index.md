# How RAPID intake works

RAPID intake turns an upload into Synapse files without moving the data. Each provider has its own S3 bucket, connected to its own Synapse project. When a sidecar lands in a bucket, a Step Functions run checks the batch, registers each file that passes as a Synapse file pointing at its S3 object, and publishes a report to the project.

## The parts

```mermaid
flowchart LR
    subgraph provider["Provider"]
        C["contribute.py<br>(STS credentials from the sts folder)"]
    end
    subgraph bucketstack["Bucket stack, one per provider"]
        B[("Provider bucket")]
    end
    subgraph pipeline["Pipeline stack, one per environment"]
        E["EventBridge rules"]
        S["Step Functions run<br>Prepare → ResolveStorage → WaitForSubmitter<br>→ SyncFiles → Finalize"]
        T["CloudTrail trail<br>of sidecar writes"]
        R[("Results bucket")]
    end
    subgraph synapse["Synapse"]
        P["Provider's project:<br>files and reports"]
    end
    C -- "files, then the sidecar" --> B
    B -- "Object Created" --> E
    B -. "sidecar write" .-> T
    T -.-> E
    E -- "a *_sidecar.json" --> S
    E -. "who wrote it" .-> R
    S <--> R
    S -- "as the bucket's service account" --> P
```

A provider's files never pass through the pipeline. The pipeline reads only the sidecar and the bucket's listing, and tells Synapse where each object is ([The pipeline's own access](access.md#the-pipelines-own-access)).

## Two kinds of stack

Each [provider bucket](../reference/glossary.md#provider) is a stack of its own, [`rapid-{env}-bucket-<bucket_name>`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py). Adding or retiring a provider then touches only that provider's stack, and a bucket is kept when its stack is deleted. The bucket stack holds the versioned bucket, its [bucket policy](access.md#what-the-bucket-allows-an-upload) and its [`owner.txt`](#aws-and-synapse-are-set-up-separately), and the bucket sends every event to EventBridge.

One [pipeline stack](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), [`rapid-{env}-pipeline`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), serves every bucket of an environment. The pipeline stack refers to the buckets by name from config rather than through cross-stack references, so bucket stacks come and go without the pipeline stack depending on them.

The pipeline stack holds the [state machine](run.md) and its Lambda functions, the [results bucket](#where-the-state-lives), the [CloudTrail trail](run.md#waitforsubmitter) of sidecar writes, the [EventBridge rules](run.md#what-starts-a-run), the service accounts' [token secrets](../develop/deploy.md#rotate-a-service-accounts-token), and the [alarms](observability.md#alarms) and [dashboard](observability.md#the-dashboard).

## AWS and Synapse are set up separately

The CDK app deploys only AWS resources. Each provider's Synapse project is declared in [`config/synapse/{env}.yaml`](../reference/schemas.md#synapsetemplate) and set up after every deploy by [`tools/setup_synapse_projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py), which reads the deploy's outputs.

The order matters. Synapse checks that a bucket's [`owner.txt`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_bucket_stack.py) lists the account creating a [storage location](../reference/glossary.md#storage-location) on it. The deploy writes that file at the bucket's root, with the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its [service account](../reference/glossary.md#service-account). A project that existed before its upload destination was set would store uploads in Synapse's default storage, so projects are never created by hand.

## Where the state lives

Synapse holds the lasting record: the registered files, each batch's report and the provenance. Each run reads the files' current state from Synapse, never from an earlier run's records, so a run's working files can expire.

The pipeline's [results bucket](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) holds each run's working files under [`runs/<runId>/`](run.md), which expire after [`SYNC.runs_retention_days`](../reference/schemas.md#sync.runs_retention_days) (365 by default). The results bucket also holds the batch locks under [`locks/`](run.md#one-run-per-batch) and the uploader records under [`submitters/`](run.md#waitforsubmitter).

## Limits

A batch that outgrows a resource fails or times out. Each resource below is a config value ([Changing the configuration](../develop/change-config.md)), and a run of the same sidecar registers only what an earlier run did not ([Sending a batch again](run.md#sending-a-batch-again)).

| Limit | Value | Where it comes from |
|---|---|---|
| One file | 5 TB | S3's limit on one object. |
| One invocation of [Prepare](run.md#prepare), [Sync](run.md#syncfiles) or [Finalize](run.md#finalize) | 15 minutes | Lambda's maximum, which no setting raises. |
| Prepare's, Sync's and Finalize's memory | [`SYNC.prepare_memory_mb`](../reference/schemas.md#sync.prepare_memory_mb) (2048), [`sync_memory_mb`](../reference/schemas.md#sync.sync_memory_mb) (1024), [`finalize_memory_mb`](../reference/schemas.md#sync.finalize_memory_mb) (2048) | Config, 128 to 10,240 MB. Prepare holds the whole sidecar, Finalize the whole report, and Sync one [Map batch](../reference/glossary.md#map-batch). |
| One run | [`SYNC.run_timeout_hours`](../reference/schemas.md#sync.run_timeout_hours) (24) | Config, at most 8,760. The [state machine](run.md) times the run out. |
| Throughput | [`SYNC.max_concurrency`](../reference/schemas.md#sync.max_concurrency) (20) Sync invocations at once | Config. Synapse's request rate is the real limit, and runs at the same time share it. |
| Waiting for the uploader | [`SYNC.submitter_wait_seconds`](../reference/schemas.md#sync.submitter_wait_seconds) (300) | Config, at most 840, so that the waiting function stays within Lambda's 15 minutes. |
| Message recipients | 50 distinct team or user IDs per project | Synapse's limit per message, a team counting as one. Config validation enforces it. |
| Messages | 10 a minute from one sender | Synapse's limit. A throttled message is retried for up to 2 minutes, then the run is [`FAILED`](../reference/schemas.md#outcome.failed), with its report already stored. |
| [Upload credentials](../reference/glossary.md#upload-credentials) | 12 hours | Synapse's STS credentials. |

## In this section

- [A run, step by step](run.md): one run through its stages, what every run guarantees, and what sending a batch again changes.
- [Storage and access](access.md): who can upload, who can read, and what the bucket refuses.
- [What Synapse gets](synapse.md): the files, annotations, report, message and provenance that a run writes.
- [Observability](observability.md): the logs, metrics, traces and alarms, and what they keep out.
