"""
The receipt checks: every sidecar-level and folder-level check, one report row per file, and
each file's Synapse metadata. Pure functions of the sidecar, its folder's listing and the
bucket's config; prepare.py makes the S3 calls.

The schema is rddc-model's generated JSON Schema, copied unchanged (rddc_sidecar.schema.json,
pinned in prepare.py), checked with Draft201909Validator: the sidecar with an empty distribution
against the root schema, then each distribution item against the class its additionalType
names. That finds the same errors as the root schema's anyOf over every class, much faster, and
says what is wrong with an item instead of "is not valid under any of the given schemas".
What the schema leaves out (each file class's modality and sensitivity) is in rddc_classes.json,
from the same rddc-model commit.
"""

import json
import re
from collections import Counter
from pathlib import Path

from jsonschema import Draft201909Validator

import telemetry

SIDECAR_SUFFIX = "_sidecar.json"

SCHEMA = json.loads((Path(__file__).parent / "rddc_sidecar.schema.json").read_text())
# Only the pinned schema's own version is accepted
SUPPORTED_VERSION = SCHEMA["version"]
# additionalType → {"modality", "fixedSensitivity", "defaultSensitivity", "fileSetClass"}
CLASSES = json.loads((Path(__file__).parent / "rddc_classes.json").read_text())["fileClasses"]

# Each sensitivity flag's value when neither the class, the file nor the batch sets it: the
# value that claims less. A file may contain dates; it is not known to be synthetic or
# de-identified.
_UNKNOWN_SENSITIVITY = {
    "directIdentifiersRemoved": False,
    "synthetic": False,
    "containsDates": True,
    "containsSubStateGeography": True,
    "containsFreeText": True,
    "containsBiometricIdentifiers": True,
}


def _additional_type(ref: dict) -> str:
    properties = SCHEMA["$defs"][ref["$ref"].rsplit("/", 1)[1]]["properties"]
    return properties["additionalType"]["enum"][0]


_ROOT = Draft201909Validator(SCHEMA)
# additionalType → a validator for that class. Only the classes distribution accepts: $defs
# also holds abstract classes (DataFile, FileSet), which no item may name.
_CLASSES = {
    _additional_type(ref): Draft201909Validator(
        {"$schema": SCHEMA["$schema"], "$defs": SCHEMA["$defs"], **ref}
    )
    for ref in SCHEMA["properties"]["distribution"]["items"]["anyOf"]
}

# A file's fields that are not annotations of their own name: its file handle's, the two
# annotated under another name (rddcFileId, rddcClass), free text, and subjectIds, which can
# outnumber Synapse's 1000 values per annotation
_NOT_ANNOTATED = {
    "@id",
    "@type",
    "additionalType",
    "contentUrl",
    "contentSize",
    "md5",
    "sha256",
    "encodingFormat",
    "name",
    "description",
    "subjectIds",
}
_KINDS = {"string": str, "integer": int, "number": float, "boolean": bool}


def _kind(field: dict):
    """A schema field's annotation type: str, int, float, bool, list (of strings), or None."""
    if "$ref" in field:
        field = SCHEMA["$defs"][field["$ref"].rsplit("/", 1)[1]]
    types = field.get("type", [])
    types = [t for t in (types if isinstance(types, list) else [types]) if t != "null"]
    if types == ["array"]:
        return list if _kind(field.get("items", {})) is str else None
    return _KINDS.get(types[0]) if len(types) == 1 else None


# additionalType → {field: its annotation type}: each file class's fields that are annotations
# of their own name, every one that holds a string, number, boolean or list of strings
_FIELDS = {}
for _ref in SCHEMA["properties"]["distribution"]["items"]["anyOf"]:
    _properties = SCHEMA["$defs"][_ref["$ref"].rsplit("/", 1)[1]]["properties"]
    if _properties["@type"]["const"] == "cr:FileObject":
        _FIELDS[_additional_type(_ref)] = {
            name: kind
            for name, field in _properties.items()
            if name not in _NOT_ANNOTATED and (kind := _kind(field))
        }

