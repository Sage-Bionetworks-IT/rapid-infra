"""
The sync execution's Synapse steps. Two handlers in one bundle:

resolve_storage  once per execution, before the Map:
    Input:  the run context (prepare.py): {"bucket", "sidecar_key", "source_id", "batch_id",
            "project_name", "pat_secret", "rejected", ...}
    Output: {"project_id", "storage_location_id", "report_folder_id", "activity_id"}
    The bucket's project, its storage location on the bucket (indexer.resolve_storage) and its
    intake-reports folder, where Finalize puts the run's report, looked up once rather than per
    file. Never created here: each deploy sets them up (infra/modules/provider-bucket); if one is
    missing, it raises IndexingError (not retried). activity_id is
    the run's own new provenance activity, which used the sidecar; None for a rejected batch.

handler          one batch of the Distributed Map, SYNC.files_per_batch files of Prepare's
                 items.json:
    Input:  {"Items": [{"key", "size", "md5", "content_type", "annotations"}],
             "BatchInput": {"run_id", "bucket", "project_id", "storage_location_id",
                            "pat_secret", "activity_id", "submitted_by"}}
    Output: {"results": [{"key", "status": "REGISTERED" | "ERROR", "message", "entityId",
             "error"}]}
    Each file is indexed on its own (indexer.index_file), with the MD5, size, content type and
    annotations of its item, and submittedBy, the sidecar's uploader, when it is known: no S3
    object is read. A file's error is its ERROR result, with the exception's type and message as
    error, and the batch's other files go on. A
    failed sign-in, or the function's timeout, fails the batch: Step Functions retries it,
    which a file indexed already leaves unchanged, then counts it against the map's tolerated
    failure percentage.

Each file is an "index file" span, a child of its batch's span (telemetry.py).

Both sign in to Synapse as the bucket's service account, with the token in the secret pat_secret
names: the service account created the bucket's storage locations, and only a storage
location's creator may register files in it.
"""

import json
import logging
import os
from urllib.parse import quote

import boto3
import synapseclient
from opentelemetry import trace
from synapseclient.operations import find_entity_id

import telemetry
from indexer import IndexingError, create_activity, folder_ids, index_file
from indexer import resolve_storage as resolve_synapse_storage

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup()

secrets = boto3.client("secretsmanager")

# The project-root folder of each batch's report, which each deploy makes
REPORT_FOLDER = "intake-reports"

# A Synapse call that keeps failing (5xx, 429, connection errors) is retried for about a minute,
# not synapseclient's 20 to 30 minutes, so it fails its file rather than its whole batch
synapseclient.client.STANDARD_RETRY_PARAMS["retries"] = 6
synapseclient.client.STANDARD_RETRY_ASYNC_PARAMS["retry_max_wait_before_failure"] = 60

# One login per secret per warm container, not per file. Cleared after any error, so the next
# file or retry starts clean.
_syns = {}


@telemetry.traced("resolve storage")
def resolve_storage(event, _context):
    bucket, project_name = event["bucket"], event["project_name"]
    try:
        syn = sign_in(event["pat_secret"])
        project_id, location_id = resolve_synapse_storage(syn, project_name, bucket)
        report_folder_id = find_entity_id(REPORT_FOLDER, project_id, synapse_client=syn)
        if report_folder_id is None:
            raise IndexingError(
                f"Project {project_id} has no {REPORT_FOLDER} folder. Each deploy makes it"
            )
        activity_id = None
        if not event["rejected"]:
            batch = f"{event['source_id']}/{event['batch_id']}"
            activity_id = create_activity(
                syn,
                name=f"RAPID intake of {batch}",
                description=f"The sync pipeline indexed batch {batch} from its sidecar",
                used_url=f"https://{bucket}.s3.amazonaws.com/{quote(event['sidecar_key'])}",
            )
    except Exception:
        _reset()
        raise
    result = {
        "project_id": project_id,
        "storage_location_id": location_id,
        "report_folder_id": report_folder_id,
        "activity_id": activity_id,
    }
    logger.info(
        json.dumps(
            {
                "event": "storage_location",
                "run_id": event["run_id"],
                "bucket": bucket,
                "project_name": project_name,
                **result,
            }
        )
    )
    return result


@telemetry.traced("sync batch")
def handler(event, _context):
    batch = event["BatchInput"]
    return {"results": [_sync(batch, item) for item in event["Items"]]}


@telemetry.tracer.start_as_current_span("index file")
def _sync(batch: dict, item: dict) -> dict:
    # Not caught: a failed sign-in fails the batch, which Step Functions retries
    syn = sign_in(batch["pat_secret"])
    try:
        result = {"key": item["key"], "status": "REGISTERED"} | index_file(
            syn,
            bucket=batch["bucket"],
            key=item["key"],
            size=item["size"],
            md5=item["md5"],
            content_type=item["content_type"],
            annotations=item["annotations"] | _submitted_by(batch),
            project_id=batch["project_id"],
            storage_location_id=batch["storage_location_id"],
            activity_id=batch["activity_id"],
        )
    except Exception as e:
        _reset()
        # The exception's message, which can quote a path, goes in error: outcome.json and the
        # log keep it, and the report, which anyone who can view the project reads, does not
        result = {
            "key": item["key"],
            "status": "ERROR",
            "message": f"indexing failed ({type(e).__name__})",
            "error": error_text(e),
        }
        logger.exception(json.dumps({"event": "file_sync", "run_id": batch["run_id"], **result}))
        trace.get_current_span().set_attribute("rapid.file.status", "ERROR")
        return result
    logger.info(json.dumps({"event": "file_sync", "run_id": batch["run_id"], **result}))
    # What Sync did: created, new version, annotations updated, provenance linked or unchanged
    trace.get_current_span().set_attribute("rapid.file.status", result["message"])
    return result


def error_text(e: Exception) -> str:
    """An exception's type and message, at most 300 characters."""
    return f"{type(e).__name__}: {e}"[:300]


def _submitted_by(batch: dict) -> dict:
    """The submittedBy annotation, or none when the uploader is unknown."""
    return {"submittedBy": batch["submitted_by"]} if batch["submitted_by"] else {}


def sign_in(pat_secret: str) -> synapseclient.Synapse:
    """The service account whose token is in the secret, signed in once per warm container."""
    if pat_secret not in _syns:
        pat = secrets.get_secret_value(SecretId=pat_secret)["SecretString"]
        endpoint = os.environ["SYNAPSE_ENDPOINT"]
        syn = synapseclient.Synapse(
            repoEndpoint=f"{endpoint}/repo/v1",
            authEndpoint=f"{endpoint}/auth/v1",
            # The stack's file- host, such as file-prod.prod.sagebase.org, as infra/providers.tf's
            fileHandleEndpoint=f"{endpoint.replace('//repo-', '//file-')}/file/v1",
            skip_checks=True,
            cache_root_dir="/tmp/.synapseCache",
            silent=True,
        )
        syn.login(authToken=pat, silent=True)
        _syns[pat_secret] = syn
    return _syns[pat_secret]


def _reset():
    _syns.clear()
    folder_ids.clear()
