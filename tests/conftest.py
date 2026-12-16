import os
import sys
from pathlib import Path

import pytest

# Lambda handlers import their siblings and telemetry.py (which bundling copies in from src/) as
# top-level modules, as they do in the Lambda bundle, so each of these directories is on sys.path
ROOT = Path(__file__).parents[1]
for _dir in (
    ROOT / "src" / "lambda_prepare",
    ROOT / "src" / "lambda_sync",
    ROOT / "src" / "lambda_explorer",
    ROOT / "src" / "lambda_invoke",
    ROOT / "src" / "lambda_apply",
    ROOT / "src",
    # The Pulumi program's modules (dashboard.py, executor.py), which import as it runs them
    ROOT / "infra",
):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

# The Lambda modules create boto3 clients and read their environment when imported, which pytest
# does at collection, before any fixture runs. No real AWS call is ever made; these only let the
# clients be built.
os.environ.update(
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    RESULTS_BUCKET="results",
    METRICS_NAMESPACE="rapid/Intake",
    ENVIRONMENT="dev",
    AWS_REGION="us-east-1",
    # Read by the run explorer
    STATE_MACHINE_ARN="arn:aws:states:us-east-1:111111111111:stateMachine:Sync",
    FINALIZE_LOG_GROUP="finalize-logs",
    SYNC_LOG_GROUP="sync-logs",
    RUN_LOG_GROUPS="prepare-logs,sync-logs,finalize-logs",
    STATE_MACHINE_LOG_GROUP="machine-logs",
    SPANS_LOG_GROUP="aws/spans",
    # Read by the Invoke function
    SECRET_PREFIX="rapid-dev/run",
    TOKEN_KEY_ARN="arn:aws:kms:us-east-1:111111111111:key/token",
    # Read by every function that calls Synapse
    SYNAPSE_ENDPOINT="https://repo-prod.dev.sagebase.org",
)
os.environ.pop("AWS_PROFILE", None)

# receipt.py reads the pinned rddc-sidecar's schema and class table from RDDC_FILES when imported,
# and runs the validator binary beside them on each sidecar. The first run fetches that commit
# into a cache; only the tests that run the validator build it, with Docker (validator below)
sys.path.insert(0, str(ROOT))
from src import rddc_sidecar  # noqa: E402

if "RDDC_FILES" not in os.environ:
    os.environ["RDDC_FILES"] = str(
        rddc_sidecar.data_files(rddc_sidecar.CACHE / rddc_sidecar.linux_target())
    )


@pytest.fixture(scope="session")
def validator() -> Path:
    """
    receipt.VALIDATOR, the pinned validator in RDDC_FILES. When RDDC_FILES is the cache's, the
    first run builds it with Docker.
    """
    files = Path(os.environ["RDDC_FILES"])
    if files.parent == rddc_sidecar.CACHE:
        rddc_sidecar.binary(files.name)
    return files / "rddc-sidecar"


@pytest.fixture(autouse=True)
def heartbeats_unreported(monkeypatch):
    """No report is remembered from an earlier test: task_run.heartbeat skips a recent one."""
    import task_run

    monkeypatch.setattr(task_run, "_reported", {})


def pytest_collection_modifyitems(items):
    """Every test that runs the validator is an integration test."""
    for item in items:
        if "validator" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.integration)
