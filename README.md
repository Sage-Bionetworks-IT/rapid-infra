# rapid-infra

This is the RAPID infra repo, where we deploy the AWS resources needed for RAPID at scale, with
[OpenTofu](https://opentofu.org/) (`infra/aws`).

RAPID data ingestion into Synapse is one of the resources deployed here. Each data provider gets
its own S3 bucket, connected to its own Synapse project. Providers upload a folder of files,
then a `sidecar.json` in it; the sidecar's arrival indexes every file in the folder into the
provider's Synapse project, as Synapse files that point at the S3 objects (no data is copied).

Providers upload with **read-write STS credentials** that Synapse issues from an empty `sts`
"shim" folder in their project ([Synapse STS](https://docs.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)),
so they need a Synapse account with edit and delete access to it (Synapse requires DELETE for
read-write STS credentials), not AWS credentials.
`tools/contribute.py` does the whole contribution in one command.

```
provider (contribute.py, STS credentials from <project>/sts)
  uploads        s3://<provider-bucket>/<folder>/...files...
  then writes    s3://<provider-bucket>/<folder>/sidecar.json   ← written LAST
  → S3 "Object Created" → EventBridge rule (*/sidecar.json, configured buckets only)
    → Step Functions  rapid-{env}-sync
        Prepare         validate the sidecar, take the bucket's Synapse project and its service
                        account's token secret (from config)
        ResolveStorage  look up the project and its (non-STS) storage location on the bucket,
                        as the service account (set up after each deploy by
                        tools/setup_synapse_projects.py, never here)
        SyncFiles       Distributed Map over every object under <folder>/
                          → sync Lambda per object, as the service account: Synapse folders for
                            the key's path, then an external S3 file handle + File entity, at
                            <project>/<folder>/... (the same path as in S3)
    → per-file results in the results bucket; a failed run emails ALARM_EMAIL
```

The skeleton follows Sage IT's
[aws-cdk-ecs-infra-template](https://github.com/Sage-Bionetworks-IT/aws-cdk-ecs-infra-template)
(config loading, CI workflows, pre-commit, dev container), without its ECS stacks.

## What it deploys

`infra/aws` is one OpenTofu root module, applied once per environment. Its state is in the
environment's state bucket, encrypted with the environment's state key (`infra/state.yaml`).

| Resources | Purpose |
|---|---|
| Each `BUCKETS` entry's bucket (`main.tf`, `modules/hardened-bucket`) | The provider's bucket: Block Public Access, owner-enforced objects, SSE-S3, versioning and TLS only, with Synapse's AWS accounts in its bucket policy, the STS session limits, `owner.txt`, CORS and `DATA_STORE_TAGS`. Its Synapse project is set up after the deploy (below) |
| The audit trail (`audit.tf`) | The CloudTrail trail `rapid-{env}-audit` of every read and write of the provider buckets' objects, in the Object Lock bucket `rapid-{env}-audit-{account}` |
| The sync pipeline (`pipeline.tf`, `modules/sync-pipeline`) | The sidecar rule and its DLQ, the state machine, the Prepare, ResolveStorage and Sync Lambdas, each service account's token secret, the results bucket and the alarms. Shared by all buckets |

Every resource is kept in AWS when config drops it (`lifecycle { destroy = false }`): a retired
provider's bucket keeps its data, hardening and `owner.txt`. Adding a bucket back after that
needs an `import` block, as `infra/aws/imports.tf` has for dev's bucket.

Adding a provider is a config change: a `BUCKETS` entry in `config/aws/{env}.yaml` and its
project in `config/synapse/{env}.yaml`.

### The provider's Synapse project

Never create a provider's Synapse project by hand: until its upload destination is set, a new
project stores uploads in Synapse's default S3 bucket, where RAPID data must not go. OpenTofu
deploys the AWS resources; the Synapse resources are declared separately, in
`config/synapse/{env}.yaml`, and set up from the deploy's outputs:

```
config/aws/dev.yaml           BUCKETS: [{bucket_name: rapid-dev-provider-example, ...}]
  → infra/deploy.sh apply dev   (writes build/dev/outputs.json, tofu output -json)
      {"provider_buckets": {"value": {"rapid-dev-provider-example":
        {"arn": "arn:aws:s3:::rapid-dev-provider-example", "service_account_id": "..."}}}}
config/synapse/dev.yaml       projects: [{name: RAPID dev provider example,
                                            bucket: $ref.BucketName.rapid-dev-provider-example}]
  → tools/setup_synapse_projects.py --template config/synapse/dev.yaml \
      --tofu-outputs build/dev/outputs.json
```

After every deploy, CI's `apply` job (`aws-deploy.yaml`) runs the script with the deploy's
outputs. For each project, idempotently, as the bucket's service account (its
`service_account_id`, the `SynapseServiceAccountId` output):

1. Finds the project by name, or creates it. Renaming it in the template makes a new project,
   so rename it in Synapse first.
2. Creates the external S3 storage location on the deployed bucket (`BucketName`) and makes it
   the project's **only** upload destination (replacing any other, including Synapse's default
   storage). Synapse checks the bucket's `owner.txt` for the service account, which is why this
   runs after the deploy.
3. Creates the empty STS "shim" folder (`sts_folder`, default `sts`), with an STS location on the
   whole bucket: contributors with edit and delete access on it get read-write STS credentials to
   upload.
4. Makes the project's sharing settings match its `acl`, the way CloudFormation makes a stack
   match its template: each team or user in it gets exactly that permission level (`view`,
   `download`, `edit`, `edit_delete` or `admin`, as in Synapse's sharing dialog), and anyone else
   (shared by hand, public access) is removed. The service account's own access is never
   changed. Share projects in the template, not in Synapse: changes made by hand are undone.
5. `apply_project_template()`: a placeholder for the rest of the project setup (teams, folder
   permissions, folder structures, schema bindings, file views, curation tasks),
   along the lines of [htan2_project_setup](https://github.com/ncihtan/htan2_project_setup).

The job summary lists each project's ID, bucket, upload location and STS folder; the log also
has each project's `contribute.py` command for its provider. A project that fails (say,
its bucket is missing from the outputs) does not stop the others; fix it and use "Re-run
failed jobs".

### Alarms

Every alarm emails `ALARM_EMAIL` (set in config; confirm the SNS subscription email once).

| Alarm | Emails when | Vanta test it satisfies |
|---|---|---|
| Failed sync | A sync execution fails, times out or is aborted | – |
| Sidecar DLQ: message count | EventBridge couldn't start a sync, so the event went to the DLQ | – |
| Sidecar DLQ: message age | That event is still in the DLQ an hour later | Messaging queue message age monitored |
| Lambda `Errors` (one per function) | A function errors (threshold: `LAMBDA_ERROR_ALARMS.errors_per_5_minutes`, default 1 in 5 minutes). Emails again when it recovers | Serverless function error rate monitored (AWS) |

Things to know when changing them:

- **Each Lambda function has its alarm** (`aws_cloudwatch_metric_alarm.function_errors`,
  `infra/aws/modules/sync-pipeline`). A new function needs one too.
- **A threshold of 1 is noisy on purpose.** A Sync error emails even if Step Functions retries
  it and the retry succeeds.
- **New SQS queue? Add an age alarm.** Vanta wants every queue to have an
  `ApproximateAgeOfOldestMessage` alarm at 5000 s or less, as `sidecar_dlq_age` is.
- **Keep each alarm a plain metric alarm** (a top-level metric name and dimensions): Vanta
  doesn't recognize a metric math alarm.

### Data classification tags

`DATA_STORE_TAGS` (`config/aws/base.yaml`) are added to every bucket, each of which holds
contributed data or the file paths that describe it, and to the audit trail. Vanta reads them to
know the bucket holds user data. S3 tag values may only use letters, digits, spaces and
`+ - = . _ : / @`.

## Configuration

Config is split by the system it configures:

- `config/aws/` (`infra/aws`): `base.yaml` is always loaded, then deep-merged with the
  environment's `config/aws/{env}.yaml` (`.yml` or `.json` also work, one file per env): the env
  file wins, nested mappings merge key by key so an env file only lists the keys it changes, and
  lists are replaced. `src/tfvars.py` validates the result against the JSON Schema
  `schema/src/AwsConfig.schema.json`, which describes every key, and renders it as the root
  module's variables. `config/aws/example.yaml` annotates a bucket's keys.
- `config/synapse/{env}.yaml` (`tools/setup_synapse_projects.py`): one project per bucket,
  referring to its bucket. `$ref.<Output>.<bucket_name>` is an output (`BucketName`,
  `BucketArn`, `SynapseServiceAccountId`) of the provider bucket with that `BUCKETS`
  `bucket_name`, resolved from the deploy's outputs. A project's `bucket` must be
  `$ref.BucketName.<bucket_name>`. A unit test checks every reference names a bucket in the AWS
  config.

```yaml
# config/aws/dev.yaml
AWS_ACCOUNT: "576802370683"          # a deploy with credentials for any other account fails
BUCKETS:
  - bucket_name: rapid-dev-provider-example  # globally unique
    service_account_id: "3631461"    # sets up the project; the sync pipeline signs in as it
    synapse_owners:                  # owner.txt; the service account is always added
      team_ids: [3627882]

# config/synapse/dev.yaml
projects:
  - name: RAPID dev provider example # Synapse project names are global
    bucket: $ref.BucketName.rapid-dev-provider-example  # the BUCKETS entry with this bucket_name
    sts_folder: sts                  # optional: the STS shim folder's name in the project
    acl:                             # optional: the project's sharing settings, exactly
      - principal_id: 3629180        # a Synapse team or user ID
        permission: edit             # view, download, edit, edit_delete or admin
```

`owner.txt` (`synapse_owners`) lists who may register a storage location on the bucket, the
service account always among them. Providers do not need to be in it: they only use the service
account's locations (Synapse uploads, STS credentials), which takes permission on the project,
not ownership of the bucket.

## Contributing data (providers)

```console
pip install -r tools/requirements.txt
export SYNAPSE_AUTH_TOKEN=<personal access token>     # or ~/.synapseConfig
python tools/contribute.py --sts-folder <sts folder synID> ./my-batch <sourceId>/<batchId>
```

`./my-batch` needs a `sidecar.json` (any JSON object). This uploads every other file under
`./my-batch`, except hidden files, to `s3://<bucket>/<sourceId>/<batchId>/…`, the
[RDDC batch location](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar),
then the sidecar last, which indexes the batch: the files appear in the project at
`<sourceId>/<batchId>/…`.

Each file is created only where no object is (`If-None-Match: *`), so an upload never replaces a
file, and a second run skips the files already in the bucket, the sidecar included. A folder
with a file named `owner.txt` fails before anything is uploaded: `owner.txt` names who may
create a Synapse storage location on the bucket.

`python tools/contribute_mock_data.py` contributes a mock FHIR dataset to the dev project this
way, under `<synapse username>/<timestamp>/`.

To upload with other tools, get the credentials yourself
(`Folder(id=<sts>).get_sts_storage_token(permission="read_write", output_format="shell")`) and
note:

- **Every write needs the `bucket-owner-full-control` ACL** (`aws s3 cp … --acl
  bucket-owner-full-control`, boto3 `ExtraArgs={"ACL": "bucket-owner-full-control"}`, rclone
  `acl = bucket-owner-full-control`). Synapse's STS policy requires it; it is a no-op on our
  buckets, which own every object (`BucketOwnerEnforced`), but writes without it are denied.
  No bucket setting can supply it.
- **Every write that creates an object needs `If-None-Match: *`** (`aws s3api put-object
  --if-none-match '*'`, boto3 `IfNoneMatch="*"`; for a multipart upload, on its completion). The
  bucket refuses a write without it, so no upload replaces an object, and S3 answers 412 where
  the key exists. Upload credentials cannot read or delete an object either.
- Credentials last 12 hours and cover the **whole bucket**: any new key can be written.
- Write the sidecar last.
- Do not upload through the Synapse website into the `sts` folder: those files would land at
  keys Synapse chooses and live in the shim, not the index.

### Why a shim

Synapse only enables STS on a folder, never a project (`400 Can only enable STS on a folder`),
only on an empty folder, and with no other storage location. Files in an STS folder cannot
be moved to a folder with another storage location. So the `sts` folder only vends
credentials, and indexed files go elsewhere in the project on a non-STS location on the same
bucket: their Synapse path is their S3 key, and curators can reorganize them freely.

## The sidecar

The sidecar is the completion sentinel, like `manifest.ttl` in sagebrain-infra: write it after
every file in the folder is uploaded.

- Its key must be `<folder>/sidecar.json` (`SYNC.sidecar_filename`). A root-level sidecar is
  ignored.
- Its content must be a JSON object. No fields are required yet; the Synapse project is taken
  from config, never from the sidecar, so a provider cannot index into another project.
- Everything under `<folder>/` is synced, including subfolders. Sidecars and folder markers are
  skipped.
- A folder is indexed once, when its sidecar arrives: the bucket refuses an upload that would
  replace an object, the sidecar included. A file with an unchanged MD5 is left alone; a changed
  file (written by another route) becomes a new version of its Synapse entity.
- Deleting from S3 does **not** delete from Synapse.

## Indexing code

`src/lambda_sync/indexer.py` is ported from
[s3-synapse-sync](https://github.com/Sage-Bionetworks/s3-synapse-sync) (Apache-2.0; attribution
in the module docstring). Only the indexing core is taken: not its S3-notification handler,
Minerva/Batch processing or HTAN-specific configuration. It uses synapseclient's object models
(`synapseclient.models`), not the client methods deprecated in 4.x; the Synapse Lambdas run with
`PYTHONWARNINGS=default::DeprecationWarning`, so any new deprecation shows up in their logs. The
module docstring lists what changed.

## Development

The repo has a [dev container](https://containers.dev/) (`.devcontainer/`) with Python and the
AWS CLI; its `./tools/setup.sh` installs OpenTofu (`.opentofu-version`) and tflint, each checked
against a pinned SHA-256, creates `.venv` and installs the pre-commit hooks. Open the folder in it
from VS Code ("Dev Containers: Open Folder in Container...") or in a GitHub Codespace. Outside it,
run `./tools/setup.sh`, or by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate   # or python3.13 -m venv .venv
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install                       # needs tofu and tflint on PATH, and tflint --init

tofu -chdir=infra/aws init -backend=false -lockfile=readonly
tofu -chdir=infra/aws test               # the root module's tests, with a mock AWS provider
python -m pytest tests/ -v               # unit tests, no Docker or AWS needed
pre-commit run --all-files
```

The OpenTofu version is pinned (`infra/aws/versions.tf`, `.opentofu-version`), as are the aws
provider and its hashes (`infra/aws/.terraform.lock.hcl`). Upgrading the provider means
`tofu -chdir=infra/aws init -upgrade` with a new version in `versions.tf`, and committing the
lock file it writes.

## Deployment

Each environment has its own AWS account and a branch of the same name; CI deploys the branch
to its account.

```
feature branch ──PR──▶ dev ──PR──▶ prod
                       │           │
              deploy-dev.yaml   deploy-prod.yaml     (aws-deploy.yaml: plan, approve, apply)
```

- Branch from `dev`, open a PR into `dev`: `pr-check.yaml` runs pre-commit (`tofu fmt` and
  tflint among it), `tofu validate`, `tofu test` and the unit tests, with no AWS credentials.
  Merging deploys the dev account.
- Promote with a `dev` → `prod` PR; merging deploys the prod account.
- A deploy plans first: the `plan` job (GitHub environment `<env>-plan`) runs
  `infra/deploy.sh plan <env>` and writes the plan to the job summary. The `apply` job (GitHub
  environment `<env>`) waits for one of the environment's required reviewers to approve it
  ("Review deployments"), then applies exactly that plan, puts each service account's token into
  its secret and sets up the Synapse projects. A plan that the state has moved past is refused;
  re-run the deploy.
- Nothing deploys until the repository variable `TOFU_DEPLOY_ENABLED` is `true`.
- Each account's OIDC deploy role comes from organizations-infra and trusts the account's GitHub
  environments.

The same two steps deploy from a laptop:

```console
export AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}'
infra/deploy.sh plan <env>          # review the plan it shows
infra/deploy.sh apply <env>
SYNAPSE_AUTH_TOKEN=<PAT> python tools/setup_synapse_projects.py \
  --template config/synapse/<env>.yaml --tofu-outputs build/<env>/outputs.json
```

### Sandbox

`config/aws/sandbox.yaml` is a personal test environment (`rapid-sandbox-*` resources) in the
DNT dev account, not RAPID's dev. It is the one environment deployed from a laptop, never by CI,
with `AWS_PROFILE=dnt-dev-admin` and the commands above; its `AWS_ACCOUNT` makes credentials for
any other account fail the deploy.

### Adding a staging environment

For a dev → stage → prod flow, e.g. to try real provider data before prod:

1. A stage AWS account and its GitHub OIDC deploy role (Sage IT)
2. `config/aws/stage.yaml` with its own `AWS_ACCOUNT` and `BUCKETS` (bucket names are global,
   so new names) and `config/synapse/stage.yaml` with their projects
3. `"stage"` in `VALID_ENVS` (`src/utils.py`)
4. The one-time setup below for `stage`
5. `.github/workflows/deploy-stage.yaml` (a copy of `deploy-dev.yaml`) and a `stage` branch
6. Promote `dev` → `stage` → `prod`

### One-time setup per environment

1. **The state bucket and key.** A maintainer deploys `infra/state.yaml` once per account, with
   that account's credentials, and again whenever the file changes; CI never deploys it:
   ```console
   aws cloudformation deploy --region us-east-1 --stack-name rapid-<env>-tofu-state \
     --template-file infra/state.yaml --parameter-overrides Environment=<env>
   ```
2. **GitHub environments.** `<env>-plan`, with the environment's branch as its only branch, and
   `<env>`, with the same branch and required reviewers (with "Prevent self-review").
3. **Synapse service accounts.** Each bucket's `service_account_id` (`config/aws/`). It is
   written to the bucket's `owner.txt`, so it can create the bucket's Synapse storage locations,
   and the sync pipeline signs in as it.
4. **Their tokens** (view, download and modify scopes), as the `SYNAPSE_SERVICE_ACCOUNT_TOKENS`
   secret of both GitHub environments: a JSON object of each token by its account's user ID. The
   `plan` job checks each token is its account's before it plans; the `apply` job puts each into
   the account's sync pipeline secret (`rapid-<env>-synapse-pat-<user ID>`) when it differs. To
   rotate one, update the GitHub secret and redeploy.
5. **The setup script's token**, the PAT of the buckets' service account, as the
   `SYNAPSE_AUTH_TOKEN` secret of the `<env>` GitHub environment.
6. **Alarm email.** Set `ALARM_EMAIL` and confirm the SNS subscription email.

### Per provider bucket

1. Add the `BUCKETS` entry (`config/aws/{env}.yaml`) and its project
   (`config/synapse/{env}.yaml`), with a name not used anywhere in Synapse, and merge; CI deploys
   the bucket, then sets up its Synapse project, including the empty `sts` shim folder.
2. Share the project with the provider only (until `apply_project_template()` does it):
   `edit_delete` access, or at least edit and delete access to its `sts` folder (Synapse refuses
   read-write STS credentials without DELETE).
3. Send the provider the `contribute.py` command the setup prints in its log, with the `sts`
   folder's ID (also in the job summary).

The pipeline never creates a project or storage location: each run's `ResolveStorage` step looks
up the bucket's project by name and its non-STS storage location on the bucket. If either is
missing (the setup failed, or has not run yet), the run fails without retrying and emails
`ALARM_EMAIL`; rerun the setup, then upload the batch again under a new location.

### Watching a sync

```console
aws --profile <profile> stepfunctions list-executions --state-machine-arn \
  arn:aws:states:us-east-1:<account>:stateMachine:rapid-<env>-sync
```

Per-file results (`created` / `updated` / `unchanged` / `skipped`, or the error) are under
`runs/` in the bucket `rapid-<env>-sync-results-<account>`. Lambda logs carry one
`{"event": "file_sync", ...}` line per file.
