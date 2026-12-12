"""
Write schema/'s generated files from the JSON Schemas in schema/src/ (src/config_schema.py):

- rapid-config.schema.json: every schema in one draft-07 document, under definitions
- openapi.json: every schema as an OpenAPI 3.1 document's components.schemas
- README.md: a provider's entry in each config file (EXAMPLES), then a table per
  object, each type linked to its object
- using.md: how intake is used, step by step, from schema/src/using.yaml

    python tools/make_schema_docs.py

Zensical builds the GitHub Pages site from README.md and using.md (mkdocs.yml).

A unit test fails when a committed file is not what this writes.
"""

import html
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parents[1]))

from src.config_schema import SCHEMA_DIR, bundle  # noqa: E402

# The config files' root objects; any object they do not use is one the pipeline writes
ROOTS = ["AwsConfig", "SynapseTemplate"]
# A provider's entry in each config file, by root: a unit test loads each as synth does
EXAMPLES = {
    "AwsConfig": SCHEMA_DIR.parent / "config" / "aws" / "example.yaml",
    "SynapseTemplate": SCHEMA_DIR.parent / "config" / "synapse" / "example.yaml",
}
HOW_TO = (
    "A provider needs one entry in each config file, added in one pull request into the "
    "environment's branch (`dev` or `prod`); merging the pull request deploys the provider. Each "
    "comment says what its key does; the AwsConfig and SynapseTemplate tables below describe "
    "every key."
)
NOTE = "Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it."
USING = SCHEMA_DIR / "src" / "using.yaml"
# In using.yaml, [label](#Name): a link to the reference's object or row Name
LINK = re.compile(r"\[([^\]]+)\]\(#([^)]+)\)")


def outputs() -> dict:
    """{path: text} of every generated file."""
    document = bundle()
    using = yaml.safe_load(USING.read_text())
    return {
        SCHEMA_DIR / "rapid-config.schema.json": _json(document),
        SCHEMA_DIR / "openapi.json": _json(openapi(document)),
        SCHEMA_DIR / "README.md": markdown(document),
        SCHEMA_DIR / "using.md": using_markdown(document, using),
    }


def _json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def openapi(document: dict) -> dict:
    schemas = _json(document["definitions"]).replace('"#/definitions/', '"#/components/schemas/')
    return {
        "openapi": "3.1.0",
        "info": {
            "title": document["title"],
            "version": "1.0.0",
            "description": f"{document['description']} {NOTE}",
        },
        "components": {"schemas": json.loads(schemas)},
    }


def order(definitions: dict) -> list:
    """(name, is config) of every object: each root, then the objects it uses, depth first."""
    seen = {}

    def visit(name, config):
        if name not in seen:
            seen[name] = config
            for ref in re.findall(r'"#/definitions/(\w+)"', json.dumps(definitions[name])):
                visit(ref, config)

    for name in ROOTS + sorted(definitions):
        visit(name, name in ROOTS)
    return list(seen.items())


def _enum(schema: dict) -> bool:
    return "oneOf" in schema and all("const" in value for value in schema["oneOf"])


def _const(value: dict) -> str:
    """An enumeration value's const, as written in a config or a report: null for None."""
    return value["const"] if isinstance(value["const"], str) else json.dumps(value["const"])


def rows(schema: dict, prefix: str = "") -> list:
    """
    One row per property, an inline object's properties after it (SYNAPSE.aws_account_id):
    (field, required, type parts, constraints, default, title, description, examples). Type
    parts are (text, the object it names or None).
    """
    found = []
    for field, prop in schema.get("properties", {}).items():
        found.append(_row(prefix + field, field in schema.get("required", []), prop))
        if "properties" in prop:
            found += rows(prop, f"{prefix}{field}.")
    other = schema.get("additionalProperties")
    if isinstance(other, dict) and "properties" in schema:
        found.append(_row(f"{prefix}*", False, other))
    return found


def _row(field: str, required: bool, prop: dict) -> tuple:
    return (
        field,
        required,
        _type(prop),
        _constraints(prop),
        json.dumps(prop["default"], ensure_ascii=False) if "default" in prop else None,
        prop.get("title", ""),
        prop.get("description", ""),
        [json.dumps(e, ensure_ascii=False) for e in prop.get("examples", [])],
    )


def _type(schema: dict) -> list:
    if "$ref" in schema:
        name = schema["$ref"].rpartition("/")[2]
        return [(name, name)]
    kind = schema.get("type") or ("string" if isinstance(schema.get("const"), str) else None)
    if kind == "array":
        return [("array of ", None)] + _type(schema["items"])
    if kind == "object" and isinstance(schema.get("additionalProperties"), dict):
        if "properties" not in schema:
            return [("map of ", None)] + _type(schema["additionalProperties"])
    if _enum(schema):
        return [("one of " + ", ".join(json.dumps(v["const"]) for v in schema["oneOf"]), None)]
    if isinstance(kind, list):
        return [(" or ".join(kind), None)]
    return [(kind or "any", None)]


