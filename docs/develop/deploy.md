# Deploying

CI deploys `dev` and `prod`, each from its own branch to its own AWS account, with [`infra/deploy.sh`][deploy.sh], once the repository's deploy is switched on ([Switch on CI's deploy](#switch-on-cis-deploy)).
This page takes a change to an environment, prepares an account, deploys from a laptop, adds an environment, and gives the rules of the OpenTofu code.
[Adding a provider](add-a-provider.md) shows what one deploy makes for a provider.

## Environments { #environments }

Each environment has its own AWS account, its own [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) and its own [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate).

| Environment | Branch | Deployed by | GitHub environments |
|---|---|---|---|
| `dev` | `dev` | [`deploy-dev.yaml`][deploy-dev], on every push | `dev-plan` and `dev` |
| `prod` | `prod` | [`deploy-prod.yaml`][deploy-prod], on every push | `prod-plan` and `prod` |
| `sandbox` | none | [`infra/deploy.sh`][deploy.sh] from a laptop, never by CI ([The sandbox](#the-sandbox)) | none |

Every environment works with production Synapse, the default [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint).
An environment's state is `<env>.tfstate`, in the account's bucket `rapid-<env>-tofu-state-<account>`.
It holds the audit trail, the sync pipeline, and each bucket with its Synapse project.
The state holds Synapse IDs from its environment's stack, so an environment's [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint) stays the same.

## What each deploy runs { #what-each-deploy-runs }

CI and a laptop deploy an environment with the same script, [`infra/deploy.sh`][deploy.sh], in two commands.
Each stops first when the environment has no [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and builds the Synapse provider ([The Synapse provider](#the-synapse-provider)).
Each then puts the Lambda functions' bundles, for arm64 Linux, in `build/lambda/<env>/`:

- `sync/`, the sync functions' modules and wheels, each wheel checked against its pinned hash in [`src/lambda_sync/requirements.txt`][sync-requirements], and [`src/telemetry.py`][telemetry.py];
- `prepare/`, Prepare's modules, wheels and `src/telemetry.py`, each wheel checked against its pinned hash in [`src/lambda_prepare/requirements.txt`][prepare-requirements], and the [rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar) validator, the static build of the release that [`infra/rddc-sidecar.sh`][rddc-sidecar.sh] pins, checked against its pinned hash;
- `explorer/`, the [run explorer](../how-it-works/sync.md#the-run-explorer)'s modules, with `src/web/`, the theme and logo it inlines.

[`infra/pipeline.tf`][pipeline.tf] zips the Lambda bundles into `build/<env>/lambda/`.

`infra/deploy.sh plan <env>`:

1. `tofu plan` of [`infra/`][infra] writes `build/<env>/infra.tfplan`, and shows it. In CI, the plan also goes to the job summary.
2. The script names each sync pipeline secret that differs from its service account's token. In CI, it sets the step outputs `changes`, true when the plan changes something, and `secret_changes`, true when a secret differs.

`infra/deploy.sh apply <env>`:

1. `tofu apply` applies `build/<env>/infra.tfplan`: exactly the changes that the plan showed. When the state has moved on since the plan, OpenTofu refuses the plan, and the deploy must plan again.
2. The script puts each service account's token into the secret that the sync pipeline signs in with, `rapid-<env>-synapse-pat-<user ID>`, where the secret's value differs. It first asks Synapse whose the token is, and stops when the token is another user's.
3. A new plan must show no change, and the state must hold no token.
4. In CI, the script writes the Synapse IDs of each bucket's project and `sts` folder, the [`projects`][outputs.tf] output, to the job summary.

Each bucket's policy names the sync pipeline's roles, and S3 refuses a policy that names a role that does not exist.
The policy takes the roles' ARNs from [`module.sync_pipeline`][pipeline.tf], so OpenTofu makes it after the roles, in the same apply.

## Ship a change { #ship-a-change }

1. Branch from `dev`, and open a pull request into `dev`.

    **Result:** [`pr-check.yaml`][pr-check] runs [`test.yaml`][test.yaml], with no AWS credentials: the pre-commit hooks, `tofu fmt` and tflint among them; `tofu validate` and `tofu test` of [`infra/`][infra], with mock providers and the test config of [`infra/tests/config/`][tests-config]; and the unit tests.

2. Merge the pull request.

    **Result:** [`deploy-dev.yaml`][deploy-dev] runs the same checks, then [`aws-deploy.yaml`][aws-deploy]:

    - its `plan` job, in the GitHub environment `dev-plan`, runs `infra/deploy.sh plan dev`, and writes the plan to the job summary;
    - when the plan changes something, its `apply` job, in the GitHub environment `dev`, waits for an approval from the environment's required reviewers ("Review deployments"), then runs `infra/deploy.sh apply dev` on exactly that plan.

3. Open a pull request from `dev` into `prod`, and merge it.

    **Result:** [`deploy-prod.yaml`][deploy-prod] runs the checks, then plans and, once approved, applies to the prod account.

- **A push that changes nothing asks for no approval.** The `apply` job runs only when the plan changes something, or when a sync pipeline secret differs from its service account's token, as after a rotation.
- **One deploy at a time.** One environment deploys one push at a time: a second push waits for the deploy in progress.
- **The plan is encrypted.** OpenTofu encrypts the plan file with the environment's state key, and the workflow keeps it, with the Lambda bundles, as an artifact for 30 days, as long as an approval can wait.
- **Pinned and without credentials.** Every action is pinned by commit, and each job checks out the pushed commit without Git credentials.

## Prepare a new account { #prepare-a-new-account }

### The state bucket and key { #the-state-bucket-and-key }

[`infra/state.yaml`][state.yaml] is deployed by hand, once per account with that account's credentials, and again whenever the file changes; CI never deploys it:

```console
aws cloudformation deploy --region us-east-1 --stack-name rapid-<env>-tofu-state \
  --template-file infra/state.yaml --parameter-overrides Environment=<env>
```

The stack makes the state bucket `rapid-<env>-tofu-state-<account>` and the state key `alias/rapid-<env>-tofu-state` ([Where the state lives](../how-it-works/index.md#where-the-state-lives)).

### The deploy role

The account's GitHub OpenID Connect (OIDC) deploy role is the `role-to-assume` of the environment's deploy workflow, such as [`deploy-dev.yaml`][deploy-dev].
The role trusts the OIDC subject `repo:Sage-Bionetworks-IT/rapid-infra:environment:<GitHub environment>` of both of the environment's GitHub environments.
Each account's role comes from organizations-infra's GitHub OIDC provider template, which trusts every GitHub environment of the repository, `environment:*`.

### The GitHub environments

| GitHub environment | Deployment branch | Protection |
|---|---|---|
| `<env>-plan` | the environment's branch only | none |
| `<env>` | the environment's branch only | required reviewers, with "Prevent self-review" |

### Synapse service accounts and their tokens { #synapse-service-accounts-and-their-tokens }

Each bucket's [`service_account_id`](../reference/schemas.md#bucket.service_account_id) names its [service account](../reference/glossary.md#service-account), which [`owner.txt`](../reference/glossary.md#owner-txt) lists, so that it can create the bucket's storage locations, and which the sync pipeline signs in as.

Add the secret `SYNAPSE_SERVICE_ACCOUNT_TOKENS` to both GitHub environments, `<env>-plan` and `<env>`: a JSON object of each service account's [personal access token](../reference/glossary.md#personal-access-token), with the view, download and modify scopes, by the account's Synapse user ID.

```json
{"3631461": "<the token of rapid-dev-infra-service>"}
```

- **One Synapse provider per service account.** Each service account's provider instance gets that account's token only, and refuses it, at every plan and apply, unless Synapse says it is that account's ([`infra/providers.tf`][providers.tf]). Each bucket's project uses its service account's instance.
- **On a pipe.** [`infra/deploy.sh`][deploy.sh] gives `tofu` the tokens on a pipe, as the ephemeral variable [`synapse_tokens`][variables.tf], so no process's environment, no state and no plan file holds a token.
- **The apply job** puts each token into the account's sync pipeline secret, `rapid-<env>-synapse-pat-<user ID>`, when the two differ.
- **To rotate a token,** update `SYNAPSE_SERVICE_ACCOUNT_TOKENS` in both GitHub environments, `<env>-plan` and `<env>`, then re-run the deploy.

### Transaction Search

The first deploy in an account whose [Transaction Search](../how-it-works/sync.md#traces) was never on turns it on, then fails its last check, as X-Ray makes `aws/spans` only then.
Deploy again: the second deploy imports `aws/spans`, and keeps its spans 365 days.

### The alarm email

Set [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) in the environment's file, and confirm the SNS subscription email that the deploy sends to it ([The alarms](../how-it-works/sync.md#the-alarms)).

A deploy that changes or clears `ALARM_EMAIL` unsubscribes the address it replaces.

### Switch on CI's deploy { #switch-on-cis-deploy }

[`aws-deploy.yaml`][aws-deploy] deploys nothing until the repository variable `TOFU_DEPLOY_ENABLED` is `true` ([GitHub's variables](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-variables)).
Set it once `dev`'s and `prod`'s accounts are prepared.

## Deploy from a laptop { #deploy-from-a-laptop }

The same two commands deploy from a laptop, with [OpenTofu](https://opentofu.org/docs/intro/install/) at the version of [`.opentofu-version`][opentofu-version], the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), `jq`, curl, git, [Go](https://go.dev/doc/install) for the Synapse provider, and Python 3 with pip for the sync function's bundle:

```console
export AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}'
infra/deploy.sh plan <env>          # review the plan it shows
infra/deploy.sh apply <env>
```

The environment's [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) pins it to one account, so credentials for any other account fail the plan.
A laptop deploys an environment only while no other deploy of it runs, CI's included: OpenTofu's state lock covers each `tofu` command, not the tokens that `infra/deploy.sh` puts into their secrets after the apply.

### The sandbox { #the-sandbox }

[`config/aws/sandbox.yaml`][sandbox] is a personal test environment, with `rapid-sandbox-*` resources, in the AWS account that its `AWS_ACCOUNT` names, with the profile `dnt-dev-admin`.
CI never deploys it.

1. Deploy [`infra/state.yaml`][state.yaml] in the account with `Environment=sandbox` ([The state bucket and key](#the-state-bucket-and-key)).
2. Make a [personal access token][pat] for the test. Your own certified user may be the sandbox's service account, as `service_account_id` in your working copy.
3. Deploy with `AWS_PROFILE=dnt-dev-admin` and that token, with the commands above.
4. After the test, delete the token's secret, then revoke the token in Synapse:

    ```console
    aws secretsmanager delete-secret --force-delete-without-recovery \
      --secret-id rapid-sandbox-synapse-pat-<user ID>
    ```

    Without a recovery window, a later sandbox deploy can make the secret again.

## Add an environment

To add a `stage` environment, for a `dev` → `stage` → `prod` flow:

1. [Prepare the stage account](#prepare-a-new-account), with its own deploy role and GitHub environments `stage-plan` and `stage`.
2. Add `config/aws/stage.yaml`, with its own [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) and [`BUCKETS`](../reference/schemas.md#awsconfig.buckets) entries, each with its [`service_account_id`](../reference/schemas.md#bucket.service_account_id). Bucket names are unique across S3, so each bucket gets a new name.
3. Add `config/synapse/stage.yaml`, with a project for each bucket.
4. Add a run for `stage` to [`infra/tests/config.tftest.hcl`][config-tests], a copy of `dev_config_passes`, so the pull request's checks check its config.
5. Add `.github/workflows/deploy-stage.yaml`, a copy of [`deploy-dev.yaml`][deploy-dev] that names `stage` and the stage account's role, and a `stage` branch.
6. Promote each change `dev` → `stage` → `prod`.

## The OpenTofu code { #the-opentofu-code }

### Every resource is kept when config drops it { #every-resource-is-kept-when-config-drops-it }

Every resource block of [`infra/`][infra] has `lifecycle { destroy = false }`: when config drops the resource, OpenTofu forgets it, and AWS or Synapse keeps it as it is.
Each bucket's sidecar rules, their targets and its parameter ([`modules/sync-pipeline`][sync-pipeline]) are exceptions: a dropped bucket destroys them, so its sidecars start no run.
The alarm email's subscription is the other: a changed or cleared `ALARM_EMAIL` destroys it, so the address it replaces gets no more alarms.
[`tests/unit/test_tofu.py`][test_tofu.py] fails on any other resource block without it, and checks that the plan of a dropped bucket destroys only those resources.

- **Every retained resource is a resource block of this repository's own.** A module call's `lifecycle` block takes only `enabled`, so no module call can keep its resources. Each retained resource is a `resource` block in [`infra/`][infra] or in a local module under [`infra/modules/`][modules].
- **A community module suits only resources that may be destroyed with config.** Its resources have no `destroy = false` of their own, so a config change can destroy them.
- **A replacement forgets the old resource.** A change that AWS can make only by replacing a resource plans to forget the old one, then make a new one.

### Drop a service account's last bucket { #drop-a-service-accounts-last-bucket }

Each service account has its own Synapse provider instance while config has a bucket of that account ([`infra/providers.tf`][providers.tf]).
OpenTofu needs that instance to forget the bucket's resources, so a plan that drops the account's last bucket fails with `Provider instance not present`.
Take the bucket's resources out of the state first, with the deploy's AWS credentials, then deploy:

```console
export AWS_PROFILE=<profile> TF_VAR_env=<env>
eval "$(infra/synapse-provider.sh build/providers)"
tofu -chdir=infra init -reconfigure -lockfile=readonly
tofu -chdir=infra state rm 'module.provider_bucket["<bucket_name>"]'
```

[`tofu state rm`](https://opentofu.org/docs/cli/commands/state/rm/) forgets every resource of the bucket's module, and AWS and Synapse keep each one as it is.
The deploy then destroys the bucket's sidecar rules, targets and parameter, as for any dropped bucket.

### Add a retained resource back { #add-a-retained-resource-back }

A plan that adds back a resource that OpenTofu forgot plans to make it again, and the apply fails while AWS still holds it.
An [`import` block](https://opentofu.org/docs/language/import/) adopts the resource that AWS holds into the state, and does nothing once the resource is in the state.

- **A retired bucket and its Synapse project** need an `import` block for each resource of `module.provider_bucket["<bucket_name>"]` that AWS or Synapse still holds. The plan lists each resource that it would make. The deploy makes the bucket's sidecar rules, targets and parameter again.
- **A bucket made outside this repository.** Add the bucket's name to the list of the `import` block in [`infra/buckets.tf`][buckets.tf], which imports `module.provider_bucket["<bucket_name>"].module.provider_bucket.aws_s3_bucket.this`, as it does for dev's bucket, `rapid-dev-provider-example`. The apply sets the bucket's other settings again.
- **The audit trail and the sync pipeline, after the environment's last bucket was dropped.** Both are retained with fixed names, so adding a bucket back also needs an `import` block for each resource of `aws_cloudtrail.audit`, `module.audit_bucket`, the audit bucket's lock and lifecycle, and `module.sync_pipeline`. The plan lists each resource that it would make.

```hcl
import {
  to = module.audit_bucket[0].aws_s3_bucket.this
  id = "rapid-<env>-audit-<account>"
}
```

### OpenTofu's version

[`infra/versions.tf`][versions.tf] requires OpenTofu 1.13 (`~> 1.13.0`), and [`.opentofu-version`][opentofu-version] pins the release that CI, the dev container and [`tools/setup.sh`][setup.sh] install.

- **1.12** is the first version with `lifecycle { destroy = false }`.
- **1.13** is the first in which `tofu plan -out` saves a plan that replaces a retained resource, which 1.12 refuses with `invalid change action ForgetThenCreate` ([OpenTofu 1.13's changelog](https://github.com/opentofu/opentofu/blob/v1.13.0/CHANGELOG.md)).

Every deploy saves its plan with `-out`, so 1.13 is the floor.

### The aws provider

[`infra/versions.tf`][versions.tf] pins the `hashicorp/aws` provider's version, and [`infra/.terraform.lock.hcl`][lock] its hashes.
To upgrade it, set the new version in `infra/versions.tf`, run `tofu -chdir=infra init -upgrade` with the Synapse provider's mirror ([The Synapse provider](#the-synapse-provider)), and commit the lock file that it writes.

### The Synapse provider { #the-synapse-provider }

[terraform-provider-synapse][provider] has no registry release, so [`infra/synapse-provider.sh`][synapse-provider.sh] builds it with Go, from its repository at a pinned commit, into a filesystem mirror:

```console
eval "$(infra/synapse-provider.sh build/providers)"   # exports TF_CLI_CONFIG_FILE
```

- **Go.** The build needs git and Go 1.21 or later, which fetches the pinned toolchain, Go 1.25.8 (`GOTOOLCHAIN`), checked against Go's checksum database.
- **Locked.** [`infra/.terraform.lock.hcl`][lock] pins the build's hash for `linux_amd64`, `linux_arm64`, `darwin_arm64` and `darwin_amd64`, so `tofu init -lockfile=readonly` refuses any other binary. A build of the same commit with the same Go toolchain is the same, byte for byte.
- **Other platforms.** `GOOS` and `GOARCH` build the provider for another platform, as a new hash in the lock file needs.

[aws-deploy]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml
[buckets.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/buckets.tf
[config-tests]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/tests/config.tftest.hcl
[deploy-dev]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml
[deploy-prod]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml
[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[infra]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra
[lock]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/.terraform.lock.hcl
[modules]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/modules
[opentofu-version]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.opentofu-version
[outputs.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/outputs.tf
[pat]: https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)
[pipeline.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/pipeline.tf
[rddc-sidecar.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/rddc-sidecar.sh
[pr-check]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml
[provider]: https://github.com/Sage-Bionetworks/terraform-provider-synapse
[providers.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/providers.tf
[sandbox]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/sandbox.yaml
[setup.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup.sh
[state.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml
[sync-pipeline]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/modules/sync-pipeline/main.tf
[sync-requirements]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_sync/requirements.txt
[prepare-requirements]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/lambda_prepare/requirements.txt
[telemetry.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/telemetry.py
[synapse-provider.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/synapse-provider.sh
[test.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/test.yaml
[test_tofu.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tests/unit/test_tofu.py
[tests-config]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/tests/config
[variables.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/variables.tf
[versions.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/versions.tf
