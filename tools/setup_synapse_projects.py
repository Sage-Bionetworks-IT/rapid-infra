"""
Set up the Synapse projects of a Synapse template (config/synapse/{env}.yaml) on the buckets the
CDK app deployed. CI runs this after every deploy (aws-deploy.yaml), with the deploy's outputs:
each $ref.<Output>.<bucket_name> in the template is that output of the stack of the bucket with
that BUCKETS bucket_name (the stack whose BucketName output it is), as a Terraform resource would
take another's output. A project's bucket, $ref.BucketName.<bucket_name>, also names the stack
that gives the service account.

Never create a provider's project by hand: until its upload destination is set, a new project
stores uploads in Synapse's default S3 bucket, where RAPID data must not go.

Before it changes a project, the script checks in Synapse that each of the project's team IDs is
a team, each user ID a user, and that the service account may message each notify team
(verify_principals()), and that its metadata_schema and report_schema are registered
(verify_schemas()). Then it sets up, idempotently and as the service account of the project's
bucket:

1. The project, found by name or created (the service account becomes its administrator).
   Renaming it in the template makes a new project: rename it in Synapse first. A project
   found by name that the service account did not create is not set up.
2. Its upload destination: a non-STS external S3 location on the bucket, where indexed files
   live, set as the project's ONLY upload location (replacing any other, including Synapse's
   default storage). Synapse checks the bucket's owner.txt lists the service account.
3. The STS folder (the project's sts_folder, default "sts"): an empty folder with an STS
   location on the whole bucket, from which each principal that its sharing settings give
   edit_delete gets read-write STS credentials. The folder has its own sharing settings, not
   the project's, made to match the project's sts_acl exactly (ensure_acl()) before its STS
   location is set: with no sts_acl, only the service account can get credentials.
   The log shows the contribute.py command of the upload task's instructions.
4. The intake-reports folder (REPORT_FOLDER) at the project root, where each batch's report
   goes, apart from the data. The pipeline finds it by name, and never creates it. With a
   report_acl, the folder has its own sharing settings, made to match the project's project_acl
   and report_acl together (report_folder_acl()); without one, it has the project's.
5. The project's sharing settings, made to match its project_acl, as CloudFormation does a
   stack's resources: each principal in it gets exactly its permission level, and every other
   principal (anyone shared by hand, public access) is removed, except the service account.
6. The project's file-based curation task UPLOAD_TASK, on the STS folder, assigned to the
   project's assignees.upload, with how to upload a batch as its instructions. Synapse requires
   the task to have a file view: UPLOAD_VIEW in the intake-reports folder, of the project's
   files. Both are created once, and the task is never updated: synapseclient's update clears
   the task's due date.

Each project is set up as the service account in its bucket stack's SynapseServiceAccountId
output (the bucket's service_account_id), logged in with the personal access token (PAT) in
SYNAPSE_AUTH_TOKEN_<id>: only a storage location's creator may create file handles in it, which
is what the sync does. The account must be certified.

    cdk deploy --context env=dev --all --outputs-file cdk-outputs.json
    SYNAPSE_AUTH_TOKEN_<id>=<service account PAT> python tools/setup_synapse_projects.py \\
        --template config/synapse/dev.yaml --cdk-outputs cdk-outputs.json [--project NAME]
"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from synapseclient import Synapse  # noqa: E402
from synapseclient.core.exceptions import SynapseHTTPError  # noqa: E402
from synapseclient.models import (  # noqa: E402
    CurationTask,
    EntityView,
    FileBasedMetadataTaskProperties,
    Folder,
    Project,
    StorageLocation,
    StorageLocationType,
    UserProfile,
    ViewTypeMask,
)
from synapseclient.operations import find_entity_id  # noqa: E402

# Imported for its log filter, which keeps every URL's query string (a presigned URL's signature)
# out of the log
from src import telemetry  # noqa: E402, F401
from src.synapse_template import (  # noqa: E402
    DEFAULT_STS_FOLDER,
    PERMISSIONS,
    SCHEMA_FIELDS,
    assignee_id,
    ids,
    load_template,
    parse_ref,
    principals,
)

logger = logging.getLogger(__name__)

# Each project's folder of batch reports; ResolveStorage (src/lambda_sync/sync.py) finds it by
# this name
REPORT_FOLDER = "intake-reports"
# The project's upload task (Synapse allows one task per dataType in a project) and its file view
UPLOAD_TASK = "upload"
UPLOAD_VIEW = "files"
# Where a contributor downloads contribute.py, the one file that uploads a batch
CONTRIBUTE_URL = "https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py"


class SetupError(Exception):
    """A project's Synapse setup cannot proceed; rerunning will not help until it is fixed."""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--template", required=True, help="config/synapse/{env}.yaml")
    parser.add_argument(
        "--cdk-outputs", required=True, help="the JSON of cdk deploy --outputs-file"
    )
    parser.add_argument("--project", help="Only this project (its name in the template)")
    args = parser.parse_args(argv)

    projects = [
        p for p in load_template(args.template)["projects"] if args.project in (None, p["name"])
    ]
    if args.project and not projects:
        sys.exit(f"No project '{args.project}' in {args.template}")
    outputs = json.loads(Path(args.cdk_outputs).read_text())

    clients = {}  # service account ID -> (its Synapse client, the logged-in user ID)
    results, failures = [], []
    for project in projects:
        try:
            bucket = bucket_outputs(outputs, parse_ref(project["bucket"]).bucket)
            account = str(bucket["SynapseServiceAccountId"])
            if account not in clients:
                clients[account] = login(account)
            syn, current_user = clients[account]
            results.append(setup_project(syn, current_user, resolve_refs(project, outputs), bucket))
        except (SetupError, SynapseHTTPError) as e:
            failures.append((project, e))
            logger.error("✗ %s: %s", project["name"], e)

    _report(args.template, results, failures)
    return 1 if failures else 0


