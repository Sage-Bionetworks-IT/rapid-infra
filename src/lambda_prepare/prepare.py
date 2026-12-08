"""
First step of a sync execution: check a sidecar and its folder, and turn the sidecar's S3
"Object Created" event into the run context, the only input that later states read.

Input (the state machine's payload):
    {"detail": <the EventBridge event's detail: {"bucket": {"name"}, "object": {"key"}, ...}>,
     "runId", "executionArn",
     "sources": {<bucket>: {"project_name", "source_id", "contributor_id",
                            "service_account_id", "pat_secret_arn"}}}
Output, the run context:
    {"runId", "executionArn", "bucket", "prefix", "sidecarKey", "sidecarETag",
     "sidecarVersionId", "sourceId", "contributorId", "batchId", "validationMode",
     "projectName", "runAsPrincipalId", "patSecretArn", "filesAssigneeId", "notify",
     "receiptKey", "itemsKey", "itemCount", "rejected"}

1. Read the sidecar and run every sidecar-level and folder-level check (receipt.check_sidecar,
   receipt.folder_issues), the one-sidecar-per-folder check included. Every issue is
   collected, and any issue rejects the batch: no file is registered.
2. List the folder's latest object versions and compare them with the sidecar's files: one
   report row per file.
3. Write runs/<runId>/receipt.json (the run context, issues, warnings and rows) and
   runs/<runId>/items.json (the files to register, empty when rejected) to the results bucket.

A rejected batch is an outcome, not an error: only an infrastructure error raises. prefix is
the sidecar's folder, which must be <sourceId>/<batchId>/, the RDDC batch location, and each
segment of it must be able to name a Synapse folder. A root-level sidecar is
rejected (prefix ""): its folder is the whole bucket, so it is neither listed nor compared. A
batch's report and task are named with the bucket's source_id and receipt.batch_name(): the
sidecar's batchId, or for a rejected sidecar a name made from its folder ("_root" for the
bucket's root).

The project, account and IDs come from config (sources), never from the sidecar: anyone who can
write to the bucket could otherwise point the service account at any project it can edit.
"""

import json
import logging
import os
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

import receipt

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]

SIDECAR_SUFFIX = receipt.SIDECAR_SUFFIX

REJECTED = "not registered: the sidecar was rejected"
# RDDC: once received, a sidecar cannot be edited. The same sidecar sent again resumes its batch
CHANGED = (
    "the sidecar differs from the one first received in this folder: a received sidecar cannot "
    "change, so upload the corrected batch with a new batchId"
)


class InvalidSidecarError(Exception):
    """The event is not for a configured bucket's sidecar; retrying will not help."""


