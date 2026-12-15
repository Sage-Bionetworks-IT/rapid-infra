# Running the local stack

The `local` stack runs rapid-infra's executors, the [executor design](../how-it-works/index.md#the-executor-design), on [LocalStack](https://www.localstack.cloud/), invoked by a Synapse that runs on your machine.
A batch then goes through the real Invoke, Prepare, Sync and Finalize, and the QC run it chains to, with only AWS emulated.
Nothing in it is real: the AWS account is LocalStack's `000000000000`, its keys are `test`, and the users are the local Synapse's.

## What you need

- A [Synapse-Repository-Services](https://github.com/Sage-Bionetworks/Synapse-Repository-Services) checkout of a branch with the executor API, whose `./local/synapse` runs a local Synapse (its `local/README.md`).
- Docker, the [Pulumi CLI](https://www.pulumi.com/docs/iac/download-install/) on your `PATH`, and [uv](https://docs.astral.sh/uv/).
- The program's environment, as for every stack: `uv venv --python 3.13 infra/.venv && uv pip install --python infra/.venv -r requirements.txt pip`.
- A `python3` on your `PATH` with the tools' packages ([`tools/requirements.txt`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/requirements.txt)), `pulumi`, and a [synapseformation](https://github.com/Sage-Bionetworks/synapseformation) newer than 1.1.0, which honours `SYNAPSEFORMATION_ENDPOINT`. The `project` step refuses an older synapseformation, which would log in to production Synapse.

## Run it with one command

In the Synapse checkout, name this checkout:

```console
SYNAPSE_LOCAL_LAMBDA=1 SYNAPSE_LOCAL_RAPID=../rapid-infra ./local/synapse up
```

`SYNAPSE_LOCAL_LAMBDA=1` lets LocalStack run the functions, each in a container on the local Synapse's Docker network.
`SYNAPSE_LOCAL_RAPID` makes `./local/synapse` run this checkout's [`tools/local_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) with its own commands:

| `./local/synapse` | Then runs, in this checkout |
|---|---|
| `up` | `python3 tools/local_stack.py up`, once the local Synapse is seeded |
| `verify` | `python3 tools/local_stack.py verify`, after its own checks |
| `down` | `python3 tools/local_stack.py down`, before it stops the local Synapse |

Each runs on the host, with `SYNAPSE_LOCAL_STATE` naming the local Synapse's `local/.state/users.json`, the users that its seed writes.
Later commands keep the checkout until `down`.

## What `up` does

`up` deploys the executors, registers them, sets up the provider's project and saves its Upload Task.
Each step sets LocalStack's keys, its endpoint and the local Pulumi state for itself, so none of it reaches AWS or your Pulumi login.

| Step | Command |
|---|---|
| The OAuth clients and their secrets, the sidecar schema, the Pulumi state bucket and key, and the config | `python tools/local_stack.py setup` |
| The deploy | `cd infra && pulumi stack select --create local && pulumi up --stack local`, with the shell below |
| The exchange policies and the registrations | `python tools/local_stack.py register` |
| The project | `python tools/local_stack.py project` |
| The Upload Task | `SYNAPSE_AUTH_TOKEN=<the data manager's token> python tools/data_manager.py --env local --bucket rapid-local-provider upload-task` |

**Result:** on LocalStack, the functions, their two front doors as function URLs, the intake state machine, the buckets, the key, the queue and the alarms ([What the executor design deploys](add-a-provider.md#what-the-executor-design-deploys)).
In the local Synapse, both executors are registered, and the provider's project has its folders, its storage locations on `rapid-local-provider` and its Upload Task ([What connects a data manager's provider to Synapse](add-a-provider.md#what-connects-in-the-executor-design)).
The users' tokens and the clients' secrets are in `.local/state.json` (mode 0600), never in a config file.
Run again, `up` changes nothing.

**Example:** `up` on a stack that is up already, on 2026-12-13.

```console
$ python tools/local_stack.py up
...
Resources:
    95 unchanged
registered rapid-intake
registered cirro-qc-stub
...
Resources:
    14 unchanged
project syn9602620, folders {'data': 'syn9602624', 'submissions': 'syn9602622', 'reports': 'syn9602623', 'sts': 'syn9602621'}: {'same': 14}
Upload Task 1001
```

To run `pulumi` yourself, point the shell at LocalStack and the local state, as `local_stack.py` does:

```console
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_REGION=us-east-1 AWS_ENDPOINT_URL=http://localhost:4566
export PULUMI_BACKEND_URL='s3://rapid-local-pulumi-state-000000000000/aws?region=us-east-1&use_path_style=true'
export PULUMI_CONFIG_PASSPHRASE=
```

The passphrase is empty because [`infra/Pulumi.local.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/Pulumi.local.yaml) holds no secret.

## What `verify` does

`verify` writes [`tools/make_fixtures.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/make_fixtures.py)'s `good` batch with a new batch ID, uploads and submits it as the contributor with [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py), and follows the run as the contributor, then the QC run it chains to, until each completes. Between the two, it reads the batch's report and lists its files, as the contributor too.

**Result:** the last line starts with `OK`, and the command exits 0.
Each file is in the `data` folder at its S3 key, with its annotations and provenance, and the report is in `intake-reports`.
[Sending a batch](../contribute/send-a-batch.md) shows the same steps one by one, on this stack.

**Example:**

```console
$ python tools/local_stack.py verify
uploaded s3://rapid-local-provider/example-source-local/verify-20261213-065759/docs/README.txt
uploaded s3://rapid-local-provider/example-source-local/verify-20261213-065759/fhir/Patient.ndjson
uploaded s3://rapid-local-provider/example-source-local/verify-20261213-065759/registry/visits.csv
submitted _sidecar.json: {"runId": 114, "taskId": 1001, ..., "state": "PENDING", ..., "batchId": "verify-20261213-065759", ...}
run 114: PENDING
run 114: RUNNING
run 114: RUNNING prepared: 3 files
run 114: COMPLETED SUCCEEDED publishing the report
the report: 3 rows; the files: Patient.ndjson, README.txt, visits.csv
run 115: PENDING
run 115: COMPLETED SUCCEEDED checking synapse-run://samplesheet.csv of run 114 of task 1001
OK: batch verify-20261213-065759, run 114 SUCCEEDED, then QC task 1135's run 115 SUCCEEDED
```

Then check that no token was left anywhere, with LocalStack's keys and endpoint in the shell ([Check that no token is left](deploy.md#check-that-no-token-is-left)):

```console
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1 AWS_ENDPOINT_URL=http://localhost:4566 \
  SYNAPSE_AUTH_TOKEN=<the contributor's token> python tools/check_no_token.py --env local
```

The stack has no apply executor, so its state machine and log group count nothing.

## Take it down

`python tools/local_stack.py down`, which `./local/synapse down` runs, empties the stack's buckets, destroys the stack, the project and the registrations, then clears `.local/`.

## How the local Synapse and the executors reach each other

| From | To | Address |
|---|---|---|
| A function | The local Synapse | `http://backend:8080/services-repository-develop-SNAPSHOT`, on its Docker network: [`SYNAPSE.api_url`](../reference/schemas.md#awsconfig.synapse.api_url) |
| The local Synapse | A function URL | `http://localhost:8082/lambda-url/<url-id>/`, its front door's route to LocalStack's `<url-id>.lambda-url.us-east-1.localhost.localstack.cloud`. `register` registers each executor at this address. |
| The host | A function URL | `http://localhost:8080/lambda-url/<url-id>/` |

- **The registrations.** The local Synapse accepts an `http://localhost:<port>` executor endpoint, so `rapid-intake`'s `endpointUrl` and `cirro-qc-stub`'s `launchUrl` are its own addresses of the two function URLs.
- **The tokens.** The front doors accept run tokens from [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint), not from the address they call.
- **The users.** [`tools/local_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/local_stack.py) reads the local Synapse's users from the `local/.state/users.json` that its seed writes. Set `SYNAPSE_LOCAL_STATE` to that file when you run `local_stack.py` yourself and your Synapse checkout is not a sibling of this one named `Synapse-Repository-Services`. Without the file, `setup` makes the users itself.

## How it differs from AWS { #how-it-differs-from-aws }

| On AWS | Locally | Why |
|---|---|---|
| The apply executor sets up the project | `local_stack.py project` does, with the same template, applied the same way ([`src/synapse_stack.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/src/synapse_stack.py)) | The apply executor is an image, and LocalStack's free edition has no ECR, so the local config registers no `rapid-infra-apply` client. |
| The functions call Synapse at [`SYNAPSE.endpoint`](../reference/schemas.md#awsconfig.synapse.endpoint) | They call [`SYNAPSE.api_url`](../reference/schemas.md#awsconfig.synapse.api_url), its Docker network address, and still accept only the tokens of the Synapse stack at `endpoint` | [How the local Synapse and the executors reach each other](#how-the-local-synapse-and-the-executors-reach-each-other) |
| The functions are `arm64` | `x86_64` (`rapid:architecture`) | On an x86_64 host LocalStack emulates `arm64`, and the functions then start too slowly for it |
| Sync indexes [`files_per_batch`](../reference/schemas.md#sync.files_per_batch) files per invocation | One | LocalStack runs a Distributed Map's `ItemSelector`, not its `ItemBatcher` |
| The Map writes its results to the results bucket, for Finalize | They stay in the state (`rapid:localstack`) | LocalStack 4.14 writes a `ResultWriter`'s manifest but none of its results |
| The alarms are tagged | They are not (`rapid:localstack`) | LocalStack 4.14 answers 500 to `DescribeAlarms` for a tagged alarm in the protocol the AWS provider uses |

`rapid:architecture` and `rapid:localstack` are settings of the local stack in [`infra/Pulumi.local.yaml`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/infra/Pulumi.local.yaml).