def login(account: str):
    """
    A Synapse client logged in with the PAT in SYNAPSE_AUTH_TOKEN_<account>, and the logged-in
    user's ID. The account must be certified: Synapse lets an uncertified user create a project,
    but not the STS folder or any file.
    """
    env_var = f"SYNAPSE_AUTH_TOKEN_{account}"
    token = os.environ.get(env_var)
    if not token:
        raise SetupError(f"Set {env_var} to the Synapse PAT of service account {account}")
    # Not synapseclient's cached default client: a call that left out synapse_client would run
    # as whichever account logged in last, instead of failing
    syn = Synapse(skip_checks=True, silent=True, cache_client=False)
    syn.login(authToken=token, silent=True)
    # With no id or username, UserProfile gets the logged-in user
    current_user = str(UserProfile().get(synapse_client=syn).id)
    # Mask 0x8: isCertified, what Synapse authorizes by. UserProfile.is_certified() reads the
    # quiz record's "passed", which stays true after the certification is revoked.
    if not syn.restGET("/user/bundle?mask=8").get("isCertified"):
        raise SetupError(
            f"Synapse user {current_user} (from {env_var}) is not certified: it could create the "
            "project, but not the STS folder or any file"
        )
    return syn, current_user


def bucket_outputs(outputs: dict, bucket: str) -> dict:
    """The outputs of the stack that deployed the bucket (its BucketName output)."""
    stacks = [name for name, out in outputs.items() if out.get("BucketName") == bucket]
    if len(stacks) != 1:
        raise SetupError(
            f"Expected one deployed stack for bucket '{bucket}' in the CDK outputs, found "
            f"{stacks or 'none'}: is it a BUCKETS bucket_name, and was its stack deployed?"
        )
    return outputs[stacks[0]]


