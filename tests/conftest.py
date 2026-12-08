import json
import os
import sys
from pathlib import Path

import aws_cdk as cdk
import pytest

# Lambda handlers import their siblings and telemetry.py (which bundling copies in from src/) as
# top-level modules, as they do in the Lambda bundle, so each of these directories is on sys.path
ROOT = Path(__file__).parents[1]
for _dir in (ROOT / "src" / "lambda_prepare", ROOT / "src" / "lambda_sync", ROOT / "src"):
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
)
os.environ.pop("AWS_PROFILE", None)

# receipt.py reads the pinned rddc-sidecar's binary, schema and class table when imported. The
# first run downloads that commit and builds the binary for this host (Docker), into a cache.
sys.path.insert(0, str(ROOT))
from src import rddc_sidecar  # noqa: E402

os.environ.setdefault("RDDC_FILES", str(rddc_sidecar.prepare_files(rddc_sidecar.host_target())))


@pytest.fixture
def app():
    """
    A CDK app with cdk.json's feature flags, as `cdk synth` uses, that skips asset bundling
    (no Docker, no pip) for template assertions.
    """
    context = json.loads((ROOT / "cdk.json").read_text())["context"]
    return cdk.App(context={**context, "aws:cdk:bundling-stacks": []})
