# Develop

rapid-infra is a [Pulumi](https://www.pulumi.com/docs/iac/) program in Python, configured by two YAML files per environment.
Each change to them is a pull request:

1. The pull request's checks load every environment's config and test the program with Pulumi's mocks.
2. Merging it runs [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) for the environment. Its [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) deploys the provider buckets, and the executors where [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) registers them.
3. Then [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies the Synapse project of each bucket that names a [service account](../reference/glossary.md#service-account), as that account.

In the [executor design](../how-it-works/index.md#the-executor-design), a bucket names a [data manager](../reference/glossary.md#data-manager) in the service account's place, and [`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py), run as the data manager, applies the bucket's Synapse project and saves its Upload Task.

| To | Read |
|---|---|
| give a new provider a bucket and a Synapse project, and see every resource and connection that makes | [Adding a provider](add-a-provider.md) |
| change a setting of the stack or of a Synapse project | [Changing the configuration](change-config.md) |
| take a change from a pull request to an environment, or prepare an account | [Deploying](deploy.md) |
| run the executors on your machine, against a local Synapse | [Running the local stack](local.md) |

[How it works](../how-it-works/index.md) explains the mechanism behind each part.
[Configuration and records](../reference/schemas.md) lists every key.