def resolve_refs(value, outputs: dict):
    """The value with every $ref.<Output>.<bucket_name> in it replaced by that stack output."""
    if isinstance(value, dict):
        return {key: resolve_refs(item, outputs) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_refs(item, outputs) for item in value]
    ref = parse_ref(value)
    if ref is None:
        return value
    stack = bucket_outputs(outputs, ref.bucket)
    if ref.output not in stack:
        raise SetupError(
            f"{value}: the stack of bucket '{ref.bucket}' has no output '{ref.output}' "
            f"(it has {', '.join(sorted(stack))})"
        )
    return stack[ref.output]


def setup_project(syn, current_user: str, project: dict, bucket: dict) -> dict:
    name, bucket_name = project["name"], bucket["BucketName"]
    sts_folder = project.get("sts_folder", DEFAULT_STS_FOLDER)
    sts_acl = project.get("sts_acl", {})
    if current_user != str(bucket["SynapseServiceAccountId"]):
        raise SetupError(
            f"Logged in as Synapse user {current_user}, not the service account "
            f"{bucket['SynapseServiceAccountId']} in s3://{bucket_name}'s owner.txt: the sync "
            "could not use the storage location"
        )
    verify_principals(syn, project, current_user)
    verify_schemas(syn, project)
    try:
        project_id = ensure_project(syn, name, current_user)
        # Set straight after creation, so nothing is uploaded to the project before the bucket is
        # its only upload destination
        location_id = ensure_only_location(syn, Project(id=project_id), bucket_name)
        sts_folder_id = find_entity_id(sts_folder, project_id, synapse_client=syn)
        sts_folder_id = sts_folder_id or _create_folder(syn, sts_folder, project_id)
        # The folder's own sharing first, so no one the project shares with gets STS credentials
        # from the folder
        sts_acl_changes = ensure_acl(syn, Folder(id=sts_folder_id), sts_acl, current_user)
        sts_location_id = ensure_only_location(syn, Folder(id=sts_folder_id), bucket_name, sts=True)
        report_folder_id = find_entity_id(REPORT_FOLDER, project_id, synapse_client=syn)
        report_folder_id = report_folder_id or _create_folder(syn, REPORT_FOLDER, project_id)
        acl_changes = ensure_acl(
            syn, Project(id=project_id), project.get("project_acl", {}), current_user
        )
        report_acl_changes = ensure_report_folder_sharing(
            syn, Folder(id=report_folder_id), project, current_user
        )
    except SynapseHTTPError as e:
        if _status(e) in (400, 403):
            raise SetupError(
                f"Could not connect s3://{bucket_name} to '{name}': {e}. Check the bucket's "
                "owner.txt lists the service account, that the service account administers the "
                f"project, and that '{sts_folder}' is empty with no other storage location "
                "(Synapse only adds STS to such a folder)"
            ) from e
        raise
    upload_task_id = ensure_upload_task(
        syn, project_id, project, sts_folder_id, report_folder_id, bucket
    )
    logger.info(
        "✓ %s: %s on s3://%s, upload location %s; STS folder %s %s (location %s); %s %s; "
        "upload task %s",
        name,
        project_id,
        bucket_name,
        location_id,
        sts_folder,
        sts_folder_id,
        sts_location_id,
        REPORT_FOLDER,
        report_folder_id,
        upload_task_id,
    )
    for change in acl_changes:
        logger.info("  sharing %s", change)
    for change in sts_acl_changes:
        logger.info("  %s sharing %s", sts_folder, change)
    for change in report_acl_changes:
        logger.info("  %s sharing %s", REPORT_FOLDER, change)
    logger.info(
        "  Upload task %s's instructions, for the provider once the project's sts_acl gives them "
        "edit_delete on %s:\n    %s",
        upload_task_id,
        sts_folder_id,
        _upload_instructions(sts_folder_id, bucket),
    )
    return {
        "name": name,
        "project_id": project_id,
        "bucket": bucket_name,
        "storage_location_id": location_id,
        "sts_folder_id": sts_folder_id,
        "sts_location_id": sts_location_id,
        "sts_sharing": [
            f"{principal}: {level}"
            for level, members in sts_acl.items()
            for principal in ids(members)
        ],
        "report_folder_id": report_folder_id,
        "upload_task_id": upload_task_id,
    }


