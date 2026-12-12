"""
Write the generated files from the JSON Schemas in schema/src/ (src/config_schema.py):

- schema/rapid-config.schema.json: every schema in one draft-07 document, under definitions,
  plus AwsEnvConfig (env_config()) for an editor; each config file's first line names its root
  there (EDITOR_LINE)
- schema/openapi.json: every schema as an OpenAPI 3.1 document's components.schemas
- docs/reference/schemas.md: a provider's entry in each config file (EXAMPLES),
  then a table per object, each type linked to its object

    python tools/make_schema_docs.py

On the page, a code span that names a key, an enumeration value or a thing in LINKS links to
it, and so does the first name in WORDS in each section. The descriptions stay plain sentences,
since the run explorer shows them as hover help. A table cell holds a long description's first
sentence, and the rest is under the table, in a Details block.

Zensical builds the Markdown page into the GitHub Pages site, with the rest of docs/
(mkdocs.yml).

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
# A YAML editor (yaml-language-server) checks a file against the schema this comment names
EDITOR_LINE = "# yaml-language-server: $schema="
INTRO = (
    "Every key of the two config files, and every record the pipeline writes. The same schemas "
    "are in {bundle} (one draft-07 document) and {openapi} (OpenAPI 3.1 components)."
)
HOW_TO = (
    "A provider needs one entry in each config file, added in one pull request into the "
    "environment's branch, `dev` or `prod`. Merging the pull request deploys the provider. Each "
    "comment says what its key does, and the AwsConfig and SynapseTemplate tables describe every "
    "key. [Adding a provider](../develop/add-a-provider.md) gives the steps, with the checks to run "
    "first."
)
# Each group's heading and purpose, config objects first
GROUPS = {
    True: (
        "Configuration",
        "The keys of `config/aws/{env}.yaml` (AwsConfig) and `config/synapse/{env}.yaml` "
        "(SynapseTemplate), and the objects they use.",
    ),
    False: (
        "Pipeline objects",
        "The records a run writes to the results bucket and to Synapse, and the values they hold.",
    ),
}
NOTE = "Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it."
# The site's source (mkdocs.yml's docs_dir), and the generated page's path in it
DOCS = SCHEMA_DIR.parent / "docs"
SCHEMAS_PAGE = "reference/schemas.md"
# Where the site links the generated JSON documents, which stay in schema/ beside their sources
GITHUB = "https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/"
SCHEMA_URL = GITHUB + "schema"
CONFIG_URL = "https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/config"

RDDC = "https://sage-bionetworks.github.io/rddc-model/"
RDDC_SIDECAR = "https://github.com/Sage-Bionetworks/rddc-sidecar#usage"
SIDECAR = RDDC + "reference.html#sidecar"
FILE = RDDC + "reference.html#fileobject-abstract"
FILE_SET = RDDC + "reference.html#fileset-abstract"
EXTENSION = RDDC + "concepts.html#extensions-and-hints"
SYNAPSE_REST = "https://rest-docs.synapse.org/rest/"
MAP_FIELDS = (
    "https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html"
    "#map-state-distributed-additional-fields"
)
# Where a code span links when it names no key or enumeration value. A path is relative to the
# schemas page's folder, docs/reference/, as in AT and WORDS; _Linker rebases it for a page
# elsewhere. #x is object or row x of the schemas page.
LINKS = {
    "$ref.BucketName.<bucket_name>": "#project.bucket",
    "*_sidecar.json": "glossary.md#sidecar",
    "@id": SIDECAR,
    "BatchBusy": "glossary.md#batchbusy",
    "BucketName": "#project.bucket",
    "Errors": "../how-it-works/observability.md#alarms",
    "FhirNdjsonFile": RDDC + "data-classes.html#fhirndjsonfile",
    "FhirResourceFile": RDDC + "data-classes.html#fhirresourcefile",
    "GET /userGroupHeaders/batch": SYNAPSE_REST + "GET/userGroupHeaders/batch.html",
    "MaxConcurrency": MAP_FIELDS,
    "POST /message": SYNAPSE_REST + "POST/message.html",
    "POST /teamList": SYNAPSE_REST + "POST/teamList.html",
    "SYNAPSE_AUTH_TOKEN_<id>": GITHUB + "tools/setup_synapse_projects.py",
    "SyncFailedRule": "../how-it-works/observability.md#alarms",
    "ToleratedFailurePercentage": MAP_FIELDS,
    "additionalProperty": EXTENSION,
    "additionalType": FILE,
    "annotations": "#reportrow.*",
    "base.yaml": CONFIG_URL + "/aws/base.yaml",
    "batchId": SIDECAR,
    "config/aws/base.yaml": CONFIG_URL + "/aws/base.yaml",
    "config/aws/{env}.yaml": CONFIG_URL + "/aws",
    "config/synapse/{env}.yaml": CONFIG_URL + "/synapse",
    "conformsTo": FILE_SET,
    "contentSize": FILE,
    "contentType": SYNAPSE_REST + "org/sagebionetworks/repo/model/file/FileHandle.html",
    "contentUrl": FILE,
    "contribute.py": GITHUB + "tools/contribute.py",
    "contributorId": SIDECAR,
    "description": FILE,
    "dev": "../develop/deploy.md#environments",
    "encodingFormat": FILE,
    "exception.message": "../how-it-works/observability.md#identifying-attributes",
    "excludes": FILE_SET,
    "ext:<namespace>:<key>": EXTENSION,
    "file_sync": "../how-it-works/observability.md#one-trace-per-run",
    "intake-reports": "glossary.md#intake-reports-folder",
    "hasPart": FILE_SET,
    "includes": FILE_SET,
    "intake-report <sourceId> <batchId>": "glossary.md#report",
    "md5": FILE,
    "owner.txt": "glossary.md#owner-txt",
    "prod": "../develop/deploy.md#environments",
    "python tools/contribute.py --sts-folder <sts folder ID> <local folder>": (
        GITHUB + "tools/contribute.py"
    ),
    "rapid-{env}-bucket-<bucket_name>": "glossary.md#bucket-stack",
    "rapid-{env}-pipeline": "glossary.md#pipeline-stack",
    "rapid.file.name": "../how-it-works/observability.md#identifying-attributes",
    "rapid.file.path": "../how-it-works/observability.md#identifying-attributes",
    "rapid.sidecar.key": "../how-it-works/observability.md#identifying-attributes",
    "rddc-sidecar confirm": RDDC_SIDECAR,
    "rddc-sidecar generate": RDDC_SIDECAR,
    "rddc-sidecar validate": RDDC_SIDECAR,
    "rddc_classes.json": GITHUB + "src/rddc_sidecar.py",
    "receipt.file_metadata": GITHUB + "src/lambda_prepare/receipt.py",
    "recordCount": RDDC + "data-classes.html#datafile-abstract",
    "resourceType": RDDC + "data-classes.html#fhirsingletypefile-abstract",
    "runContext": "glossary.md#receipt",
    "runs/<runId>/": "glossary.md#results-bucket",
    "runs/<runId>/items.json": "../how-it-works/run.md#prepare",
    "runs/<runId>/map": "glossary.md#map-batch",
    "runs/<runId>/outcome.json": "glossary.md#outcome",
    "runs/<runId>/receipt.json": "glossary.md#receipt",
    "sourceId": SIDECAR,
    "span.name": "../how-it-works/observability.md#keeping-identifying-values-out",
    "sts": "glossary.md#sts-folder",
    "subjectIds": RDDC + "data-classes.html#datafile-abstract",
    "submittedBy": "glossary.md#submittedby",
    "synapse-setup": "../develop/deploy.md#ship-a-change",
    "tools/setup_synapse_projects.py": GITHUB + "tools/setup_synapse_projects.py",
    "url": SIDECAR,
    "{PROJECT_NAME}-{env}-bucket-{bucket_name}": "glossary.md#bucket-stack",
    "{PROJECT_NAME}-{env}-pipeline": "glossary.md#pipeline-stack",
}
# A code span that names something else in one description: {(object or object.key, span): link}
AT = {
    ("FileAnnotations.fileSetId", "@id"): FILE_SET,
    ("FileAnnotations.rddcFileId", "@id"): FILE,
    ("ReportRow", "rows"): "glossary.md#receipt",
    ("ReportRow.batchId", "batchId"): "#runcontext.batchid",
    ("RunOutcome.batchId", "batchId"): "#runcontext.batchid",
}
# Names in plain text that link to what they name, each target only at its first name in a
# section. An object's name is here only when it cannot be read as a plain word, so the objects
# Bucket and Sync are not.
_OBJECTS = ["AwsConfig", "SynapseTemplate", "FileAnnotations", "FileStatus", "OutcomeRow"]
_OBJECTS += ["ReportRow", "RunContext", "RunOutcome"]
WORDS = {
    **{name: f"#{name.lower()}" for name in _OBJECTS},
    "run context": "#runcontext",
    "Prepare": "../how-it-works/run.md#prepare",
    "ResolveStorage": "../how-it-works/run.md#resolvestorage",
    "WaitForSubmitter": "../how-it-works/run.md#waitforsubmitter",
    "SyncFiles": "../how-it-works/run.md#syncfiles",
    "Sync": "../how-it-works/run.md#syncfiles",
    "sync Lambda": "../how-it-works/run.md#syncfiles",
    "Finalize": "../how-it-works/run.md#finalize",
    "run explorer": "../how-it-works/observability.md#the-dashboard",
    "state machine": "../how-it-works/run.md",
    "results bucket": "glossary.md#results-bucket",
    "Distributed Map": "glossary.md#distributed-map",
    "Map batch": "glossary.md#map-batch",
    "service account": "glossary.md#service-account",
    "storage location": "glossary.md#storage-location",
    "RecordSet": "glossary.md#recordset",
    "receipt": "glossary.md#receipt",
    "provenance activity": "glossary.md#provenance-activity",
    "sidecar": "glossary.md#sidecar",
    "certified": "glossary.md#certified-user",
    "personal access token": "glossary.md#personal-access-token",
    "sharing settings": "glossary.md#sharing-settings",
    "upload credentials": "glossary.md#upload-credentials",
    "CloudTrail": "../how-it-works/run.md#waitforsubmitter",
    "OpenTelemetry traces": "../how-it-works/observability.md#one-trace-per-run",
    "X-Ray Transaction Search": "../how-it-works/observability.md#a-setting-of-the-whole-account",
    "modality": RDDC + "data-overview.html#the-modalities",
    "Sensitivity flag": RDDC + "data-overview.html#sensitivity-flags-by-class",
    "W3C traceparent": "https://www.w3.org/TR/trace-context/#traceparent-header",
}
# A description of more words than this keeps only its first sentence in its table cell
LONG = 30
# A constraint of more characters than this, such as a long pattern, is under the table instead
WIDE = 60
_WORD = re.compile(r"\b(" + "|".join(sorted(map(re.escape, WORDS), key=len, reverse=True)) + r")\b")
# A Markdown link, a code span or a URL: the parts of a text that _Linker.text keeps whole
_PART = re.compile(r"(\[[^\]]+\]\([^)]+\)|`[^`]*`|https://\S+[^\s.,;:)])")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
# Where a description's sentence ends: a full stop, then the next sentence's first character
_SENTENCE = re.compile(r"\.\s+(?=[A-Z0-9`(])")


def outputs() -> dict:
    """{path: text} of every generated file."""
    document = bundle()
    definitions = {**document["definitions"], "AwsEnvConfig": env_config(document["definitions"])}
    return {
        SCHEMA_DIR / "rapid-config.schema.json": _json({**document, "definitions": definitions}),
        SCHEMA_DIR / "openapi.json": _json(openapi(document)),
        DOCS / SCHEMAS_PAGE: markdown(document),
    }


def env_config(definitions: dict) -> dict:
    """
    The schema of one config/aws/{env}.yaml file on its own: AwsConfig with no key of a mapping
    required, since synth deep-merges the file over base.yaml before it checks AwsConfig. A list
    item keeps its required keys, since the env file's list replaces base.yaml's.
    """
    found = _optional(definitions["AwsConfig"], definitions)
    found["title"] = "AWS env config"
    found["description"] = (
        "One `config/aws/{env}.yaml` file: the AwsConfig keys the environment changes, each "
        "optional. Synth deep-merges the file over `config/aws/base.yaml`, then checks the result "
        "against AwsConfig."
    )
    return found


def _optional(schema: dict, definitions: dict) -> dict:
    """A copy of a mapping's schema with no key required in it or in a mapping under it."""
    if "$ref" in schema:
        found = {**definitions[schema["$ref"].rpartition("/")[2]], **schema}
        del found["$ref"]
    else:
        found = dict(schema)
    found.pop("required", None)
    if "properties" in found:
        found["properties"] = {
            key: prop if prop.get("type") == "array" else _optional(prop, definitions)
            for key, prop in found["properties"].items()
        }
    return found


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
    (field, required, property) of each property, an inline object's properties after it
    (SYNAPSE.aws_account_id), and * for additionalProperties beside properties.
    """
    found = []
    for field, prop in schema.get("properties", {}).items():
        found.append((prefix + field, field in schema.get("required", []), prop))
        if "properties" in prop:
            found += rows(prop, f"{prefix}{field}.")
    other = schema.get("additionalProperties")
    if isinstance(other, dict) and "properties" in schema:
        found.append((f"{prefix}*", False, other))
    return found


def _type(schema: dict) -> list:
    """(text, the object it names or None) of each part of a property's type."""
    if "$ref" in schema:
        name = schema["$ref"].rpartition("/")[2]
        return [(name, name)]
    kind = schema.get("type") or ("string" if isinstance(schema.get("const"), str) else None)
    if kind == "array":
        return [("array of ", None)] + _type(schema["items"])
    if kind == "object" and isinstance(schema.get("additionalProperties"), dict):
        if "properties" not in schema:
            return [("map of ", None)] + _type(schema["additionalProperties"])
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
    """
    Markdown text for a table cell. Outside `code`, HTML, * and | are escaped. A | in `code` is
    left as it is, since a table keeps it in its cell and would show an escape's backslash.
    """
    parts = re.split(r"(`[^`]*`)", text.replace("\n", " "))
    escaped = [
        (
            p
            if p.startswith("`")
            else html.escape(p, quote=False).replace("*", "\\*").replace("|", "\\|")
        )
        for p in parts
    ]
    return "".join(escaped)


