"""The JSON Schemas of the config files (schema/src/) and the example files they describe."""

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft7Validator

from src import config_schema
from src.synapse_template import PERMISSIONS, find_refs

DEFINITIONS = config_schema.bundle()["definitions"]
EXAMPLE_CONFIG = yaml.safe_load(Path("config/aws/example.yaml").read_text())
EXAMPLE_TEMPLATE = yaml.safe_load(Path("config/synapse/example.yaml").read_text())


def _validator(name: str) -> Draft7Validator:
    return Draft7Validator({**config_schema.bundle(), "$ref": f"#/definitions/{name}"})


def test_the_bundle_is_a_draft_07_schema():
    Draft7Validator.check_schema(config_schema.bundle())


def _described(schema: dict, where: str) -> None:
    assert schema.get("title") and schema.get("description"), f"{where} needs both"
    for key, prop in schema.get("properties", {}).items():
        _described(prop, f"{where}.{key}")
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict) and "$ref" not in schema[key]:
            _described(schema[key], f"{where}.{key}")
    for value in schema.get("oneOf", []):
        _described(value, f"{where}.{value['const']}")


def test_every_object_property_and_value_has_a_title_and_description():
    for name, schema in DEFINITIONS.items():
        _described(schema, name)


def test_each_example_bucket_follows_the_bucket_schema():
    (bucket,) = EXAMPLE_CONFIG["BUCKETS"]
    config_schema.check("Bucket", bucket)


def test_the_example_template_follows_its_schema_and_names_the_example_buckets():
    config_schema.check("SynapseTemplate", EXAMPLE_TEMPLATE)
    buckets = {b["bucket_name"] for b in EXAMPLE_CONFIG["BUCKETS"]}
    assert {ref.bucket for _, ref in find_refs(EXAMPLE_TEMPLATE, "")} == buckets


def test_check_names_where_the_config_breaks_the_schema():
    (bucket,) = EXAMPLE_CONFIG["BUCKETS"]
    with pytest.raises(ValueError, match=r"^service_account_id: 'jdoe' does not match"):
        config_schema.check("Bucket", {**bucket, "service_account_id": "jdoe"})
    with pytest.raises(ValueError, match="'bukcet_name' was unexpected"):
        config_schema.check("Bucket", {**bucket, "bukcet_name": "typo"})


def test_the_acl_levels_are_the_permissions():
    levels = DEFINITIONS["Acl"]["properties"]
    assert list(levels) == list(PERMISSIONS)
    for level, access in PERMISSIONS.items():
        assert levels[level]["description"] == f"Access types: {', '.join(access)}."


def test_no_principal_is_synapses_public_groups():
    principals = _validator("Principals")
    assert principals.is_valid({"team_ids": [1000001], "user_ids": [2000001]})
    for public in (273948, 273949):
        assert not principals.is_valid({"team_ids": [public]})
        assert not principals.is_valid({"user_ids": [public]})


def test_the_audit_trail_is_locked_in_a_mode_for_90_to_36500_days():
    audit = _validator("Audit")
    cases = {
        (90, "COMPLIANCE"): True,
        (2555, "GOVERNANCE"): True,
        (36500, "GOVERNANCE"): True,
        (89, "GOVERNANCE"): False,
        # S3 refuses a default retention of more than 100 years
        (36501, "GOVERNANCE"): False,
        (365, "LEGAL_HOLD"): False,
        (365.5, "GOVERNANCE"): False,
    }
    for (days, mode), valid in cases.items():
        assert audit.is_valid({"retention_days": days, "object_lock_mode": mode}) == valid


def test_the_sidecar_is_a_file_name_and_the_alarm_email_an_address_or_empty():
    sync = DEFINITIONS["AwsConfig"]["properties"]["SYNC"]
    defaults = {key: prop["default"] for key, prop in sync["properties"].items()}
    config = _validator("AwsConfig")
    base = {
        "AWS_ACCOUNT": "123456789012",
        "SYNAPSE": {
            "endpoint": "https://repo-prod.prod.sagebase.org",
            "aws_account_ids": ["325565585839"],
        },
        "SYNC": defaults,
        "ALARM_EMAIL": "",
        "LAMBDA_ERROR_ALARMS": {"errors_per_5_minutes": 1},
        "AUDIT": {"object_lock_mode": "GOVERNANCE", "retention_days": 365},
    }
    assert config.is_valid(base)
    assert config.is_valid({**base, "ALARM_EMAIL": "aws-rapid-dev@sagebase.org"})
    assert not config.is_valid({**base, "ALARM_EMAIL": "not an address"})
    assert not config.is_valid({**base, "SYNC": {**defaults, "sidecar_filename": "a/sidecar.json"}})
    assert not config.is_valid({**base, "AWS_ACCOUNT": "dnt-dev"})
    assert not config.is_valid({key: value for key, value in base.items() if key != "AWS_ACCOUNT"})


def test_the_schema_files_are_json_with_a_draft_07_schema_each():
    for path in sorted(Path("schema/src").glob("*.schema.json")):
        assert json.loads(path.read_text())["$schema"] == config_schema.DRAFT_07, path


def test_the_synapse_endpoint_is_an_https_base_url():
    endpoint = DEFINITIONS["AwsConfig"]["properties"]["SYNAPSE"]["properties"]["endpoint"]
    validator = Draft7Validator(endpoint)
    endpoints = {
        "https://repo-prod.prod.sagebase.org": True,
        "http://repo-prod.prod.sagebase.org": False,
        "https://repo-prod.prod.sagebase.org/repo/v1": False,
        "https://repo-prod.prod.sagebase.org/": False,
    }
    for value, valid in endpoints.items():
        assert validator.is_valid(value) == valid, value
