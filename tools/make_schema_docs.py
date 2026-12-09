"""
Write schema/'s generated files from the JSON Schemas in schema/src/ (src/config_schema.py):

- rapid-config.schema.json: every schema in one draft-07 document, under definitions
- openapi.json: the same as an OpenAPI 3.1 document's components.schemas
- README.md: a provider's entry in each config file (schema/src/examples/), then a table per
  object, each type linked to its object
- index.html: the same as a static page, styled and with icons from src/web/
  (tools/copy_synapse_theme.py), with no script
- USING.md and using.html: the page's second tab, how intake is used step by step, from
  schema/src/using.yaml

    python tools/make_schema_docs.py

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

WEB = Path(__file__).parents[1] / "src" / "web"
# The config files, then what the pipeline writes
ROOTS = ["AwsConfig", "SynapseTemplate"]
# A provider's entry in each config file, as <root>.yaml: a unit test loads each as synth does
EXAMPLES = SCHEMA_DIR / "src" / "examples"
HOW_TO = (
    "A provider takes one entry in each config file, added in one pull request into the "
    "environment's branch (`dev` or `prod`), which deploys it. Each comment says what its key "
    "does; the AwsConfig and SynapseTemplate tables below describe every key."
)
NOTE = "Written by tools/make_schema_docs.py from schema/src/: edit those, then run it."
USING = SCHEMA_DIR / "src" / "using.yaml"
# The page's tabs: (file, label)
TABS = [("index.html", "Reference"), ("using.html", "Using intake")]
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
        SCHEMA_DIR / "index.html": page(document),
        SCHEMA_DIR / "USING.md": using_markdown(document, using),
        SCHEMA_DIR / "using.html": using_page(document, using),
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
        "The same, as one draft-07 document: [rapid-config.schema.json](rapid-config.schema.json); "
        "as OpenAPI 3.1 components: [openapi.json](openapi.json); as a page: "
        "[index.html](index.html). How intake is used, step by step: [USING.md](USING.md).",
        "",
    ]
    lines += [
        f"- {heading}: " + ", ".join(f"[{name}](#{name.lower()})" for name in names)
        for heading, names in _groups(objects)
    ]
    lines += ["", "## Adding a provider", "", _md(HOW_TO)]
    for root in ROOTS:
        lines += ["", "```yaml", (EXAMPLES / f"{root}.yaml").read_text().strip(), "```"]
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


def _text(text: str) -> str:
    """Escaped, with `code` and links."""
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text, quote=False))
    return re.sub(r"(https?://[^\s<]+[^\s<.,)])", r'<a href="\1">\1</a>', text)


def page(document: dict) -> str:
    definitions = document["definitions"]
    objects = order(definitions)
    object_icon = {
        True: (WEB / "icons" / "standardDataModel.svg").read_text().strip(),
        False: (WEB / "icons" / "file.svg").read_text().strip(),
    }
    body = [
        "<main>",
        f"<p>{_text(document['description'])}</p>",
        '<p>The same, as one draft-07 document: <a href="rapid-config.schema.json">'
        'rapid-config.schema.json</a>; as OpenAPI 3.1 components: <a href="openapi.json">'
        "openapi.json</a>.</p>",
        "<nav>",
    ]
    for heading, names in _groups(objects):
        body.append(f"<h2>{heading}</h2><ul>")
        body += [
            f'<li><a href="#{name}">{name}</a> {html.escape(definitions[name]["title"])}</li>'
            for name in names
        ]
        body.append("</ul>")
    body.append("</nav>")
    body += ['<section id="adding-a-provider">', "<h2>Adding a provider</h2>"]
    body.append(f"<p>{_text(HOW_TO)}</p>")
    body += [
        f"<pre><code>{html.escape((EXAMPLES / f'{root}.yaml').read_text().strip())}</code></pre>"
        for root in ROOTS
    ]
    body.append("</section>")
    for name, config in objects:
        schema = definitions[name]
        body += [
            f'<section id="{name}">',
            f"<div>{object_icon[config]}<h2>{name}</h2>"
            f'<span class="title">{html.escape(schema["title"])}</span></div>',
            f"<p>{_text(schema['description'])}</p>",
            "<table>",
        ]
        if _enum(schema):
            body.append("<tr><th>Value</th><th>Description</th></tr>")
            body += [
                f'<tr id="{name}.{_const(v)}"><td><code>{html.escape(_const(v))}</code></td>'
                f"<td><b>{_text(v['title'])}.</b> {_text(v['description'])}</td></tr>"
                for v in schema["oneOf"]
            ]
        else:
            body.append("<tr><th>Field</th><th>Type</th><th>Default</th><th>Description</th></tr>")
            for field, required, kind, rules, default, title, text, examples in rows(schema):
                cell = "".join(
                    f'<a href="#{ref}">{ref}</a>' if ref else html.escape(t) for t, ref in kind
                )
                cell += "".join(f"<br>{_text(rule)}" for rule in rules)
                described = f"<b>{_text(title)}.</b> {_text(text)}"
                described += "".join(f" Example: <code>{html.escape(e)}</code>." for e in examples)
                body.append(
                    f'<tr id="{name}.{field}"><td><code>{html.escape(field)}</code>'
                    f"{'<br>required' if required else ''}</td><td>{cell}</td>"
                    f"<td>{f'<code>{html.escape(default)}</code>' if default else ''}</td>"
                    f"<td>{described}</td></tr>"
                )
        body.append("</table>")
        body += [
            f"<p>Example:</p><pre><code>{html.escape(_example(e, config)[1])}</code></pre>"
            for e in schema.get("examples", [])
        ]
        body.append("</section>")
    body.append("</main>")
    return _html(document["title"], "index.html", document, body)


def _html(title: str, tab: str, document: dict, body: list) -> str:
    """The page's tab (a TABS file): the header, with a link to each tab, then body."""
    logo = (WEB / "icons" / "synapse-logo.svg").read_text().strip()
    current = ' aria-current="page"'
    tabs = "".join(
        f'<a href="{file}"{current if file == tab else ""}>{label}</a>' for file, label in TABS
    )
    style = (WEB / "synapse-theme.css").read_text()
    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{html.escape(title)}</title>",
            f"<!-- {NOTE} -->",
            f"<style>\n{style}</style>",
            "</head>",
            "<body>",
            f"<header>{logo}<h1>{html.escape(document['title'])}</h1><nav>{tabs}</nav></header>",
            *body,
            "</body>",
            "</html>",
            "",
        ]
    )


