# rapid-infra

rapid-infra gives each RAPID data provider an S3 bucket and a Synapse project, declared in two YAML config files per environment.
[`config/aws/<env>.yaml`](reference/schemas.md#awsconfig) declares the environment's AWS resources, and [`config/synapse/<env>.yaml`](reference/schemas.md#synapsetemplate) declares each bucket's Synapse project.

[Configuration](reference/schemas.md){ .md-button .md-button--primary }
[Reference](reference/index.md){ .md-button }
