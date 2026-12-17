"""
The JSON Schemas of the config files (schema/src/), the example files they describe, and the files
and site tools/make_schema_docs.py generates from them.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml
from jsonschema import Draft7Validator

from src import config_schema

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import make_schema_docs  # noqa: E402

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
    assert _validator("Bucket").is_valid(bucket)
    assert not _validator("Bucket").is_valid({**bucket, "service_account_id": "jdoe"})
    assert not _validator("Bucket").is_valid({**bucket, "bukcet_name": "typo"})


def test_the_example_template_follows_its_schema_and_names_the_example_buckets():
    assert _validator("SynapseTemplate").is_valid(EXAMPLE_TEMPLATE)
    buckets = {b["bucket_name"] for b in EXAMPLE_CONFIG["BUCKETS"]}
    refs = {p["bucket"].removeprefix("$ref.BucketName.") for p in EXAMPLE_TEMPLATE["projects"]}
    assert refs == buckets


def test_the_acl_levels_are_the_permissions_infra_grants():
    # The permissions map of infra/modules/config, one level per line
    module = Path("infra/modules/config/main.tf").read_text()
    block = re.search(r"permissions = \{\n(.*?)\n  \}", module, re.S)[1]
    permissions = dict(re.findall(r"^\s*(\w+)\s*= \[(.*)\]$", block, re.M))
    levels = DEFINITIONS["Acl"]["properties"]
    assert list(levels) == list(permissions)
    for level, access in permissions.items():
        assert levels[level]["description"] == f"Access types: {access.replace('\"', '')}."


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
        "TAGS": {},
        "DATA_STORE_TAGS": {},
        "BUCKETS": [],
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


def test_generated_files_are_current():
    for path, text in make_schema_docs.outputs().items():
        assert path.read_text() == text, f"{path} is stale: run python tools/make_schema_docs.py"


def test_the_site_builds_with_every_link_resolving(tmp_path):
    # Zensical takes only a relative docs_dir, so build a copy
    shutil.copytree("docs", tmp_path / "docs")
    shutil.copy("mkdocs.yml", tmp_path)
    built = subprocess.run(
        [sys.executable, "-m", "zensical", "build", "--strict"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    assert (tmp_path / "site" / "index.html").exists()


def test_each_config_file_follows_the_schema_its_first_line_names():
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    line = f"{make_schema_docs.EDITOR_LINE}../../schema/rapid-config.schema.json#/definitions/"
    for path in sorted(Path("config").glob("*/*.yaml")):
        root = {"aws": "AwsEnvConfig", "synapse": "SynapseTemplate"}[path.parent.name]
        assert path.read_text().startswith(f"{line}{root}\n"), f"{path} starts with {line}{root}"
        validator = Draft7Validator({**document, "$ref": f"#/definitions/{root}"})
        assert not list(validator.iter_errors(yaml.safe_load(path.read_text()) or {})), path


def test_each_environment_merged_with_base_follows_aws_config():
    # infra/config.tf's merge: the env file wins, and each top-level mapping merges key by key
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    validator = Draft7Validator({**document, "$ref": "#/definitions/AwsConfig"})
    base = yaml.safe_load(Path("config/aws/base.yaml").read_text())
    # example.yaml is a BUCKETS entry to copy, not an environment
    for path in sorted(Path("config/aws").glob("*.yaml")):
        if path.stem in ("base", "example"):
            continue
        env = yaml.safe_load(path.read_text()) or {}
        config = {
            key: (
                {**base[key], **env[key]}
                if isinstance(base.get(key), dict) and isinstance(env.get(key), dict)
                else env.get(key, base.get(key))
            )
            for key in base | env
        }
        assert not list(validator.iter_errors(config)), path


def test_an_empty_synapse_template_has_no_projects():
    # An empty or comment-only file, which the config-file test reads as {} and modules/config as null
    assert _validator("SynapseTemplate").is_valid({})


def test_no_service_account_serves_two_environments():
    # One account may serve many buckets, all of one environment
    envs = {}
    for path in sorted(Path("config/aws").glob("*.yaml")):
        for bucket in (yaml.safe_load(path.read_text()) or {}).get("BUCKETS") or []:
            envs.setdefault(bucket["service_account_id"], set()).add(path.stem)
    assert {account: e for account, e in envs.items() if len(e - {"example"}) > 1} == {}


def test_an_aws_config_file_requires_only_a_list_items_keys():
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    validator = Draft7Validator({**document, "$ref": "#/definitions/AwsEnvConfig"})
    assert validator.is_valid({"AUDIT": {"retention_days": 90}, "SYNAPSE": {}})
    assert not validator.is_valid({"BUCKETS": [{"service_account_id": "3000001"}]})
    assert not validator.is_valid({"BUCKETS": [{"bucket_name": "rapid-test-a"}]})
    assert not validator.is_valid({"NOT_A_KEY": 1})


def test_the_reference_links_each_code_span_to_what_it_names():
    linker = make_schema_docs._Linker(DEFINITIONS)
    # A span links to a key path through a $ref from any object, to an enumeration value, or to
    # its LINKS entry
    assert linker.target("AUDIT.retention_days") == "#audit.retention_days"
    assert linker.target("sts_acl.edit_delete") == "#acl.edit_delete"
    assert linker.target("GOVERNANCE") == "#audit.object_lock_mode.governance"
    assert linker.target("infra") == make_schema_docs.LINKS["infra"]
    # The owner's own key first; never the row the span is in
    assert linker.target("bucket_name", "Bucket") == "#bucket.bucket_name"
    assert linker.target("retention_days", "Audit", "retention_days") is None
    assert linker.text("`dev`") == "[`dev`](../develop/deploy.md#environments)"


def test_a_long_description_is_cut_at_a_sentence_outside_code():
    words = " ".join(["word"] * make_schema_docs.LONG)
    assert make_schema_docs._sentences(f"{words}. Short.") == [f"{words}.", "Short."]
    assert make_schema_docs._sentences(f"Keys under `ext. A` and {words}.") == [
        f"Keys under `ext. A` and {words}."
    ]
    assert make_schema_docs._sentences("One. Two.") == ["One. Two."]
    # A description of exactly LONG words stays whole
    exact = " ".join(["w"] * (make_schema_docs.LONG - 1)) + ". Next."
    assert make_schema_docs._sentences(exact) == [exact]


def test_a_table_cell_escapes_a_pipe_only_outside_code():
    assert make_schema_docs._md("a | b `(iam|sts)`") == "a \\| b `(iam|sts)`"