# A file's additionalProperty ext:<namespace>:<key> is its annotation ext.<namespace>.<key>:
# Synapse allows only letters, digits, _ and . in an annotation's name
EXTENSION_PREFIX = "ext."
_EXTENSION = re.compile(SCHEMA["$defs"]["Extension"]["properties"]["propertyID"]["pattern"])

# The annotations a run owns, but those that start with EXTENSION_PREFIX and the run's own
# (sync.py): what file_metadata() can set on any file
ANNOTATION_KEYS = sorted(
    {
        "modality",
        "rddcFileId",
        "rddcClass",
        "fileSetId",
        "conformsTo",
        *_UNKNOWN_SENSITIVITY,
        *(name for fields in _FIELDS.values() for name in fields),
    }
)

# Every pattern is matched with re.fullmatch: re.match's $ also matches before a final newline
_VERSION = re.compile(r"https://w3id\.org/rddc/sidecar/([0-9]+\.[0-9]+\.[0-9]+)")
_ID = re.compile(SCHEMA["properties"]["batchId"]["pattern"])
_PATH = re.compile(SCHEMA["$defs"]["GenericFile"]["properties"]["contentUrl"]["pattern"])
# Batch folders and files are mirrored into Synapse, whose entity names allow only these
_SYNAPSE_NAME = re.compile(r"[A-Za-z0-9 _.+'()-]{1,256}")
_NOT_SYNAPSE_NAME = re.compile(r"[^A-Za-z0-9 _.+'()-]")
_MD5 = re.compile(r"[0-9a-f]{32}")
_SIZE = re.compile(r"([0-9]+) B")

# All of them go in one report cell, and a large sidecar can have an error per file
_MAX_ERRORS = 50
_NAME_RULE = "(Synapse names allow letters, digits, spaces and _ . + ' ( ) -)"

_COLUMNS = [
    "batchId",
    "relativePath",
    "status",
    "expectedSize",
    "observedSize",
    "expectedMd5",
    "checksumVerification",
    "missingMetadata",
    "s3VersionId",
    "fileHandleId",
    "entityId",
    "message",
]


def row(**fields) -> dict:
    """
    A report row, with every column; None unless given. The MD5 is never verified. Its
    annotations become more columns.
    """
    return {
        **dict.fromkeys(_COLUMNS),
        "checksumVerification": "UNVERIFIED",
        "missingMetadata": [],
        "annotations": {},
        **fields,
    }


def valid_id(value) -> bool:
    """An RDDC identifier that can also name a folder (not "." or "..")."""
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and value not in (".", "..")


def batch_name(doc, prefix: str, bucket: str) -> str:
    """
    The batchId that names a run's report and task, even when the batch is rejected: the
    sidecar's batchId if it is a Synapse name and the sidecar's url is its own folder, else
    "_" and the folder with each "/" and each character a Synapse name does not allow as "_"
    ("_root" for the bucket's root). A sidecar outside the folder it names never names that
    batch's report.
    """
    batch_id = doc.get("batchId") if doc else None
    if (
        prefix
        and isinstance(batch_id, str)
        and _SYNAPSE_NAME.fullmatch(batch_id)
        and doc.get("url") == f"s3://{bucket}/{prefix}"
    ):
        return batch_id
    return "_" + (_NOT_SYNAPSE_NAME.sub("_", prefix.removesuffix("/")) or "root")


def folder_issues(bucket: str, prefix: str) -> list:
    """
    The batch folder's own checks: it is not the bucket's root, and each of its segments can
    name a Synapse folder, since the folder is mirrored into the project.
    """
    folder = f"s3://{bucket}/{prefix}"
    if not prefix:
        return [
            f"the sidecar is at the bucket's root `{folder}`: a batch is the folder that holds "
            "its sidecar, and cannot be the root"
        ]
    return [
        f"the folder `{folder}` has `{part}`, which cannot name a Synapse folder {_NAME_RULE}"
        for part in prefix.split("/")
        if part and not _SYNAPSE_NAME.fullmatch(part)
    ]


