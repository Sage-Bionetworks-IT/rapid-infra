"""
First step of a sync execution: check a sidecar and its folder, and turn the sidecar's S3
"Object Created" event into the run context, the only input that later states read.

Input (the state machine's payload):
    {"detail": <the EventBridge event's detail: {"bucket": {"name"}, "object": {"key"},
                "request-id", ...}>,
     "runId", "executionArn", "startTime" (the execution's, for Finalize's run duration),
     "sources": {<bucket>: {"project_name", "source_id", "contributor_id",
                            "service_account_id", "pat_secret_arn",
                            "notify": {"contributors", "failure", "success"}}}}
Output, the run context:
    {"runId", "executionArn", "startTime", "bucket", "prefix", "sidecarKey", "sidecarRequestId",
     "sidecarVersionId", "sourceId", "contributorId", "batchId", "sidecarId",
     "sidecarVersion", "projectName", "runAsPrincipalId", "patSecretArn", "notify",
     "annotationKeys", "receiptKey", "itemsKey", "mapResultsPrefix", "itemCount", "rejected",
     "busy", "traceparent"}

1. Open the sidecar (its key, size and version; not yet its content) and take its folder's lock.
   If a running execution holds it, return busy: true and do nothing else.
2. Read the sidecar and run every sidecar-level and folder-level check (receipt.check_sidecar,
   receipt.folder_issues), the one-sidecar-per-folder check included. Every issue is
   collected, and any issue rejects the batch: no file is registered.
3. List the folder's latest object versions and compare them with the sidecar's files: one
   report row per file, with the file's annotations.
4. Write runs/<runId>/receipt.json (the run context, issues, rows and the sidecar's row, which
   is in rows only when it has an issue) and
   runs/<runId>/items.json (the files to register, with their contentType and annotations;
   empty when rejected) to the results bucket.

sidecarId (the sidecar's @id) and sidecarVersion, with sourceId, batchId and contributorId,
are annotations on every file the run indexes; sidecarId and sidecarVersion are None for a
rejected batch.

A rejected batch is an outcome, not an error: only an infrastructure error raises, and it leaves
the lock in place until take_lock() finds that its holder is not running. prefix is the
sidecar's folder, which must be <sourceId>/<batchId>/, the RDDC batch location, and each segment
of it must be able to name a Synapse folder. A root-level sidecar is
rejected (prefix ""): its folder is the whole bucket, so it is neither listed nor compared. A
batch's report is named with the bucket's source_id and receipt.batch_name(): the
sidecar's batchId, or for a rejected sidecar a name made from its folder ("_root" for the
bucket's root).

The project, account and IDs come from config (sources), never from the sidecar: anyone who can
write to the bucket could otherwise point the service account at any project it can edit.

The handler's span is the root of the run's trace (telemetry.py), and traceparent names that
span, so that each later state's span is its child.
"""

import json
import logging
import os
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError
from opentelemetry import trace

import receipt
import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("prepare")

s3 = boto3.client("s3")
sfn = boto3.client("stepfunctions")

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


