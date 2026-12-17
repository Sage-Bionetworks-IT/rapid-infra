"""
The JSON Schemas (draft-07) of the config files and the objects in them: one per object in
schema/src/<Name>.schema.json, each $ref naming another as #/definitions/<Name>. bundle()
returns them all in one document, under definitions.
"""

import json
from pathlib import Path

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
        "title": "rapid-infra",
        "description": (
            "The config files of rapid-infra: AwsConfig and SynapseTemplate, each in definitions, "
            "by name."
        ),
        "definitions": definitions,
    }
