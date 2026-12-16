# Changing the configuration

Change a setting of the AWS resources or of a Synapse project in a pull request, whose checks test the change.
[Configuration](../reference/schemas.md) lists every key with its default.

## Which step applies each change { #which-step-applies-each-change }

Merging a change plans it, and the approved apply deploys it ([Ship a change](deploy.md#ship-a-change)).
Each deploy plans both root modules, so each change goes to the root modules that read it ([What each deploy runs](deploy.md#what-each-deploy-runs)).

| Root module | Applies | With | Its state |
|---|---|---|---|
| [`infra/aws`][infra-aws] | The audit trail and the sync pipeline, from [`config/aws/`](../reference/schemas.md#awsconfig) | The environment's AWS role | `aws/<env>.tfstate` |
| [`infra/bucket`][infra-bucket] | Each bucket and its project, from its [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entry, its [`config/synapse/`](../reference/schemas.md#synapsetemplate) project and the [`config/aws/`](../reference/schemas.md#awsconfig) keys every bucket shares | The AWS role and the bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id)'s token, after `infra/aws` | `bucket/<env>-<bucket_name>.tfstate`, one per bucket |

## Change an AWS setting

The deploy loads [`config/aws/base.yaml`][base.yaml], then deep-merges [`config/aws/<env>.yaml`][config-aws] over it ([`src/utils.py`][utils.py]).
The environment's file wins.
Nested mappings merge key by key, and a list or a scalar from the environment's file is taken whole.
An environment's file may also be `<env>.yml` or `<env>.json`, one file per environment.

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

**Result:** [`pr-check.yaml`][pr-check] runs the tests, which load every environment's config and stop at the key that fails a check ([What the checks catch](#what-the-checks-catch)).
Merging the change plans it, and the plan in the job summary shows each resource it changes ([Ship a change](deploy.md#ship-a-change)).

## Change a project's Synapse setup

Edit the project in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and open a pull request with the change, as for an AWS setting.
The deploy applies [`name`](../reference/schemas.md#project.name), [`sts_folder`](../reference/schemas.md#project.sts_folder), [`project_acl`](../reference/schemas.md#project.project_acl) and [`sts_acl`](../reference/schemas.md#project.sts_acl) as the bucket's service account.

**Result:** after the apply, the project's and the `sts` folder's sharing settings match the file exactly, and every principal the file does not list is removed, except the service account that set the project up ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

!!! warning "A project's name is global in Synapse"
    A new [`name`](../reference/schemas.md#project.name) renames the project in place, and the apply fails when another Synapse project already has that name.

## What the checks catch { #what-the-checks-catch }

The deploy, and the tests that load every environment's config, validate the merged AWS config and the Synapse config against their [schemas](../reference/schemas.md) ([`src/config_schema.py`][config_schema.py]).
Each check that fails stops with the place of the error, such as `BUCKETS[0].bucket_name`.

- A key that its object's schema does not have, or a value that the key's schema does not allow.
- A bucket without a [`service_account_id`](../reference/schemas.md#bucket.service_account_id), and a `service_account_id` that buckets of two environments name.
- Two buckets with one [`bucket_name`](../reference/schemas.md#bucket.bucket_name).
- Two projects with one [`name`](../reference/schemas.md#project.name) or one [`bucket`](../reference/schemas.md#project.bucket), a bucket with no project, and a [`$ref`](../reference/schemas.md#project.bucket) that names no bucket.
- An ID listed as a team in one place of a project and as a user in another, and Synapse's public groups in any sharing setting ([Principals](../reference/schemas.md#principals)).
- An ID under two levels of one [`project_acl`](../reference/schemas.md#project.project_acl) or [`sts_acl`](../reference/schemas.md#project.sts_acl), and the bucket's service account in either of them, since the service account administers the project already.

Each config file's first line names its schema in [`schema/rapid-config.schema.json`][bundle], so an editor with [yaml-language-server](https://github.com/redhat-developer/yaml-language-server), such as VS Code's YAML extension, checks each key as it is typed.

[base.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/base.yaml
[bundle]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/schema/rapid-config.schema.json
[config-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws
[config_schema.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/config_schema.py
[infra-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/aws
[infra-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/bucket
[pr-check]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml
[utils.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py