def ensure_upload_task(
    syn, project_id: str, project: dict, sts_folder_id: str, report_folder_id: str, bucket: dict
) -> int:
    """The project's UPLOAD_TASK, created with its UPLOAD_VIEW if missing; its ID. bucket is its stack's outputs."""
    for task in CurationTask.list(project_id=project_id, synapse_client=syn):
        if task.data_type == UPLOAD_TASK:
            return task.task_id
    view_id = find_entity_id(UPLOAD_VIEW, report_folder_id, synapse_client=syn)
    if view_id is None:
        view_id = (
            EntityView(
                name=UPLOAD_VIEW,
                parent_id=report_folder_id,
                scope_ids={project_id},
                view_type_mask=ViewTypeMask.FILE,
                include_default_columns=True,
            )
            .store(synapse_client=syn)
            .id
        )
    return (
        CurationTask(
            project_id=project_id,
            data_type=UPLOAD_TASK,
            instructions=_upload_instructions(sts_folder_id, bucket),
            # None: unassigned
            assignee_principal_id=assignee_id(project, "upload"),
            task_properties=FileBasedMetadataTaskProperties(
                upload_folder_id=sts_folder_id, file_view_id=view_id
            ),
        )
        .store(synapse_client=syn)
        .task_id
    )


def _upload_instructions(sts_folder_id: str, bucket: dict) -> str:
    return (
        "Draft each batch's sidecar with the RDDC model's tool, rddc-sidecar "
        "(https://github.com/Sage-Bionetworks/rddc-sidecar): rddc-sidecar generate <local-dir> "
        f"--source-id {bucket['SourceId']} --contributor-id {bucket['ContributorId']} "
        f"--bucket {bucket['BucketName']} --prefix '{{sourceId}}/{{batchId}}/' "
        "--batch-id <batchId> --contributor-contact <email>, adding "
        "--attest-direct-identifiers-removed once direct identifiers are removed. Then accept "
        "or correct the values it inferred (rddc-sidecar confirm <local-dir>/_sidecar.json) and "
        "check the sidecar against the files (rddc-sidecar validate <local-dir>/_sidecar.json). "
        "Upload each batch with contribute.py, one file from "
        f"{CONTRIBUTE_URL} that needs Python with synapseclient and boto3: "
        f"python contribute.py --sts-folder {sts_folder_id} <local-dir>. <local-dir> holds "
        "exactly one *_sidecar.json, at its top level, whose url "
        f"is s3://{bucket['BucketName']}/<s3-folder>/. The command uploads <local-dir> there "
        "with read-write "
        "STS credentials, the sidecar last; the sidecar's arrival starts indexing the folder "
        f"into the project at <s3-folder>/. Each batch's report is in {REPORT_FOLDER}."
    )


def verify_schemas(syn, project: dict) -> None:
    """
    Check that each JSON Schema $id the project names (SCHEMA_FIELDS) is registered in Synapse
    (GET /schema/type/registered/{id}). Raises one SetupError naming every one that is not.
    """
    missing = []
    for field in SCHEMA_FIELDS:
        schema_id = project.get(field)
        if schema_id is None:
            continue
        try:
            syn.restGET(f"/schema/type/registered/{schema_id}")
        except SynapseHTTPError as e:
            if _status(e) != 404:
                raise
            missing.append(f"{field}: {schema_id} is not a registered Synapse JSON Schema")
    if missing:
        raise SetupError(f"'{project['name']}' was not changed: {'; '.join(missing)}")


