# Reference

Every key of the two config files, and every record a run writes.
[How it works](../how-it-works/index.md) explains the design behind them.

| To look up | Read |
|---|---|
| a key of [`config/aws/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws), the Pulumi stack's settings | [AwsConfig](schemas.md#awsconfig) and the objects under it |
| a key of [`config/synapse/{env}.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/synapse), each bucket's Synapse project | [SynapseTemplate](schemas.md#synapsetemplate) and the objects under it |
| a complete provider entry to copy from | [Adding a provider](schemas.md#adding-a-provider) |
| an annotation, a report row or a run's outcome | [FileAnnotations](schemas.md#fileannotations), [ReportRow](schemas.md#reportrow) and [RunOutcome](schemas.md#runoutcome) |
| an intake term | [Glossary](glossary.md) |

Each report status and its fix is in [After the run](../contribute/after-the-run.md#statuses).
Each rejection message is in [What rejects a batch](../contribute/checks.md).
