# rapid-infra

This is the RAPID infra repo, where we deploy the AWS resources needed for RAPID at scale, with
the AWS CDK (Python).

RAPID data ingestion into Synapse is one of the resources deployed here. Each data provider gets
its own S3 bucket, connected to its own Synapse project. Providers upload a folder of files,
then a sidecar in it (any file whose name ends in `_sidecar.json`); the sidecar's arrival
indexes every file in the folder into the provider's Synapse project, as Synapse files that
point at the S3 objects (no data is copied).

Providers upload with **read-write STS credentials** that Synapse issues from an empty `sts`
"shim" folder in their project ([Synapse STS](https://docs.synapse.org/synapse-docs/compute-directly-on-data-in-synapse-or-s3)),
so they need a Synapse account that the project's `sts_acl` gives `edit_delete` on it (Synapse
requires DELETE for read-write STS credentials), not AWS credentials ([Access](#access)).
`tools/contribute.py` does the whole contribution in one command.

```
provider (contribute.py, STS credentials from <project>/sts)
  uploads        s3://<provider-bucket>/<folder>/...files...
  then writes    s3://<provider-bucket>/<folder>/<name>_sidecar.json   ← written LAST
  → S3 "Object Created" → EventBridge rule (*_sidecar.json, configured buckets only)
    → Step Functions  rapid-{env}-pipeline
        Prepare         take the folder's lock (held by a running sync: BatchBusy), check the
                        sidecar and the folder, write the receipt; the bucket's Synapse project
                        and service account come from config
        ResolveStorage  look up the project, its (non-STS) storage location on the bucket and
                        its intake-reports folder (set up after each deploy by
                        tools/setup_synapse_projects.py, never here), reject a batchId that
                        another folder's report has, and make the run's provenance activity
        WaitForSubmitter
                        wait up to SYNC.submitter_wait_seconds for who uploaded the sidecar
                        (CloudTrail, below), else go on without it
        SyncFiles       Distributed Map over the files to register (not for a rejected batch),
                        SYNC.files_per_batch at a time
                          → sync Lambda per batch, for each file: Synapse folders for the key's
                            path, then an external S3 file handle + File entity, at
                            <project>/<folder>/... (the same path as in S3), with the
                            sidecar's MD5, the listed size, the sidecar's content type and
                            the file's annotations (no object is read)
        Finalize        each file's result, the run's report published to Synapse (a
                        RecordSet in <project>/intake-reports, with the batch's files task)
                        and the run's outcome, messaged to the project's notify lists;
                        deletes the run's activity, and each one its in-place updates left, if
                        no file is linked to it; releases the lock
    → receipts and per-file results in the results bucket; a failed execution emails ALARM_EMAIL
```

The skeleton follows Sage IT's
[aws-cdk-ecs-infra-template](https://github.com/Sage-Bionetworks-IT/aws-cdk-ecs-infra-template)
(config loading, CI workflows, pre-commit, dev container), without its ECS stacks.

AWS CDK projects need each account
[bootstrapped](https://docs.aws.amazon.com/cdk/v2/guide/getting_started.html#getting_started_bootstrap)
before deployment; Sage IT bootstraps every account in the AWS Organization when creating it.

## Stacks

| Stack | Purpose |
|---|---|
| `rapid-{env}-bucket-{bucket_name}` | One per `BUCKETS` entry: the provider's bucket, with Synapse's AWS account and the provider's ARNs in its bucket policy (which narrows Synapse STS sessions, [Access](#access)), `owner.txt`, CORS, EventBridge notifications and `DATA_STORE_TAGS`. Retained on stack deletion. Its Synapse project is set up after the deploy (below) |
| `rapid-{env}-pipeline` | The sidecar rule, state machine, Prepare, Sync and Finalize Lambdas, a Synapse PAT secret per service account, results bucket, the sidecar trail (CloudTrail) with its log bucket and the uploader recorder, and alarms. Shared by all buckets |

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
job's outputs (an artifact; the job needs no AWS credentials). For each project, idempotently,
as its bucket's service account (the bucket stack's `SynapseServiceAccountId` output), which
must be certified, once it has checked in Synapse, before any change, that each of the
project's `team_ids` is a team (`POST /teamList`) and each `user_ids` a user
(`GET /userGroupHeaders/batch`), and that the service account may message each `notify` team
(`canSendEmail`):

1. Finds the project by name, or creates it. Renaming it in the template makes a new project,
   so rename it in Synapse first.
2. Creates the external S3 storage location on the deployed bucket (`BucketName`) and makes it
   the project's **only** upload destination (replacing any other, including Synapse's default
   storage). Synapse checks the bucket's `owner.txt` for the service account, which is why this
   runs after the deploy.
3. Creates the empty STS "shim" folder (`sts_folder`, default `sts`), makes the folder's own
   sharing settings match the project's `sts_acl` (as in 5, and no longer inherited from the
   project), then gives it an STS location on the whole bucket: those `sts_acl` gives
   `edit_delete` get read-write STS credentials to upload. With no `sts_acl`, only the service
   account can.
4. Creates the `intake-reports` folder at the project root, where every batch's
   [report](#the-report) goes. It is apart from the data folders, so reports can get an access
   requirement of their own; the setup sets none. The pipeline finds it by
   name and never creates it.
5. Makes the project's sharing settings match its `acl`, the way CloudFormation makes a stack
   match its template: each team or user in it gets exactly that permission level (`view`,
   `download`, `edit`, `edit_delete` or `admin`, as in Synapse's sharing dialog), and anyone else
   (shared by hand, public access) is removed. The service account's own access is never
   changed. Share projects in the template, not in Synapse: changes made by hand are undone.
6. `apply_project_template()`: a placeholder for the rest of the project setup (teams, folder
   permissions, folder structures, schema bindings, file views, curation tasks),
   along the lines of [htan2_project_setup](https://github.com/ncihtan/htan2_project_setup).
7. Creates the project's `upload` curation task, once: file-based, on the STS folder, with how to
   upload a batch (the `contribute.py` command) as its instructions, assigned to the project's
   `assignees.upload` or to no one. Synapse requires a file view on a file-based task, so the
   setup also creates the FileView `files` in `intake-reports`, of the project's files. The task
   is never updated: an update would clear a due date a curator set.

The job summary lists each project's ID, bucket, upload location, STS folder, the STS folder's
sharing, `intake-reports` folder and upload task; the log also has each sharing change and
each upload task's instructions for its provider. A project that fails (say,
its bucket stack is missing from the outputs) does not stop the others; fix it and use "Re-run
failed jobs".

### Access

- Projects are created only by the setup script, never by hand (above). A project of the
  template's name that the service account did not create is neither set up nor indexed into.
- `view` on the project (`acl`) shows its files' metadata. No one downloads data outside a
  trusted environment.
- Upload credentials come only from the `sts` folder, whose sharing settings are its own: the
  project's `sts_acl` and the service account. `edit_delete` is granted there only once the
  project's access requirement is set; the grant is then a config change. The pipeline sets no access
  requirement.
- Synapse issues upload credentials for the whole bucket, with read, list, write and delete, so
  the bucket policy gives Synapse STS sessions (Synapse's AWS account, `aws:userid` `*:sts-*`)
  only what uploading needs: `DenyStsRead` denies them `s3:GetObject*` on every object. All of
  Synapse's account is denied `s3:PutObject*` and `s3:DeleteObject*` on every key ending in
  `owner.txt` (`DenySynapseOwnerFileWrite`: Synapse never needs to write or delete an
  `owner.txt`; the deploy writes the root one). STS sessions still keep `s3:DeleteObject`, so
  an uploader can remove the extra files a report names.

### Alarms

Every alarm emails `ALARM_EMAIL` (set in config; confirm the SNS subscription email once).

| Alarm | Emails when | Vanta test it satisfies |
|---|---|---|
| Failed sync | A sync execution fails, times out or is aborted. The email is JSON: `runId` (the execution's name, a run ID in the dashboard's run explorer), `time` (when it stopped), `status`, `error`, `cause` (for a `FAILED` run, Finalize's: see [Dashboard](#dashboard)), `input` (the sidecar's S3 event) and a `console` link to the execution | – |
| Failure email not sent | EventBridge could not send a failed sync's email (`FailedInvocations` of its rule) | – |
| Sidecar DLQ: message count | EventBridge couldn't start a sync, so the event went to the DLQ | – |
| Sidecar DLQ: message age | That event is still in the DLQ an hour later | Messaging queue message age monitored |
| Submitter DLQ: message age | A sidecar's CloudTrail event could not be recorded, and is still in its DLQ an hour later (the recorder's own errors email at once) | Messaging queue message age monitored |
| Lambda `Errors` (one per function) | A function errors (threshold: `LAMBDA_ERROR_ALARMS.errors_per_5_minutes`, default 1 in 5 minutes). Lambda counts an error at its invocation's start, so each alarm watches back as far as its function's timeout. Emails again when it recovers | Serverless function error rate monitored (AWS) |

Things to know when changing them:

- **Lambda alarms are automatic.** `LambdaErrorAlarms` (`src/alarms.py`, applied in `app.py`)
  adds one to every Lambda function in every stack, including functions CDK creates for you. A
  new function needs no code change.
- **A threshold of 1 is noisy on purpose.** A Sync error emails even if Step Functions retries
  it and the retry succeeds.
- **New SQS queue? Add an age alarm.** Call `dlq_age_alarm()` (`src/alarms.py`). Vanta wants
  every queue to have an `ApproximateAgeOfOldestMessage` alarm at 5000 s or less.
- **Don't add a `label` to an alarm's metric.** CDK then writes it as a math alarm, and Vanta
  doesn't recognize it.
- The SNS topic lives in the pipeline stack. Bucket stacks import it, but the pipeline doesn't
  depend on them, so bucket stacks can still be added and removed freely.

### Data classification tags

`DATA_STORE_TAGS` (`config/aws/base.yaml`) are added to each provider bucket, and nothing else.
Vanta reads them to know the bucket holds user data. S3 tag values may only use letters, digits,
spaces and `+ - = . _ : / @`.

## Configuration

Config is split by the system it configures:

- `config/aws/` (the CDK app): `base.yaml` is always loaded, then deep-merged with the
  environment's `config/aws/{env}.yaml` (`.yml` or `.json` also work, one file per env): the env
  file wins, nested mappings merge key by key so an env file only lists the keys it changes, and
  lists are replaced. Synth validates the result against its schema, `AwsConfig`
  ([Configuration reference](#configuration-reference)), and fails on a bad value, an unknown
  key or a duplicate bucket name.
- `config/synapse/{env}.yaml` (`tools/setup_synapse_projects.py`): one project per bucket,
  referring to its bucket's stack. `$ref.<Output>.<bucket_name>` is a CloudFormation output
  (`BucketName`, `BucketArn`, `SynapseServiceAccountId`) of the stack of that `BUCKETS`
  `bucket_name`, resolved from the deploy's outputs. A project's `bucket` must be
  `$ref.BucketName.<bucket_name>`. Synth and the setup script validate it against its schema,
  `SynapseTemplate`. A unit test checks every reference names a bucket in the AWS config.

A provider's entry in each file, annotated, is in
[Adding a provider](schema/README.md#adding-a-provider), from `schema/src/examples/`, which a unit
test loads as synth and the setup script do.

Every field that names Synapse principals takes `team_ids` and `user_ids` (either may be left
out): a team ID and a user ID look alike, so the kind is stated, and the setup script checks it in
Synapse before it changes anything. Synth rejects an ID that a project lists as both, one under
two levels of an `acl`, an assignee that is not exactly one principal (Synapse assigns a task
to one), and `notify` lists of more than 50 distinct IDs. The setup script creates no teams:
their IDs go in the template once they exist.

`owner.txt` (`synapse_owners`) lists who may register a storage location on the bucket, the
bucket's service account always among them. Providers do not need to be in it: they only use the
service account's locations (Synapse uploads, STS credentials), which takes permission on the
project, not ownership of the bucket.

`SYNC` in `config/aws/base.yaml` sizes the pipeline: `prepare_memory_mb` (2048),
`sync_memory_mb` (1024) and `finalize_memory_mb` (2048) are the Prepare, sync and Finalize
Lambdas' memory (128 to 10240 MB), and `run_timeout_hours` (24, at most 8760) is how long a run
may take before the state machine times it out. A batch that outgrows them fails or times out;
raise them in config and deploy.

Each bucket names its Synapse service account (`service_account_id`): the pipeline logs in as it
for that bucket, and the setup creates the bucket's project and storage locations as it (only a
storage location's creator can index into it). One account can serve any number of buckets, and
there can be many accounts.

### Configuration reference

[`schema/README.md`](schema/README.md) describes every config key, and every object the pipeline
writes, in a table per object. Its source is `schema/src/`, a JSON Schema (draft-07) per object,
which synth validates the configs against (`src/config_schema.py`). From them,
`tools/make_schema_docs.py` writes `schema/README.md`, `schema/index.html` (the same as a page),
`schema/rapid-config.schema.json` (one draft-07 document) and `schema/openapi.json` (OpenAPI 3.1
components). It also writes the page's second tab, `schema/using.html` (and `schema/USING.md`):
how intake is used, step by step, from `schema/src/using.yaml`. A unit test fails when they are
stale, so after editing a schema or `using.yaml`:

```console
python tools/make_schema_docs.py
```

The page has Synapse's colors, fonts, spacing and icons, from `src/web/`, which
`python tools/copy_synapse_theme.py <synapse-web-monorepo checkout>` copies (Apache-2.0,
`src/web/NOTICE`).

To publish `schema/` on GitHub Pages: in the repository's settings, set Pages' source to GitHub
Actions, then add the repository variable `PAGES_ENABLED` = `true` (Secrets and variables →
Actions → Variables). `pages.yaml` then publishes it on every push to `dev`.

## Contributing data (providers)

```console
pip install synapseclient boto3
export SYNAPSE_AUTH_TOKEN=<personal access token>     # or ~/.synapseConfig
python tools/contribute.py --sts-folder <sts folder synID> ./my-batch
```

`./my-batch` needs exactly one `*_sidecar.json`, at its top level: a JSON object whose `url` is
the folder to upload to, `s3://<bucket>/<folder>/` (the bucket of the `sts` folder's
credentials, and a folder, not the bucket root). This uploads every other file under
`./my-batch` to `s3://<bucket>/<folder>/…`, then the sidecar last, under its own name, which
indexes the folder: the files appear in the project at `<folder>/…`.

`python tools/contribute_mock_data.py` contributes a mock FHIR dataset to the dev project this
way, under `<sourceId>/<timestamp>/`.

To upload with other tools, get the credentials yourself
(`Folder(id=<sts>).get_sts_storage_token(permission="read_write", output_format="shell")`) and
note:

- **Every write needs the `bucket-owner-full-control` ACL** (`aws s3 cp … --acl
  bucket-owner-full-control`, boto3 `ExtraArgs={"ACL": "bucket-owner-full-control"}`, rclone
  `acl = bucket-owner-full-control`). Synapse's STS policy requires it; it is a no-op on our
  buckets, which own every object (`BucketOwnerEnforced`), but writes without it are denied.
  No bucket setting can supply it.
- Credentials last 12 hours and cover the **whole bucket**: anywhere can be written (but no
  `owner.txt`), and an overwrite or delete of an already-indexed file leaves Synapse pointing at
  changed or missing data. They cannot read any object ([Access](#access)).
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

The sidecar is the batch's contract, an RDDC sidecar of version `0.1.0`, and its completion
sentinel, like `manifest.ttl` in sagebrain-infra: write it after every file in the folder is
uploaded.

- Its key ends in `_sidecar.json`, and its folder is the batch: any folder of the bucket but its
  root, laid out as the contributor chooses (`site-a/2026-12/`, `dataset1/`), whose every
  segment can name a Synapse folder, since the folder is mirrored into the project. The bucket's
  `source_id` is not part of it. Its `batchId` must be unique within the source.
- The Prepare step's role can read only keys that end in `_sidecar.json` (`s3:GetObject`). It
  lists the folder for sizes, and never reads a data file.
- The Synapse project is taken from config, never from the sidecar, so a provider cannot index
  into another project.
- An accepted batch registers each file that has no finding (below), in subfolders too, with
  the sidecar's `md5` and the size S3 lists. No data file is read: the sync Lambda has no
  permission on the provider buckets, and the MD5 is never verified.
- Re-uploading the sidecar re-runs the batch against live Synapse: a file whose Synapse file has
  the same MD5, size, content type and annotations is left alone (`unchanged`, no write), a file
  with another MD5 or size becomes a new version of its Synapse entity (`new version`), one
  with another content type gets a new file handle without a new version (`metadata updated`),
  one with other annotations gets them without a new version (`annotations updated`), one with
  no provenance activity is linked to the run's (`provenance linked`), and a new one is
  `created`. The sidecar's values replace the pipeline's annotations on every file it lists.
  So a run that failed partway keeps what it registered, and the same sidecar uploaded again
  finishes it.
- Deleting from S3 does **not** delete from Synapse.

### Checks

Prepare runs every check and records every issue it finds in the run's receipt,
`runs/<execution name>/receipt.json` in the results bucket (kept `SYNC.runs_retention_days`,
365): one row for the sidecar and one for each file. The batch is **rejected**, and no file is
synced, when:

- the sidecar is not a JSON object;
- the sidecar is at the bucket's root, or a segment of its folder cannot name a Synapse folder;
- another `*_sidecar.json` is in the folder, below it, or in any folder above it but the
  bucket's root;
- `conformsTo` does not name exactly one RDDC sidecar version, or the version is not `0.1.0`;
- `interaction` is present and is not `add`;
- `url` is not `s3://<bucket>/<folder>/`;
- `sourceId` or `contributorId` is not the bucket's `source_id` or `contributor_id`;
- `batchId` is not a valid ID, or cannot be in a Synapse name;
- a `contentUrl` is a sidecar;
- the sidecar fails the JSON Schema or a model rule (unique `@id`s, unique `contentUrl`s,
  `hasPart` references that resolve).

`ResolveStorage` then rejects the batch the same way when the source's report of its `batchId`
([below](#the-report)) names another folder in its `batchFolder`: "`batchId` `<id>` is already
used by `<that folder>`". A report without `batchFolder` names none.

Each file (a `cr:FileObject`'s `contentUrl`, compared with the latest version of each object
under the folder) gets a row. Only a file without a finding is listed for registering, in
`runs/<execution name>/items.json`:

| Status | The file |
|---|---|
| `MISSING` | is in the sidecar, not in S3 |
| `SIZE_MISMATCH` | has an S3 size other than its `contentSize`, or a `contentSize` that is not `<n> B` |
| `CHECKSUM_MISSING` | has no `md5`, or one that is not 32 lowercase hex digits (MD5s are never verified) |
| `UNEXPECTED` | is in S3, not in the sidecar (or is another sidecar) |

Each listed file's row gets its result from the Map: `REGISTERED` (`created`, `new version`,
`metadata updated`, `annotations updated`, `provenance linked` or `unchanged`), `METADATA_MISSING`
([below](#metadata-schema)), or `ERROR` with the reason; a file the Map did not process is
`ERROR` `not processed`. Finalize then publishes the run's [report](#the-report), and gives the
run its outcome.

#### Metadata schema

A project's `metadata_schema` and `report_schema` (both optional, in
`config/synapse/{env}.yaml`) are registered Synapse JSON Schemas' `$id`s with their versions,
`<organization>-<schema>-<x.y.z>`. The setup script checks, before it changes anything, that
each is registered (`GET /schema/type/registered/{id}`).

- `metadata_schema`: before it writes a file, the sync Lambda checks the
  [annotations](#synapse-metadata) that come from the file's sidecar item, not the run's own,
  against the schema's validation form (every `$ref` resolved), which it reads from Synapse
  once per Lambda container. A file that does not follow it is `METADATA_MISSING` and is not
  written: its `missingMetadata` lists the keys that fail, and its message the errors (at most
  50). A schema that cannot be read fails the file's batch. It is bound to no entity, so it may
  reject other properties (`"additionalProperties": false`).
- `report_schema`: Finalize binds it to each batch's RecordSet when it publishes the report, so
  a curation grid opened on the RecordSet validates every row against it. A row has the
  [report's columns](#the-report), then one per annotation key
  ([`ReportRow`](schema/README.md#reportrow)). A RecordSet keeps the schema bound to it until a
  run binds another.

Without them, nothing is checked or bound.

### The report

Every run that Prepare does not turn away as busy writes a report to the project, rejected and
failed runs too: Finalize logs in as the bucket's service account and stores the CSV as a new
version of the batch's RecordSet, `intake-report <sourceId> <batchId>` in `intake-reports`:
one RecordSet per batch, and a version for each run whose CSV differs from the latest one (a
run with the same report adds none). The CSV is uploaded to Synapse's own storage
(storage location 1), never to the provider bucket, and the pipeline sets no access requirement
on it. Its records are keyed by `batchId` and `relativePath`, and its `batchFolder` annotation is
the batch's folder, `s3://<bucket>/<folder>/`, which holds that `batchId`. A batch whose sidecar
cannot be read, whose `url` is not its own folder, or whose `batchId` another folder holds, is
named after its folder instead of its `batchId`: `_` and the folder with each `/` as `_`
(`_root` for the bucket's root), so that it never writes another batch's report.

It has one row per file in the sidecar, in S3 or under the batch's Synapse folder, plus the
sidecar's own row when the sidecar has an issue or a warning. Its columns, in order:

`batchId`, `relativePath` (relative to the batch folder), `status`, `expectedSize` (the
sidecar's `contentSize`), `observedSize` (S3's), `expectedMd5`, `checksumVerification` (always
`UNVERIFIED`), `missingMetadata`, `s3VersionId`, `fileHandleId`, `entityId` (`syn<id>.<version>`),
`message`, then one column per [annotation](#synapse-metadata) key a row has, sorted. A list
is JSON (`["a", "b"]`), a boolean `true` or `false`, and a missing value an empty cell.

| Status | The row |
|---|---|
| `REGISTERED` | a file in Synapse now; `message` is `created`, `new version`, `metadata updated`, `annotations updated`, `provenance linked` or `unchanged` |
| `MISSING`, `SIZE_MISMATCH`, `CHECKSUM_MISSING`, `UNEXPECTED` | a file Prepare did not register ([Checks](#checks)) |
| `METADATA_MISSING` | the sidecar's row when no `submittedBy` is known, or a file whose annotations do not follow the project's [`metadata_schema`](#metadata-schema), not registered |
| `ERROR` | the sidecar's row of a rejected batch (every issue in `message`), a file not registered because of it, or a file that failed or was not processed |
| `ORPHANED` | a file under the batch's Synapse folder that is in neither the sidecar nor S3. It is not deleted |

The run's outcome: `SUCCEEDED` (every row `REGISTERED`), `SUCCEEDED_WITH_FINDINGS` (a rejected
sidecar or any other status; the execution succeeds) or `FAILED` (a step failed, a file is
`ERROR` in a batch that was not rejected, or the report could not be published; the execution
fails and emails `ALARM_EMAIL`). A run whose `ResolveStorage` failed has no project, so no
report. Finalize releases the batch's lock whatever happens while publishing.

Every run that reaches Finalize, rejected and failed runs too, also records its outcome in
`runs/<execution name>/outcome.json` in the results bucket
([`RunOutcome`](schema/README.md#runoutcome)): the outcome and a `FAILED` run's cause, whether
the batch was rejected, the rows exactly as the report has them, each with an `error`: a failed
file's exception's type and message, which the report leaves out (its `message` is
`indexing failed (<type>)`), the batch, its folder, the sidecar's key (whose row is the
sidecar's own, not a data file's) and the run ID, what it published (the RecordSet and its
version, the files task, the FileView and the batch's Synapse folder, each null until it exists;
null when it published nothing), the run's
provenance activity, and `submittedBy` with how it was decided (`submitter`: a Synapse upload
session, other credentials, no CloudTrail record in time, or not checked for a rejected
batch). The dashboard's [run explorer](#run-explorer) reads it.

The project and each batch get a Synapse curation task, the skeleton of a curation workflow.
Synapse allows one task per `dataType` in a project, so a batch's task is named for the batch.
Each is created once and never updated (an update would clear a due date a curator set):

- `upload`, the project's, file-based, made by the
  [setup script](#the-providers-synapse-project): how to upload a batch. Assigned to the
  project's `assignees.upload`, or to no one.
- `files:<sourceId>:<batchId>`, file-based, made by the first run that registers a file: the
  FileView `files <sourceId> <batchId>` in `intake-reports`, of every file under the batch's
  folder (subfolders too), with Synapse's default columns and one column per
  [annotation](#synapse-metadata) key in that run's report rows, so not the run's own
  (`sourceId` to `submittedBy`), typed by its values. The
  existing sample-sheet generator takes only a file-based task, so it is started from this
  one. Assigned to the project's `assignees.files`, or to no one.

A rejected batch writes only its report (the new RecordSet version) and the run's message.

### Notifications

Each run that has a report sends one Synapse message (which Synapse delivers by email) to the
project's `notify` lists for its outcome, each principal once: each member of a team gets
it.

| Outcome | Lists |
|---|---|
| `SUCCEEDED` | `success` |
| `SUCCEEDED_WITH_FINDINGS`, a rejected batch included | `contributors`, `failure` and `success`: fixing the batch and uploading a new sidecar runs intake again |
| `FAILED` | `failure`: uploading the same sidecar again once the cause is fixed resumes the run |

Its subject is `RAPID intake: <outcome>` (`succeeded`, `succeeded with findings`, `failed`),
and its body one notice line, the RecordSet's link and `Run ID: <run ID>` (the Step Functions
execution name), never a path or a finding. No message is sent when the lists are empty. A
Synapse message goes to at most 50 recipients, counted before a team is expanded into its
members, so config validation rejects a project whose lists hold more than 50 distinct IDs
together. A team the service account may not message (it lacks `SEND_MESSAGE` on the team) would
be skipped, so the setup script checks each notify team's `canSendEmail` for the service account
before it changes anything. Synapse also allows 10 messages a minute from one sender: a throttled message is retried for up to 2 minutes, then
the run is `FAILED` (its report is already stored). The message is a stopgap until a curation
task can send these notices.

### Synapse metadata

Each registered file's Synapse file handle gets `contentType` = the file's `encodingFormat`
(`contentMd5` = `md5`, `contentSize` = the size S3 lists), and the file these annotations, the
same as its row's annotations in the receipt. A key with no value is left out.

| Annotation | From | Files |
|---|---|---|
| `modality` | the file's class (`rddc_classes.json`; not a sidecar field) | all |
| `rddcFileId` | the file's `@id` | all |
| `rddcClass` | `additionalType` without `rddc:` | all |
| `fileSetId` | the `@id` of each file set whose `hasPart` lists the file (globs do not count); a list when several | file set members |
| `conformsTo` | those file sets' `conformsTo` | file set members |
| each field of the file's class that holds a string, number, boolean or list of strings, under its own name: `recordCount`, `resourceType`, `measurementTechnique`, `referenceGenome`, ... | the file's field, as the pinned schema defines it: a field that a newly copied schema version adds is one too | when given |
| `ext.<namespace>.<key>` | each `additionalProperty` extension `ext:<namespace>:<key>`; a list when the file gives it more than once | when given |
| `directIdentifiersRemoved`, `synthetic`, `containsDates`, `containsSubStateGeography`, `containsFreeText`, `containsBiometricIdentifiers` | sensitivity: what the class fixes, else the file's, else the batch's, else the class default, else `true` for `contains*` and `false` for the other two (the values that claim less) | all |
| `sourceId`, `batchId`, `contributorId` | the batch's | all |
| `sidecarId` | the sidecar's `@id` | all |
| `sidecarVersion` | the sidecar version (`0.1.0`) | all |
| `submittedBy` | the Synapse user who uploaded the sidecar (below), when known | all |

A file's `subjectIds`, `description`, objects (`wasDerivedFrom`, `identifier`, ...) and file
handle fields (`contentUrl`, `md5`, `sha256`, ...) are not copied, nor the sidecar's own fields
(`contributorContact`, `subjects`, ...). Only the pipeline's keys are compared and replaced:
the run context's `annotationKeys`, the run's own and every key under `ext.`. An annotation a
curator adds to a file is kept. A new sensitivity flag needs its value that claims less in
`receipt._UNKNOWN_SENSITIVITY`: a unit test fails until it has one.

### Provenance

Each run that is not rejected has one Synapse provenance activity, `intake <sourceId>
<batchId>`. It used the sidecar's URL, `https://<bucket>.s3.amazonaws.com/<key>` (Synapse
rejects `s3://`), named with its `sidecarId`, with no MD5 or S3 version: once the sidecar is
uploaded again, an older activity points at the newer sidecar. Each file the run writes
(`created`, `new version`, `metadata updated`, `annotations updated`) is linked to it, as its
current version's `generatedBy` (no new version), and so is a file whose current version has
none (`provenance linked`, e.g. after a link failed); an `unchanged` file keeps the activity it
had. A run of the same sidecar again (e.g. after a failed run) gets its own activity: the run
reads each file's state from Synapse, not from an earlier run. Finalize deletes the run's
activity when no file is linked to it, as after a run whose every file is `unchanged`, and an
earlier run's once this run's annotation or metadata updates have moved its last file off it.

### Who uploaded the sidecar (`submittedBy`)

The S3 event that starts a run names no user, so the pipeline stack has a CloudTrail trail that
records one thing: the S3 data events of writes (`PutObject`, `CompleteMultipartUpload`) of keys
ending in `_sidecar.json`, in any bucket of the account and Region (an EventBridge rule then
keeps only the configured buckets). It records no management events and no other object, so
it costs next to nothing: CloudTrail bills $0.10 per 100,000 data events, one per sidecar
upload. Its logs, with log file validation, are in a private, retained SSE-S3 bucket (the
`SidecarTrailBucketName` output) and expire after `SYNC.trail_retention_days` (365).

For each such event, a recorder Lambda writes
`submitters/<bucket>/<key>/<request ID>.json` in the results bucket: the Synapse user ID in the
Synapse STS session's name (`sts-<user ID>-<entity ID>`), or none for a write with other
credentials. Before the Map, `WaitForSubmitter` waits up to `SYNC.submitter_wait_seconds` (300;
at most 840) for the record of the upload that started the run (the same S3 request ID);
CloudTrail usually delivers within 5 minutes. Without a user the run goes on: no file it lists
has a `submittedBy` (one an earlier run set is removed), and the sidecar's row is
`METADATA_MISSING` with `submittedBy` in its `missingMetadata`. Its message gives the cause: a
record that names no user means the sidecar was "not uploaded with Synapse STS credentials"; no
record by then means "CloudTrail's record of the upload did not arrive in time".

To tell whether `SYNC.submitter_wait_seconds` is long enough: the recorder's
`submitter_recorded` log line has `lagSeconds`, how long after the upload CloudTrail delivered
its record, and WaitForSubmitter's `submitter_found` line has `waitedSeconds` and `known`. A run
whose uploader is unknown has `submitter_unknown` (no record in time) or `submitter_found` with
`known` false (the upload did not use Synapse STS credentials).

### One sync per batch

Prepare takes a lock on the folder (`locks/<bucket>/<folder>/lock.json` in the results bucket,
written only if absent) before it reads the sidecar. While an execution holds it, another
upload of a sidecar to that folder ends at once as `BatchBusy`, a successful execution that
does nothing: upload the sidecar again when the first sync has finished. Finalize releases the
lock at the end of every execution it runs in, failed ones included. A lock whose execution died
without Finalize (timed out, aborted, out of memory) is taken over by the next upload, once
Step Functions says that execution is not running. Prepare's `batch_busy` log line names the
lock's holder by its run ID, and a takeover is logged as `lock_taken_over`, with the earlier
holder.

### The schema

`src/lambda_prepare/rddc_sidecar.schema.json` is rddc-model's
`schema/generated/rddc_sidecar.schema.json`, copied unchanged at commit
`f82ad9d4ce520c06eb48b410be626884c0defea1`. `rddc_classes.json` beside it holds what the JSON
Schema leaves out (each file class's modality and sensitivity), from `schema/data.yaml` at the
same commit. Only the schema's own version is accepted. To move to another commit:

```console
git -C ../rddc-model checkout <sha>
python tools/copy_rddc_schema.py --rddc-model ../rddc-model
```

then set `RDDC_MODEL_SHA` in `src/lambda_prepare/prepare.py`, and the SHA here.

### Test batches

```console
python tools/make_fixtures.py --bucket <bucket> --source-id <source_id> \
    --contributor-id <contributor_id> --out ./fixtures [--files 10000]
```

writes synthetic batches: valid ones, changed ones, and one for each rejection and each file
finding, plus `./fixtures/EXPECTED.md`, which says how to upload each and what its report should
show. `--files N` adds a batch of N files.

## Limits

| Limit | Value | |
|---|---|---|
| File size | 5 TB | S3's object limit. No file is read, so a file's size does not slow its indexing |
| Run time | `SYNC.run_timeout_hours` (24) | the state machine's timeout. Uploading the same sidecar again resumes a run that stopped |
| Notification recipients | 50 distinct team or user IDs per project | Synapse's limit per message, a team counting as one; config validation enforces it |
| Messages | 10 a minute from one sender | Synapse's limit; a throttled message is retried for up to 2 minutes |
| `submittedBy` wait | `SYNC.submitter_wait_seconds` (300, at most 840) | how long a run waits for CloudTrail's record of who uploaded the sidecar |

They are AWS's or Synapse's limits, or config. Neither a sidecar's size nor a batch's file count
has a limit of its own: a batch that outgrows Prepare's or Finalize's memory, or the run's time,
fails or times out, and those are raised in config ([Configuration](#configuration)).

## Indexing code

`src/lambda_sync/indexer.py` is ported from
[s3-synapse-sync](https://github.com/Sage-Bionetworks/s3-synapse-sync) (Apache-2.0; attribution
in the module docstring). Only the indexing core is taken: not its S3-notification handler,
Minerva/Batch processing or HTAN-specific configuration, and it makes no S3 call. It uses
synapseclient's object models (`synapseclient.models`), not the client methods deprecated in 4.x;
the Synapse Lambdas run with `PYTHONWARNINGS=default::DeprecationWarning`, so any new deprecation
shows up in their logs. The module docstring lists what changed.

## Development

The repo has a [dev container](https://containers.dev/) (`.devcontainer/`) with Python, Node,
the AWS CLI and the CDK CLI; open the folder in it from VS Code ("Dev Containers: Open Folder in
Container...") or in a GitHub Codespace. Outside it, `./tools/setup.sh` installs the CDK CLI,
creates `.venv` and installs the pre-commit hooks, or by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate   # or python3.13 -m venv .venv
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install

python -m pytest tests/ -v               # unit tests, no Docker or AWS needed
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
- Each account's OIDC deploy role comes from organizations-infra. The deploy job runs in the
  GitHub environment of the same name, so its OIDC token's subject is
  `repo:<org>/<repo>:environment:<env>`. Each account must be CDK-bootstrapped.
- Since every stack deploys at once, ordering constraints between stacks need separate PRs,
  each deployed before the next merges.

### Sandbox

`config/aws/sandbox.yaml` is a personal test environment (`rapid-sandbox-*` stacks) in the DNT dev
account, not RAPID's dev. It is the one environment deployed from a laptop, never by CI, and
its `AWS_ACCOUNT` pins it so credentials for any other account fail the deploy:

```console
cdk deploy --context env=sandbox --all --profile dnt-dev-admin --outputs-file cdk-outputs.json
SYNAPSE_AUTH_TOKEN_3324230=<PAT> python tools/setup_synapse_projects.py \
  --template config/synapse/sandbox.yaml --cdk-outputs cdk-outputs.json
aws --profile dnt-dev-admin secretsmanager put-secret-value \
  --secret-id rapid-sandbox-pipeline/synapse-pat/3324230 --secret-string '<PAT>'
```

Set one `SYNAPSE_AUTH_TOKEN_<id>` and put one `rapid-sandbox-pipeline/synapse-pat/<id>` secret
for each service account in `BUCKETS`.

### Adding a staging environment

For a dev → stage → prod flow, e.g. to try real provider data before prod:

1. A stage AWS account and its GitHub OIDC deploy role (Sage IT)
2. `config/aws/stage.yaml` with its own `BUCKETS` (bucket names are global, so new names) and
   `config/synapse/stage.yaml` with their projects
3. `"stage"` in `VALID_ENVS` (`src/utils.py`)
4. `.github/workflows/deploy-stage.yaml` (a copy of `deploy-dev.yaml`) and a `stage` branch
5. Promote `dev` → `stage` → `prod`

### One-time setup per environment

1. **Alarm email.** Set `ALARM_EMAIL` and confirm the SNS subscription email.

### Per service account

1. **Create the Synapse user and certify it.** An uncertified user can create the project, but
   not the `sts` folder or any file.
2. **Its PAT** (view, download and modify scopes), as the `SYNAPSE_AUTH_TOKEN_<id>` secret of
   the environment's GitHub environment (`dev`, `prod`), `<id>` being its Synapse user ID. The
   `synapse-setup` job logs in with it for its buckets' projects, and every deploy copies it into
   the pipeline's secret for that account (`<stack prefix>-pipeline/synapse-pat/<id>`) when it
   differs. To rotate it, update the GitHub secret and redeploy.

### Per provider bucket

1. Add the `BUCKETS` entry (`config/aws/{env}.yaml`), with its `service_account_id` (an existing
   account, or a new one set up as above), and its project
   (`config/synapse/{env}.yaml`), with a name not used anywhere in Synapse, and merge; CI deploys
   the bucket stack, then sets up its Synapse project, including the empty `sts` shim folder.
2. Give the provider's uploaders `view` on the project (`acl`). Once the project's access
   requirement is set, give each uploader `edit_delete` on the `sts` folder (`sts_acl`; Synapse
   refuses read-write STS credentials without DELETE). Upload credentials work only for those
   `sts_acl` lists.
3. Send the provider the `contribute.py` command the setup job prints in its log, with the
   `sts` folder's ID (also in the job summary).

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

Each run's receipt, items and outcome (`runs/<execution name>/`) and the Map's per-file results
(`runs/<execution name>/map/`: `REGISTERED` with `created` / `new version` / `unchanged`, or
`ERROR` with the error) are in the `ResultsBucketName` output bucket. Lambda logs carry one `{"event": "file_sync", ...}` line per
file.

Each sync Lambda run indexes `SYNC.files_per_batch` files (`config/aws/base.yaml`, default 25;
1 is one file per run), and `SYNC.max_concurrency` (default 20) run at once. Both are set from a
sandbox measurement of a large batch, with no code change.

### Dashboard

The pipeline stack's CloudWatch dashboard, named for the stack (`<PROJECT_NAME>-<env>-pipeline`), shows
every run together, then the run explorer, for one run (`src/dashboard.py`):

- **Runs**: the executions started, succeeded, failed, aborted and timed out; runs by outcome,
  and the longest run; the stack's alarms, with each Lambda's `Errors` alarm; **Recent runs**:
  time, batch, outcome (with how many Map batches failed), data files by status and the
  sidecar's own row's (`9998 REGISTERED 2 ERROR`, `3 REGISTERED + sidecar METADATA_MISSING`),
  seconds and run ID; **Failed, aborted and timed-out runs**, those
  that never reached Finalize included: time, outcome, error, run ID and cause; files indexed per
  minute; data files by status, summed over the runs in each period of the graph; and each Task and
  Map state's count, p50, p95 and longest seconds over all runs (a Map batch's `SyncFile` too),
  slowest first.
- **Lambdas, Synapse and queues**: each Lambda's invocations, errors, longest duration and
  throttles; each one's cold starts, average init, p95 and longest duration, highest memory use
  (% of its memory) and timeouts, from its `REPORT` lines; the Sync function's concurrency
  against `SYNC.max_concurrency` (each run's: runs at once add up); Synapse's HTTP status codes
  (requests, 429s and 5xx, from synapseclient's `HTTP Request:` log lines); WaitForSubmitter's
  duration, how long runs waited for their uploader's CloudTrail record; and both DLQs' depth
  and oldest message, with each EventBridge rule's failed invocations.
- **One run**: the run explorer, below.

#### Run explorer

The run explorer is a CloudWatch custom widget: its Lambda, `customWidget-<stack>-explorer`
(`src/lambda_explorer/`), returns the widget's HTML. CloudWatch runs no script in a widget, so a
link is a `cwdb-action` call to the same Lambda with the next level's parameters; each column,
label and badge has its help in its tooltip, from the field's or value's `title` and
`description` in [the schema](schema/README.md), and a **?** shows more on hover. Allow the
widget to run once (CloudWatch asks before it runs any custom widget). Its three levels:

1. **All runs** in the dashboard's time range, newest first, filtered by batch folder, `batchId`
   or outcome: when each started, its batch folder and `batchId`, its outcome (a colored badge,
   or the execution's status for one that never reached Finalize: running, busy, aborted, timed
   out), its data files registered, with findings and with errors (`+ sidecar` beside the count
   that the sidecar's own row's finding would be in: that row is not a file), its duration, its
   uploader (`known`, `other credentials`, `unknown` when no CloudTrail record came in time, or
   `not checked`), and its run ID, which opens the run. Step Functions' executions are the list; each
   run's details come from its `run_finalized` line or, until that line reaches Logs Insights,
   its `outcome.json`. A run that has neither yet (it is running, or log delivery is still under
   way: that can take a few minutes) shows `details pending`, and with a filter set it is listed
   under **Details pending** rather than left out.
2. **One run**: its outcome and a one-line reason (its cause, `rejected: <first issue>`, or
   `with findings: 3 MISSING, 1 METADATA_MISSING, the sidecar's METADATA_MISSING`); while it
   runs and for 5 minutes after it stops, `Logs still arriving: counts on this page may grow
   for a few minutes`; then a section for each question:
   - *Accepted*, *What needs fixing*, *Why it wasn't accepted* (rejected), *Why it failed*, or,
     without an outcome record, *Where it stopped*: every issue that rejected the batch, or the
     files that need action by status, with what clears each, and the next step for the
     outcome. A finding on the sidecar's own row is listed as the sidecar's: no section counts
     or lists that row as a file;
   - *What's now in Synapse*: the registered files and the batch's Synapse folder, links to the
     report (the RecordSet's version) and the files task, and the `METADATA_MISSING` files
     with their missing keys;
   - *What data it holds*: the files by modality, resource type and RDDC class;
   - *Who sent it, and how sensitive it is*: `submittedBy`, or why it is unknown, whether the
     sidecar came through a Synapse upload session, each sensitivity flag's count over the
     batch's files, and a lock taken over or held by another run;
   - *How it ran*: each stage's start, duration, attempts and end, the failures with their
     errors (a Lambda timeout or crash in a Map batch too), retries, Lambda timeouts, the run's
     own Synapse 429s and 5xx, and, with `TELEMETRY.enabled`, a link to its trace.
3. **One file**: its status and message, declared and actual size, MD5 and S3 version, every
   annotation, its Synapse entity and version, its provenance activity, its error, and the run's
   trace (in prod, file names are redacted in the spans).

Each level links back and shows its run ID and file key to copy. It reads AWS only, never
Synapse, and caches nothing: Step Functions' executions and histories (without any state's input
or output), each run's `outcome.json` (and `items.json`'s annotations for a run without one),
and Logs Insights: one query of Finalize's `run_finalized` lines for the list (and the
`outcome.json` of at most 50 runs that succeeded or failed without one), and for a run,
queries of the pipeline's own log groups over that run's start to its stop only, with one span
of `aws/spans` for its trace ID. A run without `outcome.json`, one that stopped before Finalize,
shows what Step Functions and its log lines have, and says `no outcome record`. Its queries are
stopped after 40 seconds, inside the Lambda's 60-second timeout. Every value from a sidecar, a
log line or Synapse is HTML-escaped, before a message's backtick pairs are shown as code, and
each call's parameters are JSON that cannot end its `cwdb-action`. Its role may only read: `s3:GetObject` on the results bucket's `runs/*` and
`s3:ListBucket`; `states:ListExecutions` on the state machine, and `DescribeExecution` and
`GetExecutionHistory` on its executions; and `logs:StartQuery` and `GetQueryResults` on the
pipeline's log groups and `aws/spans`, and `logs:StopQuery`, which has no resource.

Each log widget shows a few named columns, never a whole log line: an error, message or cause
is cut to its first 120 to 220 characters on one line, and a key to its file name (expand a row
in Logs Insights for the whole line). No widget lists the Lambda platform's `START`, `END`,
`REPORT` or `INIT_START` lines, library warnings, or synapseclient's `HTTP Request:` lines: the
`REPORT` lines are counted in cold starts, memory and timeouts, and the `HTTP Request:` lines in
Synapse's HTTP status codes.

The state machine logs every Step Functions event (`ALL`) without any state's input or output,
for the stage timings: about 7 events per Map batch and about 36 per run.

The run metrics come from Finalize's `run_finalized` log line, in CloudWatch's embedded metric
format, in the `<PROJECT_NAME>/Intake` namespace: `Runs` (1 per run) by `Environment` and
`Outcome`; and `Files` (the data files: every row of the report but the sidecar's own),
`DurationSeconds` (since the execution started), `BatchesFailed` (the Map's batches that
failed, which tells a failed batch from failed files: both read `indexing failed (<Error>)` in
the report) and a count of data files per status (`REGISTERED`, `MISSING`, ...) by
`Environment`. The sidecar's own row is no file: its status is the line's `sidecarStatus`
(null when it has no row), not a metric. No metric has a run or batch dimension: the run and
batch IDs are only on the line. Each of the pipeline's own JSON log lines about a run (`{"event": ...}`)
has its `runId`.

These log lines say which stage failed and why, with telemetry on or off:

| `event` | Logged by | Has |
|---|---|---|
| `stage_failed` (`ERROR`) | any stage whose handler raised (each Map batch attempt too) | `stage`, `runId`, `batchId`, `error` (type and message, at most 500 characters) |
| `stage_timeout` (`ERROR`) | any stage 10 s before its Lambda times out | `stage`, `runId`, `batchId`, and a Sync batch's `key`, the file it was on |
| `batch_busy` | Prepare, when a running execution holds the batch's lock | `holder`, that execution's run ID |
| `lock_taken_over` (`WARNING`) | Prepare, when it takes over a dead execution's lock | `holder`, the earlier run ID |
| `batch_prepared` | Prepare | `rejected`, `itemCount`, `issues` (a count) and `issueText` (the first 5 issues, at most 200 characters each) |
| `submitter_found` | WaitForSubmitter, once the uploader's record is there | `waitedSeconds`, and `known` (false: the sidecar was not uploaded with Synapse STS credentials) |
| `submitter_unknown` (`WARNING`) | WaitForSubmitter, when no record came in `SYNC.submitter_wait_seconds` | the record's `key` |
| `submitter_recorded` | the recorder | `lagSeconds`, how long after the upload CloudTrail delivered its record (no `runId`: it comes before the run looks) |
| `file_sync` | Sync, per file | `key`, `status`, `message`, and an `ERROR` file's `error` |
| `batch_failed` (`WARNING`) | Finalize, per failed Map batch | `error`, `cause`, `files` and `firstKey` |
| `report_failed` (`ERROR`) | Finalize | the traceback |

A `FAILED` run's Finalize gives the Fail state its cause, so the execution, its
`ExecutionFailed` event and the failure email say why: the caught step's error, how many Map
batches failed and the first one's error, how many rows are `ERROR` and their 3 most common
messages, the failed files' 3 most common errors (an exception's type and message, from Sync's
result for the file: the report's message has the type only), and why the report was not
published, each at most 300 characters.

### Telemetry

With `TELEMETRY.enabled` (`config/aws/{env}.yaml`; off in `base.yaml`, on in dev, sandbox and
prod, where `rapid.file.path`, `rapid.file.name` and `rapid.sidecar.key` are redacted), every
pipeline Lambda sends OpenTelemetry traces to CloudWatch: each stage, the steps inside Prepare
and Finalize, each file indexed (`index file`), and every AWS call (botocore) and Synapse call
(synapseclient's HTTP instrumentation). Each run is one trace: Prepare's span is its root, and
its `traceparent` travels in the run context to every later state and each Map batch. The
CloudTrail recorder is its own small trace. Telemetry never fails a run.

Each Lambda sends its spans as OTLP over HTTP (protobuf) to the region's X-Ray endpoint,
`https://xray.<region>.amazonaws.com/v1/traces`, signed with SigV4 with its own role's
credentials; the role may `xray:PutTraceSegments`, the action that endpoint authorizes. X-Ray
stores the spans as log events in the `aws/spans` log group. Find them in the CloudWatch console
under Application Signals, Transaction Search (filter on an attribute such as `rapid.run.id`,
then open a span's trace), or query `aws/spans` with Logs Insights. Every stage flushes its
spans before its handler returns, since Lambda may freeze or end the container then. An export
that fails, and a flush that does not finish, log a `span_export_failed` warning, so a span
missing from `aws/spans` is never silent.

The pipeline stack turns Transaction Search on (`AWS::XRay::TransactionSearchConfig`), with the
CloudWatch Logs resource policy that lets X-Ray write to `aws/spans`, and indexes 1% of spans as
X-Ray trace summaries. Transaction Search is a setting of the whole account and region, not of
the stack: while it is on, X-Ray puts every span and segment sent in that account and region, by
this pipeline or anything else, in `aws/spans` (billed as CloudWatch span ingestion), and indexes
1% of them as trace summaries. CloudFormation turns it on only while it is off. Turning
`TELEMETRY.enabled` off, or deleting the stack, turns Transaction Search off for the account and
region and keeps `aws/spans`. So each environment's pipeline stack owns its account's
Transaction Search setting: prod's owns the prod account's, as the sandbox's owns the sandbox
account's.

The pipeline's spans carry IDs, counts, statuses, sizes, timings and error messages; never
sidecar values, contributors' Synapse user IDs or credentials. Values that can identify someone
are only in `rapid.file.path`, `rapid.file.name`, `rapid.sidecar.key` and `exception.message`,
never in a span name. List an attribute in `TELEMETRY.redact_attributes` to have its value
replaced with `[REDACTED]` before export, on every span and span event (`exception.message`
also covers the stack trace and span status that repeat it). The instrumentation adds its own:
synapseclient's `synapse.file.name` and `user.id` (the service account) can be listed too, and
some of its span names include the name of the folder they store (`Folder_Store: <name>`): list
`span.name` to cut every span name at its first `: `. The query string of every `http.url` and
`url.full` value (a presigned URL's signature) is always removed before export, and from the URL
of every `HTTP Request:` log line, tracing on or off (the Lambdas' and the setup job's).

Each stage span's `faas.invocation_id` is the Lambda request ID, which is on every line of that
invocation's CloudWatch log, and its `faas.coldstart` is true on its process's first invocation.
Each Synapse login is a `synapse login` span. Each `index file` span has `rapid.file.status`, and
a failed file's span status has its error's type and message (redacted with
`exception.message`). Every span started in a stage span has the run's `rapid.run.id`, by which
the run explorer finds its trace.
