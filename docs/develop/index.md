# Develop

rapid-infra is one [OpenTofu](https://opentofu.org/) root module, [`infra/`][infra], with one state per environment.
Two YAML files per environment configure it: [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) and [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate).
Each change to them is a pull request:

1. The pull request's checks run the pre-commit hooks, `tofu validate` and `tofu test` of the root module with mock providers, and the unit tests, which check every environment's config.
2. Merging it plans the environment with [`infra/deploy.sh`][deploy.sh], in one plan: the audit trail, the sync pipeline, and each bucket with its Synapse project.
3. When the plan changes something, the apply waits for an approval from the GitHub environment's required reviewers, then applies exactly that plan. Each bucket's project is applied with the bucket's [service account](../reference/glossary.md#service-account)'s token.

| To | Read |
|---|---|
| give a new provider a bucket and a Synapse project, see every resource that makes, or retire a provider | [Adding a provider](add-a-provider.md) |
| change a setting of the AWS resources or of a Synapse project | [Changing the configuration](change-config.md) |
| take a change from a pull request to an environment, prepare an account, or deploy from a laptop | [Deploying](deploy.md) |

[How it works](../how-it-works/index.md) explains the mechanism behind each part.
[Configuration](../reference/schemas.md) lists every key.
The repository's [README][readme] gives its layout, and the commands to set it up and test it.

[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[infra]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra
[readme]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/README.md
