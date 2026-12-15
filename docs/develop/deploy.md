# Deploying

CI deploys `dev` and `prod`, each from its own branch to its own AWS account, with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh), once the repository's deploy is switched on ([Switch on CI's deploy](#switch-on-cis-deploy)).
This page takes a change to an environment, prepares an account, registers the executors, deploys an environment from a laptop, and adds an environment.
[Adding a provider](add-a-provider.md) shows what one deploy makes for a provider.

## Environments

Each environment is one of [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py), with its own AWS account, its own [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), its own [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate) and its own AWS stack, named after it.

| Environment | Branch | Deployed by | Synapse |
|---|---|---|---|
| `dev` | `dev` | [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml), on every push, while [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is `true` | production, no executor |
| `prod` | `prod` | [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml), on every push, while [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is `true` | production, no executor |
| `sandbox` | none | [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) from a laptop ([Deploy from a laptop](#deploy-from-a-laptop)), never by CI | production, no executor |
| `poc` | none | [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) from a laptop ([Deploy from a laptop](#deploy-from-a-laptop)), never by CI | the developer stack, in the [executor design](../how-it-works/index.md#the-executor-design) |
| `local` | none | [`tools/local_stack.py up`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py), on LocalStack ([Running the local stack](local.md)) | a local Synapse, in the executor design |

[`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) keeps an environment's state in the account's `rapid-<env>-pulumi-state-<account>` bucket: the AWS stack `<env>` under `/aws`, and each project's stack `<env>-<bucket_name>`, of the Pulumi project `rapid-synapse`, under `/synapse`.

## What each deploy runs { #what-each-deploy-runs }

CI and a laptop deploy an environment with the same script, [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh), which stops first when the environment has no [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig):

1. It deploys [`infra/state.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml), the CloudFormation stack `rapid-<env>-pulumi-state`: the state bucket and `alias/rapid-<env>-pulumi`, the key of both halves' Pulumi secrets.
   Both are kept when the stack is deleted, since a new key could not read the stacks' secrets.
   When `state.yaml` is unchanged, the deploy leaves the stack as it is.
2. It keeps `aws/spans` 365 days while X-Ray Transaction Search sends spans there, and warns when it is off ([A setting of the whole account](../how-it-works/observability.md#a-setting-of-the-whole-account)).
3. It runs [`pulumi up`](https://www.pulumi.com/docs/iac/cli/commands/pulumi_up/) on the AWS stack named after the environment, and makes the stack on the first deploy.
   The apply executor finds the key by its alias, so no key ARN is in config.
4. It runs [`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py), which applies the Synapse project of each bucket that names a [`service_account_id`](../reference/schemas.md#bucket.service_account_id), with that account's token from `SYNAPSE_SERVICE_ACCOUNT_TOKENS` ([Prepare a new account](#prepare-a-new-account)).
   It first checks that each token is its account's, and stops when one is missing or another user's.
   Each project is the stack `<env>-<bucket_name>` ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)): `pulumi up`, which refreshes first so that whatever changed by hand is put back, then a refresh and a preview that each expect no changes, then a check that the stack's state holds no trace of the token.
   A data manager's bucket is left to the apply executor ([Set up the Synapse project](add-a-provider.md#3-set-up-the-synapse-project)).

## Ship a change

1. Branch from `dev`, and open a pull request into `dev`.

    **Result:** [`pr-check.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml) runs the pre-commit hooks and the tests ([`test.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/test.yaml)), which load every environment's config and test the Pulumi program with Pulumi's mocks.

2. Merge the pull request.

    **Result:** [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) runs the same checks, then [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml), which runs `infra/deploy.sh dev` with the `dev` environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret ([What each deploy runs](#what-each-deploy-runs)). While [`PULUMI_DEPLOY_ENABLED`](#switch-on-cis-deploy) is not `true`, it runs only the checks.

3. Open a pull request from `dev` into `prod`, and merge it.

    **Result:** [`deploy-prod.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml) runs the checks, then deploys to the prod account.

- **One deploy at a time.** One environment deploys one change at a time: a second push waits for the deploy in progress.
- **Service accounts' tokens only.** CI holds the environment's AWS role and its `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret. The AWS stack runs with the role alone. Each token reaches synapseformation only as its project's `SYNAPSE_AUTH_TOKEN`, and is never a Pulumi input, config or output ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)).
- **A data manager's project.** In the [executor design](../how-it-works/index.md#the-executor-design), a data manager's project changes only when its data manager runs an apply ([Set up the Synapse project](add-a-provider.md#3-set-up-the-synapse-project)).

## Switch on CI's deploy { #switch-on-cis-deploy }

[`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) deploys nothing until the repository variable `PULUMI_DEPLOY_ENABLED` is `true` ([GitHub's variables](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-variables)).
Set it once `dev`'s and `prod`'s accounts are prepared ([Prepare a new account](#prepare-a-new-account)), and what each account holds already is imported ([Import what an account holds already](#import-what-an-account-holds-already)).
The first deploy makes the environment's state bucket, key and stack ([What each deploy runs](#what-each-deploy-runs)).
A stack secret, such as `alarmEmail`, is in the stack's settings, `infra/Pulumi.<env>.yaml`, which CI reads only when it is committed.

## Prepare a new account

1. Create a GitHub OpenID Connect (OIDC) deploy role in the account, and name it as the `role-to-assume` of the environment's deploy workflow, such as [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml).
   Besides what the stack's other resources need, the role needs:
    - CloudFormation's change set actions on the stack `rapid-<env>-pulumi-state`, and what its bucket and key need;
    - `xray:GetTraceSegmentDestination`, and `logs:PutRetentionPolicy` on `aws/spans`;
    - what [the audit trail](#the-audit-trail) needs.
2. Create a GitHub environment named after the environment, whose OIDC subject the role trusts.
3. Add the GitHub environment's secret `SYNAPSE_SERVICE_ACCOUNT_TOKENS`: a JSON object of each [service account](../reference/glossary.md#service-account)'s Synapse user ID, as its [`service_account_id`](../reference/schemas.md#bucket.service_account_id) names it, to a [personal access token](../reference/glossary.md#personal-access-token) of that account.

    ```json
    {"3631461": "<the token of rapid-dev-infra-service>"}
    ```

    [`aws-deploy.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml) gives it to `infra/deploy.sh`, and each deploy stops when a bucket's service account has no token in it ([What each deploy runs](#what-each-deploy-runs)).
4. In the [executor design](../how-it-works/index.md#the-executor-design), which has the alarms, set [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) in the environment's config, or the stack's secret `alarmEmail` with `pulumi config set --secret alarmEmail <address>`, which keeps the address out of the public repository.
5. After the first deploy, confirm the subscription email that SNS sends to the address.

    **Result:** SNS delivers alarms to the address. Before the confirmation, SNS delivers none.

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

Each stack with a provider bucket, but a local one, since LocalStack's free edition has no CloudTrail, makes the audit bucket and its trail ([The audit trail](../how-it-works/observability.md#the-audit-trail)).
The role that deploys the stack needs, besides what its other resources need:

- **on the trail**, `cloudtrail:CreateTrail`, `cloudtrail:UpdateTrail`, `cloudtrail:PutEventSelectors`, `cloudtrail:StartLogging`, `cloudtrail:AddTags` and `cloudtrail:GetTrailStatus`, with `cloudtrail:DescribeTrails`, `cloudtrail:GetEventSelectors` and `cloudtrail:ListTags` for Pulumi's reads;
- **on the audit bucket**, `s3:PutBucketObjectLockConfiguration` and `s3:GetBucketObjectLockConfiguration`, which also let S3 make the bucket with Object Lock on.

The bucket's policy denies the deploy role, like every other principal, any write of a log file and any change to a log file's retention.

> **Warning.** In [`COMPLIANCE`](../reference/schemas.md#audit.object_lock_mode.compliance) mode, no one, the account's root user included, can delete a log file or shorten its retention until the retention ends: 7 years in `prod`.
> Every environment keeps [`GOVERNANCE`](../reference/schemas.md#audit.object_lock_mode.governance).
> Whether `prod` switches to `COMPLIANCE` is Milen's and IT's decision, not a config change to make in passing.
> Whether the data events also go to log-central (IT-5276) is IT's.

## Register the executors { #register-the-executors }

In the [executor design](../how-it-works/index.md#the-executor-design), each executor that an environment runs has, in Synapse, an OAuth client with its exchange policy, which alone holds the scopes of the runs' tokens, and a registration that names where Synapse invokes it.

1. Create the executor's [OAuth client](https://rest-docs.synapse.org/rest/org/sagebionetworks/repo/model/oauth/OAuthClient.html) in Synapse, and have it verified.
2. Put its client ID in the environment's [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors), under its `executorId`, and deploy.
3. Put its client secret in Secrets Manager as `rapid-<env>/executor/<executorId>`, by hand: it is never in config.
4. Have ACT write the client's exchange policy, `PUT /auth/v1/oauth2/client/<client ID>/exchangePolicy`, before the registration.
   Synapse registers no executor, invokes no run and exchanges no token for a client without one.
   A `PUT` that replaces a policy carries the policy's current `etag`, which `GET` on the same path returns.
   When Synapse's exchange policies first reach a Synapse stack, ACT writes one for every executor already registered there, or each run of that executor needs attention.

    | Client of | `maxScopes` | `subjectTokenLifetimeSeconds` | `accessTokenLifetimeSeconds` | `allowRefresh` | `maxDelegationLifetimeSeconds` | `allowExecutionConsent` |
    |---|---|---|---|---|---|---|
    | [`rapid-intake`](../reference/glossary.md#executor) | `view`, `download`, `modify` | 300 | 90000 | `false` | 90000 | `true` |
    | [`rapid-infra-apply`](../reference/glossary.md#executor) | `view`, `modify` | 300 | 3600 | `false` | 3600 | `true` |
    | [`cirro-qc-stub`](../reference/glossary.md#executor) | `view`, `modify` | 300 | 3600 | `false` | 3600 | `true` |

    - **Why 25 hours for `rapid-intake`.** Nothing refreshes a run's access token, so it must outlast the run: [`SYNC.run_timeout_hours`](../reference/schemas.md#sync.run_timeout_hours), at most 24 hours.
      Cleanup completes a timed-out run with the same token, so the token lasts an hour longer than the longest run.
      An apply run, at most 20 minutes, and a stub run, one invocation, need an hour at most.
    - **Why no refresh.** No executor refreshes a token, so a refresh token in the run's secret would only be one more token to leak.
    - **Why `view` and `modify`.** Reading a run, reporting its progress and completing it take `view` and `modify`, so every client's `maxScopes` holds both, though the stub reads no file.
    - **Why the policy holds the scopes.** A registration has none: a run's subject token, and the data manager's consent, take the client's `maxScopes`, so changing them asks the data manager to consent again.

5. Register the executor in Synapse, at the stack output of its front door:

    | Executor | Registered at |
    |---|---|
    | [`rapid-intake`](../reference/glossary.md#executor) | `endpointUrl`: the stack output [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |
    | [`rapid-infra-apply`](../reference/glossary.md#executor) | `endpointUrl`: the stack output [`invokeUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |
    | [`cirro-qc-stub`](../reference/glossary.md#executor) | `launchUrl`: the stack output [`cirroStubUrl`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/__main__.py) |

6. Optionally, have ACT set each registration's `traceUrlTemplate` to the run's trace in CloudWatch, `https://<region>.console.aws.amazon.com/cloudwatch/home?region=<region>#xray:traces/{xrayTraceId}`, so that Synapse links each run to its trace ([One trace per run](../how-it-works/observability.md#one-trace-per-run)).
   That the console opens a trace that X-Ray took in over OTLP at that address is still to be checked in a real account.

The apply executor is an image, which the stack builds when `rapid-infra-apply` is in [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors).
Its synapseformation is one commit, [`SYNAPSEFORMATION`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/executor.py), which `pulumi up` builds into a wheel with `git` and `pip`.
[`infra/projects.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/projects.py) runs the same commit, from [`requirements.txt`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/requirements.txt).

**Example:** the local stack's [`tools/local_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) makes both clients and their secrets in `setup`, then, as the local ACT member, writes both clients' exchange policies ([`EXCHANGE_POLICIES`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py)) and registers both executors:

```console
$ python tools/local_stack.py register
registered rapid-intake
registered cirro-qc-stub
```

The registrations' endpoints are the local Synapse's routes to LocalStack's function URLs: `http://localhost:8082/lambda-url/p3bp2rz2zox60sxahbnvhsuyul4itrbf/`, the `endpointUrl` of `rapid-intake`, and `http://localhost:8082/lambda-url/uquc2yqeotjbsic8ylbfl6xyrfeo3xvt/`, the `launchUrl` of `cirro-qc-stub`.

## Deploy from a laptop { #deploy-from-a-laptop }

[`config/aws/sandbox.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) and [`config/aws/poc.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config/aws) describe environments that CI never deploys.
Each one's [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) pins it to one account, so credentials for any other account fail the deploy.
Every deploy needs the [Pulumi CLI](https://www.pulumi.com/docs/iac/download-install/), and a deploy in the [executor design](../how-it-works/index.md#the-executor-design) also needs [Docker](https://docs.docker.com/get-started/get-docker/), which builds the Lambda bundles.

1. Make the program's environment:

    ```console
    uv venv --python 3.13 infra/.venv && uv pip install --python infra/.venv -r requirements.txt pip
    ```

2. Fill in the placeholder IDs in your working copy, and never commit them: the public repository holds none of the real ones.
   For `sandbox` they are in `config/aws/sandbox.yaml`, and for `poc` in `config/aws/poc.yaml` and `config/synapse/poc.yaml`.
3. Deploy with [`infra/deploy.sh`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh) ([What each deploy runs](#what-each-deploy-runs)), with the token of each service account that the environment names in `SYNAPSE_SERVICE_ACCOUNT_TOKENS`; `poc` names none.
   For the sandbox, your own certified user may be its service account:

    ```console
    AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}' infra/deploy.sh <env>
    ```

4. For `poc`, [register the executors](#register-the-executors), then set up each bucket's project and Upload Task as [Adding a provider in the executor design](add-a-provider.md#3-set-up-the-synapse-project) says.

## Check that no token is left

After runs, [`tools/check_no_token.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/check_no_token.py) scans the executions' histories, inputs and outputs, every log group, the spans, the run records and the Synapse half's Pulumi state for anything shaped like a token, and counts the run secrets left.
It also looks for your own token's value, from `SYNAPSE_AUTH_TOKEN` or `~/.synapseConfig`, which it compares only on your machine.

```console
AWS_PROFILE=<profile> python tools/check_no_token.py --env <env>
```

**Result:** every count is 0, and the command exits 0.
It exits 1 when a count is not 0, and 2 when no execution started in the window it checks, the last 24 hours unless `--hours` says otherwise.

**Example:** the local stack, after every run of the day:

```console
$ SYNAPSE_AUTH_TOKEN=<redacted> python tools/check_no_token.py --env local
   0  apply executions (0): history, input, output
   0  intake executions (5): history, input, output
   0  /aws/lambda/rapid-local-cirro-qc-stub (19 events)
   0  /aws/lambda/rapid-local-cleanup (24 events)
   0  /aws/lambda/rapid-local-finalize (92 events)
   0  /aws/lambda/rapid-local-invoke (24 events)
   0  /aws/lambda/rapid-local-prepare (64 events)
   0  /aws/lambda/rapid-local-resolve-storage (25 events)
   0  /aws/lambda/rapid-local-sync (202 events)
   0  /aws/lambda/customWidget-rapid-local-explorer (0 events)
   0  /aws/vendedlogs/states/rapid-local-apply (0 events)
   0  /aws/vendedlogs/states/rapid-local-intake (155 events)
   0  aws/spans (0 events)
   0  s3://rapid-local-results-000000000000/runs/ (15 objects)
   0  s3://rapid-local-pulumi-state-000000000000/synapse/ (0 objects)
   0  run secrets left
```

## Add an environment

To add a `stage` environment, for a `dev` → `stage` → `prod` flow:

1. [Prepare the stage account](#prepare-a-new-account).
2. Add `config/aws/stage.yaml`, with [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entries of its own, each with its [`service_account_id`](../reference/schemas.md#bucket.service_account_id). Bucket names are unique across S3, so each bucket gets a new name.
3. Add `config/synapse/stage.yaml`, with a project for each bucket.
4. Add `"stage"` to [`VALID_ENVS`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py) in [`src/utils.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py).
5. Add `.github/workflows/deploy-stage.yaml`, a copy of [`deploy-dev.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml) that names `stage` and the stage account's role, and a `stage` branch.
6. For a stage stack whose [`SYNAPSE.executors`](../reference/schemas.md#awsconfig.synapse.executors) registers executors, [register them](#register-the-executors).
7. Promote each change `dev` → `stage` → `prod`.
