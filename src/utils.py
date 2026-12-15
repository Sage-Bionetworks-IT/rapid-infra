import functools
import json
import re
from pathlib import Path
from typing import Any, Dict

import yaml

from src import config_schema, rddc_sidecar

# sandbox and poc: personal test environments, deployed from a laptop; never by CI
VALID_ENVS = {"dev", "local", "poc", "prod", "sandbox"}


@functools.cache
def _sidecar_ids() -> dict:
    """
    Each bucket ID field's pattern. The sidecar's sourceId and contributorId must equal a
    bucket's source_id and contributor_id, so the bucket's fields must match the pinned RDDC
    schema's patterns for them. The schema is read on first use, so importing this module
    fetches nothing.
    """
    properties = rddc_sidecar.schema()["properties"]
    return {
        field: re.compile(properties[sidecar_field]["pattern"])
        for field, sidecar_field in (("source_id", "sourceId"), ("contributor_id", "contributorId"))
    }


def run_as(bucket: Dict[str, Any]) -> str:
    """
    The Synapse user a bucket's project is set up as, who creates its storage locations: its
    service account, or its data manager in the executor design.
    """
    return bucket.get("service_account_id") or bucket["data_manager_id"]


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
    Load the Pulumi program's AWS config from a YAML or JSON file.

    Supports:

    - .yaml/.yml OR .json (but not both)
    - base.yaml deep-merged with the environment config (env wins; nested dicts are
      merged key by key, lists and scalars are replaced)
    - Only the environments in VALID_ENVS

    Raises:
        ValueError: if the environment is invalid, multiple config files exist, or the merged
            config is invalid
        FileNotFoundError: if the expected config file is not found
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
    Fail the Pulumi program early, naming the offending key, instead of at deploy time: the config
    must follow the AwsConfig schema (schema/src/), and no two buckets may have the same
    bucket_name. Each bucket names a service_account_id or a data_manager_id. A data manager's
    bucket is the executor design's: it needs SYNAPSE.executors, and a source_id and
    contributor_id that match the pinned RDDC schema's patterns.
    """
    config_schema.check("AwsConfig", config)
    # api_url receives the client secrets and run tokens: plain HTTP only on a local stack
    synapse = config["SYNAPSE"]
    if synapse.get("api_url", "").startswith("http://") and not synapse["endpoint"].startswith(
        "http://localhost"
    ):
        raise ValueError("SYNAPSE.api_url may be http:// only with an http://localhost endpoint")
    seen = set()
    for i, bucket in enumerate(config.get("BUCKETS") or []):
        where = f"BUCKETS[{i}]"
        if bucket["bucket_name"] in seen:
            raise ValueError(
                f"{where}.bucket_name '{bucket['bucket_name']}' is used by another bucket"
            )
        seen.add(bucket["bucket_name"])
        if ("service_account_id" in bucket) == ("data_manager_id" in bucket):
            raise ValueError(f"{where} names one of service_account_id and data_manager_id")
        if "service_account_id" in bucket:
            continue
        if not synapse.get("executors"):
            raise ValueError(
                f"{where}.data_manager_id needs SYNAPSE.executors: production Synapse runs no "
                "executor, so name a service_account_id"
            )
        for field, pattern in _sidecar_ids().items():
            if field not in bucket:
                raise ValueError(f"{where}.{field} is required with a data_manager_id")
            if not pattern.fullmatch(bucket[field]):
                raise ValueError(
                    f"{where}.{field} must match {pattern.pattern}, got '{bucket[field]}'"
                )
