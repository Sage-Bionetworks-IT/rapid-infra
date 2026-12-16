# Deploying

CI deploys `dev` and `prod`, each from its own branch to its own AWS account, with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh), once the repository's deploy is switched on ([Switch on CI's deploy](#switch-on-cis-deploy)).
This page takes a change to an environment, prepares an account, deploys an environment from a laptop, and adds an environment.
[Adding a provider](add-a-provider.md) shows what one deploy makes for a provider.

## Environments

Each environment is one of [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py), with its own AWS account, its own [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), its own [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) and its own AWS stack, named after it.

| Environment | Branch | Deployed by | Synapse |
|---|---|---|---|
| `dev` | `dev` | [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml), on every push, while [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is `true` | production |
| `prod` | `prod` | [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml), on every push, while [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is `true` | production |
| `sandbox` | none | [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) from a laptop ([Deploy from a laptop](#deploy-from-a-laptop)), never by CI | production |

[`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) keeps an environment's state in the account's `rapid-<env>-pulumi-state-<account>` bucket: the AWS stack `<env>` under `/aws`, and each project's stack `<env>-<bucket_name>`, of the Pulumi project `rapid-synapse`, under `/synapse`.

## What each deploy runs { #what-each-deploy-runs }

CI and a laptop deploy an environment with the same script, [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh), which stops first when the environment has no [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig):

1. It deploys [`infra/state.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml), the CloudFormation stack `rapid-<env>-pulumi-state`: the state bucket and `alias/rapid-<env>-pulumi`, the key of both halves' Pulumi secrets.
   Both are kept when the stack is deleted, since a new key could not read the stacks' secrets.
   When `state.yaml` is unchanged, the deploy leaves the stack as it is.
2. It runs [`pulumi up --refresh`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) on the AWS stack named after the environment, and makes the stack on the first deploy.
   The refresh reads each of the stack's resources from AWS first, so the update puts back whatever changed by hand.
3. It runs [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py), which applies each bucket's Synapse project as the bucket's service account ([`service_account_id`](../reference/schemas.md#bucket.service_account_id)), with that account's token from `SYNAPSE_SERVICE_ACCOUNT_TOKENS` ([Prepare a new account](#prepare-a-new-account)).
   It first checks that each token is its account's, and stops when one is missing or another user's.
   A project that fails to apply holds back no other: the deploy applies the rest, then fails, naming each bucket whose project failed.
   Each project is the stack `<env>-<bucket_name>` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)): `pulumi up`, which refreshes first so that whatever changed by hand is put back, then a refresh and a preview that each expect no changes, then a check that the stack's state holds no trace of the token.

## Ship a change

1. Branch from `dev`, and open a pull request into `dev`.

    **Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the pre-commit hooks and the tests ([`test.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/test.yaml)), which load every environment's config and test the Pulumi program with Pulumi's mocks.

2. Merge the pull request.

    **Result:** [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) runs the same checks, then [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml), which runs `infra/deploy.sh dev` with the `dev` environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret ([What each deploy runs](#what-each-deploy-runs)). While [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is not `true`, it runs only the checks.

3. Open a pull request from `dev` into `prod`, and merge it.

    **Result:** [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml) runs the checks, then deploys to the prod account.

- **One deploy at a time.** One environment deploys one change at a time: a second push waits for the deploy in progress.
- **Service accounts' tokens only.** CI holds the environment's AWS role and its `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret. The AWS stack runs with the role alone. Each token reaches synapseformation only as its project's `SYNAPSE_AUTH_TOKEN`, and is never a Pulumi input, config or output ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)).

## Switch on CI's deploy { #switch-on-cis-deploy }

[`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) deploys nothing until the repository variable `PULUMI_DEPLOY_ENABLED` is `true` ([GitHub's variables](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-variables)).
Set it once `dev`'s and `prod`'s accounts are prepared ([Prepare a new account](#prepare-a-new-account)), and what each account holds already is imported ([Import what an account holds already](#import-what-an-account-holds-already)).
The first deploy makes the environment's state bucket, key and stack ([What each deploy runs](#what-each-deploy-runs)).

## Prepare a new account

1. Create a GitHub OpenID Connect (OIDC) deploy role in the account, and name it as the `role-to-assume` of the environment's deploy workflow, such as [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml).
   Besides what the stack's other resources need, the role needs:
    - CloudFormation's change set actions on the stack `rapid-<env>-pulumi-state`, and what its bucket and key need;
    - what [the audit trail](#the-audit-trail) needs.
2. Create a GitHub environment named after the environment, whose OIDC subject the role trusts.
3. Add the GitHub environment's secret `SYNAPSE_SERVICE_ACCOUNT_TOKENS`: a JSON object of each [service account](../reference/glossary.md#service-account)'s Synapse user ID, as its [`service_account_id`](../reference/schemas.md#bucket.service_account_id) names it, to a [personal access token](https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)) of that account.

    ```json
    {"3631461": "<the token of rapid-dev-infra-service>"}
    ```

    [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) gives it to `infra/deploy.sh`, and each deploy stops when a bucket's service account has no token in it ([What each deploy runs](#what-each-deploy-runs)).

## Import what an account holds already { #import-what-an-account-holds-already }

An account can hold a state bucket and key, or a provider bucket, from before its first deploy.
Import each one once, before the environment's first deploy, in this order.

**A state bucket and key made by hand.** An account whose `rapid-<env>-pulumi-state-<account>` bucket and `alias/rapid-<env>-pulumi` key were made outside CloudFormation needs them imported into the CloudFormation stack `rapid-<env>-pulumi-state` before [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh)'s first run, which would otherwise try to create them.
Import them with an `IMPORT` change set of `StateBucket`, `SecretsKey` and `SecretsKeyAlias`, from a copy of [`infra/state.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml) without `StateBucketPolicy`, since an import may make no other change.
The first `infra/deploy.sh` then adds the bucket policy.

```console
aws cloudformation create-change-set --stack-name rapid-<env>-pulumi-state --change-set-name import \
  --change-set-type IMPORT --template-body file://<state.yaml without StateBucketPolicy> \
  --parameters ParameterKey=Environment,ParameterValue=<env> --resources-to-import '[
    {"ResourceType": "AWS::S3::Bucket", "LogicalResourceId": "StateBucket", "ResourceIdentifier": {"BucketName": "rapid-<env>-pulumi-state-<account>"}},
    {"ResourceType": "AWS::KMS::Key", "LogicalResourceId": "SecretsKey", "ResourceIdentifier": {"KeyId": "<the key ID of alias/rapid-<env>-pulumi>"}},
    {"ResourceType": "AWS::KMS::Alias", "LogicalResourceId": "SecretsKeyAlias", "ResourceIdentifier": {"AliasName": "alias/rapid-<env>-pulumi"}}]'
aws cloudformation execute-change-set --stack-name rapid-<env>-pulumi-state --change-set-name import
```

**dev's provider bucket.** The dev account holds the bucket `rapid-dev-provider-example` of dev's CDK app, whose `RemovalPolicy.RETAIN` keeps the bucket when the app's stacks are deleted.
Before dev's first Pulumi deploy, delete dev's CDK stacks, then import the bucket into the stack `dev` once, with the dev account's credentials and the program's environment ([Deploy from a laptop](#deploy-from-a-laptop)), so that the stack manages it:

```console
aws cloudformation deploy --stack-name rapid-dev-pulumi-state --template-file infra/state.yaml \
  --parameter-overrides Environment=dev --no-fail-on-empty-changeset
cd infra && export PULUMI_BACKEND_URL=s3://rapid-dev-pulumi-state-<account>/aws
pulumi stack select --create dev --secrets-provider 'awskms://alias/rapid-dev-pulumi?region=us-east-1'
pulumi import aws:s3/bucket:Bucket bucket-rapid-dev-provider-example rapid-dev-provider-example --stack dev
```

`aws cloudformation deploy` and `pulumi stack select` are what `infra/deploy.sh` runs before `pulumi up` ([What each deploy runs](#what-each-deploy-runs)), so its first run finds the stack `dev` with the bucket in it.

## The audit trail

Each stack with a provider bucket makes the audit bucket and its trail ([The audit trail](../how-it-works/access.md#the-audit-trail)).
The role that deploys the stack needs, besides what its other resources need:

- **on the trail**, `cloudtrail:CreateTrail`, `cloudtrail:UpdateTrail`, `cloudtrail:PutEventSelectors`, `cloudtrail:StartLogging`, `cloudtrail:AddTags` and `cloudtrail:GetTrailStatus`, with `cloudtrail:DescribeTrails`, `cloudtrail:GetEventSelectors` and `cloudtrail:ListTags` for Pulumi's reads;
- **on the audit bucket**, `s3:PutBucketObjectLockConfiguration` and `s3:GetBucketObjectLockConfiguration`, which also let S3 make the bucket with Object Lock on.

The bucket's policy denies the deploy role, like every other principal, any write of a log file and any change to a log file's retention.

> **Warning.** In [`COMPLIANCE`](../reference/schemas.md#audit.object_lock_mode.compliance) mode, no one, the account's root user included, can delete a log file or shorten its retention until the retention ends: 7 years in `prod`.
> Every environment keeps [`GOVERNANCE`](../reference/schemas.md#audit.object_lock_mode.governance).
> Whether `prod` switches to `COMPLIANCE` is Milen's and IT's decision, not a config change to make in passing.
> Whether the data events also go to log-central (IT-5276) is IT's.

## Deploy from a laptop { #deploy-from-a-laptop }

[`config/aws/sandbox.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/sandbox.yaml) describes an environment that CI never deploys.
Its [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) pins it to one account, so credentials for any other account fail the deploy.
The deploy needs the [Pulumi CLI](https://www.pulumi.com/docs/iac/download-install/) and the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).

1. Make the program's environment:

    ```console
    uv venv --python 3.13 infra/.venv && uv pip install --python infra/.venv -r requirements.txt pip
    ```

2. Fill in the placeholder IDs of `config/aws/sandbox.yaml` in your working copy, and never commit them: the public repository holds none of the real ones.
3. Deploy with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) ([What each deploy runs](#what-each-deploy-runs)), with the token of each service account that the environment names in `SYNAPSE_SERVICE_ACCOUNT_TOKENS`.
   Your own certified user may be the sandbox's service account:

    ```console
    AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}' infra/deploy.sh sandbox
    ```

## Add an environment

To add a `stage` environment, for a `dev` → `stage` → `prod` flow:

1. [Prepare the stage account](#prepare-a-new-account).
2. Add `config/aws/stage.yaml`, with [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entries of its own, each with its [`service_account_id`](../reference/schemas.md#bucket.service_account_id). Bucket names are unique across S3, so each bucket gets a new name.
3. Add `config/synapse/stage.yaml`, with a project for each bucket.
4. Add `"stage"` to [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py) in [`src/utils.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py).
5. Add `.github/workflows/deploy-stage.yaml`, a copy of [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) that names `stage` and the stage account's role, and a `stage` branch.
6. Promote each change `dev` → `stage` → `prod`.
