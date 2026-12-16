"""
The Synapse template, config/synapse/{env}.yaml: the Synapse resources of an environment, as the
AWS config (config/aws/{env}.yaml) declares its AWS resources. A project names its bucket as
$ref.BucketName.<bucket_name>, the BUCKETS entry with that bucket_name.

The template follows the SynapseTemplate schema (schema/src/, docs/reference/schemas.md);
config/synapse/example.yaml is an annotated example. compile_projects() turns it into each
bucket's synapseformation template, applied as the bucket's service account by CI
(infra/projects.py).
"""

import re
from pathlib import Path
from typing import Any, Dict, Iterator, NamedTuple, Optional, Tuple

import yaml

from src import config_schema

# https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucketnamingrules.html (the common subset),
# without dots, the separator of $ref.BucketName.<bucket_name> (and AWS advises against them, as
# they break virtual-hosted-style HTTPS)
_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")

# $ref.<Output>.<bucket_name>: the output (BucketName) of the BUCKETS entry with that bucket_name
# (which has no dots)
_REF = re.compile(r"^\$ref\.(?P<output>[A-Za-z0-9]+)\.(?P<bucket>[^.]+)$")

# The permission levels of Synapse's sharing settings dialog, as access types
PERMISSIONS = {
    "view": ["READ"],
    "download": ["READ", "DOWNLOAD"],
    "edit": ["READ", "DOWNLOAD", "CREATE", "UPDATE"],
    "edit_delete": ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE"],
    "admin": [
        "READ",
        "DOWNLOAD",
        "CREATE",
        "UPDATE",
        "DELETE",
        "CHANGE_PERMISSIONS",
        "CHANGE_SETTINGS",
        "MODERATE",
    ],
}


class Ref(NamedTuple):
    output: str
    bucket: str  # a BUCKETS bucket_name


def parse_ref(value: Any) -> Optional[Ref]:
    """The Ref a value names, or None if the value is not a $ref... string."""
    if not isinstance(value, str) or not value.startswith("$ref"):
        return None
    match = _REF.match(value)
    if not match or not _BUCKET_NAME.match(match["bucket"]):
        raise ValueError(f"'{value}' must be $ref.<Output>.<BUCKETS bucket_name>")
    return Ref(match["output"], match["bucket"])


def find_refs(value: Any, where: str) -> Iterator[Tuple[str, Ref]]:
    """Every reference in a value, with where it is."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from find_refs(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from find_refs(item, f"{where}[{i}]")
    else:
        try:
            ref = parse_ref(value)
        except ValueError as e:
            raise ValueError(f"{where}: {e}") from None
        if ref:
            yield where, ref


# The STS "shim" folder in each provider's project: empty, it only vends read-write STS
# credentials for the whole bucket
DEFAULT_STS_FOLDER = "sts"


def load_template(path) -> Dict[str, Any]:
    """Load and validate a Synapse template; an empty file has no projects."""
    with open(Path(path)) as f:
        template = yaml.safe_load(f) or {}
    template.setdefault("projects", [])
    validate_template(template)
    return template


def validate_template(template: Dict[str, Any]) -> None:
    """
    Raise ValueError unless the template follows the SynapseTemplate schema (schema/src/) and
    passes what the schema cannot check: no two projects share a name or bucket; and in a project,
    each principal (principals()) is under one level of each acl, and is a team everywhere or a
    user everywhere.
    """
    config_schema.check("SynapseTemplate", template)
    seen = {"name": set(), "bucket": set()}
    for i, project in enumerate(template["projects"]):
        where = f"projects[{i}]"
        for field, value in (
            ("name", project["name"]),
            ("bucket", parse_ref(project["bucket"]).bucket),
        ):
            if value in seen[field]:
                # One project per bucket: each provider's data indexes into its own project
                raise ValueError(f"{where}.{field} '{value}' is used by another project")
            seen[field].add(value)
        _validate_principals(where, project)


# A project's sharing settings: each maps PERMISSIONS levels to Principals
ACL_FIELDS = ("project_acl", "sts_acl")


def principals(project: Dict[str, Any]) -> Iterator[Tuple[str, str, int]]:
    """
    (where, kind, ID) of each principal in a project: where as project_acl.edit, kind team or
    user.
    """
    for field in ACL_FIELDS:
        for name, value in (project.get(field) or {}).items():
            for kind in ("team", "user"):
                for principal in value.get(f"{kind}_ids", []):
                    yield f"{field}.{name}", kind, principal


def _validate_principals(where: str, project: Dict[str, Any]) -> None:
    kinds, levels = {}, {}
    for at, kind, principal in principals(project):
        if principal in kinds and kinds[principal][0] != kind:
            raise ValueError(
                f"{where}.{at}: {principal} is a {kind} here and a {kinds[principal][0]} in "
                f"{kinds[principal][1]}: a Synapse ID is a team or a user, never both"
            )
        kinds[principal] = (kind, at)
        field, _, level = at.partition(".")
        if (field, principal) in levels:
            raise ValueError(
                f"{where}.{at}: {principal} is also under {field}.{levels[field, principal]}: "
                "a principal gets one level"
            )
        levels[field, principal] = level


def ids(principals: Dict[str, list]) -> list:
    """A Principals' IDs, its teams' then its users'."""
    return principals.get("team_ids", []) + principals.get("user_ids", [])


