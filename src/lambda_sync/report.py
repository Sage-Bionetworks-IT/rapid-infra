"""
A run's report, published by Finalize (finalize.py) to the bucket's Synapse project:

- ORPHANED rows (orphaned_rows): the files under the batch's Synapse folder that no row names,
  so in neither the sidecar nor S3. They are reported, never deleted.
- The CSV (csv_text): COLUMNS in order, then one column per annotation key, sorted. A list is
  JSON, a boolean true or false, None empty. A value that a spreadsheet would run as a formula
  starts with ' (_cell).
- publish: the CSV uploaded to Synapse's own storage (storage location 1), never to the
  provider bucket, and stored as a new version of the batch's RecordSet,
  `intake-report <sourceId> <batchId>` in the project's intake-reports folder, with one
  record per (batchId, relativePath) and the batch's folder in its batchFolder annotation:
  batchId is unique within the source, and sync.resolve_storage rejects another folder's
  batch that takes it. The project's report_schema (reportSchema), when it names one, is bound
  to the RecordSet, so that a grid opened on it validates every record. Then, once a file is
  registered, the FileView `files <sourceId> <batchId>` of the batch folder with the batch's
  file-based curation task `files:<sourceId>:<batchId>` on it, assigned to filesAssigneeId,
  which the sample-sheet generator takes. The task is created once, and never updated. Last, one
  Synapse message to the run's notify lists for its outcome: a notice, the report's link
  and the run ID, never a path or a finding, since Synapse delivers it by email.

Every call is made as the bucket's service account, which uploads the CSV and so may use it
(Synapse lets only a file handle's creator put it in an entity).
"""

import csv
import io
import json
import logging
import posixpath

from synapseclient import Synapse
from synapseclient.core.async_utils import wrap_async_to_sync
from synapseclient.core.upload.multipart_upload_async import multipart_upload_string_async
from synapseclient.models import (
    Column,
    ColumnType,
    CsvTableDescriptor,
    CurationTask,
    EntityView,
    FileBasedMetadataTaskProperties,
    Folder,
    RecordSet,
    ViewTypeMask,
)
from synapseclient.operations import find_entity_id

import telemetry

logger = logging.getLogger()

