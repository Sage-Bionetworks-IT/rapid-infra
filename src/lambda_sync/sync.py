"""
The sync execution's Synapse steps. Two handlers in one bundle:

resolve_storage  once per execution, before the Map:
    Input:  {"bucket", "project_name", "pat_secret", ...}
    Output: {"project_id", "storage_location_id"}
    The bucket's project and its storage location on the bucket (indexer.resolve_storage),
    looked up once rather than per file. Never created here: each deploy sets them up
    (infra/bucket); if either is missing, it raises IndexingError (not retried).

handler          one item of the Distributed Map:
    Input:  {"bucket", "key", "project_id", "storage_location_id", "pat_secret"}
    Output: {"key", "status": "created" | "updated" | "unchanged" | "skipped", "entity_id"?,
             "reason"?}
    An exception fails the item; Step Functions retries it, then counts it against the map's
    tolerated failure percentage.

Both sign in to Synapse as the bucket's service account, with the token in the secret pat_secret
names: the service account created the bucket's storage locations, and only a storage
location's creator may register files in it.
"""

import json
import logging
import os
import posixpath

import boto3
import synapseclient

from indexer import index_object
from indexer import resolve_storage as resolve_synapse_storage

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")
secrets = boto3.client("secretsmanager")

# One login per secret per warm container, not per file. Cleared after any error, so a retry
# starts clean.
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
    bucket, key = event["bucket"], event["key"]
    filename = posixpath.basename(key)

    if not filename:
        return _log({"key": key, "status": "skipped", "reason": "folder marker"})
    if "" in key.split("/")[:-1]:
        # a//b/x.csv would index as a/b/x.csv, a new version of another file
        return _log({"key": key, "status": "skipped", "reason": "empty path segment"})
    if filename == os.environ["SIDECAR_FILENAME"]:
        # The trigger (or a nested folder's); it is not data
        return _log({"key": key, "status": "skipped", "reason": "sidecar"})

    try:
        result = index_object(
            _synapse(event["pat_secret"]),
            s3,
            bucket=bucket,
            key=key,
            project_id=event["project_id"],
            storage_location_id=event["storage_location_id"],
        )
    except Exception:
        _reset()
        logger.exception(json.dumps({"event": "file_sync", "key": key, "status": "error"}))
        raise
    return _log({"key": key, **result})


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


def _log(result: dict) -> dict:
    logger.info(json.dumps({"event": "file_sync", **result}))
    return result