def verify_principals(syn, project: dict, current_user: str) -> None:
    """
    Check in Synapse that each of the project's team IDs is a team (POST /teamList) and each
    user ID a user (GET /userGroupHeaders/batch), as the template states them: synth cannot
    tell, since teams and users share one ID space. Also checks that the service account may
    message each notify team (canSendEmail): Synapse would skip a team it may not message, and
    email only the sender. Raises one SetupError naming every problem.
    """
    where = {}
    for at, kind, principal in principals(project):
        where.setdefault((kind, principal), at)
    teams = sorted(p for kind, p in where if kind == "team")
    users = sorted(p for kind, p in where if kind == "user")
    problems = []
    if teams:
        found = syn.restPOST("/teamList", body=json.dumps({"list": teams}))["list"]
        known = {int(team["id"]) for team in found}
        problems += [
            f"{where['team', t]}: {t} is not a Synapse team" for t in teams if t not in known
        ]
        for team in sorted(t for t in known if where["team", t].startswith("notify.")):
            status = syn.restGET(f"/team/{team}/member/{current_user}/membershipStatus")
            if not status["canSendEmail"]:
                problems.append(
                    f"{where['team', team]}: the service account {current_user} may not "
                    f"message team {team}"
                )
    if users:
        found = syn.restGET(f"/userGroupHeaders/batch?ids={','.join(map(str, users))}")["children"]
        known = {int(header["ownerId"]) for header in found if header["isIndividual"]}
        problems += [
            f"{where['user', u]}: {u} is not a Synapse user" for u in users if u not in known
        ]
    if problems:
        raise SetupError(f"'{project['name']}' was not changed: {'; '.join(problems)}")


def ensure_project(syn, name: str, current_user: str) -> str:
    # Project names are unique across Synapse: a project the service account cannot see may have
    # the name. Synapse then refuses the lookup (403) or the create (409)
    hidden = (
        f"A Synapse project named '{name}' exists, but the service account cannot see it: "
        "rename the project in the template"
    )
    try:
        project_id = find_entity_id(name, None, synapse_client=syn)
    except SynapseHTTPError as e:
        if _status(e) == 403:
            raise SetupError(hidden) from e
        raise
    if project_id:
        if str(Project(id=project_id).get(synapse_client=syn).created_by) != current_user:
            # Made by hand: it may hold uploads in Synapse's default storage
            raise SetupError(
                f"The Synapse project '{name}' ({project_id}) was not created by the service "
                f"account {current_user}, and only a project this script creates is set up: "
                "rename the project in the template"
            )
        return project_id
    try:
        return Project(name=name, create_or_update=False).store(synapse_client=syn).id
    except SynapseHTTPError as e:
        if _status(e) == 409:
            raise SetupError(hidden) from e
        raise


def ensure_only_location(syn, container, bucket: str, sts: bool = False) -> int:
    """
    Make the service account's external S3 location on the bucket (STS-enabled or not) the
    container's only upload destination; returns its ID. StorageLocation.store() returns this
    user's existing identical location rather than a duplicate.
    """
    location_id = (
        StorageLocation(
            storage_type=StorageLocationType.EXTERNAL_S3, bucket=bucket, sts_enabled=sts or None
        )
        .store(synapse_client=syn)
        .storage_location_id
    )
    setting = container.get_project_setting(setting_type="upload", synapse_client=syn)
    if list((setting.locations if setting else None) or []) != [location_id]:
        # A destructive update: the given list replaces the container's locations
        container.set_storage_location(storage_location_id=location_id, synapse_client=syn)
    return location_id


