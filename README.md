# rapid-infra

This is the RAPID infra repo, where we deploy the AWS resources needed for RAPID at scale, with
the AWS CDK (Python).

RAPID data ingestion into Synapse is one of the resources deployed here. Each data provider gets
its own S3 bucket, connected to its own Synapse project. Providers upload a folder of files,
then a sidecar into the same folder (any file whose name ends in `_sidecar.json`). The
sidecar's arrival indexes every file in the folder into the provider's Synapse project, as
Synapse files that point at the S3 objects (no data is copied).

Providers upload with **read-write STS credentials** (AWS Security Token Service), not AWS
account credentials. Synapse issues them from an empty `sts` "shim" folder in the provider's
project ([Synapse STS](https://docs.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)),
to each principal that the project's `sts_acl` gives `edit_delete` on that folder; Synapse
requires DELETE for read-write STS credentials ([Access](#access)).
`tools/contribute.py` does the whole contribution in one command.

```
provider (contribute.py, STS credentials from <project>/sts)
  uploads        s3://<provider-bucket>/<folder>/...files...
  then writes    s3://<provider-bucket>/<folder>/<name>_sidecar.json   ← written LAST
  → S3 "Object Created" → EventBridge rule (*_sidecar.json, configured buckets only)
    → Step Functions  the rapid-{env}-pipeline stack's state machine
        Prepare         take the folder's lock (BatchBusy if another run holds it), check the
                        sidecar and the folder, write the receipt; the bucket's Synapse project
                        and service account come from config
        ResolveStorage  look up the project, its (non-STS) storage location on the bucket and
                        its intake-reports folder (set up after each deploy by
                        tools/setup_synapse_projects.py, never by the pipeline), and make the
                        run's provenance activity
        WaitForSubmitter
                        wait up to SYNC.submitter_wait_seconds for CloudTrail's record of who
                        uploaded the sidecar, else go on without it
        SyncFiles       Distributed Map over the files to register (not for a rejected batch),
                        SYNC.files_per_batch files per Map batch
                          → one Sync Lambda invocation per Map batch, for each file: Synapse
                            folders for the key's path, then an external S3 file handle + File
                            entity, at <project>/<folder>/... (the same path as in S3), with
                            the sidecar's MD5, the size S3 lists, the sidecar's content type
                            and the file's annotations (no object is read)
        Finalize        collect each file's result, publish the run's report to Synapse (a
                        RecordSet in <project>/intake-reports), message the run's outcome to
                        the project's notify lists, delete each provenance activity that no
                        file is linked to (the run's own, or an earlier run's that this run's
                        updates left empty), release the lock
    → receipts and per-file results in the results bucket; a failed execution emails ALARM_EMAIL
```

The skeleton follows Sage IT's
[aws-cdk-ecs-infra-template](https://github.com/Sage-Bionetworks-IT/aws-cdk-ecs-infra-template)
(config loading, CI workflows, pre-commit, dev container), without its ECS stacks.

AWS CDK projects need each account
[bootstrapped](https://docs.aws.amazon.com/cdk/v2/guide/getting_started.html#getting_started_bootstrap)
before deployment; every account in the AWS Organization is bootstrapped when it is created.

## Stacks

| Stack | Purpose |
|---|---|
| `rapid-{env}-bucket-{bucket_name}` | One per `BUCKETS` entry: the provider's bucket, with Synapse's AWS account in its bucket policy (which narrows Synapse STS sessions, [Access](#access)), `owner.txt`, CORS, EventBridge notifications and `DATA_STORE_TAGS`. The bucket is retained when the stack is deleted. Its Synapse project is set up after the deploy ([The provider's Synapse project](#the-providers-synapse-project)) |
| `rapid-{env}-pipeline` | One stack, shared by all buckets: the sidecar rule, state machine, Prepare, ResolveStorage, WaitForSubmitter, Sync and Finalize Lambdas, a Synapse personal access token (PAT) secret per service account, results bucket, the sidecar trail (CloudTrail) with its log bucket and the uploader recorder, alarms, the [dashboard](#dashboard) with its run explorer Lambda, and, with `TELEMETRY.enabled`, Transaction Search ([Telemetry](#telemetry)) |

Adding a provider is a config change: a `BUCKETS` entry in `config/aws/{env}.yaml` and its
project in `config/synapse/{env}.yaml`.

### The provider's Synapse project

Never create a provider's Synapse project by hand: until its upload destination is set, a new
project stores uploads in Synapse's default S3 bucket, where RAPID data must not go. The CDK app
deploys the AWS resources; the Synapse resources are declared separately, in
`config/synapse/{env}.yaml`, and set up from the deploy's outputs, the way a Terraform resource
would take another's output:

```
config/aws/dev.yaml           BUCKETS: [{bucket_name: rapid-dev-provider-example, ...}]
  → cdk deploy --all --outputs-file cdk-outputs.json
      {"rapid-dev-bucket-rapid-dev-provider-example":
        {"BucketName": "rapid-dev-provider-example", "SynapseServiceAccountId": "..."}}
config/synapse/dev.yaml       projects: [{name: RAPID dev provider example,
                                            bucket: $ref.BucketName.rapid-dev-provider-example}]
  → tools/setup_synapse_projects.py --template config/synapse/dev.yaml --cdk-outputs cdk-outputs.json
```

After every deploy, CI's `synapse-setup` job (`aws-deploy.yaml`) runs the script with the deploy
job's outputs (an artifact; the job needs no AWS credentials). The script works on each project
idempotently, logged in as its bucket's service account (the bucket stack's
`SynapseServiceAccountId` output), which must be certified. Before it changes anything, it
checks in Synapse that each of the project's `team_ids` is a team (`POST /teamList`), that each
of its `user_ids` is a user (`GET /userGroupHeaders/batch`), and that the service account may
message each `notify` team (`canSendEmail`). Then, for each project, the script:

1. Finds the project by name, or creates it. Renaming it in the template makes a new project,
   so rename it in Synapse first.
2. Creates the external S3 storage location on the deployed bucket (`BucketName`) and makes it
   the project's **only** upload destination (replacing any other, including Synapse's default
   storage). Synapse checks that the bucket's `owner.txt` lists the service account, and the
   deploy writes that file, so the script runs after the deploy.
3. Creates the empty STS "shim" folder (`sts_folder`, default `sts`) and makes the folder's
   sharing settings match the project's `sts_acl` exactly; the folder keeps its own settings and
   does not inherit the project's. The script then gives the folder an STS location on the
   whole bucket. Each principal that `sts_acl` gives `edit_delete` can get read-write STS
   credentials to upload; with no `sts_acl`, only the service account can get them.
4. Creates the `intake-reports` folder at the project root, where every batch's
   [report](#the-report) goes. The folder is kept apart from the data folders. The pipeline
   finds the folder by name and never creates it. With a `report_acl`, the folder gets its own
   sharing settings: the project's `project_acl` and `report_acl` together, a principal in both
   at the higher level. Without one, the folder has the project's, and any of its own are removed.
5. Makes the project's sharing settings match its `project_acl`, the way CloudFormation makes a
   stack match its template. Each team or user in the `project_acl` gets exactly its permission
   level (`view`, `download`, `edit`, `edit_delete` or `admin`, as in Synapse's sharing
   dialog), and anyone else (shared by hand, public access) is removed. The service account's
   own access is never changed. Share projects in the template, not in Synapse: changes made by
   hand are undone.

The job summary lists each project's ID, bucket, upload location, STS folder, the STS folder's
sharing and `intake-reports` folder. The log also has each sharing change. A project that fails
(say, its bucket stack is missing from the outputs) does not stop the others; fix the cause,
then use "Re-run failed jobs".

### Access

- Projects are created only by the setup script, never by hand
  ([The provider's Synapse project](#the-providers-synapse-project)). A project of the
  template's name that the service account did not create is neither set up nor indexed into.
- `view` on the project (`project_acl`) shows its files' metadata and its reports' names. Opening
  or downloading a report takes `download`, from the project's `project_acl` or its `report_acl`,
  which shares the `intake-reports` folder and not the files.
- Upload credentials come only from the `sts` folder, whose sharing settings are its own: the
  project's `sts_acl` and the service account. Only the principals in `sts_acl` get upload
  (read-write STS) credentials, which Synapse issues only with `edit_delete`; with no `sts_acl`,
  only the service account does.
- Synapse issues upload credentials for the whole bucket, with read, list, write and delete. So
  the bucket policy gives Synapse STS sessions (Synapse's AWS account, `aws:userid` `*:sts-*`)
  only what uploading needs: `DenyStsRead` denies them `s3:GetObject*` on every object. All of
  Synapse's account is denied `s3:PutObject*` and `s3:DeleteObject*` on every key ending in
  `owner.txt` (`DenySynapseOwnerFileWrite`: Synapse never needs to write or delete an
  `owner.txt`; the deploy writes the root one).
- STS sessions cannot delete or replace an object. `DenyStsDelete` denies them
  `s3:DeleteObject*`. `DenyStsOverwrite` denies them any write that creates an object
  (`PutObject`, `CompleteMultipartUpload`, `CopyObject`) without `If-None-Match: *`, with which
  S3 refuses a key that exists (412). A sidecar is exempt, so that the same sidecar can be sent
  again to resume its batch; Prepare rejects a sidecar whose bytes differ from its first
  version's.
- Provider buckets are versioned, so S3 keeps every version of every object.

### Alarms

Every alarm emails `ALARM_EMAIL` (set in config; confirm the SNS subscription email once).

| Alarm | Emails when | Vanta test it satisfies |
|---|---|---|
| Failed sync | A run (a state machine execution) fails, times out or is aborted. The email is JSON: `runId` (the execution's name, which the dashboard's run explorer lists), `time` (when it stopped), `status`, `error`, `cause` (for a `FAILED` run, the cause Finalize gives; see [Dashboard](#dashboard)), `input` (the sidecar's S3 event) and a `console` link to the execution | – |
| Failure email not sent | EventBridge could not send a failed run's email (`FailedInvocations` of its rule) | – |
| Sidecar DLQ: message count | EventBridge couldn't start a run, so the sidecar's event went to the sidecar dead-letter queue (DLQ) | – |
| Sidecar DLQ: message age | A sidecar's event is still in the sidecar DLQ an hour later | Messaging queue message age monitored |
| Submitter DLQ: message age | A sidecar's CloudTrail event could not be recorded, and is still in its DLQ an hour later (the recorder Lambda's `Errors` alarm emails at once) | Messaging queue message age monitored |
| Lambda `Errors` (one per function) | A function errors (threshold: `LAMBDA_ERROR_ALARMS.errors_per_5_minutes`, default 1 in 5 minutes). Lambda counts an error at its invocation's start, so each alarm evaluates enough 5-minute periods to cover its function's timeout. The alarm emails again when the function recovers | Serverless function error rate monitored (AWS) |

When changing the alarms, keep in mind:

- **Lambda alarms are automatic.** `LambdaErrorAlarms` (`src/alarms.py`, applied in `app.py`)
  adds an `Errors` alarm to every Lambda function in every stack, including functions CDK
  creates for you. A new function needs no code change.
- **A threshold of 1 is noisy on purpose.** A Sync Lambda error sends an email even when Step
  Functions retries the invocation and the retry succeeds.
- **New SQS queue? Add an age alarm.** Call `dlq_age_alarm()` (`src/alarms.py`). Vanta wants
  every queue to have an `ApproximateAgeOfOldestMessage` alarm at 5000 s or less.
- **Don't add a `label` to an alarm's metric.** CDK then writes the alarm as a metric math
  alarm, which Vanta doesn't recognize.
- The alarms' SNS topic lives in the pipeline stack. Bucket stacks import the topic, but the
  pipeline stack doesn't depend on them, so bucket stacks can still be added and removed freely.

### Data classification tags

`DATA_STORE_TAGS` (`config/aws/base.yaml`) are added to each provider bucket and to no other
resource. Vanta reads them to know the bucket holds user data. S3 tag values may only use
letters, digits, spaces and `+ - = . _ : / @`.

## Configuration

Config is split by the system it configures:

- `config/aws/` configures the CDK app. `base.yaml` is always loaded, then deep-merged with the
  environment's `config/aws/{env}.yaml` (`.yml` or `.json` also work, one file per env). In the
  merge, the env file wins, nested mappings merge key by key so an env file only lists the keys
  it changes, and lists are replaced. Synth validates the result against its schema, `AwsConfig`
  ([Configuration reference](#configuration-reference)), and fails on a bad value, an unknown
  key or a duplicate bucket name.
- `config/synapse/{env}.yaml` configures `tools/setup_synapse_projects.py`: one project per
  bucket, each referring to its bucket's stack. `$ref.<Output>.<bucket_name>` is a CloudFormation
  output (`BucketName`, `BucketArn`, `SynapseServiceAccountId`) of the stack of that `BUCKETS`
  `bucket_name`, resolved from the deploy's outputs. A project's `bucket` must be
  `$ref.BucketName.<bucket_name>`. Synth and the setup script validate the file against its
  schema, `SynapseTemplate`. A unit test checks every reference names a bucket in the AWS config.

[Adding a provider](docs/reference/schemas.md#adding-a-provider) shows a provider's annotated entry in
each file. Its sources are `config/aws/example.yaml` and `config/synapse/example.yaml`, which a
unit test loads the same way synth and the setup script load config.

Every field that names Synapse principals takes `team_ids` and `user_ids` (either may be left
out). A team ID and a user ID look alike, so each field states the kind, and the
setup script checks the kind in Synapse before it changes anything. Synth rejects an ID that a
project lists as both a team and a user, an ID under two levels of one `project_acl`, `sts_acl` or `report_acl`, and `notify` lists
of more than 50 distinct IDs. The setup script creates no teams: a team's ID goes in the template once the team
exists.

`owner.txt` (`synapse_owners`) lists the principals that may register a storage location on the
bucket; the bucket's service account is always among them. Uploads use only the service
account's storage locations (Synapse uploads, STS credentials). Those need permission on the
project, not a place in `owner.txt`, so `synapse_owners` need not list the providers.

`SYNC` in `config/aws/base.yaml` sizes the pipeline. `prepare_memory_mb` (2048),
`sync_memory_mb` (1024) and `finalize_memory_mb` (2048) are the Prepare, Sync and Finalize
Lambdas' memory (128 to 10240 MB). `run_timeout_hours` (24, at most 8760) is how long a run
may take before the state machine times it out. A batch that outgrows these settings fails or
times out; raise them in config and deploy.

Each bucket names its Synapse service account (`service_account_id`). The pipeline logs in as
that account for the bucket, and the setup script creates the bucket's project and storage
locations as that account, since only a storage location's creator can index files into it. One
account can serve any number of buckets, and there can be many accounts.

### Configuration reference

[`docs/reference/schemas.md`](docs/reference/schemas.md) describes every config key, and every
object the pipeline writes, in a table per object. Its source is `schema/src/`, a JSON Schema
(draft-07) per object, which synth validates the configs against (`src/config_schema.py`). From
them, `tools/make_schema_docs.py` writes `docs/reference/schemas.md`,
`schema/rapid-config.schema.json` (one draft-07 document) and `schema/openapi.json` (OpenAPI 3.1
components). Each config file's first line points a YAML editor, such as VS Code with the Red Hat
YAML extension, at its root in `schema/rapid-config.schema.json`. An env file under `config/aws/`
uses `AwsEnvConfig`: AwsConfig with no mapping's key required, since synth merges the file over
`base.yaml`. A unit test fails when the generated files are stale, so after editing a schema:

```console
python tools/make_schema_docs.py
```

[Zensical](https://zensical.org/) builds the GitHub Pages site from `docs/` (`mkdocs.yml`), in
Synapse's colors (`docs/stylesheets/synapse.css`): pages for contributors, for changing the
config and deploying, and on how intake works, and the generated reference above. A unit test
builds it with `--strict`, which fails on a broken link or anchor. To preview it, run `python -m zensical serve`.

To publish the site: in the repository's settings, set Pages' source to GitHub Actions, then add
the repository variable `PAGES_ENABLED` = `true` (Secrets and variables → Actions → Variables).
`pages.yaml` then builds and publishes it on every push to `dev`, at
[sage-bionetworks-it.github.io/rapid-infra](https://sage-bionetworks-it.github.io/rapid-infra/).

## Contributing data (providers)

```console
curl -O https://raw.githubusercontent.com/Sage-Bionetworks-IT/rapid-infra/dev/tools/contribute.py
pip install synapseclient boto3
export SYNAPSE_AUTH_TOKEN=<personal access token>     # or log in with ~/.synapseConfig
python contribute.py --sts-folder <sts folder synID> ./my-batch
```

`./my-batch` needs exactly one `*_sidecar.json`, at its top level. The sidecar is a JSON object
whose `url` is the folder to upload to, `s3://<bucket>/<folder>/`: a folder (not the bucket
root) of the bucket that the `sts` folder's credentials cover. `contribute.py` uploads every
other file under `./my-batch` to `s3://<bucket>/<folder>/…`, then the sidecar last, under its
own name. The sidecar's arrival indexes the folder, and the files appear in the project at
`<folder>/…`.

`python tools/contribute_mock_data.py` contributes a mock FHIR dataset to the dev project with
`contribute.py`, under `<sourceId>/<timestamp>/`.

To upload with other tools, get the credentials yourself
(`Folder(id=<sts>).get_sts_storage_token(permission="read_write", output_format="shell")`) and
note:

- **Every write needs the `bucket-owner-full-control` ACL** (`aws s3 cp … --acl
  bucket-owner-full-control`, boto3 `ACL="bucket-owner-full-control"`). Synapse's STS policy
  requires it; it is a no-op on our buckets, which own every object (`BucketOwnerEnforced`),
  but writes without it are denied. No bucket setting can supply it.
- **Every write of a file needs `If-None-Match: *`** (boto3 `put_object(…, IfNoneMatch="*")`,
  or `complete_multipart_upload(…, IfNoneMatch="*")` for a multipart upload), with which S3
  refuses a key that exists (412); a write without it is denied. boto3's `upload_file` cannot
  send it. AWS CLI v2's `aws s3 cp … --no-overwrite` sends it, and skips a key that exists
  without saying so. The sidecar is the one key that may be written without it.
- Credentials last 12 hours and cover the **whole bucket**: they create any key but an
  `owner.txt`, only where no object is, and delete nothing. They cannot read any object
  ([Access](#access)).
- Write the sidecar last.
- Do not upload through the Synapse website into the `sts` folder: those files would land at
  keys Synapse chooses and live in the shim, not the index.

### Why a shim

Synapse only enables STS on a folder, never a project (`400 Can only enable STS on a folder`),
only on an empty folder, and with no other storage location. Files in an STS folder cannot
be moved to a folder with another storage location. So the `sts` folder only vends
credentials, and indexed files go elsewhere in the project on a non-STS location on the same
bucket: their Synapse path is their S3 key, and they can be reorganized freely in Synapse.

## The sidecar

The sidecar is the batch's contract, an
[RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html) of version
`0.1.0`. It is also the batch's completion sentinel, like `manifest.ttl` in sagebrain-infra, so
write it after every file in the folder is uploaded.

- Its key ends in `_sidecar.json`, and its folder is the batch: `<sourceId>/<batchId>/`, the
  RDDC batch location, so each `batchId` has one folder within the source. The folder is
  mirrored into the project, so every segment of its path must be able to name a Synapse
  folder.
- The Prepare step's role can read only keys that end in `_sidecar.json` (`s3:GetObject`).
  Prepare lists the folder for sizes, and never reads a data file.
- The Synapse project is taken from config, never from the sidecar, so a provider cannot index
  into another project.
- An accepted batch registers each file that has no finding ([Checks](#checks)), in subfolders
  too, with the sidecar's `md5` and the size S3 lists. No data file is read: the sync Lambda has
  no permission on the provider buckets, and the MD5 is never verified.
- Re-uploading the sidecar starts a new run of the batch, which compares each file with its
  current Synapse file:
  - A file whose Synapse file has the same MD5, size, content type and annotations is left
    alone (`unchanged`, no write).
  - A file with another MD5 or size becomes a new version of its Synapse entity
    (`new version`).
  - A file with another content type gets a new file handle without a new version
    (`metadata updated`).
  - A file with other annotations gets the sidecar's annotations without a new version
    (`annotations updated`).
  - A file whose Synapse file has no provenance activity is linked to the run's activity
    (`provenance linked`).
  - A file not yet in Synapse is `created`.

  The sidecar's values replace the pipeline's annotations on every file it lists. A run that
  fails partway keeps the files it registered, and uploading the same sidecar again finishes
  the batch.
- Deleting from S3 does **not** delete from Synapse.

### Checks

Prepare runs every check and records every issue it finds in the run's receipt,
`runs/<runId>/receipt.json` in the results bucket (kept for `SYNC.runs_retention_days` days,
default 365). The receipt has one row for the sidecar and one for each file. The batch is
**rejected**, and no file is synced, when:

- the sidecar is not a JSON object;
- the sidecar is at the bucket's root, or a segment of its folder cannot name a Synapse folder;
- another `*_sidecar.json` is in the folder or below it;
- `conformsTo` does not name exactly one RDDC sidecar version, or the version is not `0.1.0`;
- `interaction` is present and is not `add`;
- `url` is not `s3://<bucket>/<folder>/`, or the folder is not `<sourceId>/<batchId>/`, the
  RDDC batch location;
- `sourceId` or `contributorId` is not the bucket's `source_id` or `contributor_id`;
- `batchId` is not a valid ID, or cannot be in a Synapse name;
- a `contentUrl` is a sidecar, or has a segment that cannot name a Synapse file or folder;
- the RDDC model's validator finds an error in the sidecar ([The validator](#the-validator)):
  its JSON Schema, or a model rule such as unique `@id`s and `contentUrl`s, references that
  resolve, a non-empty subjects table, every inferred value confirmed, and
  `directIdentifiersRemoved` unless `synthetic`. Its warnings reject nothing.

Each file (a `cr:FileObject`'s `contentUrl`, compared with the latest version of each object
under the folder) gets a row. Only a file without a finding is listed for registering, in
`runs/<runId>/items.json`:

| Status | Meaning |
|---|---|
| `MISSING` | The file is in the sidecar, not in S3 |
| `SIZE_MISMATCH` | The file has an S3 size other than its `contentSize`, or a `contentSize` that is not `<n> B` |
| `CHECKSUM_MISSING` | The file has no `md5`, or one that is not 32 lowercase hex digits (MD5s are never verified) |
| `UNEXPECTED` | The file is in S3, not in the sidecar (or is another sidecar) |

Each listed file's row gets its result from the Map: `REGISTERED` (`created`, `new version`,
`metadata updated`, `annotations updated`, `provenance linked` or `unchanged`) or `ERROR` with
the reason. A file with no result from the Map (its Map batch or the whole Map never ran) is
`ERROR` `not processed`. Finalize then publishes the run's [report](#the-report), and gives
the run its outcome.

### The report

Every run whose `ResolveStorage` succeeds writes a report to the project, rejected and
failed runs too. Finalize logs in as the bucket's service account and stores the report's CSV
as a new version of the batch's RecordSet, `intake-report <sourceId> <batchId>` in
`intake-reports`. Each batch has one RecordSet, with a version for each run whose CSV differs
from the latest version (a run with the same report adds none). The CSV is uploaded to
Synapse's own storage (storage location 1), never to the provider bucket.
The RecordSet's records are keyed by `batchId` and `relativePath`. A batch whose sidecar is
rejected (it cannot be read, its `url` is not its own folder, or any other [check](#checks)
fails) gets a RecordSet named after its folder, not its `batchId`: `_` and the folder with each `/` as `_` (`_root` for the bucket's
root). Such a batch never writes another batch's report, so a rejected sidecar uploaded over a
registered batch leaves that batch's report as it was.

The report has one row per file in the sidecar, in S3 or under the batch's Synapse folder, plus
the sidecar's own row when the batch is rejected or its uploader is unknown. The report's
columns, in order, are:

`batchId`, `relativePath` (relative to the batch folder), `status`, `expectedSize` (the
sidecar's `contentSize`), `observedSize` (S3's), `expectedMd5`, `checksumVerification` (always
`UNVERIFIED`), `missingMetadata`, `s3VersionId`, `fileHandleId`, `entityId` (`syn<id>.<version>`),
`message`, then one column per [annotation](#synapse-metadata) key a row has, sorted. In a
cell, a list is JSON (`["a", "b"]`), a boolean is `true` or `false`, and a missing value is
empty.

| Status | Meaning |
|---|---|
| `REGISTERED` | The row is a file registered in Synapse; its `message` is `created`, `new version`, `metadata updated`, `annotations updated`, `provenance linked` or `unchanged` |
| `MISSING`, `SIZE_MISMATCH`, `CHECKSUM_MISSING`, `UNEXPECTED` | The row is a file that Prepare did not list for registering ([Checks](#checks)) |
| `METADATA_MISSING` | The row is the sidecar's own row when no `submittedBy` is known |
| `ERROR` | The row is the sidecar's own row of a rejected batch (every issue in `message`), a file not registered because the batch was rejected, or a file that failed to index or got no result from the Map |
| `ORPHANED` | The row is a file under the batch's Synapse folder that is in neither the sidecar nor S3. The pipeline does not delete the file |

A run's outcome is `SUCCEEDED` (every row `REGISTERED`), `SUCCEEDED_WITH_FINDINGS` (a rejected
sidecar or any other status; the execution succeeds) or `FAILED` (a step failed, a file is
`ERROR` in a batch that was not rejected, or the report could not be published; the execution
fails and emails `ALARM_EMAIL`). A run whose `ResolveStorage` failed has no project, so it
writes no report. Finalize releases the batch's lock whatever happens while publishing.

Every run that reaches Finalize, rejected and failed runs too, also records its outcome in
`runs/<runId>/outcome.json` in the results bucket
([`RunOutcome`](docs/reference/schemas.md#runoutcome)). The dashboard's [run explorer](#run-explorer)
reads this file. It holds:

- the outcome, and a `FAILED` run's cause;
- whether the batch was rejected;
- the rows exactly as the report has them, each with an `error` that holds a failed file's
  exception type and message (the report's `message` has only the type,
  `indexing failed (<type>)`);
- the batch, its folder, the sidecar's key and the run ID (the row at the sidecar's key is the
  sidecar's own, not a data file's);
- what the run published: the RecordSet and its version, and the batch's Synapse folder (null
  when there is none; the whole field is null when the run published nothing);
- the run's provenance activity;
- `submittedBy`, and how it was decided (`submitter`): a Synapse upload session, other
  credentials, no CloudTrail record in time, or not checked for a rejected batch.

For a rejected batch, the run writes only its report (the new RecordSet version) and sends
only its message.

### Notifications

Each run that has a report sends one Synapse message (which Synapse delivers by email) to the
project's `notify` lists for its outcome, once to each principal; every member of a listed team
gets the message.

| Outcome | Lists |
|---|---|
| `SUCCEEDED` | `success` |
| `SUCCEEDED_WITH_FINDINGS`, a rejected batch included | `contributors`, `failure` and `success`: uploading a missing file and then the same sidecar again, or the corrected batch with a new `batchId`, starts a new run |
| `FAILED` | `failure`: uploading the same sidecar again, once the cause is fixed, starts a run that finishes the batch |

The message's subject is `RAPID intake: <outcome>` (`succeeded`, `succeeded with findings`,
`failed`). Its body has one notice line, the RecordSet's link and `Run ID: <run ID>` (the Step
Functions execution name), never a path or a finding. No message is sent when the lists are
empty. A Synapse message goes to at most 50 recipients, counted before a team is expanded into
its members, so config validation rejects a project whose lists hold more than 50 distinct IDs
together. A team that the service account may not message (the account lacks `SEND_MESSAGE`
on the team) would be skipped, so the setup script checks each notify team's `canSendEmail` for
the service account before it changes anything. Synapse also allows 10 messages a minute from
one sender: a throttled message is retried for up to 2 minutes, then the run is `FAILED` (its
report is already stored).

### Synapse metadata

Each registered file's Synapse file handle gets `contentType` = the file's `encodingFormat`,
`contentMd5` = `md5` and `contentSize` = the size S3 lists. The file gets the following
annotations, the same as its row's annotations in the receipt; a key with no value is left out.

| Annotation | From | Files |
|---|---|---|
| `modality` | the file's class (`rddc_classes.json`; not a sidecar field) | all |
| `rddcFileId` | the file's `@id` | all |
| `rddcClass` | `additionalType` without `rddc:` | all |
| `fileSetId` | the `@id` of each file set the file is a member of: its `hasPart` lists the file, or its `includes` globs match the file's `contentUrl` and no `excludes` glob does; a list when several | file set members |
| `conformsTo` | the `conformsTo` of each file set the file is a member of (see `fileSetId`) | file set members |
| each field of the file's class that holds a string, number, boolean or list of strings, under its own name: `recordCount`, `resourceType`, `measurementTechnique`, `referenceGenome`, ... | the file's field, as the pinned schema defines it, including any field that a newly copied schema version adds | when given |
| `ext.<namespace>.<key>` | each `additionalProperty` extension `ext:<namespace>:<key>`; a list when the file gives it more than once | when given |
| `directIdentifiersRemoved`, `synthetic`, `containsDates`, `containsSubStateGeography`, `containsFreeText`, `containsBiometricIdentifiers` | sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `true` for `contains*` and `false` for the other two (the values that claim less) | all |
| `sourceId`, `batchId`, `contributorId` | the batch's | all |
| `sidecarId` | the sidecar's `@id` | all |
| `sidecarVersion` | the sidecar version (`0.1.0`) | all |
| `submittedBy` | the Synapse user who uploaded the sidecar ([Who uploaded the sidecar](#who-uploaded-the-sidecar-submittedby)), when known, set once: a file keeps the first one it gets | all |

The pipeline does not copy a file's `subjectIds`, `description`, objects (`wasDerivedFrom`,
`identifier`, ...) or file handle fields (`contentUrl`, `md5`, `sha256`, ...), or the sidecar's
own fields (`contributorContact`, `subjects`, ...). Only the pipeline's keys are compared and
replaced: the run context's `annotationKeys`, the run-level keys (`sourceId` to `submittedBy`)
and every key under `ext.`, except that a file keeps the `submittedBy` it has. An annotation
added to a file in Synapse is kept. A new sensitivity
flag needs its default, the value that claims less, in `receipt._UNKNOWN_SENSITIVITY`; a unit
test fails until the flag has one.

### Provenance

Each run that is not rejected has one Synapse provenance activity, `intake <sourceId>
<batchId>`. The activity used the sidecar's URL, `https://<bucket>.s3.amazonaws.com/<key>`
(Synapse rejects `s3://`), named with the sidecar's `sidecarId`, with `?versionId=` the S3
version the run read. So a sidecar sent again later, even a rejected one,
does not change what an earlier run's activity points at.
Each file the run writes (`created`, `new version`, `metadata updated`, `annotations updated`)
is linked to the activity as its current version's `generatedBy`, without a new version. So is
a file whose current version has no activity (`provenance linked`, e.g. after a link failed).
An `unchanged` file keeps the activity it had. A new run of the same sidecar (e.g. after a
failed run) gets its own activity, and reads each file's state from Synapse, not from an
earlier run. Finalize deletes the run's activity when no file is linked to it, as after a run
whose every file is `unchanged`. Finalize also deletes an earlier run's activity once this
run's annotation or metadata updates have moved the last file off it.

### Who uploaded the sidecar (`submittedBy`)

The S3 event that starts a run names no user, so the pipeline stack has a CloudTrail trail that
records who wrote each sidecar. The trail records only the S3 data events of writes
(`PutObject`, `CompleteMultipartUpload`) of keys ending in `_sidecar.json`, in any bucket of
the account and region; an EventBridge rule then keeps only the configured buckets. The trail
records no management events and no other object, so it costs next to nothing: CloudTrail
bills $0.10 per 100,000 data events, one per sidecar upload. The trail's logs, with log file
validation, are in a private, retained bucket with S3-managed encryption (SSE-S3; the
`SidecarTrailBucketName` output) and expire after `SYNC.trail_retention_days` (365).

For each sidecar write event, a recorder Lambda writes
`submitters/<bucket>/<key>/<request ID>.json` in the results bucket. The record holds the
Synapse user ID from the Synapse STS session's name (`sts-<user ID>-<entity ID>`), or no user
for a write with other credentials. Before the Map, `WaitForSubmitter` waits up to
`SYNC.submitter_wait_seconds` (300; at most 840) for the record of the upload that started the
run (the same S3 request ID); CloudTrail usually delivers within 5 minutes. A file keeps the
first `submittedBy` it gets: a run gives it the run's uploader only if it has none, so whoever
sends the same sidecar again, e.g. to resume the batch, does not replace the batch's uploader.
When no user is known, the run goes on, and the files it registers get no `submittedBy` from it.
The sidecar's row is `METADATA_MISSING`, with `submittedBy` in its `missingMetadata`. The row's message gives the cause: a record that names no user means
the sidecar was "not uploaded with Synapse STS credentials"; no record by then means
"CloudTrail's record of the upload did not arrive in time".

To tell whether `SYNC.submitter_wait_seconds` is long enough: the recorder's
`submitter_recorded` log line has `lagSeconds`, how long after the upload CloudTrail delivered
its record, and WaitForSubmitter's `submitter_found` line has `waitedSeconds` and `known`. A run
whose uploader is unknown has `submitter_unknown` (no record in time) or `submitter_found` with
`known` false (the upload did not use Synapse STS credentials).

### One sync per batch

Prepare takes a lock on the folder (`locks/<bucket>/<folder>/lock.json` in the results bucket,
written only if absent) before it reads the sidecar. While a run holds the lock, a run started by
another sidecar upload to that folder ends at once as `BatchBusy`, a successful execution that
does nothing. Upload the sidecar again once the first run has finished. Finalize releases the
lock at the end of every execution it runs in, failed ones included. A lock whose execution died
without Finalize (timed out, aborted, out of memory) is taken over by the next upload, once
Step Functions says that execution is not running. Prepare's `batch_busy` log line names the
lock's holder by its run ID, and a takeover is logged as `lock_taken_over`, with the earlier
holder.

### The validator

Prepare runs the RDDC model's own validator,
[rddc-sidecar](https://github.com/Sage-Bionetworks/rddc-sidecar), on every sidecar
(`rddc-sidecar validate --no-data`), the same tool contributors draft and check their sidecars
with. It runs at the one commit that `SHA` in `src/rddc_sidecar.py` pins, and that commit
supplies everything else the pipeline takes from the RDDC model:

- the sidecar JSON Schema it bundles, from which Prepare reads each file class's fields;
- the class table (each file class's modality and sensitivity), built from the rddc-model
  `data.yaml` it bundles;
- its fixture batches, from which the tests generate real sidecars.

Nothing of the model is copied into this repo. Prepare accepts only sidecars of the bundled
schema's own version, and each run's `receipt.json` records the commit (`rddcSidecarSha`) and
its rddc-model release (`rddcModelRef`).

The commit is fetched once with git, into `~/.cache/rapid-infra/rddc-sidecar/<sha>/`. Git
checks every object against its ID, and the fetch fails unless the commit is on the
`develop` branch. The validator is built once for each target with Docker, in the
cargo-zigbuild image that `_BUILDER` pins by digest, and a build is used only if its sha256 is
the one `BINARY_SHA256` pins for its target. Deploying builds it for the Prepare Lambda
(`aarch64-unknown-linux-musl`), and the integration tests build it for the host:

```console
python -m src.rddc_sidecar [--target aarch64-unknown-linux-musl]
```

To move to another commit, set `SHA` in `src/rddc_sidecar.py`, then run the command above with
`--target aarch64-unknown-linux-musl` and with `--target x86_64-unknown-linux-musl`. Each build
fails and names its digest until `BINARY_SHA256` has it.

### Test batches

```console
python tools/make_fixtures.py --bucket <bucket> --source-id <source_id> \
    --contributor-id <contributor_id> --out ./fixtures [--files 10000]
```

`tools/make_fixtures.py` writes synthetic batches: valid ones, changed ones, and one for each
rejection and each file finding. It also writes `./fixtures/EXPECTED.md`, which says how to
upload each batch and what its report should show. `--files N` adds a batch of N files.

## Limits

| Limit | Value | |
|---|---|---|
| File size | 5 TB | S3's object limit. No file is read, so a file's size does not slow its indexing |
| Run time | `SYNC.run_timeout_hours` (24) | the state machine's timeout. Uploading the same sidecar again starts a run that finishes the batch |
| Notification recipients | 50 distinct team or user IDs per project | Synapse's limit per message, a team counting as one; config validation enforces it |
| Messages | 10 a minute from one sender | Synapse's limit; a throttled message is retried for up to 2 minutes |
| `submittedBy` wait | `SYNC.submitter_wait_seconds` (300, at most 840) | how long a run waits for CloudTrail's record of who uploaded the sidecar |

Each limit is AWS's, Synapse's or a config value. A batch that outgrows Prepare's or Finalize's
memory, or the run's time, fails or times out; raise those in config
([Configuration](#configuration)).

## Indexing code

`src/lambda_sync/indexer.py` is ported from
[s3-synapse-sync](https://github.com/Sage-Bionetworks/s3-synapse-sync) (Apache-2.0; attribution
in the module docstring). Only the indexing core is ported, without s3-synapse-sync's
S3-notification handler, Minerva/Batch processing or HTAN-specific configuration; the module
makes no S3 call. It uses synapseclient's object models (`synapseclient.models`), not the client
methods deprecated in 4.x. The Synapse Lambdas run with
`PYTHONWARNINGS=default::DeprecationWarning`, so any new deprecation shows up in their logs. The
module docstring lists what differs from s3-synapse-sync.

## Development

The repo has a [dev container](https://containers.dev/) (`.devcontainer/`) with Python, Node,
the AWS CLI, the CDK CLI and Docker; open the folder in it from VS Code ("Dev Containers: Open
Folder in Container...") or in a GitHub Codespace. The tests need a Linux host, since the
validator they run is a Linux binary: on another OS, run them in the dev container. Outside
it, `./tools/setup.sh` installs the CDK CLI, creates `.venv` and installs the pre-commit hooks.
To do the same by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate   # or python3.13 -m venv .venv
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install

python -m pytest tests/ -v               # no AWS; the first run builds the validator with Docker
python -m pytest tests/ -m "not integration"   # no Docker: leaves out the tests that run the validator
cdk synth --context env=dev              # needs Docker: bundles the Lambdas for arm64
pre-commit run --all-files
```

The CDK CLI must be at least as new as `aws-cdk-lib` in `requirements.txt`
(`npx aws-cdk@latest synth ...` works if a global install is older).

## Deployment

Each environment has its own AWS account and a branch of the same name; CI deploys the branch
to its account, and nobody deploys from a laptop.

```
feature branch ──PR──▶ dev ──PR──▶ prod
                       │           │
              deploy-dev.yaml   deploy-prod.yaml     (cdk deploy --all)
```

- Branch from `dev`, open a PR into `dev`: `pr-check.yaml` runs tests, pre-commit and a synth
  of the dev environment. Merging deploys the dev account.
- Promote with a `dev` → `prod` PR; merging deploys the prod account (`deploy-prod.yaml`
  runs the tests and a prod synth before deploying).
- Each account's OIDC (OpenID Connect) deploy role comes from organizations-infra. The deploy
  job runs in the GitHub environment of the same name, so its OIDC token's subject is
  `repo:<org>/<repo>:environment:<env>`. Each account must be CDK-bootstrapped.
- Since every stack deploys at once, ordering constraints between stacks need separate PRs,
  each deployed before the next merges.

### Sandbox

`config/aws/sandbox.yaml` is a personal test environment (`rapid-sandbox-*` stacks) in the DPE prod
account, not RAPID's prod. It is the one environment deployed from a laptop, never by CI, and
its `AWS_ACCOUNT` pins it to that account, so credentials for any other account fail the deploy:

```console
cdk deploy --context env=sandbox --all --profile dpe-prod-admin --outputs-file cdk-outputs.json
SYNAPSE_AUTH_TOKEN_3489192=<PAT> python tools/setup_synapse_projects.py \
  --template config/synapse/sandbox.yaml --cdk-outputs cdk-outputs.json
aws --profile dpe-prod-admin --region us-east-1 secretsmanager put-secret-value \
  --secret-id rapid-sandbox-pipeline/synapse-pat/3489192 --secret-string '<PAT>'
```

Set one `SYNAPSE_AUTH_TOKEN_<id>` and put one `rapid-sandbox-pipeline/synapse-pat/<id>` secret
for each service account in `BUCKETS`.

### Adding a staging environment

For a dev → stage → prod flow, e.g. to try real provider data before prod:

1. Get a stage AWS account and its GitHub OIDC deploy role from organizations-infra.
2. Add `config/aws/stage.yaml` with its own `BUCKETS` (bucket names are global, so new names)
   and `config/synapse/stage.yaml` with their projects.
3. Add `"stage"` to `VALID_ENVS` (`src/utils.py`).
4. Add `.github/workflows/deploy-stage.yaml` (a copy of `deploy-dev.yaml`) and a `stage` branch.
5. Promote `dev` → `stage` → `prod`.

### One-time setup per environment

1. **Alarm email.** Set `ALARM_EMAIL` and confirm the SNS subscription email.

### Per service account

1. **Create the Synapse user and certify it.** An uncertified user can create the project, but
   not the `sts` folder or any file.
2. **Store its personal access token (PAT).** Create a PAT with the view, download and modify
   scopes, and store it as the `SYNAPSE_AUTH_TOKEN_<id>` secret of the environment's GitHub
   environment (`dev`, `prod`), where `<id>` is the account's Synapse user ID. The
   `synapse-setup` job logs in with the PAT for the account's buckets' projects. Every deploy
   copies the PAT into the pipeline's secret for that account
   (`<stack prefix>-pipeline/synapse-pat/<id>`) when the two differ. To rotate the PAT, update
   the GitHub secret and redeploy.

### Per provider bucket

1. Add the `BUCKETS` entry (`config/aws/{env}.yaml`) with its `service_account_id`, an
   existing account or a new one set up as in [Per service account](#per-service-account). Add
   its project (`config/synapse/{env}.yaml`) with a name not used anywhere in Synapse, and
   merge. CI deploys the bucket stack, then sets up its Synapse project, including the empty
   `sts` shim folder.
2. List the provider's uploaders in the project's `project_acl` with `view`, in its `report_acl` with
   `download` and in its `sts_acl` with `edit_delete` (Synapse refuses read-write STS
   credentials without DELETE). Synapse issues upload credentials only to the principals in
   `sts_acl`.
3. Each contributor needs the `sts` folder's ID, which the job summary lists, and the bucket's
   `bucket_name`, `source_id` and `contributor_id`
   ([Your values](docs/contribute/index.md#your-values)).

The pipeline never creates a project, storage location or folder of reports: each execution's
`ResolveStorage` step looks up the bucket's project by name, its non-STS storage location on the
bucket and its `intake-reports` folder. If any is missing (the setup job failed, or has not run
yet), the execution fails without retrying and emails `ALARM_EMAIL`; rerun the setup job, then
re-upload the sidecar.

### Watching a sync

```console
aws --profile <profile> stepfunctions list-executions --state-machine-arn \
  $(aws --profile <profile> cloudformation describe-stacks --stack-name rapid-dev-pipeline \
    --query "Stacks[0].Outputs[?OutputKey=='SyncStateMachineArn'].OutputValue" --output text)
```

Each run's receipt, items and outcome (`runs/<runId>/`) and the Map's per-file results
(`runs/<runId>/map/`: each file's status and message, as in [Checks](#checks)) are in the
`ResultsBucketName` output bucket. Lambda logs carry one `{"event": "file_sync", ...}` line per
file.

Each sync Lambda invocation indexes one Map batch of `SYNC.files_per_batch` files
(`config/aws/base.yaml`, default 25; 1 gives one file per invocation), and up to
`SYNC.max_concurrency` invocations (default 20) run at once. Both are config values: tune them
from a sandbox measurement of a large batch, with no code change.

### Dashboard

The pipeline stack's CloudWatch dashboard (`src/dashboard.py`) is named for the stack,
`<PROJECT_NAME>-<env>-pipeline`. It shows every run together, then the run explorer for one
run, in three sections:

- **Runs** shows:
  - the executions started, succeeded, failed, aborted and timed out;
  - runs by outcome, and the longest run;
  - the stack's alarms, with each Lambda's `Errors` alarm;
  - **Recent runs**, with each run's time, batch, outcome (with how many Map batches failed),
    data files by status and the sidecar's own row's status (`9998 REGISTERED 2 ERROR`,
    `3 REGISTERED + sidecar METADATA_MISSING`), seconds and run ID;
  - **Failed, aborted and timed-out runs**, including those that never reached Finalize, with
    each run's time, outcome, error, run ID and cause;
  - files indexed per minute;
  - data files by status, summed over the runs in each period of the graph;
  - each Task and Map state's count, p50, p95 and longest seconds over all runs (a Map batch's
    `SyncFile` too), slowest first.
- **Lambdas, Synapse and queues** shows:
  - each Lambda's invocations, errors, longest duration and throttles;
  - each Lambda's cold starts, average init duration, p95 and longest duration, highest memory
    use (% of its memory) and timeouts, from its `REPORT` log lines;
  - the Sync function's concurrency against `SYNC.max_concurrency`, which limits each run's
    Map, so runs at the same time add up;
  - Synapse's HTTP status codes (requests, 429s and 5xx, from synapseclient's `HTTP Request:`
    log lines);
  - WaitForSubmitter's duration, which is how long runs waited for their uploader's CloudTrail
    record;
  - both DLQs' depth and oldest message, with each EventBridge rule's failed invocations.
- **One run** holds the [run explorer](#run-explorer).

#### Run explorer

The run explorer is a CloudWatch custom widget: its Lambda, `customWidget-<stack>-explorer`
(`src/lambda_explorer/`), returns the widget's HTML. CloudWatch runs no script in a widget, so
each link is a `cwdb-action` call to the same Lambda with the next level's parameters. Each
column, label and badge has its help in a tooltip, from the field's or value's `title` and
`description` in [the schema](docs/reference/schemas.md), and a **?** shows more on hover. Allow the
widget to run once (CloudWatch asks before it runs any custom widget). The explorer has three
levels:

1. **All runs** lists the runs in the dashboard's time range (at most 2000), newest first, and
   filters them by batch folder, `batchId` or outcome. Each run's row has:
   - when the run started, its batch folder and its `batchId`;
   - its outcome as a colored badge or, for a run that never reached Finalize, the execution's
     status (running, busy, aborted, timed out);
   - its data files registered, with findings and with errors, and `+ sidecar` beside the count
     that the sidecar's own row's finding belongs to (that row is not counted as a file);
   - its duration;
   - its uploader (`known`, `other credentials`, `unknown` when no CloudTrail record came in
     time, or `not checked`);
   - its run ID, which opens the run.

   The list is Step Functions' executions. Each run's details come from its `run_finalized` log
   line or, until that line reaches Logs Insights, from its `outcome.json`. A run that has
   neither yet, because it is in progress or its log lines are still being delivered (which can
   take a few minutes), shows `details pending`. With a filter set, such a run is listed under
   **Details pending** rather than left out.
2. **One run** shows the run's outcome and a one-line reason (its cause,
   `rejected: <first issue>`, or
   `with findings: 3 MISSING, 1 UNEXPECTED, the sidecar's METADATA_MISSING`). While the
   run is in progress and for 5 minutes after it stops, the page also shows
   `Logs still arriving: counts on this page may grow for a few minutes`. Then the page has a
   section for each question:
   - One of *Accepted*, *What needs fixing*, *Why it wasn't accepted* (rejected),
     *Why it failed* or, without an outcome record, *Where it stopped*. This section lists
     every issue that rejected the batch, or the files that need action by status with what
     clears each, and the next step for the outcome. A finding on the sidecar's own row is
     listed as the sidecar's; no section counts or lists that row as a file.
   - *What's now in Synapse* lists the registered files and the batch's Synapse folder, and
     links to the report (the RecordSet's version).
   - *What data it holds* counts the files by modality, resource type and RDDC class.
   - *Who sent it, and how sensitive it is* shows `submittedBy` or why it is unknown, whether
     the sidecar came through a Synapse upload session, each sensitivity flag's count over the
     batch's files, and a lock that the run took over or that another run held.
   - *How it ran* shows each stage's start, duration, attempts and end, the failures with their
     errors (a Lambda timeout or crash in a Map batch too), retries, Lambda timeouts, the run's
     own Synapse 429s and 5xx, and, with `TELEMETRY.enabled`, a link to its trace.
3. **One file** shows the file's status and message, declared and actual size, MD5 and S3
   version, every annotation, its Synapse entity and version, its provenance activity, its
   error, and the run's trace (in prod, file and folder names are redacted from its spans'
   attributes and names).

Each level links back, and shows its run ID and file key to copy. The explorer reads only AWS,
never Synapse, and caches nothing. It reads:

- Step Functions' executions, each one's input where it needs the sidecar's bucket and key (a
  busy run's, and the run it opens), and histories without any state's input or output;
- each run's `outcome.json`, and `items.json`'s annotations for a run without an
  `outcome.json`;
- Logs Insights. For the list, one query reads Finalize's `run_finalized` lines, and the
  explorer also reads the `outcome.json` of at most 50 runs that succeeded or failed without
  such a line. For one run, queries read the pipeline's own log groups over only that run's
  start to its stop, and one query of `aws/spans` reads one of the run's spans for its trace ID.

A run without `outcome.json` (one that stopped before Finalize) shows what Step Functions and
its log lines have, and says `no outcome record`. The explorer stops its queries after 40
seconds, inside its Lambda's 60-second timeout. Every value from a sidecar, a log line or
Synapse is HTML-escaped before the explorer shows a message's backtick pairs as code. Each
`cwdb-action` call's parameters are JSON that cannot end the `cwdb-action` element. The
explorer has Synapse's colors, fonts, spacing and logo, from `src/web/`, which
`python tools/copy_synapse_theme.py <synapse-web-monorepo checkout>` copies (Apache-2.0,
`src/web/NOTICE`). The explorer Lambda's role can only read. It has:

- `s3:GetObject` on the results bucket's `runs/*`, and `s3:ListBucket`;
- `states:ListExecutions` on the state machine, and `DescribeExecution` and
  `GetExecutionHistory` on its executions;
- `logs:StartQuery` and `GetQueryResults` on the pipeline's log groups and `aws/spans`, and
  `logs:StopQuery`, which has no resource.

Each log widget shows a few named columns, never a whole log line: an error, message or cause
is cut to its first 120 to 220 characters on one line, and an S3 key is cut to its file name
(expand a row in Logs Insights for the whole line). No widget lists the Lambda platform's
`START`, `END`, `REPORT` or `INIT_START` lines, library warnings, or synapseclient's
`HTTP Request:` lines. The widgets count the `REPORT` lines in cold starts, memory and timeouts,
and the `HTTP Request:` lines in Synapse's HTTP status codes.

The state machine logs every Step Functions event (`ALL`) without any state's input or output,
for the stage timings: about 7 events per Map batch and about 36 per run.

The run metrics come from Finalize's `run_finalized` log line, in CloudWatch's embedded metric
format, in the `<PROJECT_NAME>/Intake` namespace. `Runs` (1 per run) is by `Environment` and
`Outcome`. These metrics are by `Environment` only:

- `Files`, the data files (every row of the report but the sidecar's own);
- `DurationSeconds`, the time since the execution started;
- `BatchesFailed`, the Map batches that failed, which tells a failed Map batch from failed
  files (both read `indexing failed (<Error>)` in the report);
- a count of data files per status (`REGISTERED`, `MISSING`, ...).

The sidecar's own row is not a file. Its status is the line's `sidecarStatus` (null when the
sidecar has no row), not a metric. No metric has a run or batch dimension: the run and batch IDs
are only on the line. Each of the pipeline's own JSON log lines about a run
(`{"event": ...}`) has the run's `runId`.

These log lines say which stage failed and why, with telemetry on or off:

| `event` | Logged by | Has |
|---|---|---|
| `stage_failed` (`ERROR`) | any stage whose handler raised (each Map batch attempt too) | `stage`, `runId`, `batchId`, `error` (type and message, at most 500 characters) |
| `stage_timeout` (`ERROR`) | any stage 10 s before its Lambda times out | `stage`, `runId`, `batchId`, and, for a Sync invocation, `key`, the file it was indexing |
| `batch_busy` | Prepare, when another run holds the batch's lock | `holder`, the run ID of the run that holds the lock |
| `lock_taken_over` (`WARNING`) | Prepare, when it takes over the lock of a run that stopped without Finalize | `holder`, the earlier run ID |
| `batch_prepared` | Prepare | `rejected`, `itemCount`, `issues` (a count) and `issueText` (the first 5 issues, at most 200 characters each) |
| `submitter_found` | WaitForSubmitter, once the uploader's record exists | `waitedSeconds`, and `known` (false when the sidecar was not uploaded with Synapse STS credentials) |
| `submitter_unknown` (`WARNING`) | WaitForSubmitter, when no record came in `SYNC.submitter_wait_seconds` | the record's `key` |
| `submitter_recorded` | the recorder | `lagSeconds`, how long after the upload CloudTrail delivered its record (no `runId`, because the recorder writes the record before a run reads it) |
| `file_sync` | Sync, per file | `key`, `status`, `message`, and an `ERROR` file's `error` |
| `batch_failed` (`WARNING`) | Finalize, per failed Map batch | `error`, `cause`, `files` and `firstKey` |
| `report_failed` (`ERROR`) | Finalize | the traceback |

For a `FAILED` run, Finalize gives the Fail state its cause, so the execution, its
`ExecutionFailed` event and the failure email say why the run failed. The cause has these
parts, each at most 300 characters:

- the caught step's error;
- how many Map batches failed, and the first one's error;
- how many rows are `ERROR`, and their 3 most common messages;
- the failed files' 3 most common errors, each an exception's type and message from Sync's
  result for the file (the report's message has only the type);
- why the report was not published.

### Telemetry

`TELEMETRY.enabled` (`config/aws/{env}.yaml`) is off in `base.yaml` and on in dev, sandbox and
prod; prod redacts file and folder names from spans' attributes and names. With telemetry
enabled, every pipeline Lambda sends OpenTelemetry traces to CloudWatch, with a span for each
stage, the steps inside Prepare and Finalize, each file indexed (`index file`), every AWS call
(botocore) and every Synapse call (synapseclient's HTTP instrumentation). Each run is one
trace. Prepare's span is the trace's root, and the trace's `traceparent` travels in the run
context to every later state and each Map batch. Each CloudTrail recorder invocation is its own
small trace. Telemetry never fails a run.

Each Lambda sends its spans as OTLP (the OpenTelemetry protocol) over HTTP (protobuf) to the
region's X-Ray endpoint, `https://xray.<region>.amazonaws.com/v1/traces`, signed with SigV4
(AWS Signature Version 4) with its own role's credentials. The role may
`xray:PutTraceSegments`, the action that endpoint authorizes. X-Ray
stores the spans as log events in the `aws/spans` log group. Find them in the CloudWatch console
under Application Signals, Transaction Search (filter on an attribute such as `rapid.run.id`,
then open a span's trace), or query `aws/spans` with Logs Insights. Every stage flushes its
spans before its handler returns, since Lambda may freeze or end the container then. An export
that fails, and a flush that does not finish, log a `span_export_failed` warning, so a span
missing from `aws/spans` is never silent.

The pipeline stack turns Transaction Search on (`AWS::XRay::TransactionSearchConfig`), with the
CloudWatch Logs resource policy that lets X-Ray write to `aws/spans`, and sets it to index 1% of
spans as X-Ray trace summaries. Transaction Search is a setting of the whole account and region,
not of the stack. While it is on, X-Ray puts every span and segment sent in that account and
region in `aws/spans`, whether this pipeline or anything else sent it, and indexes 1% of them as
trace summaries; the spans are billed as CloudWatch span ingestion. CloudFormation turns
Transaction Search on only when it is off. Turning
`TELEMETRY.enabled` off, or deleting the stack, turns Transaction Search off for the account and
region and keeps `aws/spans`. So each environment's pipeline stack owns its account's
Transaction Search setting: prod's owns the prod account's, as the sandbox's owns the sandbox
account's.

The pipeline's spans carry IDs, counts, statuses, sizes, timings and error messages, never
sidecar values, contributors' Synapse user IDs or credentials. Values that can identify someone
are only in `rapid.file.path`, `rapid.file.name`, `rapid.sidecar.key` and `exception.message`,
never in a span name. List an attribute in `TELEMETRY.redact_attributes` to have its value
replaced with `[REDACTED]` before export, on every span and span event (`exception.message`
also covers the stack trace and span status that repeat it). The instrumentation adds attributes
of its own: synapseclient's `synapse.file.name` and `user.id` (the service account) can be
listed too. Some synapseclient span names include the name of the folder they store
(`Folder_Store: <name>`); list `span.name` to cut every span name at its first `: `. Prod lists
`rapid.file.path`, `rapid.file.name`, `rapid.sidecar.key`, `synapse.file.name` and `span.name`.
The query string of every `http.url` and `url.full` value (a presigned URL's signature) is
always removed before export. The query string is also removed from the URL of every
`HTTP Request:` log line, in the Lambdas and the setup job, with tracing on or off.

Each stage span's `faas.invocation_id` is the Lambda request ID, which is on every line of that
invocation's CloudWatch log, and its `faas.coldstart` is true on its process's first invocation.
Each Synapse login is a `synapse login` span. Each `index file` span has `rapid.file.status`, and
a failed file's span status has its error's type and message (redacted with
`exception.message`). Every span started in a stage span has the run's `rapid.run.id`, by which
the run explorer finds its trace.
