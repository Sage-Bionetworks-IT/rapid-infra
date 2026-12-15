# Changing the configuration

Change a setting of the stack or of a Synapse project in a pull request, whose checks test the change.
[Configuration and records](../reference/schemas.md) lists every key with its default.

## Which step applies each change { #which-step-applies-each-change }

Merging a change deploys it ([Ship a change](deploy.md#ship-a-change)).
One step applies each change: a step of the deploy, or, in the executor design, a command run as the data manager.

| Change | Applied by | Command | Pulumi stack |
|---|---|---|---|
| a [`config/aws/`](../reference/schemas.md#awsconfig) key | [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) | [`infra/deploy.sh <env>`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh), on each deploy ([What each deploy runs](deploy.md#what-each-deploy-runs)) | `<env>`, its state under `/aws` |
| a [`config/synapse/`](../reference/schemas.md#synapsetemplate) project whose bucket names a [`service_account_id`](../reference/schemas.md#bucket.service_account_id) | [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py), as the service account | `infra/deploy.sh <env>`, after `pulumi up` | `<env>-<bucket_name>` of the Pulumi project `rapid-synapse`, its state under `/synapse` |
| in the [executor design](../how-it-works/index.md#the-executor-design), a data manager's project: its [`name`](../reference/schemas.md#project.name), [`sts_folder`](../reference/schemas.md#project.sts_folder), [`submissions_folder`](../reference/schemas.md#project.submissions_folder), [`assignee`](../reference/schemas.md#project.assignee)'s access to the submissions folder, [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) and [`report_acl`](../reference/schemas.md#project.report_acl) | the apply executor, as the data manager ([Set up the Synapse project](add-a-provider.md#3-set-up-the-synapse-project)) | `python tools/data_manager.py --env <env> --bucket <bucket_name> apply` ([`tools/data_manager.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/data_manager.py)), as the data manager | `<env>-<bucket_name>` of `rapid-synapse`, its state under `/synapse` |
| in the executor design, [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id), [`assignee`](../reference/schemas.md#project.assignee) and [`next_task_template`](../reference/schemas.md#project.next_task_template) | the Upload Task, saved again ([Save the Upload Task](add-a-provider.md#4-save-the-upload-task)) | `python tools/data_manager.py --env <env> --bucket <bucket_name> upload-task`, as the data manager | none: Synapse holds the task |
| in the executor design, [`notify`](../reference/schemas.md#project.notify) | `pulumi up`, into the intake state machine's definition, which every run reads | `infra/deploy.sh <env>` | `<env>` |

## Change an AWS setting

The program loads [`config/aws/base.yaml`](../reference/schemas.md#awsconfig), then deep-merges [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) over it.
The environment's file wins.
Nested mappings merge key by key, and a list or a scalar from the environment's file is taken whole.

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

**Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the tests, which load every environment's config and stop at the key that fails a check ([What the checks catch](#what-the-checks-catch)).
Merging the change deploys it ([Ship a change](deploy.md#ship-a-change)).

A stage's memory, the Map's size and a run's timing are [`SYNC`](../reference/schemas.md#sync) keys.
[Limits](../how-it-works/index.md#limits) says which limit each key raises.
[`files_per_batch`](../reference/schemas.md#sync.files_per_batch) and [`max_concurrency`](../reference/schemas.md#sync.max_concurrency) share Synapse's request rate, so measure a large batch in the [sandbox](deploy.md#deploy-from-a-laptop) before raising either.

## Change a project's Synapse setup

Edit the project in [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate), and open a pull request with the change, as for an AWS setting.

- **A service account's bucket.** The deploy applies [`name`](../reference/schemas.md#project.name), [`sts_folder`](../reference/schemas.md#project.sts_folder), [`project_acl`](../reference/schemas.md#project.project_acl) and [`sts_acl`](../reference/schemas.md#project.sts_acl) as the bucket's service account. The project's other keys, [`sidecar_schema_id`](../reference/schemas.md#project.sidecar_schema_id), [`assignee`](../reference/schemas.md#project.assignee), [`attestation_text_version`](../reference/schemas.md#project.attestation_text_version), [`next_task_template`](../reference/schemas.md#project.next_task_template), [`report_acl`](../reference/schemas.md#project.report_acl), [`notify`](../reference/schemas.md#project.notify) and [`submissions_folder`](../reference/schemas.md#project.submissions_folder), and the template's [`control_project_id`](../reference/schemas.md#synapsetemplate.control_project_id), are read only for a data manager's bucket.
- **A data manager's bucket.** In the [executor design](../how-it-works/index.md#the-executor-design), each key reaches Synapse by the step that [Which step applies each change](#which-step-applies-each-change) names for it.

**Result:** after the apply, the project's and its folders' sharing settings match the file exactly, and every principal the file does not list is removed, except the service account or data manager that set the project up ([Sharing matches config](../how-it-works/access.md#sharing-matches-config)).

!!! warning "Renaming a project makes a new one"
    Project names are global in Synapse, so a new [`name`](../reference/schemas.md#project.name) makes the apply create a new project.
    Rename the project in Synapse first.

## What the checks catch { #what-the-checks-catch }

The program, and the tests that load every environment's config, validate the merged AWS config and the Synapse template against their [schemas](../reference/schemas.md).
Each check that fails stops with the place of the error, such as `BUCKETS[0].bucket_name`.

- A key that its object's schema does not have, or a value that the key's schema does not allow.
- Two buckets with one [`bucket_name`](../reference/schemas.md#bucket.bucket_name).
- A bucket that names both or neither of [`service_account_id`](../reference/schemas.md#bucket.service_account_id) and [`data_manager_id`](../reference/schemas.md#bucket.data_manager_id), and a `data_manager_id` without [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors), [`source_id`](../reference/schemas.md#bucket.source_id) or [`contributor_id`](../reference/schemas.md#bucket.contributor_id).
- A [`source_id`](../reference/schemas.md#bucket.source_id) or [`contributor_id`](../reference/schemas.md#bucket.contributor_id) that does not match the pinned RDDC sidecar schema's pattern.
- Two projects with one [`name`](../reference/schemas.md#project.name) or one [`bucket`](../reference/schemas.md#project.bucket), a bucket with no project, and a [`$ref`](../reference/schemas.md#project.bucket) that names no bucket.
- An ID listed as a team in one place of a project and as a user in another, and Synapse's public groups in any ACL ([Principals](../reference/schemas.md#principals)).
- An ID under two levels of one [`project_acl`](../reference/schemas.md#project.project_acl), [`sts_acl`](../reference/schemas.md#project.sts_acl) or [`report_acl`](../reference/schemas.md#project.report_acl), and the bucket's service account or data manager in any of them, who administers the project already.
- [`notify`](../reference/schemas.md#project.notify) lists that hold more than 50 distinct IDs together.
