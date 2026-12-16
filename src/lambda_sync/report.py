"""
A run's report, published by Finalize (finalize.py) to the Upload Task's project:

- ORPHANED rows (orphaned_rows): the files under the batch's Synapse folder that no row names,
  so in neither the sidecar nor S3. They are reported, never deleted.
- The CSV (csv_text): COLUMNS in order, then one column per annotation key, sorted. A list is
  written as JSON, a boolean as true or false, and None as an empty cell. A value that a
  spreadsheet would run as a formula starts with ' (_cell).
- publish: uploads the CSV to Synapse's own storage (storage location 1), never to the
  provider bucket, and stores it as a new version of the batch's RecordSet,
  `intake-report <sourceId> <batchId>` in the task's report folder, with one
  record per (batchId, relativePath): batchId is unique within the source, since a batch's
  folder is <sourceId>/<batchId>/ (receipt.check_sidecar). Then publish sends one Synapse
  message to the run's notify lists for its outcome: a notice, the report's link and the run ID,
  never a path or a finding, since Synapse delivers it by email.

Every call is made as the Upload Task's run-as user, with the run's token: that user uploads the
CSV and so may use it (Synapse lets only a file handle's creator put it in an entity, or name it
as the run's result).
"""

import csv
import io
import json
import logging
import os
import posixpath

from synapseclient import Synapse
from synapseclient.core.async_utils import wrap_async_to_sync
from synapseclient.core.upload.multipart_upload_async import multipart_upload_string_async
from synapseclient.models import CsvTableDescriptor, Folder, RecordSet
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
    "s3VersionId",
    "fileHandleId",
    "entityId",
    "message",
]
UPSERT_KEYS = ["batchId", "relativePath"]
# Synapse's own S3 storage, not the provider bucket that is the project's only upload destination
SYNAPSE_STORAGE = 1

ORPHANED = "in Synapse, but neither in the sidecar nor in S3"

# The notify lists messaged about each outcome
RECIPIENTS = {
    "SUCCEEDED": ("success",),
    "SUCCEEDED_WITH_FINDINGS": ("contributors", "failure", "success"),
    "FAILED": ("failure",),
}
NOTICES = {
    "SUCCEEDED": "A RAPID intake run registered every file of its batch.",
    "SUCCEEDED_WITH_FINDINGS": (
        "A RAPID intake run has findings for its batch: its report says what they are. Upload "
        "a missing file, then submit the same sidecar to the Upload Task again, or submit the "
        "corrected batch with a new batchId, to run intake again."
    ),
    "FAILED": (
        "A RAPID intake run failed: once the cause is fixed, submit the same sidecar to the "
        "Upload Task again to resume it."
    ),
}
# The Synapse stack's web client (SYNAPSE.web_url), where a message links the report
WEB_URL = os.environ.get("SYNAPSE_WEB_URL", "https://www.synapse.org")
# Synapse allows 10 messages a minute per sender, so a message is retried for 120 s rather than
# the 60 s sync.py gives every other Synapse call
MESSAGE_RETRY = {"retry_max_wait_before_failure": 120}


def batch_folder(syn: Synapse, data_folder_id: str, prefix: str) -> str | None:
    """
    The batch's Synapse folder: the folder at its S3 prefix under the data folder, as
    indexer.index_file mirrors keys. None if there is none: nothing was ever indexed there, or
    the prefix is the bucket's root (a rejected root-level sidecar).
    """
    folder_id = data_folder_id
    for name in filter(None, prefix.split("/")):
        folder_id = find_entity_id(name, folder_id, synapse_client=syn)
        if folder_id is None:
            return None
    return None if folder_id == data_folder_id else folder_id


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
                        "entityId": f"{f.id}.{f.version_number}",
                        "message": ORPHANED,
                        "annotations": {},
                    }
                )
    return found


# A spreadsheet runs a cell that starts with one of these as a formula
_FORMULA = ("=", "+", "-", "@", "\t", "\r")
# The formula starts checked in the upsert keys' columns: a file name or batchId may start with
# + or -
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


def publish(syn: Synapse, run: dict, rows: list, outcome: str) -> dict:
    """
    Store the rows as a new version of the batch's RecordSet and message the run's outcome.
    Returns what it published (RunOutcome's published): the RecordSet, its version and its
    CSV's file handle.
    """
    record_set = store_report(syn, run, rows)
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
    return {
        "recordSetId": record_set.id,
        "recordSetVersion": record_set.version_number,
        "fileHandleId": record_set.data_file_handle_id,
    }


def report_name(run: dict) -> str:
    """The name of the batch's RecordSet, one per batchId in its source."""
    return f"intake-report {run['sourceId']} {run['batchId']}"


def store_report(syn: Synapse, run: dict, rows: list) -> RecordSet:
    name = report_name(run)
    text = csv_text(rows)
    # Never the bucket, whose files Synapse keeps as no RecordSet's data file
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
    # Synapse finds the RecordSet by name and parent, and stores a new version only when the CSV
    # differs from the latest version's
    with telemetry.tracer.start_as_current_span("store record set") as span:
        record_set = RecordSet(
            name=name,
            parent_id=run["storage"]["reportFolderId"],
            data_file_handle_id=file_handle_id,
            upsert_keys=UPSERT_KEYS,
            csv_descriptor=CsvTableDescriptor(line_end="\n", is_first_line_header=True),
        ).store(synapse_client=syn)
        span.set_attribute("rapid.entity.id", f"{record_set.id}.{record_set.version_number}")
    return record_set


@telemetry.tracer.start_as_current_span("send message")
def send_message(syn: Synapse, run: dict, outcome: str, record_set_id: str) -> int:
    """
    One Synapse message about the run to its notify lists for the outcome, each principal once
    (each member of a team gets it); none if they are empty. Returns how many principals it
    went to.
    """
    notify = run["notify"]
    recipients = list(
        dict.fromkeys(
            principal for group in RECIPIENTS[outcome] for principal in notify.get(group, [])
        )
    )
    if not recipients:
        return 0
    body = f"{NOTICES[outcome]}\n{WEB_URL}/Synapse:{record_set_id}\n" f"Run ID: {run['runId']}\n"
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