# The report's columns, in order: receipt.row()'s, in the Prepare bundle
COLUMNS = [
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
UPSERT_KEYS = ["batchId", "relativePath"]
# Synapse's own S3 storage, not the provider bucket (the project's only upload destination)
SYNAPSE_STORAGE = 1

ORPHANED = "in Synapse, but neither in the sidecar nor in S3"

FILES_INSTRUCTIONS = (
    "This batch's registered files and their metadata, in a file view. The sample-sheet "
    "generator is started from this task."
)

# The notify lists messaged about each outcome
RECIPIENTS = {
    "SUCCEEDED": ("success",),
    "SUCCEEDED_WITH_FINDINGS": ("contributors", "failure", "success"),
    "FAILED": ("failure",),
}
NOTICES = {
    "SUCCEEDED": "A RAPID intake run registered every file of its batch.",
    "SUCCEEDED_WITH_FINDINGS": (
        "A RAPID intake run has findings for its batch: its report says what they are. Fix the "
        "batch and upload a new sidecar to run intake again."
    ),
    "FAILED": (
        "A RAPID intake run failed: once the cause is fixed, upload the same sidecar again to "
        "resume it."
    ),
}
# The client would otherwise retry a throttled message (10 a minute per sender) for 20 minutes
MESSAGE_RETRY = {"retry_max_wait_before_failure": 120}


def _view_column(key: str, values: list) -> Column:
    """The FileView's column of an annotation, of the type of its values in the rows."""
    if any(isinstance(v, list) for v in values):
        # e.g. a file in several file sets
        kind = {"column_type": ColumnType.STRING_LIST, "maximum_size": 256}
    elif all(isinstance(v, bool) for v in values):
        kind = {"column_type": ColumnType.BOOLEAN}
    elif all(type(v) is int for v in values):
        kind = {"column_type": ColumnType.INTEGER}
    elif all(type(v) in (int, float) for v in values):
        kind = {"column_type": ColumnType.DOUBLE}
    else:
        kind = {"column_type": ColumnType.STRING, "maximum_size": 256}
    return Column(name=key, **kind)


def batch_folder(syn: Synapse, project_id: str, prefix: str) -> str | None:
    """
    The batch's Synapse folder: the folder at its S3 prefix, as indexer.index_file mirrors
    keys. None if there is none: nothing was ever indexed there, or the prefix is the bucket's
    root (a rejected root-level sidecar).
    """
    folder_id = project_id
    for name in filter(None, prefix.split("/")):
        folder_id = find_entity_id(name, folder_id, synapse_client=syn)
        if folder_id is None:
            return None
    return None if folder_id == project_id else folder_id


@telemetry.tracer.start_as_current_span("find orphaned files")
def orphaned_rows(syn: Synapse, run: dict, folder_id: str | None, rows: list) -> list:
    """An ORPHANED row for each file under the batch folder (folder_id) that no row names."""
    if folder_id is None:
        return []
    named = {row["relativePath"] for row in rows}
    found = []
    folder = Folder(id=folder_id, name=posixpath.basename(run["prefix"].rstrip("/")))
    # ponytail: one sequential call per 50 files, slow for a large batch; a view query if too slow
    for (path, _), _, files in folder.walk(include_types=["folder", "file"], synapse_client=syn):
        # path is the folder's name, then each subfolder's: "<batch>/sub/..."
        subfolder = path.partition("/")[2]
        for f in files:
            relative_path = posixpath.join(subfolder, f.name)
            if relative_path not in named:
                found.append(
                    {
                        **dict.fromkeys(COLUMNS),
                        "batchId": run["batchId"],
                        "relativePath": relative_path,
                        "status": "ORPHANED",
                        "checksumVerification": "UNVERIFIED",
                        "missingMetadata": [],
                        "entityId": f"{f.id}.{f.version_number}",
                        "message": ORPHANED,
                        "annotations": {},
                    }
                )
    return found


# A spreadsheet runs a cell that starts with one of these as a formula
_FORMULA = ("=", "+", "-", "@", "\t", "\r")
# The upsert key's: a file name or batchId may start with + or -
_KEY_FORMULA = ("=", "@", "\t", "\r")


def _cell(value, column: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = json.dumps(value) if isinstance(value, list) else str(value)
    formula = _KEY_FORMULA if column in UPSERT_KEYS else _FORMULA
    return "'" + text if text.startswith(formula) else text


@telemetry.tracer.start_as_current_span("write csv")
def csv_text(rows: list) -> str:
    """The report CSV: a header, then one line per row."""
    keys = sorted({key for row in rows for key in row["annotations"]})
    out = io.StringIO()
    # Synapse reads a backslash as an escape character (CsvTableDescriptor's default), so one in
    # a value is escaped, and so is a quote
    writer = csv.writer(out, escapechar="\\", doublequote=False, lineterminator="\n")
    writer.writerow(COLUMNS + keys)
    for row in rows:
        writer.writerow(
            [_cell(row[column], column) for column in COLUMNS]
            + [_cell(row["annotations"].get(key), key) for key in keys]
        )
    return out.getvalue()


def publish(syn: Synapse, run: dict, rows: list, folder_id: str | None, outcome: str) -> dict:
    """
    Store the rows as a new version of the batch's RecordSet, create the batch's files task if
    it does not exist yet, and message the run's outcome. The files task (and its view of
    folder_id, the batch folder) waits until a file is registered. A rejected batch registers
    none: its report and the message are all it writes. The task is never updated:
    synapseclient's update clears its due date, which a curator may have set.
    Returns what it published (RunOutcome's published): the RecordSet and its version, the
    files task and the FileView, None when there is none yet.
    """
    project_id = run["storage"]["projectId"]
    record_set = store_report(syn, run, rows)
    with telemetry.tracer.start_as_current_span("create curation task"):
        # Synapse allows one task per dataType in a project. A task with no team is unassigned.
        tasks = {
            task.data_type: task
            for task in CurationTask.list(project_id=project_id, synapse_client=syn)
        }
        files_task = f"files:{run['sourceId']}:{run['batchId']}"
        if files_task not in tasks and any(row["status"] == "REGISTERED" for row in rows):
            tasks[files_task] = CurationTask(
                project_id=project_id,
                data_type=files_task,
                instructions=FILES_INSTRUCTIONS,
                assignee_principal_id=run["filesAssigneeId"],
                task_properties=FileBasedMetadataTaskProperties(
                    upload_folder_id=folder_id,
                    file_view_id=_ensure_view(syn, run, folder_id, rows),
                ),
            ).store(synapse_client=syn)
    recipients = send_message(syn, run, outcome, record_set.id)
    logger.info(
        json.dumps(
            {
                "event": "report_published",
                "runId": run["runId"],
                "recordSetId": f"{record_set.id}.{record_set.version_number}",
                "rows": len(rows),
                "recipients": recipients,
            }
        )
    )
    files = tasks.get(files_task)
    return {
        "recordSetId": record_set.id,
        "recordSetVersion": record_set.version_number,
        "filesTaskId": files and files.task_id,
        "fileViewId": files and files.task_properties.file_view_id,
    }


def report_name(run: dict) -> str:
    """The batch's RecordSet, one per batchId in its source."""
    return f"intake-report {run['sourceId']} {run['batchId']}"


def batch_folder_url(run: dict) -> str:
    """The batch's folder, which its RecordSet names in its batchFolder annotation."""
    return f"s3://{run['bucket']}/{run['prefix']}"


def store_report(syn: Synapse, run: dict, rows: list) -> RecordSet:
    name = report_name(run)
    text = csv_text(rows)
    # File.store() or RecordSet.store() with a path would upload to the project's (the
    # bucket's) storage
    with telemetry.tracer.start_as_current_span("upload report"):
        file_handle_id = wrap_async_to_sync(
            multipart_upload_string_async(
                syn,
                text,
                dest_file_name=f"{name}.csv",
                content_type="text/csv",
                storage_location_id=SYNAPSE_STORAGE,
                preview=False,
            )
        )
    # Found by name and parent; Synapse stores a new version of it only when the CSV differs
    # from the latest version's
    with telemetry.tracer.start_as_current_span("store record set") as span:
        record_set = RecordSet(
            name=name,
            parent_id=run["storage"]["reportFolderId"],
            data_file_handle_id=file_handle_id,
            upsert_keys=UPSERT_KEYS,
            csv_descriptor=CsvTableDescriptor(line_end="\n", is_first_line_header=True),
            # The folder that holds this batchId (sync.resolve_storage)
            annotations={"batchFolder": [batch_folder_url(run)]},
        ).store(synapse_client=syn)
        span.set_attribute("rapid.entity.id", f"{record_set.id}.{record_set.version_number}")
    if run["reportSchema"]:
        with telemetry.tracer.start_as_current_span("bind report schema"):
            record_set.bind_schema(json_schema_uri=run["reportSchema"], synapse_client=syn)
    return record_set


@telemetry.tracer.start_as_current_span("create file view")
def _ensure_view(syn: Synapse, run: dict, folder_id: str, rows: list) -> str:
    """
    The batch's FileView: the files under its folder, with a column per annotation key the rows
    have; its ID.
    """
    # ponytail: the columns are the first registering run's, and a string column holds 256
    # characters a value: a key a later run adds has no column, and a longer value (an
    # extension's) does not fit. Add columns to an existing view, sized from the values, if
    # reruns or extensions need it.
    values = {}
    for row in rows:
        for key, value in row["annotations"].items():
            values.setdefault(key, []).append(value)
    name = f"files {run['sourceId']} {run['batchId']}"
    parent_id = run["storage"]["reportFolderId"]
    view_id = find_entity_id(name, parent_id, synapse_client=syn)
    if view_id is None:
        view_id = (
            EntityView(
                name=name,
                parent_id=parent_id,
                # Recursive: every subfolder's files too
                scope_ids={folder_id},
                view_type_mask=ViewTypeMask.FILE,
                include_default_columns=True,
                columns=[_view_column(key, found) for key, found in sorted(values.items())],
            )
            .store(synapse_client=syn)
            .id
        )
    return view_id


@telemetry.tracer.start_as_current_span("send message")
def send_message(syn: Synapse, run: dict, outcome: str, record_set_id: str) -> int:
    """
    One Synapse message about the run to its notify lists for the outcome, each principal once
    (each member of a team gets it); none if they are empty. Returns how many principals it
    went to.
    """
    notify = run["notify"]
    recipients = list(
        dict.fromkeys(user for group in RECIPIENTS[outcome] for user in notify.get(group, []))
    )
    if not recipients:
        return 0
    body = (
        f"{NOTICES[outcome]}\nhttps://www.synapse.org/Synapse:{record_set_id}\n"
        f"Run ID: {run['runId']}\n"
    )
    # Synapse's own storage (the default), like any message body
    body_id = wrap_async_to_sync(
        multipart_upload_string_async(syn, body, content_type="text/plain")
    )
    wrap_async_to_sync(
        syn.rest_post_async(
            "/message",
            body=json.dumps(
                {
                    "recipients": recipients,
                    "subject": f"RAPID intake: {outcome.replace('_', ' ').lower()}",
                    "fileHandleId": body_id,
                }
            ),
            retry_policy=MESSAGE_RETRY,
        )
    )
    return len(recipients)