@telemetry.traced("prepare")
def handler(event, _context):
    span = trace.get_current_span()
    bucket, key, source = _source(event)

    key, sidecar = _open(bucket, key)
    span.set_attributes(
        {
            "rapid.bucket": bucket,
            "rapid.sidecar.key": key,
            "rapid.sidecar.size": sidecar["ContentLength"],
            "rapid.source.id": source["source_id"],
        }
    )
    prefix = key[: key.rfind("/") + 1]
    run_id = event["runId"]
    context = {
        "runId": run_id,
        "executionArn": event["executionArn"],
        "startTime": event["startTime"],
        "bucket": bucket,
        "prefix": prefix,
        "sidecarKey": key,
        "sidecarVersionId": sidecar.get("VersionId"),
        # The upload's S3 request ID, which its CloudTrail record has too (submitter.py)
        "sidecarRequestId": event["detail"]["request-id"],
        "sourceId": source["source_id"],
        "contributorId": source["contributor_id"],
        "batchId": None,
        "sidecarId": None,
        "sidecarVersion": None,
        "projectName": source["project_name"],
        "runAsPrincipalId": source["service_account_id"],
        "patSecretArn": source["pat_secret_arn"],
        "notify": source.get("notify", {}),
        # The annotation keys Sync owns on each file; it also owns every key under
        # receipt.EXTENSION_PREFIX
        "annotationKeys": receipt.ANNOTATION_KEYS,
        "receiptKey": f"runs/{run_id}/receipt.json",
        "itemsKey": f"runs/{run_id}/items.json",
        # Where the Distributed Map writes its results, for Finalize
        "mapResultsPrefix": f"runs/{run_id}/map",
        "itemCount": 0,
        "rejected": False,
        "busy": False,
        "traceparent": telemetry.traceparent(),
    }
    taken, holder = take_lock(bucket, prefix, event["executionArn"])
    if not taken:
        span.set_attribute("rapid.busy", True)
        sidecar["Body"].close()
        logger.info(_lock_line("batch_busy", event["executionArn"], bucket, prefix, holder))
        return {**context, "busy": True}

    body = sidecar["Body"].read()
    doc, issues = _parse(body)
    issues += receipt.folder_issues(bucket, prefix)
    if doc is not None:
        issues += receipt.check_sidecar(
            doc,
            body,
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
        if _changed_since_received(bucket, key, body):
            issues.append(CHANGED)
        if doc is not None:
            files = receipt.declared_files(doc)

    rejected = bool(issues)
    # A rejected sidecar's report is named after its folder, so that it never replaces the
    # report of the batch its batchId names
    batch_id = receipt.batch_name(None if rejected else doc, prefix, bucket)
    rows, items = receipt.file_rows(files, listing, prefix=prefix, batch_id=batch_id, doc=doc)
    if rejected:
        items = []
        for row in rows:
            if row["status"] is None:
                row.update(status="ERROR", message=REJECTED)
    # The sidecar's own row, also saved in the receipt apart from rows: the report has it when
    # the batch is rejected or its uploader is unknown
    sidecar_row = receipt.row(
        batchId=batch_id,
        relativePath=key[len(prefix) :],
        observedSize=sidecar["ContentLength"],
        s3VersionId=context["sidecarVersionId"],
    )
    if rejected:
        sidecar_row.update(status="ERROR", message="; ".join(issues))
        rows.insert(0, sidecar_row)

    context.update(batchId=batch_id, itemCount=len(items), rejected=rejected)
    if not rejected:
        sidecar_id = doc.get("@id")
        context.update(
            sidecarId=sidecar_id if isinstance(sidecar_id, str) else None,
            sidecarVersion=receipt.SUPPORTED_VERSION,
        )
    with telemetry.tracer.start_as_current_span("write receipt and items"):
        _put_json(context["itemsKey"], items)
        _put_json(
            context["receiptKey"],
            {
                "rddcSidecarSha": receipt.CLASS_TABLE["rddcSidecarSha"],
                "rddcModelRef": receipt.CLASS_TABLE["rddcModelRef"],
                "runContext": context,
                "issues": issues,
                "rows": rows,
                "sidecarRow": sidecar_row,
            },
        )
    span.set_attributes(
        {
            "rapid.batch.id": batch_id,
            "rapid.rejected": rejected,
            "rapid.file_count": len(items),
            "rapid.issue_count": len(issues),
            **telemetry.status_counts(rows),
        }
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


def _source(event):
    """The event's bucket and sidecar key, and the bucket's source config."""
    bucket, key = event["detail"]["bucket"]["name"], event["detail"]["object"]["key"]
    source = event["sources"].get(bucket)
    if source is None:
        raise InvalidSidecarError(f"Bucket '{bucket}' has no Synapse project configured")
    if not key.endswith(SIDECAR_SUFFIX):
        raise InvalidSidecarError(f"'{key}' is not a *{SIDECAR_SUFFIX}")
    return bucket, key, source


def lock_key(bucket: str, prefix: str) -> str:
    """The batch's lock in the results bucket; finalize.py releases it."""
    return f"locks/{bucket}/{prefix}lock.json"


@telemetry.tracer.start_as_current_span("take lock")
def take_lock(bucket: str, prefix: str, execution_arn: str) -> tuple[bool, str | None]:
    """
    Take the batch's lock: an object naming the execution that holds it, written only if
    absent (If-None-Match). A lock that this execution already holds (a retried invocation) is
    kept. A lock whose execution is no longer running (it timed out, was aborted, or ran out of
    memory before Finalize) is taken over, only if unchanged since it was read (If-Match).
    A takeover is logged, lock_taken_over, with the earlier holder. Returns (False, the holder's
    ARN) if a running execution holds it, else (True, None).
    """
    key = lock_key(bucket, prefix)
    body = json.dumps({"executionArn": execution_arn})
    while True:
        try:
            s3.put_object(Bucket=RESULTS_BUCKET, Key=key, Body=body, IfNoneMatch="*")
            return True, None
        except ClientError as e:
            # 409: a delete of the lock raced this write
            if _code(e) not in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise
        try:
            held = s3.get_object(Bucket=RESULTS_BUCKET, Key=key)
        except ClientError as e:
            if _code(e) != "NoSuchKey":
                raise
            continue  # the lock was released after the write failed
        holder = json.loads(held["Body"].read())["executionArn"]
        if holder == execution_arn:
            return True, None
        if _running(holder):
            return False, holder
        if _take_over(key, body, held["ETag"]):
            trace.get_current_span().set_attribute("rapid.lock.taken_over", True)
            logger.warning(_lock_line("lock_taken_over", execution_arn, bucket, prefix, holder))
            return True, None


def _take_over(key: str, body: str, etag: str) -> bool:
    try:
        s3.put_object(Bucket=RESULTS_BUCKET, Key=key, Body=body, IfMatch=etag)
        return True
    except ClientError as e:
        # Another run took it over first, or released it: try again from the start
        if _code(e) not in ("PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey"):
            raise
        return False


def _running(execution_arn: str) -> bool:
    try:
        return sfn.describe_execution(executionArn=execution_arn)["status"] == "RUNNING"
    except ClientError as e:
        if _code(e) != "ExecutionDoesNotExist":
            raise
        return False


def _lock_line(event: str, execution_arn: str, bucket: str, prefix: str, holder: str) -> str:
    """A log line about the lock: the run and the lock's holder, each by its run ID (name)."""
    run_id, holder_id = (arn.rpartition(":")[2] for arn in (execution_arn, holder))
    return json.dumps(
        {"event": event, "runId": run_id, "bucket": bucket, "prefix": prefix, "holder": holder_id}
    )


@telemetry.tracer.start_as_current_span("read sidecar")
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


@telemetry.tracer.start_as_current_span("parse sidecar")
def _parse(body: bytes):
    """(the sidecar's JSON object, []), or (None, [the issue]) if it is not one."""
    try:
        doc = json.loads(body)
    except ValueError as e:  # JSONDecodeError, UnicodeDecodeError
        return None, [f"not valid JSON: {e}"]
    if not isinstance(doc, dict):
        return None, ["not a JSON object"]
    return doc, []


@telemetry.tracer.start_as_current_span("compare with the first sidecar")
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


@telemetry.tracer.start_as_current_span("list folder")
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
                # S3 lists an object put before its bucket was versioned as version "null"
                "versionId": None if version["VersionId"] == "null" else version["VersionId"],
            }
    trace.get_current_span().set_attribute("rapid.file_count", len(objects))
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