@telemetry.tracer.start_as_current_span("check sidecar")
def check_sidecar(doc: dict, *, bucket, prefix, source_id, contributor_id) -> list:
    """The sidecar's own checks: each issue rejects the batch, schema and model-rule errors too."""
    issues = []
    conforms = doc.get("conformsTo")
    versions = [
        m[1]
        for url in (conforms if isinstance(conforms, list) else [])
        if isinstance(url, str) and (m := _VERSION.fullmatch(url))
    ]
    if len(versions) != 1:
        issues.append(f"`conformsTo` must name one RDDC sidecar version, not {len(versions)}")
    elif versions[0] != SUPPORTED_VERSION:
        issues.append(f"unsupported sidecar version {versions[0]}")
    # Absent means add
    if "interaction" in doc and doc["interaction"] != "add":
        issues.append(f"`interaction` `{doc['interaction']}` is not supported")
    folder = f"s3://{bucket}/{prefix}"
    if doc.get("url") != folder:
        issues.append(f"`url` `{doc.get('url')}` is not the sidecar's folder `{folder}`")
    for field, expected in (("sourceId", source_id), ("contributorId", contributor_id)):
        if doc.get(field) != expected:
            issues.append(f"`{field}` `{doc.get(field)}` is not the bucket's `{expected}`")
    batch_id = doc.get("batchId")
    if not valid_id(batch_id):
        issues.append(f"`batchId` `{batch_id}` is not a valid ID")
    elif not _SYNAPSE_NAME.fullmatch(batch_id):
        issues.append(f"`batchId` `{batch_id}` cannot be in a Synapse name {_NAME_RULE}")
    issues += [
        f"`contentUrl` `{path}` is a sidecar, not a data file"
        for path in sorted(_content_urls(doc))
        if path.endswith(SIDECAR_SUFFIX)
    ]
    unnamable = [
        path
        for path in sorted(_content_urls(doc))
        if any(part and not _SYNAPSE_NAME.fullmatch(part) for part in path.split("/"))
    ]
    issues += [
        f"`contentUrl` `{path}` cannot name a Synapse file or folder {_NAME_RULE}"
        for path in unnamable[:_MAX_ERRORS]
    ]
    if len(unnamable) > _MAX_ERRORS:
        issues.append(f"and {len(unnamable) - _MAX_ERRORS} more such `contentUrl`s")

    errors = [*schema_errors(doc), *(error for rule in MODEL_RULES for error in rule(doc))]
    if len(errors) > _MAX_ERRORS:
        errors = [*errors[:_MAX_ERRORS], f"and {len(errors) - _MAX_ERRORS} more errors"]
    return issues + errors


def schema_errors(doc: dict):
    """The sidecar's JSON Schema errors, each with the JSON path it is at."""
    distribution = doc.get("distribution")
    if not isinstance(distribution, list):
        yield from (_schema_error(e, "$") for e in _ROOT.iter_errors(doc))
        return
    yield from (_schema_error(e, "$") for e in _ROOT.iter_errors({**doc, "distribution": []}))
    for i, item in enumerate(distribution):
        where = f"$.distribution[{i}]"
        cls = item.get("additionalType") if isinstance(item, dict) else None
        validator = _CLASSES.get(cls) if isinstance(cls, str) else None
        if validator is None:
            yield f"schema: {where}: `additionalType` `{cls}` is not an RDDC file or file set class"
            continue
        yield from (_schema_error(e, where) for e in validator.iter_errors(item))


def _schema_error(error, where: str) -> str:
    # An anyOf error quotes the whole instance
    message = error.message if len(error.message) <= 300 else error.message[:300] + "…"
    return f"schema: {where}{error.json_path[1:]}: {message}"


def _items(doc: dict) -> list:
    distribution = doc.get("distribution")
    return (
        [i for i in distribution if isinstance(i, dict)] if isinstance(distribution, list) else []
    )


def _files(doc: dict) -> list:
    """Only cr:FileObject items declare files."""
    return [i for i in _items(doc) if i.get("@type") == "cr:FileObject"]


def _content_urls(doc: dict) -> list:
    return [i["contentUrl"] for i in _files(doc) if isinstance(i.get("contentUrl"), str)]


