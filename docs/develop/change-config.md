# Changing the configuration

Change a setting of the CDK app or of a Synapse project, in a pull request whose checks test the change. [Configuration and records](../reference/schemas.md) lists every key with its default.

| Directory | Configures | Read by |
|---|---|---|
| [`config/aws/`](../reference/schemas.md#awsconfig) | the CDK app | synth |
| [`config/synapse/`](../reference/schemas.md#synapsetemplate) | each bucket's Synapse project | the [setup script](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) after each deploy, and synth |

## Change an AWS setting

Synth loads [`config/aws/base.yaml`](../reference/schemas.md#awsconfig), then deep-merges [`config/aws/{env}.yaml`](../reference/schemas.md#awsconfig) over it. The environment's file wins. Nested mappings merge key by key, and a list or a scalar from the environment's file is taken whole.

=== "Every environment"

    Edit the key in [`config/aws/base.yaml`](../reference/schemas.md#awsconfig).

=== "One environment"

    Add only that key to the environment's file:

    ```yaml
    # config/aws/prod.yaml
    SYNC:
      finalize_memory_mb: 4096
    ```

Open a pull request with the change.

**Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the tests and a synth of [`dev`](deploy.md#environments). The tests load every environment's config. Synth stops and names the key that fails a check ([What synth checks](#what-synth-checks)). Merging the change deploys it ([Ship a change](deploy.md#ship-a-change)).

A stage's memory, the Map's size and a run's timing are [`SYNC`](../reference/schemas.md#sync) keys. [Limits](../how-it-works/index.md#limits) says which limit each key raises. [`files_per_batch`](../reference/schemas.md#sync.files_per_batch) and [`max_concurrency`](../reference/schemas.md#sync.max_concurrency) share Synapse's request rate, so measure a large batch in the [sandbox](deploy.md#deploy-the-sandbox) before raising either.

## Change a project's Synapse setup

Edit the project in [`config/synapse/{env}.yaml`](../reference/schemas.md#synapsetemplate), and open a pull request with the change, as for an AWS setting.

**Result:** after the next deploy, the setup script makes the project's sharing and its [`sts`](../reference/glossary.md#sts-folder) folder's sharing match the file exactly, removing every principal the file does not list ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

## What synth checks

Synth validates the merged AWS config and the Synapse template against their [schemas](../reference/schemas.md). Each check that fails stops synth with the place of the error, such as `BUCKETS[0].bucket_name`.

- A key that its object's schema does not have, or a value that the key's schema does not allow.
- Two buckets with one [`bucket_name`](../reference/schemas.md#bucket.bucket_name).
- A [`source_id`](../reference/schemas.md#bucket.source_id) or [`contributor_id`](../reference/schemas.md#bucket.contributor_id) that does not match the pinned RDDC sidecar schema's pattern.
- Two projects with one [`name`](../reference/schemas.md#project.name) or one [`bucket`](../reference/schemas.md#project.bucket).
- A bucket with no project.
- An ID listed as a team in one place of a project and as a user in another.
- An ID under two levels of one [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) or [`report_acl`](../reference/schemas.md#project.report_acl).
- [`notify`](../reference/schemas.md#project.notify) lists that hold more than 50 distinct IDs together.
