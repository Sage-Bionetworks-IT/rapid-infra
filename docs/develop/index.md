# Develop

rapid-infra is an AWS CDK app in Python, configured by two YAML files per environment. Each change to them is a pull request:

1. The pull request's checks test the config and synthesize the stacks.
2. Merging it deploys the [provider buckets](../reference/glossary.md#provider) and the intake pipeline.
3. The [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) then configures each bucket's Synapse project.

| To | Read |
|---|---|
| give a new provider a bucket and a Synapse project | [Adding a provider](add-a-provider.md) |
| change a setting of the CDK app or of a Synapse project | [Changing the configuration](change-config.md) |
| take a change from a pull request to an environment, or deploy the sandbox | [Deploying](deploy.md) |

[How it works](../how-it-works/index.md) explains the mechanism behind each part. [Configuration and records](../reference/schemas.md) lists every key.