def _constraints(schema: dict) -> list:
    found = []
    if "const" in schema:
        found.append(f"always {json.dumps(schema['const'])}")
    if "pattern" in schema:
        found.append(f"matches `{schema['pattern']}`")
    if "format" in schema:
        found.append(f"format {schema['format']}")
    for low, high, unit in (
        ("minimum", "maximum", ""),
        ("minLength", "maxLength", " characters"),
        ("minItems", "maxItems", " items"),
    ):
        if low in schema and high in schema:
            found.append(f"{schema[low]} to {schema[high]}{unit}")
        elif low in schema:
            found.append(f"at least {schema[low]}{unit}")
        elif high in schema:
            found.append(f"at most {schema[high]}{unit}")
    if schema.get("uniqueItems"):
        found.append("no duplicates")
    for key, what in (("items", "each"), ("additionalProperties", "each value")):
        if isinstance(schema.get(key), dict) and "$ref" not in schema[key]:
            found += [f"{what} {c}" for c in _constraints(schema[key])]
    return found


def _md(text: str) -> str:
    """Markdown text for a table cell: HTML and * escaped outside `code`, and every |."""
    parts = re.split(r"(`[^`]*`)", text.replace("\n", " "))
    escaped = [
        p if p.startswith("`") else html.escape(p, quote=False).replace("*", "\\*") for p in parts
    ]
    return "".join(escaped).replace("|", "\\|")


def _example(value, config: bool) -> tuple:
    """(language, text) of an object's example: YAML for a config object, else JSON."""
    if config:
        return "yaml", yaml.safe_dump(value, sort_keys=False, default_flow_style=None).strip()
    return "json", _json(value).strip()


def _groups(objects: list) -> list:
    """(heading, names) of each group of objects that has any."""
    groups = [
        (heading, [name for name, c in objects if c is config])
        for config, heading in ((True, "Configuration"), (False, "Pipeline objects"))
    ]
    return [(heading, names) for heading, names in groups if names]


def markdown(document: dict) -> str:
    definitions = document["definitions"]
    objects = order(definitions)
    lines = [
        f"# {document['title']}",
        "",
        f"<!-- {NOTE} -->",
        "",
        _md(document["description"]),
        "",
        "Every schema, as one draft-07 document: "
        "[rapid-config.schema.json](rapid-config.schema.json); "
        "as OpenAPI 3.1 components: [openapi.json](openapi.json). How intake is used, step by "
        "step: [using.md](using.md).",
        "",
    ]
    lines += [
        f"- {heading}: " + ", ".join(f"[{name}](#{name.lower()})" for name in names)
        for heading, names in _groups(objects)
    ]
    lines += ["", "## Adding a provider", "", _md(HOW_TO)]
    for root in ROOTS:
        lines += ["", "```yaml", EXAMPLES[root].read_text().strip(), "```"]
    for name, config in objects:
        schema = definitions[name]
        lines += [
            "",
            f"## {name}",
            "",
            f"**{_md(schema['title'])}.** {_md(schema['description'])}",
            "",
        ]
        if _enum(schema):
            lines += ["| Value | Description |", "|---|---|"]
            lines += [
                f"| `{_const(v)}` | **{_md(v['title'])}.** {_md(v['description'])} |"
                for v in schema["oneOf"]
            ]
        else:
            lines += ["| Field | Type | Default | Description |", "|---|---|---|---|"]
            for field, required, kind, rules, default, title, text, examples in rows(schema):
                cell = "".join(f"[{t}](#{ref.lower()})" if ref else t for t, ref in kind)
                cell += "".join(f"<br>{_md(rule)}" for rule in rules)
                described = f"**{_md(title)}.** {_md(text)}"
                described += "".join(f" Example: {_md(f'`{e}`')}." for e in examples)
                default = _md(f"`{default}`") if default else ""
                lines.append(
                    f"| `{field}`{' (required)' if required else ''} | {cell} | {default} "
                    f"| {described} |"
                )
        for value in schema.get("examples", []):
            language, text = _example(value, config)
            lines += ["", "Example:", "", f"```{language}", text, "```"]
    return "\n".join(lines) + "\n"


def _md_linked(text: str) -> str:
    """_md, with each [label](#Name) linked to Name's heading in README.md."""
    return LINK.sub(lambda m: f"[{m[1]}](README.md#{m[2].split('.')[0].lower()})", _md(text))


def using_markdown(document: dict, using: dict) -> str:
    lines = [
        f"# {document['title']}: {using['title']}",
        "",
        f"<!-- {NOTE} -->",
        "",
        _md_linked(using["description"]),
        "",
        "Every key and object: [README.md](README.md).",
    ]
    for section in using["sections"]:
        columns = section["table"]["columns"]
        lines += ["", f"## {section['heading']}", ""]
        if "text" in section:
            lines += [_md_linked(section["text"]), ""]
        lines += ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
        lines += [
            "| " + " | ".join(_md_linked(cell) for cell in row) + " |"
            for row in section["table"]["rows"]
        ]
        if "notes" in section:
            lines += [""] + [f"- {_md_linked(note)}" for note in section["notes"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    for path, text in outputs().items():
        path.write_text(text)


if __name__ == "__main__":
    main()
