# rapid-infra

Layout and setup: [README.md](README.md). User-facing docs: [docs/](docs/).

## Checks

CI's [test.yaml](.github/workflows/test.yaml), run locally from the repo root (`./tools/setup.sh` installs the pinned tofu and tflint, `.venv` and the hooks):

```console
pre-commit run --all-files                            # needs tofu and tflint on PATH, and `tflint --init` once
eval "$(infra/synapse-provider.sh build/providers)"   # builds the Synapse provider with Go; exports TF_CLI_CONFIG_FILE
export TF_VAR_env=test TF_VAR_config_dir=tests/config # the backend and the provider for_each read these before any test variable
tofu -chdir=infra init -backend=false -input=false -lockfile=readonly
tofu -chdir=infra validate
tofu -chdir=infra test
python -m pytest tests/ -v                            # in the same shell as the lines above
```

## Writing

- Docs, code comments, commit messages and PR text describe the design as it is, in present tense: never compare it with an earlier or removed design ("used to", "now", "no longer").
- Commit subjects are imperative and name the behavior, such as `Email each failed run through a role of the failed-run rule's own`.
- PR text links every file, config key and resource it names.

## Config

- How `config/aws/<env>.yaml` merges over `config/aws/base.yaml`, and which deploy step applies each key: [docs/develop/change-config.md](docs/develop/change-config.md).
- Each config file's first line is `# yaml-language-server: $schema=../../schema/rapid-config.schema.json#/definitions/<root>`, with `AwsEnvConfig` for `config/aws/` and `SynapseTemplate` for `config/synapse/`; `tests/unit/test_config_schema.py` checks each file against the root it names.
- An environment's `SYNAPSE.endpoint` never changes, because its state holds Synapse IDs that mean other entities, or none, on another stack.

## Pins

- `tools/setup.sh` pins the SHA-256 of each platform's OpenTofu and tflint download: a new `.opentofu-version` needs its four hashes there, and a new tflint version changes `tools/setup.sh` and `.github/workflows/test.yaml` together.
- Every GitHub Action is pinned by commit SHA with a `# vX.Y.Z` comment, and every checkout sets `persist-credentials: false`.

## docs/

- Never add a CLAUDE.md under `docs/`: Zensical publishes every Markdown file there as a page, and the strict build fails on its links.
- Zensical builds the site from `mkdocs.yml`, which holds the nav; `python -m zensical serve` previews it at http://localhost:8000.
- `tests/unit/test_config_schema.py` builds the site with `--strict`, so every link in `docs/` must resolve.
- A docs page holds one sentence per line.
- A docs page links every named symbol: a config key to its row of `docs/reference/schemas.md` (such as `../reference/schemas.md#bucket.service_account_id`), and a term to `docs/reference/glossary.md#<term>`.
- A docs page links a repository file with a reference-style link at its foot to `https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/<path>`, or `tree/dev/<path>` for a folder, because the built site holds no repository file.
- A docs heading that another page links to gets an explicit anchor, `## Title { #anchor }`.
- Docs pages link the RDDC model's terms and the sidecar's format to https://sage-bionetworks.github.io/rddc-model/ and never restate them.

## tools/

- `tools/contribute.py`'s pre-upload checks are repeated in the boto3 script of [docs/contribute/upload-with-other-tools.md](docs/contribute/upload-with-other-tools.md): change both together.