def _sentences(text: str) -> list:
    """
    A description's sentences, or the whole description as one if it is LONG words or fewer. A
    full stop in `code` ends no sentence.
    """
    if len(text.split()) <= LONG:
        return [text]
    code = [m.span() for m in re.finditer(r"`[^`]*`", text)]
    found, start = [], 0
    for m in _SENTENCE.finditer(text):
        if not any(a <= m.start() < b for a, b in code):
            found.append(text[start : m.start() + 1])
            start = m.end()
    return found + [text[start:]]


def _code(value) -> str:
    """A JSON value as a code span."""
    return f"`{json.dumps(value, ensure_ascii=False)}`"


def _example(value, config: bool) -> tuple:
    """(language, text) of an object's example: YAML for a config object, else JSON."""
    if config:
        return "yaml", yaml.safe_dump(value, sort_keys=False, default_flow_style=None).strip()
    return "json", _json(value).strip()


def _indent(lines: list) -> list:
    return [f"    {line}" if line else "" for line in lines]


def anchor(name: str, key: str) -> str:
    """
    The anchor element of object name's row key on the schemas page, whose id is <name>.<key> in
    lowercase.
    """
    target = f"{name}.{key}".lower()
    return f'<a id="{target}"></a>'


class _Linker:
    """
    Markdown of the schemas page's descriptions, each code span and the first of each WORDS name
    in a section linked to what it names.
    """

    def __init__(self, definitions: dict):
        self.definitions = definitions
        self.config = dict(order(definitions))
        # {const: [(object, anchor)]} of every string enumeration value
        self.values = {}
        for name, schema in definitions.items():
            enums = [("", schema)] + [(f"{f}.", p) for f, _, p in rows(schema)]
            for prefix, enum in enums:
                for value in enum.get("oneOf", []) if _enum(enum) else []:
                    if isinstance(value["const"], str):
                        target = f"{name}.{prefix}{value['const']}".lower()
                        self.values.setdefault(value["const"], []).append((name, target))

    def key(self, name: str, path: str):
        """The anchor of key path a.b in object name, through each $ref; None if it is not one."""
        schema, field = self.definitions[name], []
        parts = path.split(".")
        for i, part in enumerate(parts):
            prop = schema.get("properties", {}).get(part)
            if prop is None:
                return None
            field.append(part)
            ref = (prop.get("items") or prop).get("$ref")
            if i < len(parts) - 1 and ref:
                name, field = ref.rpartition("/")[2], []
                schema = self.definitions[name]
            elif i < len(parts) - 1:
                schema = prop
        return f"{name}.{'.'.join(field)}".lower()

    def target(self, span: str, owner: str | None = None, field: str | None = None):
        """
        Where a code span in owner's description (field's, if given) links: AT, else owner's
        own key, else LINKS, else the one key or value of another object it names, a config
        object's first. None for a span that names nothing, or names the row it is in.
        """
        own = f"{owner}.{field}" if field else owner
        found = AT.get((own, span))
        if found is None and owner:
            key = self.key(owner, span)
            found = f"#{key}" if key and key != (own or "").lower() else None
        if found is None:
            found = LINKS.get(span)
        if found is None:
            named = [(n, self.key(n, span)) for n in self.definitions if n != owner]
            named = [(n, k) for n, k in named if k] + self.values.get(span, [])
            config = [(n, k) for n, k in named if self.config[n]]
            if len(config or named) == 1:
                found = f"#{(config or named)[0][1]}"
        return None if own and found == f"#{own.lower()}" else found

    def link(self, label: str, target: str) -> str:
        return f"[{label}]({target})"

    def text(self, text: str, owner=None, field=None, seen=None) -> str:
        """
        Markdown of text: each code span linked (target), each [label](#Name) linked to Name on
        the schemas page, each URL a link, and each WORDS name linked unless seen holds its
        target. seen gets every target linked.
        """
        seen = set() if seen is None else seen
        if owner:
            seen.add(f"#{owner.lower()}")

        def word(match):
            target = WORDS[match[0]]
            if target in seen:
                return match[0]
            seen.add(target)
            return self.link(match[0], target)

        out = []
        for part in _PART.split(text.replace("\n", " ")):
            if part.startswith("`"):
                target = self.target(part[1:-1], owner, field)
                seen.add(target)
                out.append(self.link(_md(part), target) if target else _md(part))
            elif part.startswith("https://"):
                out.append(f"<{part}>")
            elif (link := _LINK.fullmatch(part)) is not None:
                label, target = link[1], link[2]
                target = target.lower() if target.startswith("#") else target
                out.append(self.link(_md(label), target))
            else:
                out.append(_WORD.sub(word, _md(part)))
        return "".join(out)


