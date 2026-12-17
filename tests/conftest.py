import os
import sys
from pathlib import Path

from src.utils import VALID_ENVS

# Lambda handlers import their siblings as top-level modules, as they do in the Lambda bundle
ROOT = Path(__file__).parents[1]
for _dir in (ROOT / "src" / "lambda_prepare", ROOT / "src" / "lambda_sync"):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

# The Lambda modules create boto3 clients when imported, which pytest does at collection, before
# any fixture runs. No real AWS call is ever made; these only let the clients be built.
os.environ.update(
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
)
os.environ.pop("AWS_PROFILE", None)

# The environments whose config is committed: a synapse-in-a-box sandbox writes local's
ENVS = sorted(VALID_ENVS - {"local"})


def declared_variables(root) -> set:
    """The names of the variables a root module under infra/ declares."""
    return {
        line.split('"')[1]
        for path in (ROOT / "infra" / root).glob("*.tf")
        for line in path.read_text().splitlines()
        if line.startswith("variable ")
    }
