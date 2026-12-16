# rapid-infra

rapid-infra registers RAPID providers' data in Synapse as a Synapse executor.
Each provider gets its own S3 bucket, connected to its own Synapse project.

1. A contributor uploads a batch's files to the provider's bucket, with read-write STS credentials from the project's `sts` folder.
2. The contributor submits the batch's [RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html), which lists the files, to the project's Upload Task in Synapse.
3. Synapse invokes the `rapid-intake` executor for the run, and the executor acts for the bucket's data manager on that run only.
4. The run checks the batch, registers each file as a Synapse file that points at its S3 object, so no data is copied, publishes the batch's report to the project, and completes the run.

`tools/contribute.py` does steps 1 and 2 in one command.

Steps 2 to 4 run only in the [executor design](https://sage-bionetworks-it.github.io/rapid-infra/how-it-works/index.html#the-executor-design), an environment whose `SYNAPSE.executors` registers an executor, since they need Synapse's Upload Task from [Synapse-Repository-Services #5978](https://github.com/Sage-Bionetworks/Synapse-Repository-Services/pull/5978).
Against production Synapse, an environment deploys each provider's bucket and sets up its project with the `sts` folder, so step 1 works.

## Documentation

The site, [sage-bionetworks-it.github.io/rapid-infra](https://sage-bionetworks-it.github.io/rapid-infra/), is built from [`docs/`](docs/):

| For | Read |
|---|---|
| Contributors | [Contribute data](https://sage-bionetworks-it.github.io/rapid-infra/contribute/index.html): send a batch, read its report, fix what it finds |
| Evaluators | [How it works](https://sage-bionetworks-it.github.io/rapid-infra/how-it-works/index.html): a run's stages, storage and access, and what Synapse gets |
| Developers | [Develop](https://sage-bionetworks-it.github.io/rapid-infra/develop/index.html): add a provider, change the configuration, deploy, and run it all locally |
| Every config key | [Configuration and records](https://sage-bionetworks-it.github.io/rapid-infra/reference/schemas.html) |

## How it deploys

A [Pulumi](https://www.pulumi.com/docs/iac/) program, [`infra/`](infra/), deploys every AWS resource of an environment as one stack: the provider buckets, and the audit bucket and its CloudTrail trail; and, where `SYNAPSE.executors` registers an executor, the executors' functions and state machines, the results bucket, and the alarms and dashboard.
It reads two YAML files per environment, [`config/aws/<env>.yaml`](config/aws/) and [`config/synapse/<env>.yaml`](config/synapse/), which the JSON Schemas in [`schema/src/`](schema/src/) validate.

- **CI deploys.** A pull request into `dev` runs the tests and pre-commit hooks. Merging it runs [`infra/deploy.sh`](infra/deploy.sh) `dev` in the dev account, and a `dev` → `prod` pull request does the same for prod ([Deploying](https://sage-bionetworks-it.github.io/rapid-infra/develop/deploy.html)). The script runs `pulumi up --stack dev` with an AWS role, then [`infra/projects.py`](infra/projects.py).
- **Synapse setup runs as the bucket's service account.** `infra/projects.py` applies each project whose bucket names a `service_account_id`, as the Pulumi stack `<env>-<bucket_name>`, with that account's token from the GitHub environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret.
- **In the executor design, Synapse setup runs as the data manager.** `tools/data_manager.py apply` starts a run of the bucket's config task, for which Synapse invokes the `rapid-infra-apply` executor, which applies the project's template with synapseformation acting for the data manager. `tools/data_manager.py upload-task` then saves the project's Upload Task.
- **Locally.** `python tools/local_stack.py up` runs the executors on a [synapse-in-a-box](https://github.com/Sage-Bionetworks/synapse-in-a-box) sandbox with `./sandbox.sh lambda on`, against its Synapse ([Running the local stack](https://sage-bionetworks-it.github.io/rapid-infra/develop/local.html)).

## Layout

| Path | Holds |
|---|---|
| [`infra/`](infra/) | The Pulumi program, `state.yaml` (the CloudFormation stack of its state bucket and key), `deploy.sh`, which deploys an environment, and `projects.py`, which applies the service accounts' Synapse projects |
| [`src/`](src/) | The executors' Lambda code: Invoke, Prepare, Sync, Finalize, Cleanup, the apply executor and the cirro-qc-stub, and the run explorer; and `synapse_stack.py`, which applies a Synapse project |
| [`config/`](config/) | The YAML config, one pair of files per environment |
| [`schema/`](schema/) | The config's JSON Schemas, and the files generated from them |
| [`tools/`](tools/) | `contribute.py`, `data_manager.py`, `local_stack.py`, `check_no_token.py`, `make_fixtures.py`, `make_schema_docs.py` and `copy_synapse_theme.py` |
| [`docs/`](docs/) | The documentation site, built with [Zensical](https://zensical.org/) ([`mkdocs.yml`](mkdocs.yml)) |
| [`tests/`](tests/) | The unit tests, the Pulumi program's included |

## Development

The repo has a [dev container](https://containers.dev/) (`.devcontainer/`) with Python, the AWS CLI and Docker.
The tests need a Linux host, since the validator they run is a Linux binary: on another OS, run them in the dev container.
Outside it, `./tools/setup.sh` installs the Pulumi CLI, creates `.venv` and the Pulumi program's `infra/.venv`, and installs the pre-commit hooks.
To do the same by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install

python -m pytest tests/ -v                      # the unit tests, the Pulumi program's with Pulumi's mocks: no AWS; the first run builds the validator with Docker
python -m pytest tests/ -m "not integration"    # no Docker: leaves out the tests that run the validator
pre-commit run --all-files
python tools/make_schema_docs.py                # after a change to schema/src/: writes schema/ and docs/reference/schemas.md
python -m zensical build --strict               # the documentation site, into site/
```

The Pulumi program has its own environment, `infra/.venv` ([Deploying](https://sage-bionetworks-it.github.io/rapid-infra/develop/deploy.html#deploy-from-a-laptop)).

## Indexing code

`src/lambda_sync/indexer.py` is ported from [s3-synapse-sync](https://github.com/Sage-Bionetworks/s3-synapse-sync) (Apache-2.0; attribution in the module docstring).
Only the indexing core is ported, and the module makes no S3 call.
The module docstring lists what differs from s3-synapse-sync.

## License

[Apache License 2.0](LICENSE).
