# Deploying

CI deploys `dev` and `prod`, each from its own branch to its own AWS account. This page takes a change to an environment, prepares an account, rotates a service account's token, deploys the sandbox and adds an environment.

## Environments

Each environment is one of [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py), with its own AWS account, its own [`config/aws/{env}.yaml`](../reference/schemas.md#awsconfig) and its own [`config/synapse/{env}.yaml`](../reference/schemas.md#synapsetemplate).

| Environment | Branch | Deployed by |
|---|---|---|
| `dev` | `dev` | [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml), on every push |
| `prod` | `prod` | [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml), on every push |
| `sandbox` | none | [`cdk deploy`](https://docs.aws.amazon.com/cdk/v2/guide/cli.html) from a laptop ([Deploy the sandbox](#deploy-the-sandbox)), never by CI |
| `poc` | none | `pulumi up` from a laptop ([Deploy the executor proof of concept](#deploy-the-executor-proof-of-concept)), never by CI |

## Deploy the executor proof of concept

The [executor design](../design/executor-model.md) replaces the CDK app with a Pulumi program, `infra/`: one stack per environment, its state in the account's `rapid-<env>-pulumi-state-<account>` bucket. The rest of this page describes the CDK app, which runs today.

1. Once per account, `AWS_PROFILE=<profile> infra/bootstrap.sh <env>` makes the state bucket and the Pulumi secrets key, and keeps `aws/spans` 365 days. It prints the `pulumi login`, `pulumi stack init` and `pulumi config set` commands to run next.
2. Make the program's environment with `uv venv --python 3.13 infra/.venv && uv pip install --python infra/.venv -r requirements.txt pip`. Copy synapseformation's wheel to `infra/wheels/`, for the apply executor's image; without it the stack has no apply executor.
3. `cd infra && AWS_PROFILE=<profile> pulumi up --stack <env>`. For `poc`, first fill in the placeholder IDs of `config/aws/poc.yaml` and `config/synapse/poc.yaml` in your working copy: the public repo holds none of the real ones.
4. Register `invokeUrl`, a stack output, as the `endpointUrl` of the `rapid-intake` and `rapid-infra-apply` executors in Synapse, and put each executor's client secret in Secrets Manager as `rapid-<env>/executor/<executorId>`.
5. As the bucket's data manager, `python tools/data_manager.py --env <env> --bucket <bucket> apply` saves the bucket's config task in the control project (`control_project_id`) and starts its run, which invokes the apply executor to set up the project.
6. Once that run has completed, `python tools/data_manager.py --env <env> --bucket <bucket> upload-task` saves the project's Upload Task, as the data manager: Synapse refuses a run's token there.
7. Contribute a batch with `tools/contribute.py --sts-folder <sts> --task <Upload Task ID> --attest <version>`: the submission starts its intake run.
8. `python tools/check_no_token.py --env <env>` checks that the token is in none of the runs' histories, logs, spans, records or Pulumi state.

## Ship a change

1. Branch from `dev`, and open a pull request into `dev`.

    **Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the tests, the pre-commit hooks and a synth of `dev`.

2. Merge the pull request.

    **Result:** [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) runs the same checks, then deploys every stack to the dev account with [`cdk deploy --all`](https://docs.aws.amazon.com/cdk/v2/guide/cli.html).

3. Open a pull request from `dev` into `prod`, and merge it.

    **Result:** [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml) runs the checks against `prod`'s config, then deploys to the prod account.

After each deploy, the `synapse-setup` job of [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) runs [`setup_synapse_projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) with the deploy's outputs. The job's summary lists every project of the environment's `config/synapse/{env}.yaml`. The job needs no AWS credentials.

One environment deploys one change at a time: a second push waits for the deploy in progress.

### Order between stacks

One [`cdk deploy --all`](https://docs.aws.amazon.com/cdk/v2/guide/cli.html) deploys the [pipeline stack](../reference/glossary.md#pipeline-stack) before the [bucket stacks](../reference/glossary.md#bucket-stack), which import its alarm topic. A change that needs one stack deployed before another takes two pull requests, and the first one deploys before the second one merges.

## Prepare a new account

1. [Bootstrap CDK](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping.html) in the account.
2. Create a GitHub OpenID Connect (OIDC) deploy role in the account, and name it as the `role-to-assume` of the environment's deploy workflow, such as [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml).
3. Create a GitHub environment named after the environment, whose OIDC subject the role trusts.
4. Add each [service account](../reference/glossary.md#service-account)'s [`SYNAPSE_AUTH_TOKEN_<id>`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) secret to the GitHub environment ([Choose the service account](add-a-provider.md#1-choose-the-service-account)).
5. Set [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) in the environment's config.
6. After the first deploy, confirm the subscription email that SNS sends to [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email).

    **Result:** SNS delivers alarms to the address. Before the confirmation, SNS delivers none.

## Rotate a service account's token

=== "dev and prod"

    1. Update the GitHub environment's [`SYNAPSE_AUTH_TOKEN_<id>`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py) secret.
    2. Deploy again.

    **Result:** the deploy copies the token into the pipeline's [secret for that account](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py), and logs `Updated` with the secret's ARN.

=== "sandbox"

    Run step 3 of [Deploy the sandbox](#deploy-the-sandbox) with the new token.

## Deploy the sandbox

[`config/aws/sandbox.yaml`](../reference/schemas.md#awsconfig) describes a personal test environment, whose stacks are named `rapid-sandbox-*`. Its [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) pins the sandbox to one account, so credentials for any other account fail the deploy. The deploy needs [Docker](https://docs.docker.com/get-started/get-docker/), which builds the Lambda bundles.

1. Deploy every stack with [`cdk deploy`](https://docs.aws.amazon.com/cdk/v2/guide/cli.html):

    ```console
    npx aws-cdk@latest deploy --context env=sandbox --all --profile <profile> \
      --outputs-file cdk-outputs.json
    ```

    **Result:** CDK prints each stack's outputs, and writes them all to `cdk-outputs.json`.

2. Set up the sandbox's Synapse projects with [`setup_synapse_projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup_synapse_projects.py). Give it one `SYNAPSE_AUTH_TOKEN_<id>` for each service account in the sandbox's [`BUCKETS`](../reference/schemas.md#awsconfig.buckets):

    ```console
    SYNAPSE_AUTH_TOKEN_<id>=<token> python tools/setup_synapse_projects.py \
      --template config/synapse/sandbox.yaml --cdk-outputs cdk-outputs.json
    ```

    **Result:** one line per project, which starts with `✓`, the project's name and the project's ID.

3. Store each service account's token in the pipeline's [secret for that account](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/sync_pipeline_stack.py) with [`aws secretsmanager put-secret-value`](https://docs.aws.amazon.com/cli/latest/reference/secretsmanager/put-secret-value.html):

    ```console
    aws --profile <profile> secretsmanager put-secret-value \
      --secret-id rapid-sandbox-pipeline/synapse-pat/<id> --secret-string '<token>'
    ```

    **Result:** the command prints the secret's name and its new `VersionId`.

## Add an environment

To add a `stage` environment, for a `dev` → `stage` → `prod` flow:

1. [Prepare the stage account](#prepare-a-new-account).
2. Add `config/aws/stage.yaml`, with [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entries of its own. Bucket names are unique across S3, so each bucket gets a new name.
3. Add `config/synapse/stage.yaml`, with a project for each bucket.
4. Add `"stage"` to [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py) in [`src/utils.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py).
5. Add `.github/workflows/deploy-stage.yaml`, a copy of [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) that names `stage` and the stage account's role, and a `stage` branch.
6. Promote each change `dev` → `stage` → `prod`.
