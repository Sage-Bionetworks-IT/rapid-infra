# rapid-infra

rapid-infra gives each RAPID provider its own S3 bucket, connected to its own Synapse project, against production Synapse.

1. Two YAML files per environment declare each provider: a [`BUCKETS`](config/aws/) entry and a [`projects`](config/synapse/) entry.
2. A merge into the environment's branch deploys the provider's bucket and the audit trail with Pulumi, then applies the provider's Synapse project as the bucket's service account.
3. A contributor uploads a batch's files to the bucket, with read-write STS credentials from the project's `sts` folder. The bucket accepts each new file, and refuses any upload that would read, delete or overwrite an object.

## Documentation

The site, [sage-bionetworks-it.github.io/rapid-infra](https://sage-bionetworks-it.github.io/rapid-infra/), is built from [`docs/`](docs/):

| For | Read |
|---|---|
| Contributors | [Contribute data](https://sage-bionetworks-it.github.io/rapid-infra/contribute/index.html): get upload credentials and upload a batch |
| Evaluators | [How it works](https://sage-bionetworks-it.github.io/rapid-infra/how-it-works/index.html): what one deploy makes, storage and access, and what Synapse gets |
| Developers | [Develop](https://sage-bionetworks-it.github.io/rapid-infra/develop/index.html): add a provider, change the configuration, and deploy |
| Every config key | [Configuration](https://sage-bionetworks-it.github.io/rapid-infra/reference/schemas.html) |

## How it deploys

A [Pulumi](https://www.pulumi.com/docs/iac/) program, [`infra/`](infra/), deploys every AWS resource of an environment as one stack: the provider buckets, and the audit bucket and its CloudTrail trail.
It reads two YAML files per environment, [`config/aws/<env>.yaml`](config/aws/) and [`config/synapse/<env>.yaml`](config/synapse/), which the JSON Schemas in [`schema/src/`](schema/src/) validate.

- **CI deploys.** A pull request into `dev` runs the tests and pre-commit hooks. Merging it runs [`infra/deploy.sh`](infra/deploy.sh) `dev` in the dev account, and a `dev` → `prod` pull request does the same for prod ([Deploying](https://sage-bionetworks-it.github.io/rapid-infra/develop/deploy.html)). The script deploys [`infra/state.yaml`](infra/state.yaml), runs `pulumi up --refresh --stack dev` with an AWS role, then runs [`infra/projects.py`](infra/projects.py).
- **Synapse setup runs as the bucket's service account.** `infra/projects.py` applies each bucket's project as the Pulumi stack `<env>-<bucket_name>`, with the token of the bucket's `service_account_id` from the GitHub environment's `SYNAPSE_SERVICE_ACCOUNT_TOKENS` secret.

## Layout

| Path | Holds |
|---|---|
| [`infra/`](infra/) | The Pulumi program, `state.yaml` (the CloudFormation stack of its state bucket and key), `deploy.sh`, which deploys an environment, and `projects.py`, which applies the service accounts' Synapse projects |
| [`src/`](src/) | The config's loader and schema checks, the Synapse template's compiler, and `synapse_stack.py`, which applies a Synapse project |
| [`config/`](config/) | The YAML config, one pair of files per environment |
| [`schema/`](schema/) | The config's JSON Schemas, and the files generated from them |
| [`tools/`](tools/) | `contribute.py`, which uploads a folder to a provider bucket with Synapse STS credentials; `contribute_mock_data.py`, which uploads the mock FHIR dataset to dev with it; `make_schema_docs.py`, which writes the generated schema files; and `setup.sh` |
| [`docs/`](docs/) | The documentation site, built with [Zensical](https://zensical.org/) ([`mkdocs.yml`](mkdocs.yml)) |
| [`tests/`](tests/) | The unit tests, the Pulumi program's included |

## Development

The repo has a [dev container](https://containers.dev/) (`.devcontainer/`) with Python and the AWS CLI.
Outside it, `./tools/setup.sh` installs the Pulumi CLI, creates `.venv` and the Pulumi program's `infra/.venv`, and installs the pre-commit hooks.
To do the same by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install

python -m pytest tests/ -v                      # the unit tests, the Pulumi program's with Pulumi's mocks: no AWS
pre-commit run --all-files
python tools/make_schema_docs.py                # after a change to schema/src/: writes schema/ and docs/reference/schemas.md
python -m zensical build --strict               # the documentation site, into site/
```

The Pulumi program has its own environment, `infra/.venv` ([Deploying](https://sage-bionetworks-it.github.io/rapid-infra/develop/deploy.html)).

## License

[Apache License 2.0](LICENSE).