def handler(event, _context):
    bucket, key = event["detail"]["bucket"]["name"], event["detail"]["object"]["key"]
    source = event["sources"].get(bucket)
    if source is None:
        raise InvalidSidecarError(f"Bucket '{bucket}' has no Synapse project configured")
    if not key.endswith(SIDECAR_SUFFIX):
        raise InvalidSidecarError(f"'{key}' is not a *{SIDECAR_SUFFIX}")

    key, sidecar = _open(bucket, key)
    prefix = key[: key.rfind("/") + 1]
    run_id = event["runId"]
    context = {
        "runId": run_id,
        "executionArn": event["executionArn"],
        "bucket": bucket,
        "prefix": prefix,
        "sidecarKey": key,
        "sidecarETag": sidecar["ETag"].strip('"'),
        "sidecarVersionId": sidecar.get("VersionId"),
        "sourceId": source["source_id"],
        "contributorId": source["contributor_id"],
        "batchId": None,
        "projectName": source["project_name"],
        "runAsPrincipalId": source["service_account_id"],
        "patSecretArn": source["pat_secret_arn"],
        "filesAssigneeId": source.get("files_assignee_id"),
        "notify": source.get("notify", {}),
        "receiptKey": f"runs/{run_id}/receipt.json",
        "itemsKey": f"runs/{run_id}/items.json",
        "itemCount": 0,
        "rejected": False,
    }
    body = sidecar["Body"].read()
    doc, issues = _parse(body)
    issues += receipt.folder_issues(bucket, prefix)
    if doc is not None:
        issues += receipt.check_sidecar(
            doc,
            bucket=bucket,
            prefix=prefix,
            source_id=source["source_id"],
            contributor_id=source["contributor_id"],
        )
    files, listing = None, {}
    # A root-level sidecar's folder is the whole bucket: it is neither listed nor compared
    if prefix:
        listing = _list_folder(bucket, prefix, key)
        issues += [
            f"another sidecar is in this folder or below it: `{path}`"
            for path in listing
            if path.endswith(SIDECAR_SUFFIX)
        ]
        issues += [CHANGED] if _changed_since_received(bucket, key, body) else []
        if doc is not None:
            files = receipt.declared_files(doc)

    rejected = bool(issues)
    # A rejected sidecar's report is named after its folder, so that it never replaces the
    # report of the batch its batchId names
    batch_id = receipt.batch_name(None if rejected else doc, prefix, bucket)
    rows, items = receipt.file_rows(files, listing, prefix=prefix, batch_id=batch_id)
    if rejected:
        items = []
        for row in rows:
            if row["status"] is None:
                row.update(status="ERROR", message=REJECTED)
    if rejected:
        rows.insert(
            0,
            receipt.row(
                batchId=batch_id,
                relativePath=key[len(prefix) :],
                status="ERROR",
                observedSize=sidecar["ContentLength"],
                s3VersionId=context["sidecarVersionId"],
                message="; ".join(issues),
            ),
        )

    context.update(batchId=batch_id, itemCount=len(items), rejected=rejected)
    _put_json(context["itemsKey"], items)
    _put_json(
        context["receiptKey"],
        {
            "rddcSidecarSha": receipt.CLASS_TABLE["rddcSidecarSha"],
            "rddcModelRef": receipt.CLASS_TABLE["rddcModelRef"],
            "runContext": context,
            "issues": issues,
            "rows": rows,
        },
    )
    logger.info(
        json.dumps(
            {
                "event": "batch_prepared",
                **{k: context[k] for k in ("runId", "bucket", "prefix", "rejected", "itemCount")},
                "issues": len(issues),
                # Issue text goes on the log line only, never on the span: an issue can quote
                # a path
                "issueText": [issue[:200] for issue in issues[:5]],
            }
        )
    )
    return context


def _open(bucket: str, key: str):
    """
    The sidecar's GetObject response, its body not yet read, and its key: the event's key, or
    the URL-decoded key if the event's is encoded.
    """
    try:
        return key, s3.get_object(Bucket=bucket, Key=key)
    except ClientError as e:
        decoded = unquote_plus(key)
        if _code(e) != "NoSuchKey" or decoded == key:
            raise
        return decoded, s3.get_object(Bucket=bucket, Key=decoded)


def _parse(body: bytes):
    """(the sidecar's JSON object, []), or (None, [the issue]) if it is not one."""
    try:
        doc = json.loads(body)
    except ValueError as e:  # JSONDecodeError, UnicodeDecodeError
        return None, [f"not valid JSON: {e}"]
    if not isinstance(doc, dict):
        return None, ["not a JSON object"]
    return doc, []


def _changed_since_received(bucket: str, key: str, body: bytes) -> bool:
    """
    Whether the first version of the sidecar's key, the one first received, holds other bytes
    than body. S3 lists each key's versions newest first.
    """
    versions = [
        version
        for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=key)
        for version in page.get("Versions", [])
        if version["Key"] == key
    ]
    if len(versions) < 2:
        return False
    first = s3.get_object(Bucket=bucket, Key=key, VersionId=versions[-1]["VersionId"])
    return first["Body"].read() != body


def _list_folder(bucket: str, prefix: str, sidecar_key: str) -> dict:
    """
    {relative path: {"size", "versionId"}} of the latest version of every object under the
    folder, without the sidecar and folder markers (zero-byte keys ending in /). A
    deleted key's latest version is a delete marker, which is not in Versions.
    """
    objects = {}
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=prefix):
        for version in page.get("Versions", []):
            key = version["Key"]
            if not version["IsLatest"] or key == sidecar_key:
                continue
            if key.endswith("/") and version["Size"] == 0:
                continue
            objects[key[len(prefix) :]] = {
                "size": version["Size"],
                "versionId": version["VersionId"],
            }
    return objects


def _put_json(key: str, value) -> None:
    s3.put_object(
        Bucket=RESULTS_BUCKET,
        Key=key,
        Body=json.dumps(value).encode(),
        ContentType="application/json",
    )


def _code(error: ClientError) -> str:
    return error.response["Error"]["Code"]
