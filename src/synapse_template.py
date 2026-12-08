"""
The Synapse template, config/synapse/{env}.yaml: the Synapse resources of an environment, as the
AWS config (config/aws/{env}.yaml) declares its AWS resources. Values may reference the
CloudFormation outputs of a bucket's stack as $ref.<Output>.<bucket_name>, with the bucket's
BUCKETS bucket_name; tools/setup_synapse_projects.py resolves them from the CDK outputs, the way
a Terraform resource takes another's output.

The template follows the SynapseTemplate schema (schema/src/, schema/README.md);
schema/src/examples/SynapseTemplate.yaml is an annotated example. No CDK imports: the setup
script loads this without the CDK app. The CDK app reads only what the pipeline needs
(project_settings).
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
    """The reference a value is, or None if it is not one ($ref...)."""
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


def load_template(path) -> Dict[str, Any]:
    """Load and validate a Synapse template; an empty file has no projects."""
    with open(Path(path)) as f:
        template = yaml.safe_load(f) or {}
    template.setdefault("projects", [])
    validate_template(template)
    return template


def validate_template(template: Dict[str, Any]) -> None:
    """
    The template must follow the SynapseTemplate schema (schema/src/). Then what the schema
    cannot check: no two projects have the same name or bucket, and each project's principals
    (principals()) are each under one level of an acl, and a team everywhere or a user everywhere,
    each assignee is one principal, and the notify lists hold at most MAX_RECIPIENTS.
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
ACL_FIELDS = ("acl", "sts_acl")
# Synapse assigns a curation task to one principal
ASSIGNEES = ("upload", "files")
# A project's notify lists, each Principals
NOTIFY_LISTS = ("contributors", "failure", "success")
# Synapse rejects a message to more recipients (MessageManagerImpl), counted before it expands a
# team into its members; each run sends one
MAX_RECIPIENTS = 50
# A project's registered Synapse JSON Schema $ids: each file's annotations, each report row
SCHEMA_FIELDS = ("metadata_schema", "report_schema")


def principals(project: Dict[str, Any]) -> Iterator[Tuple[str, str, int]]:
    """(where, kind, ID) of each principal in a project: where as acl.edit, kind team or user."""
    for field in (*ACL_FIELDS, "assignees", "notify"):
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
    for task, assignee in (project.get("assignees") or {}).items():
        count = len(_ids(assignee))
        if count != 1:
            raise ValueError(
                f"{where}.assignees.{task} lists {count} principals: Synapse assigns a curation "
                "task to one team or user"
            )
    recipients = {principal for at, _, principal in principals(project) if at.startswith("notify.")}
    if len(recipients) > MAX_RECIPIENTS:
        raise ValueError(
            f"{where}.notify lists {len(recipients)} principals: a Synapse message goes to at "
            f"most {MAX_RECIPIENTS}, a team counting as one"
        )


def project_settings(template: Dict[str, Any], buckets: list) -> Dict[str, Dict[str, Any]]:
    """
    {BUCKETS bucket_name: its project's settings} for the CDK app, whose pipeline indexes each
    bucket's sidecars into its project: every bucket must have one. Settings: project_name,
    files_assignee_id, metadata_schema and report_schema when set,
    and notify with every list, each its principals' IDs: IDs are strings.
    """
    projects = {parse_ref(p["bucket"]).bucket: p for p in template["projects"]}
    missing = [b["bucket_name"] for b in buckets if b["bucket_name"] not in projects]
    if missing:
        raise ValueError(
            f"BUCKETS {', '.join(missing)} have no project in the Synapse template "
            "(config/synapse/{env}.yaml): the pipeline would have nowhere to index them"
        )
    return {b["bucket_name"]: _settings(projects[b["bucket_name"]]) for b in buckets}


def assignee_id(project: Dict[str, Any], task: str) -> Optional[str]:
    """The ID of the one principal a project's assignees give a task (ASSIGNEES), or None."""
    assignee = (project.get("assignees") or {}).get(task)
    return str(_one(assignee)) if assignee else None


def _settings(project: Dict[str, Any]) -> Dict[str, Any]:
    notify = project.get("notify") or {}
    # The upload task's is the setup script's (tools/setup_synapse_projects.py)
    files_assignee = assignee_id(project, "files")
    return {
        "project_name": project["name"],
        **({"files_assignee_id": files_assignee} if files_assignee else {}),
        **{field: project[field] for field in SCHEMA_FIELDS if project.get(field) is not None},
        "notify": {field: [str(p) for p in _ids(notify.get(field, {}))] for field in NOTIFY_LISTS},
    }


def _ids(principals: Dict[str, list]) -> list:
    """A Principals' IDs, its teams' then its users'."""
    return principals.get("team_ids", []) + principals.get("user_ids", [])


def _one(principals: Dict[str, list]) -> int:
    """The one principal of an assignee's Principals."""
    (principal,) = _ids(principals)
    return principal
