# tests/

- Run pytest from the repo root, because tests open `config/`, `docs/` and `schema/` by relative path.
- `tests/conftest.py` puts `src/` and each `src/lambda_*/` on `sys.path`, so tests import a Lambda module by its bare name (`import prepare`), as its bundle does.
- Lambda modules build boto3 clients and read environment variables at import, so `tests/conftest.py` sets fake credentials and each such variable: a module's new one needs a value there.
- Tests swap a module's clients for hand-written fakes (`tests/unit/fakes.py`, or a `Fake*` class in the test) with `monkeypatch.setattr`; no test calls AWS or Synapse.
- Besides `requirements-dev.txt`, the suite needs `tofu` on `PATH` with `TF_CLI_CONFIG_FILE` from `infra/synapse-provider.sh`, since `test_tofu.py` and `test_pipeline.py` run `tofu test`, and network access, since the `validator` fixture downloads the pinned `rddc-sidecar`.
- `tests/unit/test_pipeline.py` walks the state machine that `infra/tests/sync_pipeline.tftest.hcl` plans, running each Task's real handler with its planned environment, so a change to the state machine or to a function's environment is tested there.
