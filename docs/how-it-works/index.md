# How rapid-infra works

rapid-infra gives each provider its own S3 bucket, connected to its own Synapse project.
Two YAML files per environment declare both: [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) the AWS side, and [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) the Synapse side.
Each merge into the environment's branch plans both with [OpenTofu](https://opentofu.org/), and an approved apply deploys them ([Deploying](../develop/deploy.md)).
A contributor then uploads straight to the bucket, with [upload credentials](../reference/glossary.md#upload-credentials) from the project's [`sts`](../reference/glossary.md#sts-folder) folder, and the batch's [sidecar](../reference/glossary.md#sidecar) indexes the batch into the project.

## The parts

```mermaid
flowchart LR
    subgraph github["GitHub"]
        CFG["config/aws/env.yaml<br>config/synapse/env.yaml"]
        CI["infra/deploy.sh,<br>run by CI"]
    end
    subgraph aws["infra/aws: one OpenTofu state per environment"]
        A[("Audit bucket")]
        S["Sync pipeline"]
    end
    subgraph bucket["infra/bucket: one OpenTofu state per bucket"]
        B[("Provider bucket<br>owner.txt")]
        P["Provider's project<br>and its sts folder"]
    end
    C["Contributor"]
    CFG --> CI
    CI -- "1. tofu apply infra/aws,<br>with an AWS role" --> S
    CI -- "2. tofu apply infra/bucket, with an AWS role<br>and the service account's token" --> B
    B -- "made first" --> P
    B -. "every read and write" .-> A
    C -- "asks for<br>upload credentials" --> P
    C -- "new files,<br>sidecar last" --> B
    B -- "sidecar arrives" --> S
    S -- "indexes each file,<br>as the service account" --> P
```

A provider's files never pass through rapid-infra: the contributor's S3 client writes them to the bucket, and the [sync pipeline](sync.md) registers each object in Synapse without copying it.

## The shared AWS resources

The OpenTofu root module [`infra/aws`][infra-aws] declares what every bucket of an environment shares, with one state per environment.
The root module reads [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), through the variables that [`src/tfvars.py`][tfvars] renders, and runs with an AWS role.

| Part | Holds | Code |
|---|---|---|
| The [audit bucket](../reference/glossary.md#audit-bucket) and its trail | CloudTrail's record of every read and write of the provider buckets' objects, each log file locked ([The audit trail](access.md#the-audit-trail)) | [`audit.tf`][audit.tf] |
| The [sync pipeline](sync.md) | The state machine `rapid-<env>-sync`, its Lambda functions, each service account's token secret, the [results bucket](../reference/glossary.md#results-bucket) and the alarms, and each bucket's sidecar rule and parameter | [`pipeline.tf`][pipeline.tf], [`modules/sync-pipeline`][sync-pipeline] |

## Each bucket and its project { #each-bucket-and-its-project }

The root module [`infra/bucket`][infra-bucket] declares one provider's bucket and its Synapse project, from the bucket's entries in [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) and [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate).
[`src/projects.py`][projects.py] plans and applies it once per bucket, each with its own state.

| Part | Holds | Code |
|---|---|---|
| The provider bucket | The provider's data, its [bucket policy](access.md#what-the-bucket-allows-an-upload), its [`owner.txt`](../reference/glossary.md#owner-txt), and its S3 events to EventBridge | [`bucket.tf`][bucket.tf], [`modules/hardened-bucket`][hardened-bucket] |
| The project | The project, its `sts` folder, their storage locations and upload destinations, and their sharing settings ([What Synapse gets](synapse.md)) | [`main.tf`][bucket-main.tf] |

Every bucket is hardened the same way ([Encryption and transport](access.md#encryption-and-transport)).
[Adding a provider](../develop/add-a-provider.md#what-the-deploy-makes) lists what one deploy makes for a provider.

- **With the bucket's service account's token.** The bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id) names its [service account](../reference/glossary.md#service-account). [`src/projects.py`][projects.py] runs each bucket's `tofu` with the deploy's AWS role and that account's token only, from the GitHub environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](../develop/deploy.md#synapse-service-accounts-and-their-tokens) secret.
- **The project waits for its bucket.** Synapse lets a user create a [storage location](../reference/glossary.md#storage-location) on a bucket only if the bucket's [`owner.txt`](../reference/glossary.md#owner-txt) lists that user. Both storage locations `depends_on` the bucket, its policy and `owner.txt`, and the project `depends_on` both locations, so no project exists without its upload destination.
- **After the shared resources.** Each bucket's policy names the sync pipeline's roles, and S3 refuses a policy that names a role that does not exist, so [`infra/deploy.sh`][deploy.sh] applies the buckets after [`infra/aws`][infra-aws].
- **Never made by hand.** A project that exists before its upload destination is set stores uploads in Synapse's default storage, so only an apply creates a project.

[What Synapse gets](synapse.md) lists every resource of a bucket's project.

## Where the state lives

[`infra/state.yaml`][state.yaml], the CloudFormation stack `rapid-<env>-tofu-state`, is deployed by hand, once per account with that account's credentials; CI never deploys it ([Prepare a new account](../develop/deploy.md#prepare-a-new-account)).

| Part | Name | Holds |
|---|---|---|
| The state bucket | `rapid-<env>-tofu-state-<account>` | The shared state, `aws/<env>.tfstate`, and each bucket's state, `bucket/<env>-<bucket_name>.tfstate`, each locked by an S3 lock file while a plan or apply runs |
| The state key | `alias/rapid-<env>-tofu-state` | The KMS key that OpenTofu encrypts every state and plan file with (AES-GCM) before writing it, rotated yearly |

Both are kept when the CloudFormation stack is deleted or an update would replace them: a new key could not decrypt the state, and the bucket holds the only record of what OpenTofu made.

## Kept when config drops it

Every resource of both root modules has `lifecycle { destroy = false }`, except each bucket's sidecar rule, its target and its parameter.
When config drops a resource, OpenTofu forgets it, and AWS or Synapse keeps it as it is.
A bucket that config drops is no longer planned, so the bucket keeps its data, its hardening and its [`owner.txt`](../reference/glossary.md#owner-txt), and its project keeps its files.
The next deploy destroys the bucket's sidecar rule, target and parameter, so its sidecars start no run ([Removing a provider](../develop/add-a-provider.md#removing-a-provider)).

## Limits

| Limit | Value | Where it comes from |
|---|---|---|
| One file | 5 TB | S3's limit on one object |
| [Upload credentials](../reference/glossary.md#upload-credentials) | 12 hours | Synapse's STS credentials. An upload that outlasts them needs new credentials. |
| One batch's run | 24 hours | The state machine's timeout ([The sync pipeline](sync.md)) |
| A project's name | unique across Synapse | Synapse's project names are global, so an apply fails when another project has the name |
| Buckets per environment | 300 | Each bucket's sidecar rule is on the default event bus, which holds 300 rules unless its quota is raised. The audit trail's selector holds at most 500 values, one per bucket. |
| One environment's Synapse stack | fixed | A bucket's state holds Synapse IDs from [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint)'s stack, which mean other entities, or none, on another stack |

## In this section

- [Storage and access](access.md): who can upload and read, what the bucket refuses, and the audit trail.
- [What Synapse gets](synapse.md): the project, the `sts` folder, the storage locations, the sharing settings and the indexed files of each provider.
- [The sync pipeline](sync.md): what a batch's run does, its alarms, its results, and how to watch a run.

[audit.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/audit.tf
[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[hardened-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/modules/hardened-bucket/main.tf
[infra-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/aws
[infra-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/bucket
[bucket.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/bucket/bucket.tf
[bucket-main.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/bucket/main.tf
[pipeline.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/pipeline.tf
[projects.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/projects.py
[state.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml
[sync-pipeline]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/modules/sync-pipeline/main.tf
[tfvars]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/tfvars.py
