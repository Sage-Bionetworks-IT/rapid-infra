"""
The inputs of a plan of an environment's AWS resources (infra/aws), which infra/deploy.sh makes
before every plan:

    python -m src.tfvars <env> <build dir>

- <build dir>/aws.tfvars.json: the AWS root module's variables, rendered from config/aws/ and the
  project names in config/synapse/<env>.yaml. Loading the config validates it (src/utils.py), so
  the variables repeat none of its rules. bucket_vars() renders each bucket's root's
  (infra/bucket), which src/projects.py writes.
- <build dir>/lambda/prepare.zip and sync.zip: the sync pipeline's Lambda bundles, built for
  Python 3.13 on SYNC.lambda_architecture, sync.zip with src/lambda_sync/requirements.txt.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from src.synapse_template import compile_projects, ids, load_template
from src.utils import load_context_config

ROOT = Path(__file__).parents[1]
# The wheel platforms of each Lambda architecture (SYNC.lambda_architecture)
PLATFORMS = {
    "arm64": ["manylinux2014_aarch64", "manylinux_2_28_aarch64"],
    "x86_64": ["manylinux2014_x86_64", "manylinux_2_28_x86_64"],
}


def aws_vars(env: str, config: dict, template: dict, lambda_zips: dict) -> dict:
    """The AWS root module's variables; every bucket must have a project to index into."""
    projects = compile_projects(template, config.get("BUCKETS") or [])
    synapse = config["SYNAPSE"]
    return {
        "env": env,
        "aws_account": config["AWS_ACCOUNT"],
        "tags": config.get("TAGS") or {},
        "data_store_tags": config.get("DATA_STORE_TAGS") or {},
        # Where the functions call Synapse
        "synapse_endpoint": synapse.get("api_url") or synapse["endpoint"],
        "synapse_in_a_box": config.get("SYNAPSE_IN_A_BOX", False),
        "buckets": {
            b["bucket_name"]: {
                "service_account_id": b["service_account_id"],
                "project_name": projects[b["bucket_name"]]["project_name"],
            }
            for b in config.get("BUCKETS") or []
        },
        "sync": config["SYNC"],
        "alarm_email": config["ALARM_EMAIL"],
        "lambda_errors_per_5_minutes": config["LAMBDA_ERROR_ALARMS"]["errors_per_5_minutes"],
        "audit": config["AUDIT"],
        "lambda_zips": lambda_zips,
    }


def bucket_vars(env: str, config: dict, template: dict) -> dict:
    """
    By bucket_name, the variables of its root module (infra/bucket) but the token, which
    src/projects.py gives each tofu run.
    """
    endpoint = config["SYNAPSE"]["endpoint"]
    buckets = {b["bucket_name"]: b for b in config.get("BUCKETS") or []}
    return {
        bucket: {
            "env": env,
            "aws_account": config["AWS_ACCOUNT"],
            "tags": config.get("TAGS") or {},
            "data_store_tags": config.get("DATA_STORE_TAGS") or {},
            "synapse_aws_account_ids": config["SYNAPSE"]["aws_account_ids"],
            "repo_endpoint": f"{endpoint}/repo/v1",
            "file_endpoint": f"{endpoint}/file/v1",
            # owner.txt's principals but the service account: teams, then users
            "owner_ids": [
                str(principal) for principal in ids(buckets[bucket].get("synapse_owners") or {})
            ],
            "sidecar_filename": config["SYNC"]["sidecar_filename"],
            "synapse_in_a_box": config.get("SYNAPSE_IN_A_BOX", False),
            **project,
        }
        for bucket, project in compile_projects(template, list(buckets.values())).items()
    }


def bundle(
    source: Path, zip_path: Path, requirements: Path = None, architecture: str = "arm64"
) -> None:
    """
    Zip source's modules, with requirements' wheels for Python 3.13 on Linux on architecture,
    each checked against its pinned hash. The zip of the same files is the same bytes every time,
    so a plan changes a function only when its code or a pinned wheel does.
    """
    with tempfile.TemporaryDirectory() as tmp:
        if requirements:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir"]
                + ["--require-hashes", "--no-deps"]
                + [arg for platform in PLATFORMS[architecture] for arg in ("--platform", platform)]
                + ["--implementation", "cp", "--python-version", "3.13"]
                + ["--only-binary=:all:", "--target", tmp, "-r", str(requirements)],
                check=True,
            )
            # synapseclient's wheel installs a sample home/runner/.synapseConfig data file
            shutil.rmtree(Path(tmp) / "home", ignore_errors=True)
        for module in source.glob("*.py"):
            shutil.copy(module, tmp)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for path in sorted(Path(tmp).rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts:
                    # A fixed time and mode in place of the file's, which every build makes anew
                    entry = zipfile.ZipInfo(path.relative_to(tmp).as_posix(), (1980, 1, 1, 0, 0, 0))
                    entry.external_attr = 0o644 << 16
                    z.writestr(entry, path.read_bytes(), zipfile.ZIP_DEFLATED)


def main(env: str, build_dir: str) -> None:
    build = Path(build_dir).resolve()
    (build / "lambda").mkdir(parents=True, exist_ok=True)
    zips = {"prepare": build / "lambda" / "prepare.zip", "sync": build / "lambda" / "sync.zip"}
    config = load_context_config(env, str(ROOT / "config" / "aws"))
    template = load_template(ROOT / "config" / "synapse" / f"{env}.yaml")
    variables = aws_vars(env, config, template, {k: str(v) for k, v in zips.items()})
    bundle(ROOT / "src" / "lambda_prepare", zips["prepare"])
    lambda_sync = ROOT / "src" / "lambda_sync"
    bundle(
        lambda_sync,
        zips["sync"],
        lambda_sync / "requirements.txt",
        config["SYNC"]["lambda_architecture"],
    )
    (build / "aws.tfvars.json").write_text(json.dumps(variables, indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
