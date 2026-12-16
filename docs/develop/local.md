# Running the local stack

The `local` stack runs rapid-infra's executors, the [executor design](../how-it-works/index.md#the-executor-design), on a [synapse-in-a-box](https://github.com/Sage-Bionetworks/synapse-in-a-box) sandbox, invoked by the sandbox's Synapse.
The sandbox's LocalStack runs the functions, and its AWS emulator every other AWS service.
A batch then goes through the real Invoke, Prepare, Sync and Finalize, and the QC run it chains to, with only AWS emulated.
Nothing in it is real: the AWS account is `000000000000`, its keys are `test`, and the users are the local Synapse's.

## What you need

- A synapse-in-a-box sandbox that is up with `./sandbox.sh lambda on`, on a feature whose backend has the executor API ([Synapse-Repository-Services #5978](https://github.com/Sage-Bionetworks/Synapse-Repository-Services/pull/5978)) and whose Stack Builder has its `TASK_SUBMISSION` queue ([Synapse-Stack-Builder #1009](https://github.com/Sage-Bionetworks/Synapse-Stack-Builder/pull/1009)). The sandbox's `AGENTS.md` makes a feature with `./sandbox.sh worktree new`.
- Docker, the [Pulumi CLI](https://www.pulumi.com/docs/iac/download-install/) on your `PATH`, and [uv](https://docs.astral.sh/uv/).
- The program's environment, as for every stack: `uv venv --python 3.13 infra/.venv && uv pip install --python infra/.venv -r requirements.txt pip`.
- A `python3` on your `PATH` with the tools' packages ([`tools/requirements.txt`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/requirements.txt)), `pulumi`, and a [synapseformation](https://github.com/Sage-Bionetworks/synapseformation) newer than 1.1.0, which honours `SYNAPSEFORMATION_ENDPOINT`. The `project` step refuses an older synapseformation, which would log in to production Synapse, and its Pulumi plugin runs this `python3`.

## Run it

In this checkout, with the sandbox's admin secret:

```console
export SYNAPSE_LOCAL_ADMIN_BASIC_AUTH="admin:$(cat <the sandbox>/build/admin-secret)"
python3 tools/local_stack.py up
python3 tools/local_stack.py verify
```

`SYNAPSE_LOCAL_ADMIN_BASIC_AUTH` is the sandbox's bootstrap admin, with which `setup` makes the users.
Later commands keep the checkout's state in `.local/` until `down`.

## What `up` does

`up` deploys the executors, registers them, sets up the provider's project and saves its Upload Task.
Each step sets the sandbox's AWS keys, its endpoint and the local Pulumi state for itself, so none of it reaches AWS or your Pulumi login.

| Step | Command |
|---|---|
| The users, the OAuth clients and their secrets, the sidecar schema, the Pulumi state bucket and key, and the config | `python tools/local_stack.py setup` |
| The deploy | `cd infra && pulumi stack select --create local && pulumi up --stack local`, with the shell below |
| The exchange policies and the registrations | `python tools/local_stack.py register` |
| The project | `python tools/local_stack.py project` |
| The Upload Task | `SYNAPSE_AUTH_TOKEN=<the data manager's token> python tools/data_manager.py --env local --bucket rapid-local-provider upload-task` |

**Result:** on the sandbox's LocalStack, the functions and their two front doors as function URLs.
In its AWS emulator, the intake state machine with an activity per function, the cleanup state machine, the buckets, the key, the queue, the alarms and the audit trail ([What the executor design deploys](add-a-provider.md#what-the-executor-design-deploys)).
In the local Synapse, both executors are registered, and the provider's project has its folders, its storage locations on `rapid-local-provider` and its Upload Task ([What connects a data manager's provider to Synapse](add-a-provider.md#what-connects-in-the-executor-design)).
The users' tokens and passwords and the clients' secrets are in `.local/state.json` (mode 0600), never in a config file.
Run again, `up` changes nothing.

**Example:** `up` on a stack that is up already, on 2026-12-16.

```console
$ python tools/local_stack.py up
data manager 3412399, contributor 3412400, ACT 3412401
wrote config/aws/local.yaml, config/synapse/local.yaml and .local/state.json
...
Resources:
    99 unchanged
registered rapid-intake
registered cirro-qc-stub
...
Resources:
    16 unchanged
project syn9602645, folders {'data': 'syn9602648', 'submissions': 'syn9602647', 'reports': 'syn9602649', 'sts': 'syn9602646'}: {'same': 16}
Upload Task 1001
```

To run `pulumi` yourself, point the shell at the sandbox and the local state, as `local_stack.py` does:

```console
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_REGION=us-east-1 AWS_ENDPOINT_URL=http://localhost:4566
export PULUMI_BACKEND_URL='s3://rapid-local-pulumi-state-000000000000/aws?region=us-east-1&use_path_style=true'
export PULUMI_CONFIG_PASSPHRASE=
```

The passphrase is empty because [`infra/Pulumi.local.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/Pulumi.local.yaml) holds no secret.
That file also sends the AWS provider's Lambda calls to the sandbox's LocalStack, `http://localhost:4567`; `AWS_ENDPOINT_URL` is its AWS emulator.

## What `verify` does

`verify` writes [`tools/make_fixtures.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/make_fixtures.py)'s `good` batch with a new batch ID, uploads and submits it as the contributor with [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py), and follows the run as the contributor, then the QC run it chains to, until each completes. Between the two, it reads the batch's report and lists its files, as the contributor too.

**Result:** the last line starts with `OK`, and the command exits 0.
Each file is in the `data` folder at its S3 key, with its annotations and provenance, and the report is in `intake-reports`.
[Sending a batch](../contribute/send-a-batch.md) shows the same steps one by one, on this stack.

**Example:**

```console
$ python tools/local_stack.py verify
uploaded s3://rapid-local-provider/example-source-local/verify-20261216-230209/docs/README.txt
uploaded s3://rapid-local-provider/example-source-local/verify-20261216-230209/fhir/Patient.ndjson
uploaded s3://rapid-local-provider/example-source-local/verify-20261216-230209/registry/visits.csv
submitted _sidecar.json: {"runId": 5, "taskId": 1001, ..., "state": "PENDING", ..., "batchId": "verify-20261216-230209", ...}
run 5: PENDING
run 5: RUNNING
run 5: RUNNING preparing: checking the sidecar and its folder
run 5: RUNNING prepared: 3 files
run 5: RUNNING registering 3 files
run 5: RUNNING publishing the report
run 5: COMPLETED SUCCEEDED publishing the report
the report: 3 rows; the files: Patient.ndjson, README.txt, visits.csv
run 6: PENDING
run 6: COMPLETED SUCCEEDED checking synapse-run://samplesheet.csv of run 5 of task 1001
OK: batch verify-20261216-230209, run 5 SUCCEEDED, then QC task 1003's run 6 SUCCEEDED
```

Then check that no token was left anywhere, with the sandbox's keys and endpoint in the shell ([Check that no token is left](deploy.md#check-that-no-token-is-left)):

```console
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1 AWS_ENDPOINT_URL=http://localhost:4566 \
  SYNAPSE_AUTH_TOKEN=<the contributor's token> python tools/check_no_token.py --env local
```

The stack has no apply executor, so its state machine and log group count nothing.

## Take it down

`python tools/local_stack.py down` empties the stack's buckets, destroys the stack, the project and the registrations, then clears `.local/`.
Pulumi keeps the audit bucket, as on AWS.

## How the local Synapse and the executors reach each other

| From | To | Address |
|---|---|---|
| A function | The local Synapse | `http://backend:8080/services-repository-develop-SNAPSHOT`, on the sandbox's Docker network: [`SYNAPSE.api_url`](../reference/schemas.md#awsconfig.synapse.api_url) |
| A function | AWS | The sandbox's AWS emulator, `http://localhost.localstack.cloud:4566` on its Docker network: each function's `AWS_ENDPOINT_URL` |
| The local Synapse | A function URL | `http://localhost:8082/lambda-url/<url-id>/`, the sandbox's front door's route to LocalStack's `<url-id>.lambda-url.us-east-1.localhost.localstack.cloud`. `register` registers each executor at this address. |
| The host | A function URL | `http://localhost:8080/lambda-url/<url-id>/` |
| A state machine | A function | The activity `lambda-<function name>`, whose tasks the sandbox's `lambda-bridge` runs on the function |

- **The registrations.** The local Synapse accepts an `http://localhost:<port>` executor endpoint, so `rapid-intake`'s `endpointUrl` and `cirro-qc-stub`'s `launchUrl` are its own addresses of the two function URLs.
- **The tokens.** The front doors accept run tokens from [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint), not from the address they call.
- **The users.** `setup` makes the data manager, the contributor and the ACT member, `rapid-local-dm`, `rapid-local-contributor` and `rapid-local-act`, as the sandbox's admin. It saves a user's password in `.local/state.json` when it makes the user, for signing in to the sandbox's web client.

## How it differs from AWS { #how-it-differs-from-aws }

| On AWS | Locally | Why |
|---|---|---|
| The apply executor sets up the project | `local_stack.py project` does, with the same template, applied the same way ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)) | The apply executor is an image, and the sandbox's LocalStack has no ECR, so the local config registers no `rapid-infra-apply` client. |
| The functions call Synapse at [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint) | They call [`SYNAPSE.api_url`](../reference/schemas.md#awsconfig.synapse.api_url), its Docker network address, and still accept only the tokens of the Synapse stack at `endpoint` | [How the local Synapse and the executors reach each other](#how-the-local-synapse-and-the-executors-reach-each-other) |
| The functions are `arm64` | `x86_64` (`rapid:architecture`) | On an x86_64 host LocalStack emulates `arm64`, and the functions then start too slowly for it |
| A state machine's task names its function | It names the function's activity, `lambda-<function name>` (`rapid:localstack`) | The emulator's Step Functions cannot invoke LocalStack's functions |
| A stopped run's EventBridge rule invokes Cleanup | It starts `rapid-local-cleanup`, a one-step state machine that runs Cleanup through its activity (`rapid:localstack`) | The emulator's EventBridge cannot invoke LocalStack's functions either |
| The provider bucket's policy takes an upload only with `s3:ObjectCreationOperation`, and denies Synapse's accounts any write to `owner.txt` | Neither (`rapid:localstack`) | The emulator rejects that condition key, and its one account is both Synapse's and the deploy's, so the deny would also stop the deploy's own `owner.txt` |
| A function's log is in its log group | It is in its LocalStack container's output, kept 10 minutes after its last call | LocalStack serves Lambda alone, so no CloudWatch log group gets it |

`rapid:architecture` and `rapid:localstack` are settings of the local stack in [`infra/Pulumi.local.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/Pulumi.local.yaml).