def _md_linked(text: str) -> str:
    """_md, with each [label](#Name) linked to Name's heading in README.md."""
    return LINK.sub(lambda m: f"[{m[1]}](README.md#{m[2].split('.')[0].lower()})", _md(text))


def _html_linked(text: str) -> str:
    """_text, with each [label](#Name) linked to Name in index.html."""
    return LINK.sub(lambda m: f'<a href="index.html#{m[2]}">{m[1]}</a>', _text(text))


def using_markdown(document: dict, using: dict) -> str:
    lines = [
        f"# {document['title']}: {using['title']}",
        "",
        f"<!-- {NOTE} -->",
        "",
        _md_linked(using["description"]),
        "",
        "Every key and object: [README.md](README.md). As a page: [using.html](using.html).",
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


def using_page(document: dict, using: dict) -> str:
    body = ["<main>", f"<p>{_html_linked(using['description'])}</p>"]
    for section in using["sections"]:
        body += [f'<section id="{section["id"]}">', f"<h2>{html.escape(section['heading'])}</h2>"]
        if "text" in section:
            body.append(f"<p>{_html_linked(section['text'])}</p>")
        body.append(
            "<table><tr>"
            + "".join(f"<th>{html.escape(c)}</th>" for c in section["table"]["columns"])
            + "</tr>"
        )
        body += [
            "<tr>" + "".join(f"<td>{_html_linked(cell)}</td>" for cell in row) + "</tr>"
            for row in section["table"]["rows"]
        ]
        body.append("</table>")
        if "notes" in section:
            body.append(
                "<ul>" + "".join(f"<li>{_html_linked(n)}</li>" for n in section["notes"]) + "</ul>"
            )
        body.append("</section>")
    body.append("</main>")
    return _html(f"{using['title']} · {document['title']}", "using.html", document, body)


def main() -> None:
    for path, text in outputs().items():
        path.write_text(text)


if __name__ == "__main__":
    main()
