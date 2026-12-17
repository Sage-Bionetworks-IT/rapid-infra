import copy
import json

import pytest
import yaml

from src.utils import _deep_merge, load_context_config, validate_config
from tests.conftest import ENVS

VALID = {
    "AWS_ACCOUNT": "111111111111",
    "SYNAPSE": {
        "endpoint": "https://repo-prod.prod.sagebase.org",
        "aws_account_ids": ["325565585839"],
    },
    "SYNC": {
        "sidecar_filename": "sidecar.json",
        "max_concurrency": 10,
        "tolerated_failure_percentage": 0,
        "results_retention_days": 90,
        "lambda_architecture": "arm64",
    },
    "ALARM_EMAIL": "",
    "LAMBDA_ERROR_ALARMS": {"errors_per_5_minutes": 1},
    "AUDIT": {"object_lock_mode": "GOVERNANCE", "retention_days": 365},
    "BUCKETS": [
        {"bucket_name": "rapid-test-a", "service_account_id": "3000001"},
        {"bucket_name": "rapid-test-b", "service_account_id": "3000001"},
    ],
}


def _with(**changes):
    config = copy.deepcopy(VALID)
    for path, value in changes.items():
        target = config
        *parents, leaf = path.split("__")
        for p in parents:
            target = target[int(p)] if p.isdigit() else target[p]
        target[int(leaf) if leaf.isdigit() else leaf] = value
    return config


def _write(path, data):
    with open(path, "w") as f:
        if path.suffix == ".json":
            json.dump(data, f)
        else:
            yaml.dump(data, f)


class TestDeepMerge:
    def test_flat_merge(self):
        assert _deep_merge({"a": 1, "b": 2}, {"b": 3, "c": 4}) == {"a": 1, "b": 3, "c": 4}

    def test_nested_merge_preserves_base_keys(self):
        base = {"SYNC": {"max_concurrency": 10, "results_retention_days": 90}}
        result = _deep_merge(base, {"SYNC": {"max_concurrency": 5}})
        assert result == {"SYNC": {"max_concurrency": 5, "results_retention_days": 90}}

    def test_lists_are_replaced(self):
        assert _deep_merge({"a": [1, 2]}, {"a": [3]}) == {"a": [3]}

    def test_does_not_mutate_base(self):
        base = {"a": {"b": 1}}
        _deep_merge(base, {"a": {"b": 2}})
        assert base == {"a": {"b": 1}}

    def test_override_dict_with_non_dict(self):
        assert _deep_merge({"a": {"b": 1}}, {"a": "string"}) == {"a": "string"}


class TestLoadContextConfig:
    @pytest.mark.parametrize("env", ["dev", "prod", "sandbox"])
    def test_repo_configs_load(self, env):
        config = load_context_config(env)
        assert config["TAGS"]["CostCenter"]

    @pytest.mark.parametrize("invalid_env", ["stage", "production", "development", ""])
    def test_invalid_environment_rejected(self, invalid_env):
        with pytest.raises(ValueError, match=f"Invalid environment '{invalid_env}'"):
            load_context_config(invalid_env)

    def test_no_config_file_raises_file_not_found_error(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="No config file found for environment 'dev'"):
            load_context_config("dev", str(tmp_path))

    @pytest.mark.parametrize(
        "ext1, ext2", [(".yaml", ".json"), (".yaml", ".yml"), (".yml", ".json")]
    )
    def test_multiple_config_files_rejected(self, tmp_path, ext1, ext2):
        _write(tmp_path / f"dev{ext1}", VALID)
        _write(tmp_path / f"dev{ext2}", VALID)
        with pytest.raises(ValueError, match="Multiple config files found for environment 'dev'"):
            load_context_config("dev", str(tmp_path))

    @pytest.mark.parametrize("ext", [".yaml", ".yml", ".json"])
    def test_load_config_files(self, tmp_path, ext):
        data = {**VALID, "TAGS": {"Environment": "dev"}}
        _write(tmp_path / f"dev{ext}", data)
        assert load_context_config("dev", str(tmp_path)) == data

    def test_base_config_deep_merging(self, tmp_path):
        _write(tmp_path / "base.yaml", {**VALID, "ALARM_EMAIL": "base@example.org"})
        _write(
            tmp_path / "dev.yaml",
            {"ALARM_EMAIL": "dev@example.org", "SYNC": {"max_concurrency": 5}},
        )
        assert load_context_config("dev", str(tmp_path)) == {
            **VALID,
            "ALARM_EMAIL": "dev@example.org",
            "SYNC": {**VALID["SYNC"], "max_concurrency": 5},
        }

    def test_no_base_config(self, tmp_path):
        _write(tmp_path / "dev.yaml", VALID)
        assert load_context_config("dev", str(tmp_path)) == VALID

    def test_empty_env_config(self, tmp_path):
        _write(tmp_path / "base.yaml", VALID)
        (tmp_path / "dev.yaml").write_text("")
        assert load_context_config("dev", str(tmp_path)) == VALID

    @pytest.mark.parametrize(
        "ext, content, exception",
        [
            (".yaml", "invalid: yaml: content: [unclosed", yaml.YAMLError),
            (".json", '{"invalid": json content}', json.JSONDecodeError),
        ],
    )
    def test_invalid_config_content(self, tmp_path, ext, content, exception):
        (tmp_path / f"dev{ext}").write_text(content)
        with pytest.raises(exception):
            load_context_config("dev", str(tmp_path))

    def test_merged_config_is_validated(self, tmp_path):
        _write(tmp_path / "dev.yaml", {"TAGS": {}})
        with pytest.raises(ValueError, match="'AWS_ACCOUNT' is a required property"):
            load_context_config("dev", str(tmp_path))


def test_valid_config_passes():
    validate_config(copy.deepcopy(VALID))


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"BUCKETS__1__bucket_name": "rapid-test-a"}, "used by another bucket"),
        ({"BUCKETS__0__bucket_name": "Not_A_Bucket"}, "does not match"),
        # A dot is $ref.BucketName.<bucket_name>'s separator
        ({"BUCKETS__0__bucket_name": "rapid.test.a"}, "does not match"),
        ({"BUCKETS__0__service_account_id": "TODO"}, "does not match"),
        ({"BUCKETS__0__synapse_owners": {"team_ids": ["jdoe"]}}, "is not of type 'integer'"),
        ({"SYNC__sidecar_filename": "a/sidecar.json"}, "does not match"),
        ({"AWS_ACCOUNT": "dnt-dev"}, "does not match"),
        ({"BUCKETS__0__versioned": False}, "'versioned' was unexpected"),
    ],
)
def test_invalid_config_rejected(changes, message):
    with pytest.raises(ValueError, match=message):
        validate_config(_with(**changes))


def test_no_service_account_serves_two_environments():
    # One account may serve many buckets, all of one environment
    envs = {}
    for env in ENVS:
        for bucket in load_context_config(env)["BUCKETS"]:
            envs.setdefault(bucket["service_account_id"], set()).add(env)
    assert {account: e for account, e in envs.items() if len(e) > 1} == {}