def compile_projects(template: Dict[str, Any], buckets: list) -> Dict[str, Dict[str, Any]]:
    """
    By bucket_name, its project's synapseformation template (synapseformation_template()), and
    serviceAccountId, the bucket's service_account_id, the user CI applies the template as. Every
    bucket must have a project.
    """
    projects = {parse_ref(p["bucket"]).bucket: p for p in template["projects"]}
    missing = [b["bucket_name"] for b in buckets if b["bucket_name"] not in projects]
    if missing:
        raise ValueError(
            f"BUCKETS {', '.join(missing)} have no project in the Synapse template "
            "(config/synapse/{env}.yaml): nothing would set up their storage in Synapse"
        )
    by_name = {b["bucket_name"]: b for b in buckets}
    compiled = {}
    for bucket_name, project in projects.items():
        if bucket_name not in by_name:
            raise ValueError(f"Project '{project['name']}' names {bucket_name}, not in BUCKETS")
        owner = by_name[bucket_name]["service_account_id"]
        # The user who sets the project up keeps the administrator access it created the project
        # with; an exclusive ACL that also lists them would be refused at apply time
        for at, _, principal in principals(project):
            if str(principal) == owner:
                raise ValueError(
                    f"Project '{project['name']}': {at} lists {principal}, who sets the project "
                    "up and administers it already"
                )
        compiled[bucket_name] = {
            "template": synapseformation_template(project, bucket_name),
            "serviceAccountId": owner,
        }
    return compiled


def _grants(acl: Dict[str, Any]) -> list:
    return [
        {"principal": principal, "access_type": PERMISSIONS[level]}
        for level, members in acl.items()
        for principal in ids(members)
    ]


def synapseformation_template(project: Dict[str, Any], bucket: str) -> Dict[str, Any]:
    """
    The synapseformation template of a bucket's project, with every reference a !Ref
    ({"Ref": name}) to a resource in it, never a Synapse ID, so the template cannot reach outside
    its project. The bucket's service account sets the project up. The project has:

    - the project, and a non-STS location on the bucket as its only upload destination;
    - the sts folder, with exactly sts_acl's sharing settings, then an STS location on the
      bucket as its only upload destination: only sts_acl's principals get upload credentials;
    - the project's sharing settings, exactly project_acl's.

    Both sharing settings are set only once the bucket is the project's upload destination, so
    no upload through Synapse lands outside the bucket.

    Every ACL is exclusive: a principal shared by hand is removed by the next apply. The service
    account, which creates the project, keeps its own administrator access.
    """

    def ref(name):
        return {"Ref": name}

    resources = {
        "project": {"type": "project", "properties": {"name": project["name"]}},
        "bucket_location": {"type": "storage_location", "properties": {"bucket": bucket}},
        "project_uploads": {
            "type": "upload_destination",
            "properties": {"resource": ref("project"), "locations": [ref("bucket_location")]},
        },
        "sts_folder": {
            "type": "folder",
            "properties": {
                "name": project.get("sts_folder", DEFAULT_STS_FOLDER),
                "parent": ref("project"),
            },
        },
        "sts_folder_acl": {
            "type": "acl",
            "depends_on": ["project_uploads"],
            "properties": {
                "resource": ref("sts_folder"),
                "exclusive": True,
                "grants": _grants(project.get("sts_acl") or {}),
            },
        },
        "sts_location": {
            "type": "storage_location",
            "properties": {"bucket": bucket, "sts_enabled": True},
        },
        "sts_uploads": {
            "type": "upload_destination",
            "depends_on": ["sts_folder_acl"],
            "properties": {"resource": ref("sts_folder"), "locations": [ref("sts_location")]},
        },
        "project_acl": {
            "type": "acl",
            "depends_on": ["project_uploads"],
            "properties": {
                "resource": ref("project"),
                "exclusive": True,
                "grants": _grants(project.get("project_acl") or {}),
            },
        },
    }
    return {"version": 1, "name": project["name"], "resources": resources}