def unique_ids(doc: dict) -> list:
    counts = Counter(i["@id"] for i in _items(doc) if isinstance(i.get("@id"), str))
    return [f"`@id` `{id_}` is used {n} times" for id_, n in counts.items() if n > 1]


def unique_content_urls(doc: dict) -> list:
    counts = Counter(_content_urls(doc))
    return [f"`contentUrl` `{path}` is listed {n} times" for path, n in counts.items() if n > 1]


def has_part_resolves(doc: dict) -> list:
    files = {i["@id"] for i in _files(doc) if isinstance(i.get("@id"), str)}
    refs = [
        (s.get("@id"), part.get("@id") if isinstance(part, dict) else part)
        for s in _items(doc)
        if s.get("@type") == "cr:FileSet" and isinstance(s.get("hasPart"), list)
        for part in s["hasPart"]
    ]
    return [
        f"file set `{set_id}` has part `{ref}`, which is not a file in `distribution`"
        for set_id, ref in refs
        if not (isinstance(ref, str) and ref in files)
    ]


# Model rules: each takes the sidecar and returns its issues. Add, change or remove them as
# the 0.x model settles.
MODEL_RULES = [unique_ids, unique_content_urls, has_part_resolves]


def declared_files(doc: dict) -> dict:
    """
    The sidecar's files by relative path, which is contentUrl (never name): its cr:FileObject
    items with a valid contentUrl that is not a sidecar. Of two at one path, the last is kept
    (unique_content_urls reports them).
    """
    return {
        i["contentUrl"]: i
        for i in _files(doc)
        if isinstance(i.get("contentUrl"), str)
        and _PATH.fullmatch(i["contentUrl"])
        and not i["contentUrl"].endswith(SIDECAR_SUFFIX)
    }


def file_sets(doc: dict) -> dict:
    """{file @id: the cr:FileSet items whose hasPart lists it}. hasPart is the only membership."""
    sets = {}
    for s in _items(doc):
        if s.get("@type") == "cr:FileSet" and isinstance(s.get("hasPart"), list):
            for part in s["hasPart"]:
                ref = part.get("@id") if isinstance(part, dict) else None
                if isinstance(ref, str):
                    sets.setdefault(ref, []).append(s)
    return sets


def _take(value, kind):
    """The value, or None if it is not of the kind. A float may be given as an integer."""
    if kind is list:
        typed = isinstance(value, list) and all(isinstance(v, str) for v in value)
    elif kind is float:
        return float(value) if type(value) in (int, float) else None
    else:
        # type(), not isinstance(): true is not an integer here
        typed = type(value) is kind
    return value if typed else None


def _one_or_list(values: list):
    """None for no value, the value for one, else the distinct values."""
    values = list(dict.fromkeys(v for v in values if v is not None))
    return values[0] if len(values) == 1 else values or None


def file_metadata(item: dict, doc: dict, sets: dict):
    """
    A file's Synapse metadata: (its contentType or None, its annotations). From its sidecar
    item, its class in rddc_classes.json, the file sets whose hasPart lists it (file_sets()) and
    the batch. Each of its class's _FIELDS is an annotation of the same name, and each
    additionalProperty one under EXTENSION_PREFIX, a list when it has several values. A key
    without a value is left out, never sent empty. A value of the wrong type is not used: it is
    a schema error, which rejects the batch. A sensitivity flag is always set:
    what the class fixes, else the file's, else the batch's, else the class default, else
    _UNKNOWN_SENSITIVITY.
    """
    content_type = _take(item.get("encodingFormat"), str)
    additional_type = _take(item.get("additionalType"), str)
    cls = CLASSES.get(additional_type, {})
    file_id = _take(item.get("@id"), str)
    set_ids, standards = [], []
    for s in sets.get(file_id, []) if file_id else []:
        set_ids.append(_take(s.get("@id"), str))
        standards += _take(s.get("conformsTo"), list) or []
    values = {
        "modality": cls.get("modality"),
        "rddcFileId": file_id,
        "rddcClass": additional_type and additional_type.removeprefix("rddc:"),
        "fileSetId": _one_or_list(set_ids),
        "conformsTo": _one_or_list(standards),
        **{
            name: _take(item.get(name), kind)
            for name, kind in _FIELDS.get(additional_type, {}).items()
        },
    }
    extensions = {}
    for extension in item.get("additionalProperty") or []:
        if not isinstance(extension, dict):
            continue
        property_id, value = extension.get("propertyID"), extension.get("value")
        if isinstance(property_id, str) and _EXTENSION.fullmatch(property_id):
            extensions.setdefault(property_id.replace(":", "."), []).append(_take(value, str))
    values |= {key: _one_or_list(found) for key, found in extensions.items()}
    sources = [
        source
        for source in (item.get("sensitivity"), doc.get("sensitivity"))
        if isinstance(source, dict)
    ]
    for flag, unknown in _UNKNOWN_SENSITIVITY.items():
        value = cls.get("fixedSensitivity", {}).get(flag)
        for source in sources:
            if value is None:
                value = _take(source.get(flag), bool)
        if value is None:
            value = cls.get("defaultSensitivity", {}).get(flag, unknown)
        values[flag] = value
    # Synapse drops an empty string or list, so the next run would see it as a change
    annotations = {k: v for k, v in values.items() if v not in (None, "", [])}
    return content_type or None, annotations


