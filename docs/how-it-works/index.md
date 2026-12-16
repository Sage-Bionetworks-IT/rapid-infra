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
    subgraph aws["AWS: one OpenTofu state per environment"]
        B[("Provider bucket<br>owner.txt")]
        A[("Audit bucket")]
        S["Sync pipeline"]
    end
    subgraph synapse["Synapse: one OpenTofu state per bucket"]
        P["Provider's project<br>and its sts folder"]
    end
    C["Contributor"]
    CFG --> CI
    CI -- "tofu apply infra/aws,<br>with an AWS role" --> B
    CI -- "tofu apply infra/synapse,<br>as the service account" --> P
    B -. "every read and write" .-> A
    C -- "asks for<br>upload credentials" --> P
    C -- "new files,<br>sidecar last" --> B
    B -- "sidecar arrives" --> S
    S -- "indexes each file,<br>as the service account" --> P
```

A provider's files never pass through rapid-infra: the contributor's S3 client writes them to the bucket, and the [sync pipeline](sync.md) registers each object in Synapse without copying it.

## The AWS resources

The OpenTofu root module [`infra/aws`][infra-aws] declares every AWS resource of an environment, with one state per environment.
The root module reads [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), through the variables that [`src/tfvars.py`][tfvars] renders, and runs with an AWS role.

| Part | Holds | Code |
|---|---|---|
| One bucket per provider | The provider's data, its [bucket policy](access.md#what-the-bucket-allows-an-upload) and its [`owner.txt`](../reference/glossary.md#owner-txt) | [`main.tf`][main.tf], [`modules/hardened-bucket`][hardened-bucket] |
| The [audit bucket](../reference/glossary.md#audit-bucket) and its trail | CloudTrail's record of every read and write of the provider buckets' objects, each log file locked ([The audit trail](access.md#the-audit-trail)) | [`audit.tf`][audit.tf] |
| The [sync pipeline](sync.md) | The sidecar rule, the state machine `rapid-<env>-sync`, its Lambda functions, each service account's token secret, the [results bucket](../reference/glossary.md#results-bucket) and the alarms, shared by every bucket | [`pipeline.tf`][pipeline.tf], [`modules/sync-pipeline`][sync-pipeline] |

Every bucket is hardened the same way ([Encryption and transport](access.md#encryption-and-transport)).
[Adding a provider](../develop/add-a-provider.md#what-the-deploy-makes) lists what one deploy makes for a provider.

## AWS and Synapse are set up separately { #aws-and-synapse-are-set-up-separately }

The root module [`infra/synapse`][infra-synapse] declares one bucket's Synapse project, from the bucket's entry in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate).
[`src/projects.py`][projects.py] plans and applies it once per bucket, each with its own state.

- **Applied as the bucket's service account.** The bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id) names its [service account](../reference/glossary.md#service-account). [`src/projects.py`][projects.py] runs each bucket's `tofu` with that account's token only, from the GitHub environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](../develop/deploy.md#synapse-service-accounts-and-their-tokens) secret.
- **After the AWS resources, on every deploy.** Synapse lets a user create a [storage location](../reference/glossary.md#storage-location) on a bucket only if the bucket's [`owner.txt`](../reference/glossary.md#owner-txt) lists that user. The AWS apply writes that file at the bucket's root, with the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its service account, so [`infra/deploy.sh`][deploy.sh] applies the projects only after the AWS resources.
- **Never made by hand.** A project that exists before its upload destination is set stores uploads in Synapse's default storage, so only an apply creates a project.

[What Synapse gets](synapse.md) lists every resource of a bucket's project.

## Where the state lives

[`infra/state.yaml`][state.yaml], the CloudFormation stack `rapid-<env>-tofu-state`, is deployed by hand, once per account with that account's credentials; CI never deploys it ([Prepare a new account](../develop/deploy.md#prepare-a-new-account)).

| Part | Name | Holds |
|---|---|---|
| The state bucket | `rapid-<env>-tofu-state-<account>` | The AWS state, `aws/<env>.tfstate`, and each bucket's Synapse state, `synapse/<Synapse host>/<env>-<bucket_name>.tfstate`, each locked by an S3 lock file while a plan or apply runs |
| The state key | `alias/rapid-<env>-tofu-state` | The KMS key that OpenTofu encrypts every state and plan file with (AES-GCM) before writing it, rotated yearly |

Both are kept when the CloudFormation stack is deleted or an update would replace them: a new key could not decrypt the state, and the bucket holds the only record of what OpenTofu made.

## Kept when config drops it

Every resource of both root modules has `lifecycle { destroy = false }`.
When config drops a resource, OpenTofu forgets it, and AWS or Synapse keeps it as it is.
A retired provider's bucket keeps its data, its hardening and its [`owner.txt`](../reference/glossary.md#owner-txt), and its project keeps its files ([Removing a provider](../develop/add-a-provider.md#removing-a-provider)).

## Limits

| Limit | Value | Where it comes from |
|---|---|---|
| One file | 5 TB | S3's limit on one object |
| [Upload credentials](../reference/glossary.md#upload-credentials) | 12 hours | Synapse's STS credentials. An upload that outlasts them needs new credentials. |
| One batch's run | 24 hours | The state machine's timeout ([The sync pipeline](sync.md)) |
| A project's name | unique across Synapse | Synapse's project names are global, so an apply fails when another project has the name |

## In this section

- [Storage and access](access.md): who can upload and read, what the bucket refuses, and the audit trail.
- [What Synapse gets](synapse.md): the project, the `sts` folder, the storage locations, the sharing settings and the indexed files of each provider.
- [The sync pipeline](sync.md): what a batch's run does, its alarms, its results, and how to watch a run.

[audit.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/audit.tf
[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[hardened-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/modules/hardened-bucket/main.tf
[infra-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/aws
[infra-synapse]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/synapse
[main.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/main.tf
[pipeline.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/pipeline.tf
[projects.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/projects.py
[state.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml
[sync-pipeline]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/modules/sync-pipeline/main.tf
[tfvars]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/tfvars.py
