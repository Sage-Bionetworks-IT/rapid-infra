import os
import subprocess
import sys
from pathlib import Path

import pytest

# Lambda handlers import their siblings and telemetry as top-level modules, as they do in the
# Lambda bundle
ROOT = Path(__file__).parents[1]
for _dir in (
    ROOT / "src",
    ROOT / "src" / "lambda_prepare",
    ROOT / "src" / "lambda_sync",
    ROOT / "src" / "lambda_explorer",
):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

# The Lambda modules create boto3 clients when imported, which pytest does at collection, before
# any fixture runs. No real AWS call is ever made; these only let the clients be built.
os.environ.update(
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    RESULTS_BUCKET="rapid-test-sync-results-111111111111",
    METRICS_NAMESPACE="rapid-test/intake",
    STATE_MACHINE_ARN="arn:aws:states:us-east-1:111111111111:stateMachine:rapid-test-sync",
    FINALIZE_LOG_GROUP="/aws/lambda/rapid-test-sync-finalize",
    RUN_LOG_GROUPS=",".join(
        f"/aws/lambda/rapid-test-sync-{name}"
        for name in ("prepare", "resolve-storage", "wait-for-submitter", "file", "finalize")
    ),
)
os.environ.pop("AWS_PROFILE", None)


@pytest.fixture(scope="session")
def validator(tmp_path_factory):
    """rddc-sidecar's build for this machine, from the release the Prepare bundle pins."""
    folder = tmp_path_factory.mktemp("rddc-sidecar")
    subprocess.run([ROOT / "infra" / "rddc-sidecar.sh", folder], check=True)
    return folder / "rddc-sidecar"
