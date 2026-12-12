"""
The Synapse template, config/synapse/{env}.yaml: the Synapse resources of an environment, as the
AWS config (config/aws/{env}.yaml) declares its AWS resources. A project names its bucket as
$ref.BucketName.<bucket_name>, the BUCKETS entry with that bucket_name.

The template follows the SynapseTemplate schema (schema/src/, docs/reference/schemas.md);
config/synapse/example.yaml is an annotated example. compile_tasks() turns it into the
executors' tasks: per project, a config task whose synapseformation template the apply executor
applies as the project's data manager, and an upload task the intake executor runs.
"""

import re
from pathlib import Path
from typing import Any, Dict, Iterator, NamedTuple, Optional, Tuple

import yaml

from src import config_schema
from src.utils import _BUCKET_NAME

# $ref.<Output>.<bucket_name>: the output (a CloudFormation output's logical ID) of the stack of
# the BUCKETS entry with that bucket_name (which has no dots)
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
# credentials for the whole bucket. Files are indexed at the project root, mirroring S3.
DEFAULT_STS_FOLDER = "sts"
DEFAULT_SUBMISSIONS_FOLDER = "submissions"
# Each project's folder of batch reports; ResolveStorage (src/lambda_sync/sync.py) finds it by
# this name
REPORT_FOLDER = "intake-reports"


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
    passes what the schema cannot check: no two projects share a name or bucket; in a project,
    each principal (principals()) is under one level of each acl, and is a team everywhere or a
    user everywhere; and the notify lists hold at most MAX_RECIPIENTS principals.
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
ACL_FIELDS = ("project_acl", "sts_acl", "report_acl")
# A project's notify lists; each is a Principals
NOTIFY_LISTS = ("contributors", "failure", "success")
# The most recipients Synapse accepts on one message (MessageManagerImpl), counting a team as one
# before it expands the team into its members. Each run sends one message.
MAX_RECIPIENTS = 50


def principals(project: Dict[str, Any]) -> Iterator[Tuple[str, str, int]]:
    """
    (where, kind, ID) of each principal in a project: where as project_acl.edit, kind team or
    user.
    """
    for field in (*ACL_FIELDS, "notify"):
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
        if field in ACL_FIELDS:
            if (field, principal) in levels:
                raise ValueError(
                    f"{where}.{at}: {principal} is also under {field}.{levels[field, principal]}: "
                    "a principal gets one level"
                )
            levels[field, principal] = level
    recipients = {principal for at, _, principal in principals(project) if at.startswith("notify.")}
    if len(recipients) > MAX_RECIPIENTS:
        raise ValueError(
            f"{where}.notify lists {len(recipients)} principals: a Synapse message goes to at "
            f"most {MAX_RECIPIENTS}, a team counting as one"
        )


def project_settings(template: Dict[str, Any], buckets: list) -> Dict[str, Dict[str, Any]]:
    """
    {BUCKETS bucket_name: its project's settings} for the CDK app, whose pipeline indexes each
    bucket's sidecars into the bucket's project: every bucket must have a project. Settings:
    project_name, and notify, which maps every notify list to its principals' IDs, as
    strings.
    """
    projects = {parse_ref(p["bucket"]).bucket: p for p in template["projects"]}
    missing = [b["bucket_name"] for b in buckets if b["bucket_name"] not in projects]
    if missing:
        raise ValueError(
            f"BUCKETS {', '.join(missing)} have no project in the Synapse template "
            "(config/synapse/{env}.yaml): the pipeline would have nowhere to index them"
        )
    return {b["bucket_name"]: _settings(projects[b["bucket_name"]]) for b in buckets}


def _settings(project: Dict[str, Any]) -> Dict[str, Any]:
    notify = project.get("notify") or {}
    return {
        "project_name": project["name"],
        "notify": {field: [str(p) for p in ids(notify.get(field, {}))] for field in NOTIFY_LISTS},
    }


def ids(principals: Dict[str, list]) -> list:
    """A Principals' IDs, its teams' then its users'."""
    return principals.get("team_ids", []) + principals.get("user_ids", [])