def ensure_acl(syn, entity, acl: dict, current_user: str) -> list:
    """
    Make the project's or folder's own sharing settings exactly the acl ({level: Principals}),
    plus the service account (whose admin access is what lets this script manage the project, so
    it is never changed). A folder that still inherits the project's sharing settings (a new
    one) gets its own first, with the service account as administrator. Returns the changes
    made, for the log.
    """
    wanted = {
        str(principal): PERMISSIONS[level]
        for level, members in acl.items()
        for principal in ids(members)
    }
    if current_user in wanted:
        raise SetupError(
            f"The acl of {entity.id} lists the service account {current_user}: it administers "
            f"{entity.id} already, and changing its permissions would lock this setup out"
        )
    log = []
    # Only the entity's own ACL: none while it inherits
    entries = entity.list_acl(synapse_client=syn).entity_acl
    if not entries:
        # synapseclient starts the folder's ACL as a copy of the project's; the changes below
        # then remove everyone the acl does not list
        entity.set_permissions(
            principal_id=int(current_user),
            access_type=PERMISSIONS["admin"],
            overwrite=True,
            synapse_client=syn,
        )
        log.append("its own, no longer the project's")
        entries = entity.list_acl(synapse_client=syn).entity_acl
    current = {
        str(e.principal_id): e.permissions for e in entries if str(e.principal_id) != current_user
    }
    # Removals first, so that a failure part way leaves less access, never more
    changes = [(principal, []) for principal in current if principal not in wanted] + [
        (principal, access)
        for principal, access in wanted.items()
        if sorted(current.get(principal, [])) != sorted(access)
    ]

    for principal, access in changes:
        try:
            # An empty access_type removes the principal from the ACL
            entity.set_permissions(
                principal_id=int(principal), access_type=access, overwrite=True, synapse_client=syn
            )
        except SynapseHTTPError as e:
            if _status(e) in (400, 404):
                raise SetupError(
                    f"Could not share {entity.id} with {principal}: {e}. Is it a Synapse team "
                    "or user ID?"
                ) from e
            raise
    return log + [f"{p}: {','.join(a) if a else 'removed'}" for p, a in changes]


def report_folder_acl(project: dict) -> dict:
    """
    The intake-reports folder's sharing settings for a project with a report_acl: its
    project_acl and report_acl together, as {level: Principals}. The levels are listed lowest
    first, and ensure_acl() keeps a principal's last level, so a principal in both gets the
    higher one.
    """
    acls = (project.get("project_acl") or {}, project["report_acl"])
    return {
        level: {
            kind: [i for acl in acls for i in acl.get(level, {}).get(kind, [])]
            for kind in ("team_ids", "user_ids")
        }
        for level in PERMISSIONS
        if any(level in acl for acl in acls)
    }


def ensure_report_folder_sharing(syn, folder, project: dict, current_user: str) -> list:
    """
    Make the intake-reports folder's sharing settings report_folder_acl() with a report_acl, or
    the project's without one: a folder with its own then loses it. Returns the changes made,
    for the log.
    """
    if project.get("report_acl"):
        return ensure_acl(syn, folder, report_folder_acl(project), current_user)
    if not folder.list_acl(synapse_client=syn).entity_acl:
        return []
    folder.delete_permissions(
        show_acl_details=False, show_files_in_containers=False, synapse_client=syn
    )
    return ["the project's, no longer its own"]


def _create_folder(syn, name: str, parent_id: str) -> str:
    folder = Folder(name=name, parent_id=parent_id, create_or_update=False)
    return folder.store(synapse_client=syn).id


def _status(error: SynapseHTTPError):
    return getattr(getattr(error, "response", None), "status_code", None)


def _report(template: str, results: list, failures: list) -> None:
    """A table of every project, in the GitHub Actions job summary when run there."""
    lines = [
        f"### Synapse projects ({template})",
        "",
        f"| Project | ID | Bucket | Upload location | STS folder | STS folder sharing "
        f"| {REPORT_FOLDER} | Upload task |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {r['name']} | {r['project_id']} | `{r['bucket']}` | {r['storage_location_id']} "
        f"| {r['sts_folder_id']} (location {r['sts_location_id']}) "
        f"| {', '.join(r['sts_sharing']) or 'service account only'} | {r['report_folder_id']} "
        f"| {r['upload_task_id']} |"
        for r in results
    ]
    lines += [f"| {p['name']} | ✗ {e} | | | | | | |" for p, e in failures]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