def _details(lines: list, title: str, config: bool) -> list:
    """A Details block of lines: open for a config object, else closed."""
    return ["", f"{'???+' if config else '???'} note \"{title}\"", ""] + _indent(lines)


def _object(linker: _Linker, name: str, config: bool) -> list:
    """An object's section: its purpose, its table, then the rest of each description."""
    schema = linker.definitions[name]
    seen = set()

    def md(text, field=None):
        return linker.text(text, name, field, seen)

    purpose, *more = _sentences(schema["description"])
    lines = ["", f"### {name}", "", f"**{_md(schema['title'])}.** {md(purpose)}", ""]
    lines += [f"- {md(sentence)}" for sentence in more] + ([""] if more else [])
    notes = []
    if _enum(schema):
        lines += ["| Value | Description |", "|---|---|"]
        for value in schema["oneOf"]:
            const = _const(value)
            lead, *rest = _sentences(value["description"])
            lines.append(
                f"| {anchor(name, const)}`{const}` | **{_md(value['title'])}.** {md(lead)} |"
            )
            if rest:
                term = linker.link(f"`{const}`", f"#{name}.{const}".lower())
                notes += [term, f":   {md(' '.join(rest))}", ""]
    else:
        found = rows(schema)
        defaults = any("default" in prop for _, _, prop in found)
        lines += [
            f"| Field | Type |{' Default |' if defaults else ''} Description |",
            f"|---|---|{'---|' if defaults else ''}---|",
        ]
        values = []
        for field, required, prop in found:
            target = f"#{name}.{field}".lower()
            if _enum(prop):
                values.append((field, prop))
                consts = [_const(value) for value in prop["oneOf"]]
                cell = "one of " + ", ".join(
                    linker.link(f"`{c}`", f"{target}.{c}".lower()) for c in consts
                )
            else:
                cell = "".join(
                    linker.link(t, f"#{ref}".lower()) if ref else t for t, ref in _type(prop)
                )
            rules = _constraints(prop)
            cell += "".join(f"<br>{_md(rule)}" for rule in rules if len(rule) <= WIDE)
            lead, *rest = _sentences(prop.get("description", ""))
            rest += [f"{rule[0].upper()}{rule[1:]}." for rule in rules if len(rule) > WIDE]
            described = f"**{_md(prop.get('title', ''))}.** {md(lead, field)}"
            described += "".join(f" Example: {_md(_code(e))}." for e in prop.get("examples", []))
            default = f" {_md(_code(prop['default']))} |" if "default" in prop else "  |"
            lines.append(
                f"| {anchor(name, field)}`{field}`{' (required)' if required else ''} "
                f"| {cell} |{default if defaults else ''} {described} |"
            )
            if rest:
                notes += [linker.link(f"`{field}`", target), f":   {md(' '.join(rest), field)}", ""]
        for field, prop in values:
            target = f"#{name}.{field}".lower()
            lines += ["", f"Values of {linker.link(f'`{field}`', target)}:", ""]
            lines += ["| Value | Description |", "|---|---|"]
            lines += [
                f"| {anchor(name, f'{field}.{_const(v)}')}`{_const(v)}` "
                f"| **{_md(v['title'])}.** {md(v['description'], field)} |"
                for v in prop["oneOf"]
            ]
    if notes:
        lines += _details(notes[:-1], "Details", config)
    for value in schema.get("examples", []):
        language, text = _example(value, config)
        lines += ["", "Example:", "", f"```{language}", text, "```"]
    return lines


