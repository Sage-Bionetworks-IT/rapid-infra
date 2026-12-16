# rapid-infra

rapid-infra deploys each RAPID data provider's S3 bucket and Synapse project with
[OpenTofu](https://opentofu.org/). A contributor uploads a batch of files to the bucket with STS
credentials from the project, the batch's `sidecar.json` last, and the sidecar's arrival indexes
the batch into the project, as Synapse files that point at the S3 objects.

## Documentation

The docs site, <https://sage-bionetworks-it.github.io/rapid-infra/>, is built from
[`docs/`](docs/) by Zensical ([`mkdocs.yml`](mkdocs.yml)), and published on each push to `dev`
by [`pages.yaml`](.github/workflows/pages.yaml).

| Section | For |
|---|---|
| [Contribute data](https://sage-bionetworks-it.github.io/rapid-infra/contribute/index.html) | Contributors: what an upload needs, and uploading a batch |
| [How it works](https://sage-bionetworks-it.github.io/rapid-infra/how-it-works/index.html) | Evaluators: the AWS resources, storage and access, what Synapse gets, and the sync pipeline |
| [Develop](https://sage-bionetworks-it.github.io/rapid-infra/develop/index.html) | Developers: adding a provider, changing the configuration, and deploying |
| [Reference](https://sage-bionetworks-it.github.io/rapid-infra/reference/index.html) | Every config key, and a glossary |

## Layout

| Path | Holds |
|---|---|
| [`config/aws/`](config/aws/) | Each environment's AWS config: `base.yaml`, deep-merged with `<env>.yaml` |
| [`config/synapse/`](config/synapse/) | Each environment's Synapse projects, one per bucket |
| [`schema/src/`](schema/src/) | The JSON Schema of each config object |
| [`infra/state.yaml`](infra/state.yaml) | The CloudFormation template of an account's OpenTofu state bucket and key |
| [`infra/aws/`](infra/aws/) | The OpenTofu root module of an environment's audit trail and sync pipeline, with its modules and tests |
| [`infra/bucket/`](infra/bucket/) | The OpenTofu root module of one provider bucket and its Synapse project, with its tests |
| [`infra/deploy.sh`](infra/deploy.sh) | Plans, then applies, one environment |
| [`infra/synapse-provider.sh`](infra/synapse-provider.sh) | Builds the Synapse provider with Go |
| [`src/`](src/) | The deploy's Python, and the sync pipeline's Lambda functions |
| [`tools/`](tools/) | `contribute.py` and the other scripts |
| [`tests/`](tests/) | The unit tests |
| [`docs/`](docs/) | The docs site's pages |

## Set up

The repository has a [dev container](https://containers.dev/) ([`.devcontainer/`](.devcontainer/))
with Python, Go and the AWS CLI. Its [`tools/setup.sh`](tools/setup.sh) installs OpenTofu
([`.opentofu-version`](.opentofu-version)) and tflint, each checked against a pinned SHA-256,
creates `.venv` and installs the pre-commit hooks. Open the folder in it from VS Code ("Dev
Containers: Open Folder in Container...") or in a GitHub Codespace. Outside it, run
`./tools/setup.sh`, or by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate   # or python3.13 -m venv .venv
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install                       # needs tofu and tflint on PATH, and tflint --init
```

## Test

```console
eval "$(infra/synapse-provider.sh build/providers)"   # needs Go: builds the Synapse provider
for root in infra/aws infra/bucket; do
  tofu -chdir=$root init -backend=false -lockfile=readonly
  tofu -chdir=$root test                 # each root's tests, with mock providers
done
python -m pytest tests/ -v               # unit tests, no Docker or AWS needed
pre-commit run --all-files
```

After a change to [`schema/src/`](schema/src/), or to an example config, regenerate the
configuration reference and the bundled schema, which a unit test checks:

```console
python tools/make_schema_docs.py
python -m zensical serve                 # the docs site at http://localhost:8000
```
