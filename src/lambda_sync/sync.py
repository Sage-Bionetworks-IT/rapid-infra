"""
The sync execution's Synapse steps. Two handlers in one bundle:

resolve_storage  once per execution, before the Map:
    Input:  {"bucket", "project_name", "pat_secret", ...}
    Output: {"project_id", "storage_location_id"}
    The bucket's project and its storage location on the bucket (indexer.resolve_storage),
    looked up once rather than per file. Never created here: each deploy sets them up
    (infra/bucket); if either is missing, it raises IndexingError (not retried).

handler          one batch of the Distributed Map, SYNC.files_per_batch files of Prepare's
                 items.json:
    Input:  {"Items": [{"key", "size", "md5"}],
             "BatchInput": {"bucket", "project_id", "storage_location_id", "pat_secret"}}
    Output: {"results": [{"key", "status": "REGISTERED" | "ERROR", "message", "entityId"}]}
    Each file is indexed on its own (indexer.index_file), with the MD5 and size of its item: no
    S3 object is read. A file's error is its ERROR result, and the batch's other files go on. A
    failed sign-in, or the function's timeout, fails the batch: Step Functions retries it,
    which a file indexed already leaves unchanged, then counts it against the map's tolerated
    failure percentage.

Both sign in to Synapse as the bucket's service account, with the token in the secret pat_secret
names: the service account created the bucket's storage locations, and only a storage
location's creator may register files in it.
"""

import json
import logging
import os

import boto3
import synapseclient

from indexer import folder_ids, index_file
from indexer import resolve_storage as resolve_synapse_storage

logger = logging.getLogger()
logger.setLevel(logging.INFO)

secrets = boto3.client("secretsmanager")

# A Synapse call that keeps failing (5xx, 429, connection errors) is retried for about a minute,
# not synapseclient's 20 to 30 minutes, so it fails its file rather than its whole batch
synapseclient.client.STANDARD_RETRY_PARAMS["retries"] = 6
synapseclient.client.STANDARD_RETRY_ASYNC_PARAMS["retry_max_wait_before_failure"] = 60

# One login per secret per warm container, not per file. Cleared after any error, so the next
# file or retry starts clean.
_syns = {}


def resolve_storage(event, _context):
    bucket, project_name = event["bucket"], event["project_name"]
    try:
        project_id, location_id = resolve_synapse_storage(
            _synapse(event["pat_secret"]), project_name, bucket
        )
    except Exception:
        _reset()
        raise
    result = {"project_id": project_id, "storage_location_id": location_id}
    logger.info(
        json.dumps(
            {"event": "storage_location", "bucket": bucket, "project_name": project_name, **result}
        )
    )
    return result


def handler(event, _context):
    batch = event["BatchInput"]
    return {"results": [_sync(batch, item) for item in event["Items"]]}


def _sync(batch: dict, item: dict) -> dict:
    # Not caught: a failed sign-in fails the batch, which Step Functions retries
    syn = _synapse(batch["pat_secret"])
    try:
        result = {"key": item["key"], "status": "REGISTERED"} | index_file(
            syn,
            bucket=batch["bucket"],
            key=item["key"],
            size=item["size"],
            md5=item["md5"],
            project_id=batch["project_id"],
            storage_location_id=batch["storage_location_id"],
        )
    except Exception as e:
        _reset()
        # The exception's message, which can quote a path, stays in the log, out of the receipt
        result = {
            "key": item["key"],
            "status": "ERROR",
            "message": f"indexing failed ({type(e).__name__})",
        }
        logger.exception(json.dumps({"event": "file_sync", **result}))
        return result
    logger.info(json.dumps({"event": "file_sync", **result}))
    return result


def _synapse(pat_secret: str) -> synapseclient.Synapse:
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
