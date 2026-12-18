# Changing the configuration

Change a setting of the AWS resources or of a Synapse project in a pull request, whose checks test the change.
[Configuration](../reference/schemas.md) lists every key with its default.

## Which step applies each change { #which-step-applies-each-change }

Merging a change plans it, and the approved apply deploys it ([Ship a change](deploy.md#ship-a-change)).
Each deploy plans the whole root module, [`infra/`][infra], in one plan of the environment's state, `<env>.tfstate` ([What each deploy runs](deploy.md#what-each-deploy-runs)).

| Part | Applies | With |
|---|---|---|
| [`audit.tf`][audit.tf] and [`pipeline.tf`][pipeline.tf] | The audit trail and the sync pipeline, from [`config/aws/`](../reference/schemas.md#awsconfig) | The environment's AWS role |
| [`modules/provider-bucket`][provider-bucket], once per bucket | Each bucket and its project, from its [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry, its [`config/synapse/`](../reference/schemas.md#synapsetemplate) project and the [`config/aws/`](../reference/schemas.md#awsconfig) keys every bucket shares | The AWS role, and the bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id)'s token through that account's own Synapse provider |

## Change an AWS setting

[`infra/config.tf`][config.tf] reads [`config/aws/base.yaml`][base.yaml], then merges [`config/aws/<env>.yaml`][config-aws] over it.
The environment's file wins.
Each top-level mapping, such as `SYNC`, merges key by key; anything else from the environment's file is taken whole.

=== "Every environment"

    Edit the key in [`config/aws/base.yaml`][base.yaml].

=== "One environment"

    Add only that key to the environment's file:

    ```yaml
    # config/aws/prod.yaml
    AUDIT:
      retention_days: 2555
    ```

Open a pull request with the change.

**Result:** [`pr-check.yaml`][pr-check] runs the tests, which check every environment's config ([What the checks catch](#what-the-checks-catch)).
Merging the change plans it, and the plan in the job summary shows each resource it changes ([Ship a change](deploy.md#ship-a-change)).

## Change a project's Synapse setup

Edit the project in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and open a pull request with the change, as for an AWS setting.
The deploy applies [`name`](../reference/schemas.md#project.name), [`sts_folder`](../reference/schemas.md#project.sts_folder), [`project_acl`](../reference/schemas.md#project.project_acl) and [`sts_acl`](../reference/schemas.md#project.sts_acl) as the bucket's service account.

**Result:** after the apply, the project's and the `sts` folder's sharing settings match the file exactly, and every principal the file does not list is removed, except the service account that set the project up ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

!!! warning "A project's name is global in Synapse"
    A new [`name`](../reference/schemas.md#project.name) renames the project in place, and the apply fails when another Synapse project already has that name.

## What the checks catch { #what-the-checks-catch }

The unit tests ([`tests/unit/test_config_schema.py`][test_config_schema.py]) check each file of [`config/`][config] against its [schema](../reference/schemas.md), and fail on:

- A key that its object's schema does not have, or a value that the key's schema does not allow.
- A bucket without a [`service_account_id`](../reference/schemas.md#bucket.service_account_id), and a `service_account_id` that buckets of two environments name.
- Synapse's public groups in any sharing setting ([Principals](../reference/schemas.md#principals)).

Each plan checks what the schemas cannot, across entries and files ([`infra/modules/config`][config-module]), and fails listing every problem it finds.
The pull request's `tofu test` runs them on the config of [`dev`](deploy.md#environments), [`prod`](deploy.md#environments) and [`sandbox`](deploy.md#the-sandbox) ([`infra/tests/config.tftest.hcl`][config-tests]).

- Two buckets with one [`bucket_name`](../reference/schemas.md#bucket.bucket_name).
- Two projects with one [`name`](../reference/schemas.md#project.name) or one [`bucket`](../reference/schemas.md#project.bucket), a bucket with no project, and a [`$ref`](../reference/schemas.md#project.bucket) that names no bucket.
- An ID listed as a team in one place of a project and as a user in another.
- An ID under two levels of one [`project_acl`](../reference/schemas.md#project.project_acl) or [`sts_acl`](../reference/schemas.md#project.sts_acl), and the bucket's service account in either of them, since the service account administers the project already.

Each config file's first line names its schema in [`schema/rapid-config.schema.json`][bundle], so an editor with [yaml-language-server](https://github.com/redhat-developer/yaml-language-server), such as VS Code's YAML extension, checks each key as it is typed.

[audit.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/audit.tf
[base.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/base.yaml
[bundle]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/rapid-config.schema.json
[config]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config
[config-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws
[config-module]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/config/main.tf
[config-tests]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/tests/config.tftest.hcl
[config.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/config.tf
[infra]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra
[pipeline.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/pipeline.tf
[pr-check]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml
[provider-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/modules/provider-bucket
[test_config_schema.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tests/unit/test_config_schema.py
