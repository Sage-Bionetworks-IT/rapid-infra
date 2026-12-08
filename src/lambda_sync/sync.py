"""
The sync execution's Synapse steps: two handlers in the sync bundle, which also holds finalize.py.

resolve_storage  once per execution, before the Map:
    Input:  the run context (prepare.py): {"bucket", "prefix", "sidecarKey",
            "projectName", "patSecretArn", "rejected", ...}
    Output: {"projectId", "dataStorageLocationId", "activityId"}
    The bucket's project and its storage location on the bucket (indexer.resolve_storage),
    looked up once rather than per file. Never created here: tools/setup_synapse_projects.py
    sets them up after every deploy; missing, it raises IndexingError (not retried).
    activityId is the run's own new provenance activity, which used the sidecar's https
    URL; None for a rejected batch.

handler          one batch of the Distributed Map (SYNC.files_per_batch files of items.json):
    Input:  {"Items": [{"relativePath", "key", "size", "md5", "contentType"?, "annotations",
                        ...}],
             "BatchInput": {"bucket", "prefix", "projectId", "dataStorageLocationId",
                            "patSecretArn", "activityId", "sourceId", "batchId",
                            "contributorId", "sidecarId", "sidecarVersion",
                            "submittedBy", "annotationKeys"}}
    Output: {"results": [{"relativePath", "status": "REGISTERED" | "ERROR", "message",
                          "fileHandleId", "entityId"}]}, in the order of Items
    Each file is indexed on its own (indexer.index_file), with the MD5, size, content type and
    annotations in its item, and the batch's attribution annotations: no S3 object is
    read. Only the annotations the run owns are compared and replaced: annotationKeys, the
    attribution annotations and the extensions' (indexer.py). Each file it writes is linked to
    the activity. A file's error is its ERROR result, and the other files go on. A failed
    login, or a Lambda timeout, fails the batch: Step Functions retries it (indexing is
    idempotent), then counts it against the map's tolerated failure percentage.

Both log in as the bucket's service account, with the PAT in the secret patSecretArn.
"""

import json
import logging
from urllib.parse import quote

import boto3
import synapseclient

from indexer import create_activity, folder_ids, index_file
from indexer import resolve_storage as resolve_synapse_storage

logger = logging.getLogger()
logger.setLevel(logging.INFO)

secrets = boto3.client("secretsmanager")

# The run's own annotations on every file it indexes; one with no value is left out
# A file's submittedBy is the uploader of its batch's first sidecar: a run sets it only on a file
# without one, so whoever later sends the same sidecar again does not replace it
_SET_ONCE = {"submittedBy"}
_ATTRIBUTION = (
    "sourceId",
    "batchId",
    "contributorId",
    "sidecarId",
    "sidecarVersion",
    "submittedBy",
)

# A Synapse call that keeps failing (5xx, 429, connection errors) is retried for about a minute,
# not synapseclient's 20-30 minutes, so it fails that file rather than its batch's whole Lambda.
# A call's own retry_policy still overrides these.
synapseclient.client.STANDARD_RETRY_PARAMS["retries"] = 6
synapseclient.client.STANDARD_RETRY_ASYNC_PARAMS["retry_max_wait_before_failure"] = 60

# One login per PAT secret (service account) per warm container, not per file. A login is
# dropped after any error with it, so the next file or retry starts clean.
_clients = {}


def resolve_storage(event, _context):
    bucket, project_name = event["bucket"], event["projectName"]
    secret_arn = event["patSecretArn"]
    try:
        syn = _synapse(secret_arn)
        project_id, location_id = resolve_synapse_storage(syn, project_name, bucket)
        activity_id = None if event["rejected"] else _activity(syn, event)
    except Exception:
        _clients.pop(secret_arn, None)
        raise
    result = {
        "projectId": project_id,
        "dataStorageLocationId": location_id,
        "activityId": activity_id,
    }
    logger.info(
        json.dumps(
            {"event": "storage_location", "bucket": bucket, "project_name": project_name, **result}
        )
    )
    return result


def _activity(syn, run: dict) -> str:
    # Synapse rejects an s3:// URL as malformed. The version is the one the run read: a sidecar
    # sent again later, even a rejected one, is the key's latest version
    url = f"https://{run['bucket']}.s3.amazonaws.com/{quote(run['sidecarKey'], safe='/')}"
    url += f"?versionId={quote(run['sidecarVersionId'], safe='')}"
    return create_activity(
        syn,
        name=f"intake {run['sourceId']} {run['batchId']}",
        description=f"RAPID intake run {run['runId']}",
        url=url,
        url_name=run["sidecarId"],
    )


def handler(event, _context):
    batch = event["BatchInput"]
    return {"results": [_sync(batch, item) for item in event["Items"]]}


def _sync(batch: dict, item: dict) -> dict:
    secret_arn = batch["patSecretArn"]
    # Not caught: a login error fails the batch, which Step Functions retries
    syn = _synapse(secret_arn)
    try:
        result = {
            "status": "REGISTERED",
            **index_file(
                syn,
                bucket=batch["bucket"],
                key=item["key"],
                size=item["size"],
                md5=item["md5"],
                content_type=item.get("contentType"),
                annotations={
                    **item["annotations"],
                    **{k: batch[k] for k in _ATTRIBUTION if batch.get(k)},
                },
                owned={*batch["annotationKeys"], *_ATTRIBUTION},
                set_once=_SET_ONCE,
                project_id=batch["projectId"],
                storage_location_id=batch["dataStorageLocationId"],
                activity_id=batch["activityId"],
            ),
        }
    except Exception as e:
        _clients.pop(secret_arn, None)
        folder_ids.clear()
        result = {
            "status": "ERROR",
            # The exception's message stays in the log line below, out of the report
            "message": f"indexing failed ({type(e).__name__})",
            "fileHandleId": None,
            "entityId": None,
        }
        logger.exception(_log_line(item, result))
    else:
        logger.info(_log_line(item, result))
    return {"relativePath": item["relativePath"], **result}


def _synapse(secret_arn: str) -> synapseclient.Synapse:
    if secret_arn not in _clients:
        pat = secrets.get_secret_value(SecretId=secret_arn)["SecretString"]
        # Not synapseclient's cached default client: a call that left out synapse_client would
        # run as whichever account logged in last, instead of failing
        syn = synapseclient.Synapse(
            skip_checks=True, cache_root_dir="/tmp/.synapseCache", silent=True, cache_client=False
        )
        syn.login(authToken=pat, silent=True)
        _clients[secret_arn] = syn
    return _clients[secret_arn]


def _log_line(item: dict, result: dict) -> str:
    return json.dumps({"event": "file_sync", "key": item["key"], **result})
