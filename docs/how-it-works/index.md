# How rapid-infra works

rapid-infra gives each provider its own S3 bucket, connected to its own Synapse project.
Two YAML files per environment declare both: [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) the AWS side, and [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) the Synapse side.
Each merge into the environment's branch deploys both, with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) ([Deploying](../develop/deploy.md)).
A contributor then uploads straight to the bucket, with [upload credentials](../reference/glossary.md#upload-credentials) from the project's [`sts`](../reference/glossary.md#sts-folder) folder.

## The parts

```mermaid
flowchart LR
    subgraph github["GitHub"]
        CFG["config/aws/env.yaml<br>config/synapse/env.yaml"]
        CI["infra/deploy.sh,<br>run by CI"]
    end
    subgraph aws["AWS: one Pulumi stack per environment"]
        B[("Provider bucket<br>owner.txt")]
        R[("Replica,<br>another region")]
        A[("Audit bucket")]
    end
    subgraph synapse["Synapse: one Pulumi stack per bucket"]
        P["Provider's project<br>and its sts folder"]
    end
    C["Contributor"]
    CFG --> CI
    CI -- "pulumi up,<br>with an AWS role" --> B
    CI -- "infra/projects.py,<br>as the service account" --> P
    B -- "replicates" --> R
    B -. "every read and write" .-> A
    C -- "asks for<br>upload credentials" --> P
    C -- "new files only" --> B
```

A provider's files never pass through rapid-infra: the contributor's S3 client writes them to the bucket.

## One stack per environment

A Pulumi program, [`infra/__main__.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py), deploys every AWS resource of an environment as one stack, named after the environment.
The stack reads [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and runs with an AWS role, never with a Synapse credential.

| Part of the stack | Holds | Code |
|---|---|---|
| One bucket per provider | The provider's data, its [bucket policy](access.md#what-the-bucket-allows-an-upload) and its [`owner.txt`](../reference/glossary.md#owner-txt) | [`provider_bucket`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| The replica bucket | A copy of every provider bucket and of the state bucket, in `us-west-2` | [`Replication`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |
| The [audit bucket](../reference/glossary.md#audit-bucket) and its trail | CloudTrail's record of every read and write of the objects of the provider buckets and the replica, each log file locked ([The audit trail](access.md#the-audit-trail)) | [`audit_trail`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/storage.py) |

Every bucket is hardened the same way ([Encryption and transport](access.md#encryption-and-transport)).
[Adding a provider](../develop/add-a-provider.md) lists what one deploy makes for a provider.

## AWS and Synapse are set up separately

The Pulumi stack deploys only AWS resources.
Each provider's Synapse project is declared in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and applied with synapseformation as a Pulumi stack of its own, `<env>-<bucket_name>` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)).

- **Applied as the bucket's service account.** The bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id) names its [service account](../reference/glossary.md#service-account). [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies the project with that account's token, from the GitHub environment's [`SYNAPSE_SERVICE_ACCOUNT_TOKENS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) secret.
- **After `pulumi up`, on every deploy.** Synapse lets a user create a [storage location](../reference/glossary.md#storage-location) on a bucket only if the bucket's [`owner.txt`](../reference/glossary.md#owner-txt) lists that user. `pulumi up` writes that file at the bucket's root, with the bucket's [`synapse_owners`](../reference/schemas.md#bucket.synapse_owners) and its service account, so [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) applies the projects only after the AWS stack.
- **Never made by hand.** A project that exists before its upload destination is set stores uploads in Synapse's default storage, so only an apply creates a project.

[What Synapse gets](synapse.md) lists every resource of a project's template.

## Where the state lives

[`infra/state.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml) is a CloudFormation stack, `rapid-<env>-pulumi-state`, which every deploy runs before the Pulumi stacks.

| Part | Name | Holds |
|---|---|---|
| The state bucket | `rapid-<env>-pulumi-state-<account>` | The AWS stack's state under `/aws`, and the Synapse stacks' under `/synapse`. It replicates to the replica. |
| The secrets key | `alias/rapid-<env>-pulumi` | The KMS key of both kinds of stack's Pulumi secrets, rotated yearly |

Both are kept when the stack is deleted or would replace them: a new key could not read the stacks' secrets, and the bucket holds the only record of what each stack made.

## Limits

| Limit | Value | Where it comes from |
|---|---|---|
| One file | 5 TB | S3's limit on one object |
| [Upload credentials](../reference/glossary.md#upload-credentials) | 12 hours | Synapse's STS credentials. An upload that outlasts them needs new credentials. |
| A project's name | unique across Synapse | Synapse's project names are global, so an apply fails when another project has the name |

## In this section

- [Storage and access](access.md): who can upload and read, what the bucket refuses, and the audit trail.
- [What Synapse gets](synapse.md): the project, the `sts` folder, the storage locations and the sharing settings of each provider.
