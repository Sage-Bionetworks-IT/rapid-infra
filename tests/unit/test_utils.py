import copy
import json

import pytest
import yaml

from src.utils import _deep_merge, load_context_config, validate_config

VALID = {
    "PROJECT_NAME": "rapid",
    "SYNAPSE": {"aws_account_id": "325565585839"},
    "SYNC": {
        "files_per_batch": 25,
        "max_concurrency": 20,
        "tolerated_failure_percentage": 0,
        "submitter_wait_seconds": 300,
        "prepare_memory_mb": 2048,
        "sync_memory_mb": 1024,
        "finalize_memory_mb": 2048,
        "run_timeout_hours": 24,
        "runs_retention_days": 365,
        "trail_retention_days": 365,
    },
    "TELEMETRY": {
        "enabled": True,
        "redact_attributes": ["rapid.file.path"],
    },
    # One service account can serve several buckets
    "BUCKETS": [
        {
            "bucket_name": "rapid-test-a",
            "service_account_id": "1234567",
            "source_id": "src-01",
            "contributor_id": "org-01",
        },
        {
            "bucket_name": "rapid-test-b",
            "service_account_id": "1234567",
            "source_id": "src.02_x",
            "contributor_id": "org-02",
        },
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
        base = {"SYNC": {"max_concurrency": 10, "trail_retention_days": 365}}
        result = _deep_merge(base, {"SYNC": {"max_concurrency": 5}})
        assert result == {"SYNC": {"max_concurrency": 5, "trail_retention_days": 365}}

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
        assert config["PROJECT_NAME"] == "rapid"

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
        base_sync = {**VALID["SYNC"], "max_concurrency": 10, "tolerated_failure_percentage": 5}
        _write(tmp_path / "base.yaml", {**VALID, "ALARM_EMAIL": "a@example.org", "SYNC": base_sync})
        _write(
            tmp_path / "dev.yaml", {"ALARM_EMAIL": "b@example.org", "SYNC": {"max_concurrency": 5}}
        )
        assert load_context_config("dev", str(tmp_path)) == {
            **VALID,
            "ALARM_EMAIL": "b@example.org",
            "SYNC": {**base_sync, "max_concurrency": 5},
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
        with pytest.raises(ValueError, match="'PROJECT_NAME' is a required property"):
            load_context_config("dev", str(tmp_path))


def test_valid_config_passes():
    validate_config(copy.deepcopy(VALID))


def test_one_file_per_batch_is_valid():
    validate_config(_with(SYNC__files_per_batch=1))


def test_base_config_sets_files_per_batch():
    assert load_context_config("dev")["SYNC"]["files_per_batch"] == 25


def test_base_config_sets_the_lambdas_memory_and_the_run_timeout():
    sync = load_context_config("dev")["SYNC"]
    memory = (sync["prepare_memory_mb"], sync["sync_memory_mb"], sync["finalize_memory_mb"])
    assert (memory, sync["run_timeout_hours"]) == ((2048, 1024, 2048), 24)


def test_dev_runs_the_base_configs_sync_lambdas_at_once():
    assert load_context_config("dev")["SYNC"]["max_concurrency"] == 20


@pytest.mark.parametrize(
    "changes",
    [
        {"SYNC__sync_memory_mb": 128},
        {"SYNC__prepare_memory_mb": 10240},
        {"SYNC__run_timeout_hours": 8760},
    ],
)
def test_lambda_memory_and_run_timeout_bounds_are_valid(changes):
    validate_config(_with(**changes))


def test_base_config_sets_the_submitter_wait_and_trail_retention():
    sync = load_context_config("dev")["SYNC"]
    assert (sync["submitter_wait_seconds"], sync["trail_retention_days"]) == (300, 365)


def test_base_config_keeps_run_files_365_days():
    assert load_context_config("dev")["SYNC"]["runs_retention_days"] == 365


@pytest.mark.parametrize("seconds", [0, 840])
def test_submitter_wait_bounds_are_valid(seconds):
    validate_config(_with(SYNC__submitter_wait_seconds=seconds))


def test_telemetry_is_off_by_default_and_on_in_every_environment():
    with open("config/aws/base.yaml") as base:
        assert yaml.safe_load(base)["TELEMETRY"] == {
            "enabled": False,
            "redact_attributes": [],
        }
    # What can identify someone is redacted in prod
    assert load_context_config("prod")["TELEMETRY"] == {
        "enabled": True,
        "redact_attributes": [
            "rapid.file.path",
            "rapid.file.name",
            "rapid.sidecar.key",
            "synapse.file.name",
            "span.name",
        ],
    }
    assert load_context_config("dev")["TELEMETRY"]["enabled"] is True
    assert load_context_config("sandbox")["TELEMETRY"]["enabled"] is True


def test_telemetry_is_optional():
    config = copy.deepcopy(VALID)
    del config["TELEMETRY"]
    validate_config(config)


def test_missing_project_name_rejected():
    with pytest.raises(ValueError, match="'PROJECT_NAME' is a required property"):
        validate_config({})


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"BUCKETS__1__bucket_name": "rapid-test-a"}, "used by another bucket"),
        ({"BUCKETS__0__bucket_name": "Not_A_Bucket"}, r"BUCKETS\[0\].bucket_name: "),
        # Dots break stack names
        ({"BUCKETS__0__bucket_name": "rapid.test.a"}, r"BUCKETS\[0\].bucket_name: "),
        (
            {"BUCKETS__0__synapse_owners": {"user_ids": ["jdoe"]}},
            r"BUCKETS\[0\].synapse_owners.user_ids\[0\]: 'jdoe' is not of type 'integer'",
        ),
        ({"BUCKETS__1__service_account_id": "TODO"}, r"BUCKETS\[1\].service_account_id: "),
        ({"AWS_ACCOUNT": "dnt-dev"}, "AWS_ACCOUNT: "),
        # A misspelled key
        ({"SYNC__max_concurency": 5}, r"SYNC: .* \('max_concurency' was unexpected\)"),
        # The sidecar's sourceId and contributorId patterns, and Synapse names
        ({"BUCKETS__0__source_id": "src/01"}, r"BUCKETS\[0\].source_id: 'src/01' does not match"),
        ({"BUCKETS__0__source_id": "src-01\n"}, r"BUCKETS\[0\].source_id must match"),
        # A valid RDDC ID that cannot be in the Synapse names it is part of
        ({"BUCKETS__0__source_id": "src:01"}, r"BUCKETS\[0\].source_id: 'src:01' does not match"),
        ({"BUCKETS__1__contributor_id": ""}, r"BUCKETS\[1\].contributor_id must match"),
        ({"BUCKETS__1__contributor_id": 7}, r"BUCKETS\[1\].contributor_id: 7 is not of type"),
        # SYNC.submitter_wait_seconds: its Lambda's timeout is a minute more, within 15 minutes
        ({"SYNC__submitter_wait_seconds": 841}, "submitter_wait_seconds: "),
        ({"SYNC__submitter_wait_seconds": -1}, "submitter_wait_seconds: "),
        ({"SYNC__submitter_wait_seconds": "300"}, "submitter_wait_seconds: "),
        ({"SYNC__submitter_wait_seconds": True}, "submitter_wait_seconds: "),
        ({"TELEMETRY__enabled": "true"}, "TELEMETRY.enabled: "),
        ({"TELEMETRY__redact_attributes": "rapid.file.path"}, "TELEMETRY.redact_attributes: "),
        ({"TELEMETRY__redact_attributes": ["a,b"]}, r"TELEMETRY.redact_attributes\[0\]: "),
        ({"TELEMETRY__redact_attributes": [""]}, r"TELEMETRY.redact_attributes\[0\]: "),
        ({"TELEMETRY__redact_attributes": [7]}, r"TELEMETRY.redact_attributes\[0\]: "),
        # Lambda's memory range, in MB
        ({"SYNC__prepare_memory_mb": 127}, "SYNC.prepare_memory_mb: 127 is less than"),
        ({"SYNC__finalize_memory_mb": 10241}, "SYNC.finalize_memory_mb: 10241 is greater than"),
        ({"SYNC__finalize_memory_mb": "2048"}, "SYNC.finalize_memory_mb: '2048' is not of type"),
        ({"SYNC__finalize_memory_mb": None}, "SYNC.finalize_memory_mb: None is not of type"),
        ({"SYNC__prepare_memory_mb": True}, "SYNC.prepare_memory_mb: True is not of type"),
        # Files per sync Lambda run: a positive integer (1 is one file per run)
        ({"SYNC__files_per_batch": 0}, "SYNC.files_per_batch: "),
        ({"SYNC__files_per_batch": -5}, "SYNC.files_per_batch: "),
        ({"SYNC__files_per_batch": "25"}, "SYNC.files_per_batch: "),
        ({"SYNC__files_per_batch": 2.5}, "SYNC.files_per_batch: "),
        ({"SYNC__files_per_batch": True}, "SYNC.files_per_batch: "),
        ({"SYNC__files_per_batch": None}, "SYNC.files_per_batch: "),
        ({"SYNC__sync_memory_mb": 10241}, "SYNC.sync_memory_mb: "),
        # SYNC.run_timeout_hours: whole hours, up to a year
        ({"SYNC__run_timeout_hours": 0}, "SYNC.run_timeout_hours: "),
        ({"SYNC__run_timeout_hours": 8761}, "SYNC.run_timeout_hours: "),
        ({"SYNC__run_timeout_hours": 1.5}, "SYNC.run_timeout_hours: "),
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


@pytest.mark.parametrize("field", ["source_id", "contributor_id"])
def test_missing_source_or_contributor_rejected(field):
    config = copy.deepcopy(VALID)
    del config["BUCKETS"][1][field]
    with pytest.raises(ValueError, match=rf"BUCKETS\[1\]: '{field}' is a required property"):
        validate_config(config)


def test_missing_service_account_rejected():
    config = copy.deepcopy(VALID)
    del config["BUCKETS"][1]["service_account_id"]
    with pytest.raises(ValueError, match=r"BUCKETS\[1\]: 'service_account_id' is a required"):
        validate_config(config)
