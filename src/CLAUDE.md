# src/

The sync pipeline's Lambda code. What each step does: [docs/how-it-works/sync.md](../docs/how-it-works/sync.md).

## Bundles

- `infra/deploy.sh` builds each bundle flat. `prepare` and `sync` get the top-level `*.py` of `src/lambda_prepare/` or `src/lambda_sync/`, `src/telemetry.py` and the wheels of their `requirements.txt`; `prepare` also gets the `rddc-sidecar` binary that `infra/rddc-sidecar.sh` pins by SHA-256. `explorer` gets `src/lambda_explorer/*.py` and `src/web/`.
- Modules import their siblings and `telemetry` as top-level names: a subpackage is never copied into a bundle, and no bundle can import another bundle's modules.
- Each `requirements.txt` is generated, hash-pinned for arm64 Linux, by the `uv pip compile` command in its header: add a dependency to the `requirements.in` beside it, then run that command.
- `src/lambda_prepare/requirements.in` pins OpenTelemetry at the versions of `src/lambda_sync/requirements.txt`, because both bundles carry the same `src/telemetry.py` and `requirements-dev.txt` installs both `requirements.in` files into one environment.
- `src/web/` is written by `python tools/copy_synapse_theme.py <synapse-web-monorepo checkout>`, whose source commit is in `src/web/NOTICE`: never edit it by hand. The explorer's own styles are `STYLE` in `src/lambda_explorer/render.py`.

## Invariants

- Synapse is the source of truth: a run never reads an earlier run's S3 records to decide anything. `runs/<run ID>/outcome.json` is for the run explorer, and each claim in `locks/` only keeps a batch to its one run.
- No run resumes: a failed or rejected batch goes up again under a new `batchId`, since the bucket refuses a second sidecar at the same key.
- No span carries a path, a file name or a sidecar key. `telemetry.CleanExporter` cuts each span name at its first `": "`, keeps only the `synapse.*` attributes in `SYNAPSE_KEPT`, cuts each URL to its origin unless it is a Synapse REST call, and drops exception text, but passes every other attribute through: never set one to such a value, and add a `synapse.*` key to `SYNAPSE_KEPT` only when it can never hold a name.
- Log lines are `json.dumps({"event": ..., "run_id": ..., ...})`: the queries of `infra/modules/sync-pipeline/dashboard.tf` and of the run explorer filter on `event` and `run_id`, and Finalize's `run_finalized` line is CloudWatch embedded metric format, the source of the run metrics.
- synapseclient's model methods (`synapseclient.models`) take keyword arguments only, and every call passes `synapse_client` explicitly.
