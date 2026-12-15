# Develop

rapid-infra is a [Pulumi](https://www.pulumi.com/docs/iac/) program in Python, configured by two YAML files per environment.
Each change to them is a pull request:

1. The pull request's checks load every environment's config and test the program with Pulumi's mocks.
2. Merging it runs [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) for the environment. Its [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) deploys the provider buckets, the replica and the audit trail.
3. Then [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) applies each bucket's Synapse project as the bucket's [service account](../reference/glossary.md#service-account).

| To | Read |
|---|---|
| give a new provider a bucket and a Synapse project, and see every resource and connection that makes | [Adding a provider](add-a-provider.md) |
| change a setting of the stack or of a Synapse project | [Changing the configuration](change-config.md) |
| take a change from a pull request to an environment, or prepare an account | [Deploying](deploy.md) |

[How it works](../how-it-works/index.md) explains the mechanism behind each part.
[Configuration](../reference/schemas.md) lists every key.
