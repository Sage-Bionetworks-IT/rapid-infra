"""
The JSON Schemas (draft-07) of the config files and the pipeline's objects: one per object in
schema/src/<Name>.schema.json, each $ref naming another as #/definitions/<Name>. bundle()
returns them all in one document, under definitions; check() validates a config against one.
tools/make_schema_docs.py writes the bundle to schema/ and the reference pages to docs/.

No Pulumi imports: tools/make_schema_docs.py loads the schemas without the Pulumi program.
"""

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft7Validator
from jsonschema.exceptions import best_match

SCHEMA_DIR = Path(__file__).parents[1] / "schema"
DRAFT_07 = "http://json-schema.org/draft-07/schema#"


def bundle() -> dict:
    """Every schema in schema/src/, by name, under one draft-07 document's definitions."""
    definitions = {}
    for path in sorted((SCHEMA_DIR / "src").glob("*.schema.json")):
        schema = json.loads(path.read_text())
        # A subschema's $schema means nothing; the bundle's own $schema names the draft
        schema.pop("$schema")
        definitions[path.name.removesuffix(".schema.json")] = schema
    return {
        "$schema": DRAFT_07,
        "title": "RAPID intake",
        "description": (
            "The config files of rapid-infra (AwsConfig, SynapseTemplate) and the objects its "
            "pipeline writes. Each object is in definitions, by name."
        ),
        "definitions": definitions,
    }


def check(name: str, instance: Any) -> None:
    """
    Raise ValueError if the instance does not follow the schema named name, naming the place of
    the most relevant error, such as BUCKETS[0].bucket_name.
    """
    validator = Draft7Validator({**bundle(), "$ref": f"#/definitions/{name}"})
    error = best_match(validator.iter_errors(instance))
    if error is not None:
        where = error.json_path.removeprefix("$").removeprefix(".")
        raise ValueError(f"{where}: {error.message}" if where else error.message)
