import copy
import json

import pytest
import yaml

from src.utils import VALID_ENVS, _deep_merge, load_context_config, validate_config

VALID = {
    "SYNAPSE": {
        "endpoint": "https://repo-prod.prod.sagebase.org",
        "aws_account_ids": ["325565585839"],
    },
    "AUDIT": {"object_lock_mode": "GOVERNANCE", "retention_days": 365},
    # One service account can serve several buckets of one environment
    "BUCKETS": [
        {"bucket_name": "rapid-test-a", "service_account_id": "1234567"},
        {"bucket_name": "rapid-test-b", "service_account_id": "1234567"},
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
        base = {"AUDIT": {"object_lock_mode": "GOVERNANCE", "retention_days": 365}}
        result = _deep_merge(base, {"AUDIT": {"retention_days": 2555}})
        assert result == {"AUDIT": {"object_lock_mode": "GOVERNANCE", "retention_days": 2555}}

    def test_lists_are_replaced(self):
        assert _deep_merge({"a": [1, 2]}, {"a": [3]}) == {"a": [3]}

    def test_does_not_mutate_base(self):
        base = {"a": {"b": 1}}
        _deep_merge(base, {"a": {"b": 2}})
        assert base == {"a": {"b": 1}}

    def test_override_dict_with_non_dict(self):
        assert _deep_merge({"a": {"b": 1}}, {"a": "string"}) == {"a": "string"}


class TestLoadContextConfig:
    @pytest.mark.parametrize("env", sorted(VALID_ENVS))
    def test_repo_configs_load(self, env):
        assert load_context_config(env)["SYNAPSE"]["endpoint"]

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
        _write(tmp_path / "base.yaml", {**VALID, "TAGS": {"CostCenter": "a"}})
        _write(
            tmp_path / "dev.yaml", {"TAGS": {"CostCenter": "b"}, "AUDIT": {"retention_days": 90}}
        )
        assert load_context_config("dev", str(tmp_path)) == {
            **VALID,
            "TAGS": {"CostCenter": "b"},
            "AUDIT": {**VALID["AUDIT"], "retention_days": 90},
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
        with pytest.raises(ValueError, match="'SYNAPSE' is a required property"):
            load_context_config("dev", str(tmp_path))


def test_valid_config_passes():
    validate_config(copy.deepcopy(VALID))


@pytest.mark.parametrize("missing", ["AUDIT", "AUDIT.object_lock_mode", "AUDIT.retention_days"])
def test_a_config_without_the_audit_trails_settings_is_invalid(missing):
    # infra/__main__.py reads both for every stack with a provider bucket
    config = copy.deepcopy(VALID)
    *parents, key = missing.split(".")
    target = config
    for parent in parents:
        target = target[parent]
    del target[key]

    with pytest.raises(ValueError, match=f"'{key}' is a required property"):
        # call under test
        validate_config(config)


def test_the_audit_trail_is_kept_in_governance_mode_7_years_in_prod_and_a_year_elsewhere():
    assert load_context_config("prod")["AUDIT"] == {
        "object_lock_mode": "GOVERNANCE",
        "retention_days": 2555,
    }
    for env in sorted(VALID_ENVS - {"prod"}):
        assert load_context_config(env)["AUDIT"] == {
            "object_lock_mode": "GOVERNANCE",
            "retention_days": 365,
        }, env


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"BUCKETS__1__bucket_name": "rapid-test-a"}, "used by another bucket"),
        ({"BUCKETS__0__bucket_name": "Not_A_Bucket"}, r"BUCKETS\[0\].bucket_name: "),
        # Dots break $ref.BucketName.<bucket_name>
        ({"BUCKETS__0__bucket_name": "rapid.test.a"}, r"BUCKETS\[0\].bucket_name: "),
        (
            {"BUCKETS__0__synapse_owners": {"user_ids": ["jdoe"]}},
            r"BUCKETS\[0\].synapse_owners.user_ids\[0\]: 'jdoe' is not of type 'integer'",
        ),
        ({"BUCKETS__1__service_account_id": "TODO"}, r"BUCKETS\[1\].service_account_id: "),
        ({"AWS_ACCOUNT": "dnt-dev"}, "AWS_ACCOUNT: "),
        ({"SYNAPSE__endpoint": "http://repo-prod.prod.sagebase.org"}, "SYNAPSE.endpoint: "),
        # A misspelled key
        ({"AUDIT__retention_day": 90}, r"AUDIT: .* \('retention_day' was unexpected\)"),
    ],
)
def test_invalid_config_rejected(changes, message):
    with pytest.raises(ValueError, match=message):
        validate_config(_with(**changes))


def test_missing_bucket_field_rejected():
    config = copy.deepcopy(VALID)
    del config["BUCKETS"][0]["bucket_name"]
    with pytest.raises(ValueError, match=r"BUCKETS\[0\]: 'bucket_name' is a required property"):
        validate_config(config)


def test_a_bucket_without_a_service_account_is_invalid():
    config = copy.deepcopy(VALID)
    del config["BUCKETS"][1]["service_account_id"]
    with pytest.raises(
        ValueError, match=r"BUCKETS\[1\]: 'service_account_id' is a required property"
    ):
        validate_config(config)


def test_no_service_account_serves_two_environments():
    # So a token that one environment's deploy holds changes no other environment's project
    envs = {}
    for env in sorted(VALID_ENVS):
        for bucket in load_context_config(env).get("BUCKETS") or []:
            envs.setdefault(bucket["service_account_id"], set()).add(env)
    assert {account: e for account, e in envs.items() if len(e) > 1} == {}
