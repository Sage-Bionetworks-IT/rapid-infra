import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml
from jsonschema import Draft7Validator

import receipt
import report
import sync
from src.config_schema import bundle
from src.dashboard import OUTCOMES, STATUSES
from src.synapse_template import NOTIFY_LISTS, PERMISSIONS, find_refs, load_template
from src.utils import load_context_config

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import make_schema_docs  # noqa: E402

DEFINITIONS = bundle()["definitions"]


def test_generated_files_are_current():
    for path, text in make_schema_docs.outputs().items():
        assert path.read_text() == text, f"{path} is stale: run python tools/make_schema_docs.py"


def test_the_site_builds_with_every_link_resolving(tmp_path):
    # Zensical takes only a relative docs_dir, so build a copy
    shutil.copytree(make_schema_docs.SCHEMA_DIR, tmp_path / "schema")
    shutil.copy("mkdocs.yml", tmp_path)
    built = subprocess.run(
        [sys.executable, "-m", "zensical", "build", "--strict"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    assert (tmp_path / "site" / "index.html").exists()


def test_the_examples_are_configs_synth_and_setup_accept(tmp_path):
    (tmp_path / "base.yaml").write_text(Path("config/aws/base.yaml").read_text())
    (tmp_path / "dev.yaml").write_text(make_schema_docs.EXAMPLES["AwsConfig"].read_text())
    buckets = {b["bucket_name"] for b in load_context_config("dev", str(tmp_path))["BUCKETS"]}
    template = load_template(make_schema_docs.EXAMPLES["SynapseTemplate"])
    assert {ref.bucket for _, ref in find_refs(template, "")} == buckets


def test_the_bundle_is_a_draft_07_schema():
    Draft7Validator.check_schema(bundle())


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
    assert '"x-' not in json.dumps(DEFINITIONS)


def _defaults(schema: dict) -> dict:
    """
    {key: default} of an object's properties; a property without a default but with properties of
    its own maps to its own defaults.
    """
    if "$ref" in schema:
        schema = DEFINITIONS[schema["$ref"].rpartition("/")[2]]
    return {
        key: prop["default"] if "default" in prop else _defaults(prop)
        for key, prop in schema["properties"].items()
        if "default" in prop or "properties" in prop or "$ref" in prop
    }


def test_the_aws_configs_defaults_are_base_yaml():
    base = yaml.safe_load(Path("config/aws/base.yaml").read_text())
    assert _defaults(DEFINITIONS["AwsConfig"]) == base


def test_the_acl_levels_are_the_permissions():
    levels = DEFINITIONS["Acl"]["properties"]
    assert list(levels) == list(PERMISSIONS)
    for level, access in PERMISSIONS.items():
        assert levels[level]["description"] == f"Access types: {', '.join(access)}."


def test_the_report_rows_columns_are_the_receipts():
    assert list(DEFINITIONS["ReportRow"]["properties"]) == receipt._COLUMNS == report.COLUMNS


def test_the_file_annotations_are_the_runs():
    # Every annotation the run owns is documented, except a class field's
    documented = set(DEFINITIONS["FileAnnotations"]["properties"])
    fields = {name for found in receipt._FIELDS.values() for name in found}
    owned = {*receipt.ANNOTATION_KEYS, *sync._ATTRIBUTION}
    assert owned - fields <= documented <= owned


def test_the_notify_lists_are_the_templates():
    assert list(DEFINITIONS["Notify"]["properties"]) == list(NOTIFY_LISTS)


def test_the_outcomes_are_the_reports_and_the_dashboards():
    outcomes = [value["const"] for value in DEFINITIONS["Outcome"]["oneOf"]]
    assert outcomes == list(report.RECIPIENTS) == list(OUTCOMES)


def test_the_file_statuses_are_the_dashboards():
    statuses = [value["const"] for value in DEFINITIONS["FileStatus"]["oneOf"]]
    assert statuses == [None, *STATUSES]