def compile_tasks(template: Dict[str, Any], buckets: list) -> Dict[str, Dict[str, Any]]:
    """
    The executors' tasks, by task ID: for each project, apply-<bucket> (kind apply) holds its
    synapseformation template, and intake-<bucket> (kind intake) what an intake run needs. Each
    task runs as the bucket's data_manager_id. Every bucket must have a project.
    """
    by_name = {b["bucket_name"]: b for b in buckets}
    settings = project_settings(template, buckets)
    tasks = {}
    for project in template["projects"]:
        bucket_name = parse_ref(project["bucket"]).bucket
        if bucket_name not in by_name:
            raise ValueError(f"Project '{project['name']}' names {bucket_name}, not in BUCKETS")
        bucket = by_name[bucket_name]
        # The data manager keeps the administrator access it created the project with; an
        # exclusive ACL that also lists them would be refused at apply time
        for at, _, principal in principals(project):
            if at.split(".")[0] in ACL_FIELDS and str(principal) == bucket["data_manager_id"]:
                raise ValueError(
                    f"Project '{project['name']}': {at} lists the data manager "
                    f"{principal}, who administers the project already"
                )
        common = {
            "bucket": bucket_name,
            "project_name": project["name"],
            "run_as": bucket["data_manager_id"],
        }
        tasks[f"apply-{bucket_name}"] = {
            "kind": "apply",
            **common,
            "template": synapseformation_template(project, bucket_name),
        }
        tasks[f"intake-{bucket_name}"] = {
            "kind": "intake",
            **common,
            "source_id": bucket["source_id"],
            "contributor_id": bucket["contributor_id"],
            "notify": settings[bucket_name]["notify"],
            "submissions_folder": project.get("submissions_folder", DEFAULT_SUBMISSIONS_FOLDER),
        }
    return tasks


def _grants(acl: Dict[str, Any]) -> list:
    return [
        {"principal": principal, "access_type": PERMISSIONS[level]}
        for level, members in acl.items()
        for principal in ids(members)
    ]


def synapseformation_template(project: Dict[str, Any], bucket: str) -> Dict[str, Any]:
    """
    The synapseformation template of a project, with every reference a !Ref ({"Ref": name}) to a
    resource in it, never a Synapse ID, so the template cannot reach outside its project:

    - the project, and a non-STS location on the bucket as its only upload destination (files
      are registered there, mirroring S3);
    - the sts folder, with exactly sts_acl's sharing settings, then an STS location on the
      bucket as its only upload destination: only sts_acl's principals get upload credentials;
    - the submissions folder, where sidecars are uploaded through Synapse;
    - the intake-reports folder, with its own sharing settings when there is a report_acl;
    - the project's sharing settings, exactly project_acl's.

    Every ACL is exclusive: a principal shared by hand is removed by the next apply. The data
    manager, who creates the project, keeps its own administrator access.
    """
    ref = lambda name: {"Ref": name}  # noqa: E731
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
        "submissions_folder": {
            "type": "folder",
            "depends_on": ["project_uploads"],
            "properties": {
                "name": project.get("submissions_folder", DEFAULT_SUBMISSIONS_FOLDER),
                "parent": ref("project"),
            },
        },
        "report_folder": {
            "type": "folder",
            "depends_on": ["project_uploads"],
            "properties": {"name": REPORT_FOLDER, "parent": ref("project")},
        },
        "project_acl": {
            "type": "acl",
            "properties": {
                "resource": ref("project"),
                "exclusive": True,
                "grants": _grants(project.get("project_acl") or {}),
            },
        },
    }
    if project.get("report_acl"):
        resources["report_folder_acl"] = {
            "type": "acl",
            "properties": {
                "resource": ref("report_folder"),
                "exclusive": True,
                "grants": _report_grants(project),
            },
        }
    return {"version": 1, "name": project["name"], "resources": resources}


def _report_grants(project: Dict[str, Any]) -> list:
    """
    The intake-reports folder's grants for a project with a report_acl: its project_acl and
    report_acl together. A principal in both gets the higher level: PERMISSIONS lists the levels
    lowest first, and the last one wins.
    """
    level_of: Dict[int, str] = {}
    for level in PERMISSIONS:
        for acl in (project.get("project_acl") or {}, project["report_acl"]):
            for principal in ids(acl.get(level, {})):
                level_of[principal] = level
    return [{"principal": p, "access_type": PERMISSIONS[lv]} for p, lv in level_of.items()]
