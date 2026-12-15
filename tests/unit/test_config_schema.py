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
from dashboard import OUTCOMES, STATUSES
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


def test_the_examples_are_configs_synth_and_setup_accept(tmp_path):
    (tmp_path / "base.yaml").write_text(Path("config/aws/base.yaml").read_text())
    (tmp_path / "dev.yaml").write_text(make_schema_docs.EXAMPLES["AwsConfig"].read_text())
    buckets = {b["bucket_name"] for b in load_context_config("dev", str(tmp_path))["BUCKETS"]}
    template = load_template(make_schema_docs.EXAMPLES["SynapseTemplate"])
    assert {ref.bucket for _, ref in find_refs(template, "")} == buckets


def test_each_config_file_follows_the_schema_its_first_line_names():
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    for path in sorted(Path("config").glob("*/*.yaml")):
        root = {"aws": "AwsEnvConfig", "synapse": "SynapseTemplate"}[path.parent.name]
        if path.name == "base.yaml":
            root = "AwsConfig"
        line = f"{make_schema_docs.EDITOR_LINE}../../schema/rapid-config.schema.json#/definitions/"
        assert path.read_text().startswith(f"{line}{root}\n"), f"{path} starts with {line}{root}"
        validator = Draft7Validator({**document, "$ref": f"#/definitions/{root}"})
        assert not list(validator.iter_errors(yaml.safe_load(path.read_text()) or {})), path


def test_the_synapse_endpoint_is_https_or_a_local_stack():
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    validator = Draft7Validator({**document, "$ref": "#/definitions/AwsEnvConfig"})
    endpoints = {
        "https://repo-prod.prod.sagebase.org": True,
        "http://localhost:8080/services-repository-develop-SNAPSHOT": True,
        "http://repo-prod.prod.sagebase.org": False,
        "https://repo-prod.prod.sagebase.org/repo/v1": False,
        "http://localhost:8080/services-repository-develop-SNAPSHOT/": False,
    }
    for endpoint, valid in endpoints.items():
        assert validator.is_valid({"SYNAPSE": {"endpoint": endpoint}}) == valid, endpoint
    api_urls = {
        "http://backend:8080/services-repository-develop-SNAPSHOT": True,
        "http://backend:8080/x/": False,
    }
    for api_url, valid in api_urls.items():
        assert validator.is_valid({"SYNAPSE": {"api_url": api_url}}) == valid, api_url


def test_the_audit_trail_is_locked_in_a_mode_for_90_to_36500_days():
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    validator = Draft7Validator({**document, "$ref": "#/definitions/AwsEnvConfig"})
    audits = {
        (90, "COMPLIANCE"): True,
        (2555, "GOVERNANCE"): True,
        (36500, "GOVERNANCE"): True,
        (89, "GOVERNANCE"): False,
        # S3 refuses a default retention of more than 100 years
        (36501, "GOVERNANCE"): False,
        (365, "LEGAL_HOLD"): False,
        (365.5, "GOVERNANCE"): False,
    }
    for (days, mode), valid in audits.items():
        audit = {"retention_days": days, "object_lock_mode": mode}
        assert validator.is_valid({"AUDIT": audit}) == valid, audit


def test_an_env_config_requires_only_a_list_items_keys():
    document = json.loads(Path("schema/rapid-config.schema.json").read_text())
    validator = Draft7Validator({**document, "$ref": "#/definitions/AwsEnvConfig"})
    assert validator.is_valid({"SYNC": {"files_per_batch": 10}, "SYNAPSE": {}})
    assert not validator.is_valid({"BUCKETS": [{"service_account_id": "3000001"}]})
    assert not validator.is_valid({"NOT_A_KEY": 1})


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


def test_the_reference_links_each_code_span_to_what_it_names():
    linker = make_schema_docs._Linker(DEFINITIONS)
    # A span links to a key path through a $ref from any object, to an enumeration value, or to
    # its LINKS entry
    assert linker.target("SYNC.runs_retention_days") == "#sync.runs_retention_days"
    assert linker.target("notify.failure") == "#notify.failure"
    assert linker.target("CHECKSUM_MISSING") == "#filestatus.checksum_missing"
    assert linker.target("owner.txt") == make_schema_docs.LINKS["owner.txt"]
    # The owner's own key first, then a config object's; never the row the span is in. LINKS
    # names batchId, and both Project and RunContext have a notify.
    assert "batchId" in make_schema_docs.LINKS
    assert all("notify" in DEFINITIONS[name]["properties"] for name in ("Project", "RunContext"))
    assert linker.target("batchId", "ReportRow") == "#reportrow.batchid"
    assert linker.target("notify") == "#project.notify"
    assert linker.target("outcome", "RunOutcome", "outcome") is None
    # AT: a span that names something else in one description
    assert linker.target("rows", "ReportRow") == "glossary.md#receipt"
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
