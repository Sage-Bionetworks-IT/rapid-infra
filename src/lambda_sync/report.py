"""
A run's report, which Finalize (finalize.py) publishes to the bucket's Synapse project as the
bucket's service account:

- store_report: the rows as a CSV in Synapse's own storage (storage location 1), never the
  provider bucket, stored as a new version of the batch's RecordSet in the project's
  intake-reports folder, one record per relativePath. Synapse lets only a file handle's creator
  put it in an entity, and the service account uploads the CSV.
- send_message: one Synapse message to the run's notify lists for its outcome: a notice, the
  report's link and the run ID, never a path or a finding, since Synapse delivers it by email.
"""

import csv
import io
import json
import re

from synapseclient import Synapse
from synapseclient.core.async_utils import wrap_async_to_sync
from synapseclient.core.upload.multipart_upload_async import multipart_upload_string_async
from synapseclient.models import CsvTableDescriptor, RecordSet

COLUMNS = [
    "relativePath",
    "status",
    "expectedSize",
    "observedSize",
    "expectedMd5",
    "entityId",
    "message",
]
UPSERT_KEYS = ["relativePath"]
# Synapse's own S3 storage, not the provider bucket that is the project's only upload destination
SYNAPSE_STORAGE = 1
NOT_SYNAPSE_NAME = re.compile(r"[^A-Za-z0-9 _.+'()-]")

# The notify lists messaged about each outcome
RECIPIENTS = {
    "SUCCEEDED": ("success",),
    "SUCCEEDED_WITH_FINDINGS": ("contributors", "failure", "success"),
    "FAILED": ("failure",),
}
NOTICES = {
    "SUCCEEDED": "A RAPID intake run registered every file of its batch.",
    "SUCCEEDED_WITH_FINDINGS": (
        "A RAPID intake run has findings for its batch, which its report gives. The corrected "
        "batch goes up under a new batchId."
    ),
    "FAILED": "A RAPID intake run failed. Once the cause is fixed, the batch goes up again under a new batchId.",
}
# Synapse lets a sender send 10 messages a minute, so a message is retried for 120 s, not the
# 60 s that sync.py gives every other Synapse call
MESSAGE_RETRY = {"retry_max_wait_before_failure": 120}
# A spreadsheet runs a cell that starts with one of these as a formula. A Synapse file name may
# start with + or -, so a relativePath that Synapse can name is checked for the others only
FORMULA, PATH_FORMULA = ("=", "+", "-", "@", "\t", "\r"), ("=", "@", "\t", "\r")


def report_name(prefix: str) -> str:
    """
    The name of the batch folder's RecordSet: intake-report <sourceId> <batchId> for a batch in
    its batch folder, each character of a rejected batch's folder that Synapse refuses as _.
    """
    return "intake-report " + NOT_SYNAPSE_NAME.sub("_", prefix.rstrip("/").replace("/", " "))


def csv_text(rows: list) -> str:
    """The report: a header of COLUMNS, then one line per row."""
    out = io.StringIO()
    # Synapse reads a backslash as an escape character (CsvTableDescriptor's default), so a
    # backslash or a quote in a value is escaped
    writer = csv.writer(out, escapechar="\\", doublequote=False, lineterminator="\n")
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([_cell(row.get(column), column) for column in COLUMNS])
    return out.getvalue()


def _cell(value, column: str) -> str:
    text = "" if value is None else str(value)
    # An unexpected file's path may hold any character, so it is checked for all of them
    synapse_path = column in UPSERT_KEYS and not NOT_SYNAPSE_NAME.search(text.replace("/", ""))
    return "'" + text if text.startswith(PATH_FORMULA if synapse_path else FORMULA) else text


def store_report(syn: Synapse, run: dict, rows: list) -> RecordSet:
    name = report_name(run["prefix"])
    # A store with a path would upload to the project's storage, the provider bucket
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
    # Found by name and parent: Synapse stores a new version only when the CSV differs
    return RecordSet(
        name=name,
        parent_id=run["storage"]["report_folder_id"],
        data_file_handle_id=file_handle_id,
        upsert_keys=UPSERT_KEYS,
        csv_descriptor=CsvTableDescriptor(line_end="\n", is_first_line_header=True),
    ).store(synapse_client=syn)


def send_message(syn: Synapse, run: dict, outcome: str, record_set_id: str) -> int:
    """
    One Synapse message about the run to the notify lists of its outcome, each principal once
    (each member of a team gets it); none when they are empty. How many principals it went to.
    """
    notify = run["notify"]
    recipients = list(dict.fromkeys(p for group in RECIPIENTS[outcome] for p in notify[group]))
    if not recipients:
        return 0
    body = f"{NOTICES[outcome]}\nhttps://www.synapse.org/Synapse:{record_set_id}\nRun ID: {run['run_id']}\n"
    # In Synapse's own storage, the default, as any message body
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
