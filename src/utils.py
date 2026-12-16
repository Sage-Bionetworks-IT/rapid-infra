import json
import re
from pathlib import Path
from typing import Any, Dict

import yaml

from src import config_schema

# sandbox: a personal test account, deployed from a laptop (config/aws/sandbox.yaml); never by CI
VALID_ENVS = {"dev", "prod", "sandbox"}

# https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucketnamingrules.html (the common subset),
# without dots, the separator of $ref.BucketName.<bucket_name> (and AWS advises against them, as
# they break virtual-hosted-style HTTPS). Bucket.schema.json has the same pattern
_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override into base, returning a new dict."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_context_config(env_name: str, config_dir: str = "config/aws") -> Dict[str, Any]:
    """
    Load an environment's AWS config from a YAML or JSON file.

    Supports:
      - .yaml/.yml OR .json (but not both)
      - base.yaml deep-merged with the environment config (env wins; nested dicts are
        merged key by key, lists and scalars are replaced)
      - Only the environments in VALID_ENVS

    Raises:
      - ValueError if the environment is invalid, multiple config files exist, or the merged
        config is invalid
      - FileNotFoundError if the expected config file is not found
    """
    if env_name not in VALID_ENVS:
        raise ValueError(
            f"Invalid environment '{env_name}'. Must be one of: {', '.join(sorted(VALID_ENVS))}"
        )

    base_path = Path(config_dir) / "base.yaml"
    env_yaml = Path(config_dir) / f"{env_name}.yaml"
    env_yml = Path(config_dir) / f"{env_name}.yml"
    env_json = Path(config_dir) / f"{env_name}.json"

    base_config = _read_file(base_path) if base_path.exists() else {}

    env_files = [p for p in [env_yaml, env_yml, env_json] if p.exists()]
    if not env_files:
        raise FileNotFoundError(
            f"No config file found for environment '{env_name}' "
            f"in {config_dir}. Expected one of: {env_yaml}, {env_yml}, {env_json}"
        )
    if len(env_files) > 1:
        raise ValueError(
            f"Multiple config files found for environment '{env_name}': {env_files}. "
            f"Use only one (.yaml/.yml OR .json)."
        )

    config = _deep_merge(base_config, _read_file(env_files[0]))
    validate_config(config)
    return config


def _read_file(path: Path) -> Dict[str, Any]:
    """Read a YAML or JSON file into a dictionary."""
    with open(path, "r") as f:
        if path.suffix in (".yaml", ".yml"):
            return yaml.safe_load(f) or {}
        elif path.suffix == ".json":
            return json.load(f)
        else:
            raise ValueError(f"Unsupported config file type: {path.suffix}")


def validate_config(config: Dict[str, Any]) -> None:
    """
    Fail early, naming the offending key, instead of at deploy time: the config must follow the
    AwsConfig schema (schema/src/), and no two buckets may have the same bucket_name.
    """
    config_schema.check("AwsConfig", config)
    seen = set()
    for i, bucket in enumerate(config.get("BUCKETS") or []):
        if bucket["bucket_name"] in seen:
            raise ValueError(
                f"BUCKETS[{i}].bucket_name '{bucket['bucket_name']}' is used by another bucket"
            )
        seen.add(bucket["bucket_name"])