@telemetry.tracer.start_as_current_span("compare files")
def file_rows(files, listing: dict, *, prefix: str, batch_id: str, doc=None):
    """
    One report row per declared file and per object in the folder, sorted by relative path,
    and the items.json entry of each file that qualifies: its row's status is None.
    A declared file's row has its annotations (file_metadata()).

    files: declared_files(), or None when the sidecar could not be read; then no object is
    compared with it, and none qualifies.
    listing: {relative path: {"size", "versionId"}} of the folder's objects, not the sidecar.
    doc: the sidecar, when files is not None.
    """
    declared = files or {}
    sets = file_sets(doc) if doc else {}
    rows, items = [], []
    for path in sorted(declared.keys() | listing.keys()):
        item, obj = declared.get(path), listing.get(path)
        findings = []
        content_type, annotations = None, {}
        if item is None:
            if path.endswith(SIDECAR_SUFFIX):
                findings.append(("UNEXPECTED", "another sidecar"))
            elif files is not None:
                findings.append(("UNEXPECTED", "not in the sidecar"))
            size = md5 = None
        else:
            content_type, annotations = file_metadata(item, doc, sets)
            size, md5 = _size(item.get("contentSize")), item.get("md5")
            if obj is None:
                findings.append(("MISSING", "not in S3"))
            if size is None:
                content_size = item.get("contentSize")
                findings.append(("SIZE_MISMATCH", f"`contentSize` `{content_size}` is not `<n> B`"))
            elif obj is not None and size != obj["size"]:
                findings.append(
                    ("SIZE_MISMATCH", f"S3 has {obj['size']} bytes, the sidecar {size}")
                )
            if md5 is None:
                findings.append(("CHECKSUM_MISSING", "`md5` is missing"))
            elif not (isinstance(md5, str) and _MD5.fullmatch(md5)):
                findings.append(("CHECKSUM_MISSING", f"`md5` `{md5}` is not 32 lowercase hex"))
        rows.append(
            row(
                batchId=batch_id,
                relativePath=path,
                status=findings[0][0] if findings else None,
                expectedSize=size,
                observedSize=obj["size"] if obj else None,
                expectedMd5=md5 if isinstance(md5, str) else None,
                s3VersionId=obj["versionId"] if obj else None,
                message="; ".join(m for _, m in findings) or None,
                annotations=annotations,
            )
        )
        if item is not None and not findings:
            items.append(
                {
                    "relativePath": path,
                    "key": prefix + path,
                    "size": obj["size"],
                    "md5": md5,
                    "versionId": obj["versionId"],
                    **({"contentType": content_type} if content_type else {}),
                    "annotations": annotations,
                }
            )
    return rows, items


def _size(content_size):
    """contentSize "<n> B" as n bytes, or None if it is not that."""
    m = _SIZE.fullmatch(content_size) if isinstance(content_size, str) else None
    return int(m[1]) if m else None
