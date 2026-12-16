"""
The inputs of a plan of an environment's AWS resources (infra/aws), which infra/deploy.sh makes
before every plan:

    python -m src.tfvars <env> <build dir>

- <build dir>/aws.tfvars.json: the root module's variables, rendered from config/aws/ and the
  project names in config/synapse/<env>.yaml. Loading the config validates it (src/utils.py), so
  the variables repeat none of its rules.
- <build dir>/lambda/prepare.zip and sync.zip: the sync pipeline's Lambda bundles, built for
  Python 3.13 on arm64, sync.zip with src/lambda_sync/requirements.txt.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from src.synapse_template import load_template, parse_ref
from src.utils import load_context_config

ROOT = Path(__file__).parents[1]


def aws_vars(env: str, config: dict, template: dict, lambda_zips: dict) -> dict:
    """The root module's variables; every bucket must have a project to index into."""
    projects = {parse_ref(p["bucket"]).bucket: p["name"] for p in template["projects"]}
    buckets = config.get("BUCKETS") or []
    missing = [b["bucket_name"] for b in buckets if b["bucket_name"] not in projects]
    if missing:
        raise ValueError(
            f"BUCKETS {', '.join(missing)} have no project in config/synapse/{env}.yaml: the "
            "sync pipeline would have nowhere to index them"
        )
    return {
        "env": env,
        "aws_account": config["AWS_ACCOUNT"],
        "tags": config.get("TAGS") or {},
        "data_store_tags": config.get("DATA_STORE_TAGS") or {},
        "synapse_endpoint": config["SYNAPSE"]["endpoint"],
        "synapse_aws_account_ids": config["SYNAPSE"]["aws_account_ids"],
        "buckets": {
            b["bucket_name"]: {
                "service_account_id": b["service_account_id"],
                "project_name": projects[b["bucket_name"]],
                # owner.txt's principals but the service account: teams, then users
                "owner_ids": [
                    str(principal)
                    for kind in ("team_ids", "user_ids")
                    for principal in (b.get("synapse_owners") or {}).get(kind, [])
                ],
            }
            for b in buckets
        },
        "sync": config["SYNC"],
        "alarm_email": config["ALARM_EMAIL"],
        "lambda_errors_per_5_minutes": config["LAMBDA_ERROR_ALARMS"]["errors_per_5_minutes"],
        "audit": config["AUDIT"],
        "lambda_zips": lambda_zips,
    }


def bundle(source: Path, zip_path: Path, requirements: Path = None) -> None:
    """Zip source's modules, with requirements' wheels for Python 3.13 on arm64 Linux."""
    with tempfile.TemporaryDirectory() as tmp:
        if requirements:
            platforms = ["manylinux2014_aarch64", "manylinux_2_28_aarch64"]
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir"]
                + [arg for platform in platforms for arg in ("--platform", platform)]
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
                    z.write(path, path.relative_to(tmp))


def main(env: str, build_dir: str) -> None:
    build = Path(build_dir).resolve()
    (build / "lambda").mkdir(parents=True, exist_ok=True)
    zips = {"prepare": build / "lambda" / "prepare.zip", "sync": build / "lambda" / "sync.zip"}
    config = load_context_config(env, str(ROOT / "config" / "aws"))
    template = load_template(ROOT / "config" / "synapse" / f"{env}.yaml")
    variables = aws_vars(env, config, template, {k: str(v) for k, v in zips.items()})
    bundle(ROOT / "src" / "lambda_prepare", zips["prepare"])
    lambda_sync = ROOT / "src" / "lambda_sync"
    bundle(lambda_sync, zips["sync"], lambda_sync / "requirements.txt")
    (build / "aws.tfvars.json").write_text(json.dumps(variables, indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
