# Deploying

CI deploys `dev` and `prod`, each from its own branch to its own AWS account, with [`infra/deploy.sh`][deploy.sh], once the repository's deploy is switched on ([Switch on CI's deploy](#switch-on-cis-deploy)).
This page takes a change to an environment, prepares an account, deploys from a laptop, adds an environment, and gives the rules of the OpenTofu code.
[Adding a provider](add-a-provider.md) shows what one deploy makes for a provider.

## Environments { #environments }

Each environment is one of [`VALID_ENVS`][utils.py], with its own AWS account, its own [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig) and its own [`config/synapse/<env>.yaml`](../reference/schemas.md#synapsetemplate).

| Environment | Branch | Deployed by | GitHub environments |
|---|---|---|---|
| `dev` | `dev` | [`deploy-dev.yaml`][deploy-dev], on every push | `dev-plan` and `dev` |
| `prod` | `prod` | [`deploy-prod.yaml`][deploy-prod], on every push | `prod-plan` and `prod` |
| `sandbox` | none | [`infra/deploy.sh`][deploy.sh] from a laptop, never by CI ([The sandbox](#the-sandbox)) | none |

Every environment works with production Synapse, the default [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint).
An environment's state is in the account's bucket `rapid-<env>-tofu-state-<account>`: the audit trail's and the sync pipeline's under the key `aws/<env>.tfstate`, and each bucket's and its Synapse project's under `bucket/<env>-<bucket_name>.tfstate`.
A bucket's state holds Synapse IDs from its environment's stack, so an environment's [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint) stays the same.

## What each deploy runs { #what-each-deploy-runs }

CI and a laptop deploy an environment with the same script, [`infra/deploy.sh`][deploy.sh], in two commands.
Each stops first when the environment has no [`config/aws/<env>.yaml`](../reference/schemas.md#awsconfig), and builds the Synapse provider ([The Synapse provider](#the-synapse-provider)).

`infra/deploy.sh plan <env>`:

1. [`src/tfvars.py`][tfvars.py] loads and checks the config, and writes `build/<env>/`: the variables of [`infra/aws`][infra-aws], and the sync pipeline's Lambda bundles.
2. [`src/tokens.py`][tokens.py] checks that `SYNAPSE_SERVICE_ACCOUNT_TOKENS` holds each bucket's service account's own token, before anything changes.
3. `tofu plan` of [`infra/aws`][infra-aws] writes `build/<env>/aws.tfplan`, and shows it. In CI, the plan also goes to the job summary.
4. [`src/projects.py`][projects.py] plans each bucket's root module, [`infra/bucket`][infra-bucket], into `build/<env>/buckets/`, with the bucket's service account's token, and shows each plan that changes something.

`infra/deploy.sh apply <env>`:

1. `tofu apply` applies `build/<env>/aws.tfplan`: exactly the changes that the plan showed. When the state has moved on since the plan, OpenTofu refuses the plan, and the deploy must plan again.
2. The script puts each service account's token into the secret that the sync pipeline signs in with, `rapid-<env>-synapse-pat-<user ID>`, where the secret's value differs.
3. A new plan of [`infra/aws`][infra-aws] must show no change.
4. [`src/projects.py`][projects.py] applies each bucket's plan that changes something, with the bucket's service account's token, then checks that a new plan shows no change and that the bucket's state holds no token. The buckets come after `infra/aws`: each bucket's policy names the sync pipeline's roles, and S3 refuses a policy that names a role that does not exist.

A bucket whose plan or apply fails holds back no other: the deploy plans or applies every bucket, then fails, naming each bucket that failed.
A bucket's state that holds its token stops the deploy at once.

## Ship a change { #ship-a-change }

1. Branch from `dev`, and open a pull request into `dev`.

    **Result:** [`pr-check.yaml`][pr-check] runs [`test.yaml`][test.yaml], with no AWS credentials: the pre-commit hooks, `tofu fmt` and tflint among them; `tofu validate` and `tofu test` of each root module, with mock providers; and the unit tests.

2. Merge the pull request.

    **Result:** [`deploy-dev.yaml`][deploy-dev] runs the same checks, then [`aws-deploy.yaml`][aws-deploy]:

    - its `plan` job, in the GitHub environment `dev-plan`, runs `infra/deploy.sh plan dev`, and writes each plan to the job summary;
    - when a plan changes something, its `apply` job, in the GitHub environment `dev`, waits for an approval from the environment's required reviewers ("Review deployments"), then runs `infra/deploy.sh apply dev` on exactly those plans.

3. Open a pull request from `dev` into `prod`, and merge it.

    **Result:** [`deploy-prod.yaml`][deploy-prod] runs the checks, then plans and, once approved, applies to the prod account.

- **A push that changes nothing asks for no approval.** The `apply` job runs only when a plan changes something, or when a sync pipeline secret differs from its service account's token, as after a rotation.
- **One deploy at a time.** One environment deploys one push at a time: a second push waits for the deploy in progress.
- **The plans are encrypted.** OpenTofu encrypts each plan file with the environment's state key, and the workflow keeps the plan files as an artifact for a week, as long as an approval can wait.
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

- **The plan job** checks that each token is its account's, then plans each bucket's project with its account's token.
- **The apply job** applies each project with its account's token, and puts each token into the account's sync pipeline secret, `rapid-<env>-synapse-pat-<user ID>`, when the two differ.
- **To rotate a token,** update `SYNAPSE_SERVICE_ACCOUNT_TOKENS` in both GitHub environments, `<env>-plan` and `<env>`, then re-run the deploy.

### The alarm email

Set [`ALARM_EMAIL`](../reference/schemas.md#awsconfig.alarm_email) in the environment's file, and confirm the SNS subscription email that the deploy sends to it ([The alarms](../how-it-works/sync.md#the-alarms)).

### Switch on CI's deploy { #switch-on-cis-deploy }

[`aws-deploy.yaml`][aws-deploy] deploys nothing until the repository variable `TOFU_DEPLOY_ENABLED` is `true` ([GitHub's variables](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-variables)).
Set it once `dev`'s and `prod`'s accounts are prepared.

## Deploy from a laptop { #deploy-from-a-laptop }

The same two commands deploy from a laptop, with [OpenTofu](https://opentofu.org/docs/intro/install/) at the version of [`.opentofu-version`][opentofu-version], the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), `jq`, git, [Go](https://go.dev/doc/install) for the Synapse provider, and Python 3.13 with [`requirements.txt`][requirements.txt]:

```console
export AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}'
infra/deploy.sh plan <env>          # review the plans it shows
infra/deploy.sh apply <env>
```

The environment's [`AWS_ACCOUNT`](../reference/schemas.md#awsconfig.aws_account) pins it to one account, so credentials for any other account fail the plan.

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
4. Add `"stage"` to [`VALID_ENVS`][utils.py] in [`src/utils.py`][utils.py].
5. Add `.github/workflows/deploy-stage.yaml`, a copy of [`deploy-dev.yaml`][deploy-dev] that names `stage` and the stage account's role, and a `stage` branch.
6. Promote each change `dev` → `stage` → `prod`.

## The OpenTofu code { #the-opentofu-code }

### Every resource is kept when config drops it { #every-resource-is-kept-when-config-drops-it }

Every resource block of [`infra/`][infra] has `lifecycle { destroy = false }`: when config drops the resource, OpenTofu forgets it, and AWS or Synapse keeps it as it is.
Each bucket's sidecar rule, its target and its parameter ([`modules/sync-pipeline`][sync-pipeline]) are the only exceptions: a dropped bucket destroys them, so its sidecars start no run.
[`tests/unit/test_tofu.py`][test_tofu.py] fails on any other resource block without it, and checks that the plan of a dropped bucket destroys only those three.

- **Every retained resource is a resource block of this repository's own.** A module call's `lifecycle` block takes only `enabled`, so no module call can keep its resources. Each retained resource is a `resource` block in a root module or in a local module under [`infra/aws/modules/`][modules].
- **A community module suits only resources that may be destroyed with config.** Its resources have no `destroy = false` of their own, so a config change can destroy them.
- **A replacement forgets the old resource.** A change that AWS can make only by replacing a resource plans to forget the old one, then make a new one.

### Add a retained resource back { #add-a-retained-resource-back }

A plan that adds back a resource that OpenTofu forgot plans to make it again, and the apply fails while AWS still holds it.
An [`import` block](https://opentofu.org/docs/language/import/) adopts the resource that AWS holds into the state, and does nothing once the resource is in the state.

- **A retired bucket and its Synapse project** need no import: the bucket's state still holds every resource, and the next plan uses it again. The deploy makes the bucket's sidecar rule, target and parameter again.
- **A bucket made outside this repository.** Add the bucket's name to the list in [`infra/bucket/imports.tf`][imports.tf], which imports `module.provider_bucket.aws_s3_bucket.this`, as it does for dev's bucket, `rapid-dev-provider-example`. The apply sets the bucket's other settings again.
- **The audit trail and the sync pipeline, after the environment's last bucket was dropped.** Both are retained with fixed names, so adding a bucket back also needs an `import` block for each resource of `aws_cloudtrail.audit`, `module.audit_bucket`, the audit bucket's lock and lifecycle, and `module.sync_pipeline`. The plan lists each resource that it would make.

```hcl
import {
  to = module.audit_bucket[0].aws_s3_bucket.this
  id = "rapid-<env>-audit-<account>"
}
```

### OpenTofu's version

Each root module's `versions.tf` requires OpenTofu 1.13 (`~> 1.13.0`), and [`.opentofu-version`][opentofu-version] pins the release that CI, the dev container and [`tools/setup.sh`][setup.sh] install.

- **1.12** is the first version with `lifecycle { destroy = false }`.
- **1.13** is the first in which `tofu plan -out` saves a plan that replaces a retained resource, which 1.12 refuses with `invalid change action ForgetThenCreate` ([OpenTofu 1.13's changelog](https://github.com/opentofu/opentofu/blob/v1.13.0/CHANGELOG.md)).

Every deploy saves its plan with `-out`, so 1.13 is the floor.

### The aws provider

[`infra/aws/versions.tf`][aws-versions] and [`infra/bucket/versions.tf`][bucket-versions] pin the `hashicorp/aws` provider's version, and each root's `.terraform.lock.hcl` its hashes.
To upgrade it, set the new version in both `versions.tf` files, run `tofu -chdir=<root> init -upgrade` in each root, and commit the lock files that it writes.

### The Synapse provider { #the-synapse-provider }

[terraform-provider-synapse][provider] has no registry release, so [`infra/synapse-provider.sh`][synapse-provider.sh] builds it with Go, from its repository at a pinned commit, into a filesystem mirror:

```console
eval "$(infra/synapse-provider.sh build/providers)"   # exports TF_CLI_CONFIG_FILE
```

- **Go.** The build needs git and Go 1.21 or later, which fetches the pinned toolchain, Go 1.25.8 (`GOTOOLCHAIN`), checked against Go's checksum database.
- **Locked.** [`infra/bucket/.terraform.lock.hcl`][bucket-lock] pins the build's hash for `linux_amd64`, `linux_arm64` and `darwin_arm64`, so `tofu init -lockfile=readonly` refuses any other binary. A build of the same commit with the same Go toolchain is the same, byte for byte.
- **Other platforms.** `GOOS` and `GOARCH` build the provider for another platform, as a new hash in the lock file needs.

[aws-deploy]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/aws-deploy.yaml
[aws-lock]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/.terraform.lock.hcl
[aws-versions]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/versions.tf
[bucket-versions]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/bucket/versions.tf
[deploy-dev]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-dev.yaml
[deploy-prod]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/deploy-prod.yaml
[deploy.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/deploy.sh
[imports.tf]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/bucket/imports.tf
[infra]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra
[infra-aws]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/aws
[infra-bucket]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/bucket
[modules]: https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/infra/aws/modules
[opentofu-version]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.opentofu-version
[pat]: https://help.synapse.org/docs/Managing-Your-Account.2055405596.html#ManagingYourAccount-PersonalAccessTokens(PATs)
[pr-check]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/pr-check.yaml
[projects.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/projects.py
[provider]: https://github.com/Sage-Bionetworks/terraform-provider-synapse
[requirements.txt]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/requirements.txt
[sandbox]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/config/aws/sandbox.yaml
[setup.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/setup.sh
[state.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/state.yaml
[bucket-lock]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/bucket/.terraform.lock.hcl
[sync-pipeline]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/aws/modules/sync-pipeline/main.tf
[synapse-provider.sh]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/synapse-provider.sh
[test.yaml]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/.github/workflows/test.yaml
[test_tofu.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tests/unit/test_tofu.py
[tfvars.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/tfvars.py
[tokens.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/tokens.py
[utils.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/utils.py
