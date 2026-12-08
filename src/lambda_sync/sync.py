"""
The sync execution's Synapse steps: two handlers in the sync bundle, which also holds finalize.py.

resolve_storage  once per execution, before the Map:
    Input:  the run context (prepare.py): {"bucket", "projectName", "patSecretArn", ...}
    Output: {"projectId", "dataStorageLocationId"}
    The bucket's project and its storage location on the bucket (indexer.resolve_storage),
    looked up once rather than per file. Never created here: tools/setup_synapse_projects.py
    sets them up after every deploy; missing, it raises IndexingError (not retried).

handler          one item of the Distributed Map:
    Input:  {"bucket", "key", "project_id", "storage_location_id", "pat_secret_arn"}
    Output: {"key", "status": "created" | "updated" | "unchanged" | "skipped", "entity_id"?,
             "reason"?}
    An exception fails the item; Step Functions retries it, then counts it against the map's
    tolerated failure percentage.

Both log in as the bucket's service account, with the PAT in the secret patSecretArn
(pat_secret_arn in a Map item).
"""

import json
import logging
import posixpath

import boto3
import synapseclient

from indexer import index_object
from indexer import resolve_storage as resolve_synapse_storage

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")
secrets = boto3.client("secretsmanager")

# Any key that ends in this is a sidecar, in any folder
SIDECAR_SUFFIX = "_sidecar.json"

# One login per PAT secret (service account) per warm container, not per file. A login is
# dropped after any error with it, so a retry starts clean.
_clients = {}


def resolve_storage(event, _context):
    bucket, project_name = event["bucket"], event["projectName"]
    secret_arn = event["patSecretArn"]
    try:
        project_id, location_id = resolve_synapse_storage(
            _synapse(secret_arn), project_name, bucket
        )
    except Exception:
        _clients.pop(secret_arn, None)
        raise
    result = {"projectId": project_id, "dataStorageLocationId": location_id}
    logger.info(
        json.dumps(
            {"event": "storage_location", "bucket": bucket, "project_name": project_name, **result}
        )
    )
    return result


def handler(event, _context):
    bucket, key = event["bucket"], event["key"]
    filename = posixpath.basename(key)

    if not filename:
        return _log({"key": key, "status": "skipped", "reason": "folder marker"})
    if filename.endswith(SIDECAR_SUFFIX):
        # The trigger, or another sidecar under the folder; it is not data
        return _log({"key": key, "status": "skipped", "reason": "sidecar"})

    try:
        result = index_object(
            _synapse(event["pat_secret_arn"]),
            s3,
            bucket=bucket,
            key=key,
            project_id=event["project_id"],
            storage_location_id=event["storage_location_id"],
        )
    except Exception:
        _clients.pop(event["pat_secret_arn"], None)
        logger.exception(json.dumps({"event": "file_sync", "key": key, "status": "error"}))
        raise
    return _log({"key": key, **result})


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


def _log(result: dict) -> dict:
    logger.info(json.dumps({"event": "file_sync", **result}))
    return result