def markdown(document: dict) -> str:
    definitions = document["definitions"]
    linker = _Linker(definitions)
    objects = order(definitions)
    bundle_link = f"[rapid-config.schema.json]({SCHEMA_URL}/rapid-config.schema.json)"
    openapi_link = f"[openapi.json]({SCHEMA_URL}/openapi.json)"
    intro = INTRO.format(bundle=bundle_link, openapi=openapi_link)
    # Links into the site use the title's id, configuration-and-record-schemas
    title = "# Configuration and records { #configuration-and-record-schemas }"
    lines = [title, "", f"<!-- {NOTE} -->", "", intro]
    lines += ["", "## Adding a provider", "", linker.text(HOW_TO)]
    for root in ROOTS:
        text = EXAMPLES[root].read_text().splitlines()
        example = "\n".join(line for line in text if not line.startswith(EDITOR_LINE))
        lines += ["", "```yaml", example.strip(), "```"]
    for config, (heading, purpose) in GROUPS.items():
        names = [name for name, c in objects if c is config]
        if names:
            lines += ["", f"## {heading}", "", linker.text(purpose)]
            for name in names:
                lines += _object(linker, name, config)
    return "\n".join(lines) + "\n"


def main() -> None:
    for path, text in outputs().items():
        path.write_text(text)


if __name__ == "__main__":
    main()
