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
  batch that takes it.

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
from synapseclient.models import CsvTableDescriptor, Folder, RecordSet
from synapseclient.operations import find_entity_id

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


def publish(syn: Synapse, run: dict, rows: list) -> dict:
    """
    Store the rows as a new version of the batch's RecordSet. Returns what it published
    (RunOutcome's published): the RecordSet and its version.
    """
    record_set = store_report(syn, run, rows)
    logger.info(
        json.dumps(
            {
                "event": "report_published",
                "runId": run["runId"],
                "recordSetId": f"{record_set.id}.{record_set.version_number}",
                "rows": len(rows),
            }
        )
    )
    return {"recordSetId": record_set.id, "recordSetVersion": record_set.version_number}


def report_name(run: dict) -> str:
    """The batch's RecordSet, one per batchId in its source."""
    return f"intake-report {run['sourceId']} {run['batchId']}"


def batch_folder_url(run: dict) -> str:
    """The batch's folder, which its RecordSet names in its batchFolder annotation."""
    return f"s3://{run['bucket']}/{run['prefix']}"


def store_report(syn: Synapse, run: dict, rows: list) -> RecordSet:
    name = report_name(run)
    # File.store() or RecordSet.store() with a path would upload to the project's (the
    # bucket's) storage
    file_handle_id = wrap_async_to_sync(
        multipart_upload_string_async(
            syn,
            csv_text(rows),
            dest_file_name=f"{name}.csv",
            content_type="text/csv",
            storage_location_id=SYNAPSE_STORAGE,
            preview=False,
        )
    )
    # Found by name and parent; Synapse stores a new version of it only when the CSV differs
    # from the latest version's
    return RecordSet(
        name=name,
        parent_id=run["storage"]["reportFolderId"],
        data_file_handle_id=file_handle_id,
        upsert_keys=UPSERT_KEYS,
        csv_descriptor=CsvTableDescriptor(line_end="\n", is_first_line_header=True),
        # The folder that holds this batchId (sync.resolve_storage)
        annotations={"batchFolder": [batch_folder_url(run)]},
    ).store(synapse_client=syn)
