"""
First step of an intake run (rapid-intake): read a submitted sidecar through Synapse, check it
and its folder, and build the run context, the only input that later states read.

Input (the state machine's payload):
    {"invocation": {"taskId", "taskRunId", "tokenRef", "traceparent",
                    "submission": {"sidecarEntityId", "versionNumber"}},
     "runId", "executionArn", "startTime" (the execution's, for Finalize's run duration),
     "tasks": {<taskId>: {"kind": "intake", "bucket", "project_name", "run_as", "source_id",
                          "contributor_id", "notify", "submissions_folder"}}}
Output, the run context:
    {"runId", "executionArn", "startTime", "taskId", "taskRunId", "bucket", "prefix",
     "sidecarKey", "sidecarEntityId", "sidecarEntityVersion", "sidecarVersionId", "sourceId",
     "contributorId", "batchId", "sidecarId", "sidecarVersion", "projectName",
     "runAsPrincipalId", "tokenRef", "submitter", "notify", "annotationKeys", "receiptKey",
     "itemsKey", "mapResultsPrefix", "itemCount", "rejected", "busy", "traceparent"}

1. Download the submitted sidecar version from Synapse with the run's token (INTAKE 08 §2: the
   executor holds no s3:GetObject on the bucket). The sidecar must be a file in the task's
   project's submissions folder, a project the task's data manager created; anything else
   raises InvalidSidecarError: a run never reads a sidecar from another project, whatever its
   invocation names. Its uploader (that version's modifiedBy, which Synapse records) is the
   run's submittedBy.
2. The batch folder is the sidecar's `url`, s3://<the task's bucket>/<prefix>. Take the
   folder's lock. If a running execution holds it, return busy: true and do nothing else.
3. Run every sidecar-level and folder-level check (receipt.check_sidecar,
   receipt.folder_issues), the one-sidecar-per-folder check included, and compare the sidecar
   with the version first submitted (a received sidecar cannot change). Every issue is
   collected, and any issue rejects the batch: no file is registered. The first sidecar
   received for a folder is recorded in the results bucket (received/), and one that differs
   from it is rejected.
4. List the folder's latest object versions (ListObjectVersions, no object read) and compare
   them with the sidecar's files: one report row per file, with the file's annotations.
5. Write runs/<runId>/receipt.json and runs/<runId>/items.json to the results bucket.

sidecarId (the sidecar's @id) and sidecarVersion, with sourceId, batchId and contributorId,
are annotations on every file the run indexes; sidecarId and sidecarVersion are None for a
rejected batch. sidecarKey is <prefix><the sidecar file's name>, where the sidecar would be in
the folder; the sidecar itself is only in Synapse.

A rejected batch is an outcome, not an error. The project, the bucket and the IDs come from the
task (config), never from the sidecar or the invocation's body.

The handler's span is a child of Invoke's, the root of the run's trace (telemetry.py), and
traceparent names it, so that each later state's span is its child.
"""

import hashlib
import json
import logging
import os
import tempfile

import boto3
from botocore.exceptions import ClientError
from opentelemetry import trace

import receipt
import synapseclient
import telemetry
from synapseclient.models import File, Project
from synapseclient.operations import find_entity_id

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("prepare")

s3 = boto3.client("s3")
sfn = boto3.client("stepfunctions")
secrets = boto3.client("secretsmanager")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]

SIDECAR_SUFFIX = receipt.SIDECAR_SUFFIX

REJECTED = "not registered: the sidecar was rejected"
# RDDC: once received, a sidecar cannot be edited. The same sidecar sent again resumes its batch
CHANGED = (
    "the sidecar differs from the one first received in this folder: a received sidecar cannot "
    "change, so upload the corrected batch with a new batchId"
)


class InvalidSidecarError(Exception):
    """The invocation is not for a sidecar in its task's submissions folder; retrying will not help."""


@telemetry.traced("prepare")
def handler(event, _context):
    span = trace.get_current_span()
    invocation = event["invocation"]
    task = event["tasks"].get(invocation["taskId"])
    if task is None or task["kind"] != "intake":
        raise InvalidSidecarError(f"{invocation['taskId']} is not an upload task")
    bucket = task["bucket"]
    syn = _synapse(invocation["tokenRef"])
    sidecar = _read_submission(syn, task, invocation["submission"])
    body = sidecar["body"]
    doc, issues = _parse(body)
    prefix = _folder(doc, bucket)
    key = prefix + sidecar["name"]
    span.set_attributes(
        {
            "rapid.bucket": bucket,
            "rapid.sidecar.key": key,
            "rapid.sidecar.size": len(body),
            "rapid.source.id": task["source_id"],
        }
    )
    run_id = event["runId"]
    context = {
        "runId": run_id,
        "executionArn": event["executionArn"],
        "startTime": event["startTime"],
        "taskId": invocation["taskId"],
        "taskRunId": invocation["taskRunId"],
        "bucket": bucket,
        "prefix": prefix,
        "sidecarKey": key,
        "sidecarEntityId": sidecar["id"],
        "sidecarEntityVersion": sidecar["version"],
        # The sidecar is not an S3 object
        "sidecarVersionId": None,
        "sourceId": task["source_id"],
        "contributorId": task["contributor_id"],
        "batchId": None,
        "sidecarId": None,
        "sidecarVersion": None,
        "projectName": task["project_name"],
        "runAsPrincipalId": task["run_as"],
        "tokenRef": invocation["tokenRef"],
        # Who uploaded this version of the sidecar, as Synapse records it
        "submitter": {"submittedBy": sidecar["modified_by"]},
        "notify": task.get("notify", {}),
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
        logger.info(_lock_line("batch_busy", event["executionArn"], bucket, prefix, holder))
        return {**context, "busy": True}

    issues += receipt.folder_issues(bucket, prefix)
    if doc is not None:
        issues += receipt.check_sidecar(
            doc,
            body,
            bucket=bucket,
            prefix=prefix,
            source_id=task["source_id"],
            contributor_id=task["contributor_id"],
        )
    files, listing = None, {}
    # A root-level sidecar's folder is the whole bucket: it is neither listed nor compared
    if prefix:
        # The sidecar is in Synapse: an object at its key in the bucket is another sidecar
        listing = _list_folder(bucket, prefix, None)
        issues += [
            f"another sidecar is in this folder or below it: `{path}`"
            for path in listing
            if path.endswith(SIDECAR_SUFFIX)
        ]
        if _changed_since_received(bucket, prefix, body):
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
        observedSize=len(body),
        s3VersionId=None,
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


def _synapse(token_ref: str) -> synapseclient.Synapse:
    """A client logged in with the run's token, the only credential a run has."""
    # Not synapseclient's cached default client: a call that left out synapse_client would run as
    # whichever user logged in last, instead of failing
    syn = synapseclient.Synapse(
        skip_checks=True, silent=True, cache_client=False, cache_root_dir="/tmp/.synapseCache"
    )
    with telemetry.tracer.start_as_current_span("synapse login"):
        syn.login(
            authToken=secrets.get_secret_value(SecretId=token_ref)["SecretString"], silent=True
        )
    return syn


@telemetry.tracer.start_as_current_span("read sidecar")
def _read_submission(syn, task: dict, submission: dict) -> dict:
    """
    The submitted sidecar version's bytes, name and uploader. Raises InvalidSidecarError, before
    anything is downloaded, unless the sidecar is a *_sidecar.json in the task project's
    submissions folder and the project is the data manager's.
    """
    project_id = find_entity_id(task["project_name"], None, synapse_client=syn)
    if project_id is None or str(Project(id=project_id).get(synapse_client=syn).created_by) != str(
        task["run_as"]
    ):
        raise InvalidSidecarError(
            f"The project '{task['project_name']}' is missing or was not created by the data "
            "manager: run the apply task"
        )
    folder_id = find_entity_id(task["submissions_folder"], project_id, synapse_client=syn)
    entity_id, version = submission["sidecarEntityId"], submission["versionNumber"]
    found = File(id=entity_id, version_number=version, download_file=False).get(synapse_client=syn)
    if folder_id is None or found.parent_id != folder_id:
        raise InvalidSidecarError(
            f"{entity_id} is not in the project's '{task['submissions_folder']}' folder"
        )
    if not found.name.endswith(SIDECAR_SUFFIX):
        raise InvalidSidecarError(f"'{found.name}' is not a *{SIDECAR_SUFFIX}")
    with tempfile.TemporaryDirectory() as directory:
        sidecar = File(
            id=entity_id, version_number=version, download_file=True, path=directory
        ).get(synapse_client=syn)
        with open(sidecar.path, "rb") as f:
            body = f.read()
    return {
        "id": entity_id,
        "version": version,
        "name": found.name,
        "modified_by": str(found.modified_by),
        "body": body,
    }


@telemetry.tracer.start_as_current_span("compare with the first sidecar")
def _changed_since_received(bucket: str, prefix: str, body: bytes) -> bool:
    """
    Whether the first sidecar received for the batch folder holds other bytes than body. The
    first one's MD5 is recorded at received/<bucket>/<prefix>sidecar.json, written only if
    absent; the batch's lock, which this run holds, keeps another run from writing it at once.
    A sidecar is a version of whichever submissions-folder file it was uploaded as, so the rule
    is the folder's, not the file's.
    """
    md5 = hashlib.md5(body).hexdigest()
    key = f"received/{bucket}/{prefix}sidecar.json"
    try:
        s3.put_object(
            Bucket=RESULTS_BUCKET, Key=key, Body=json.dumps({"md5": md5}), IfNoneMatch="*"
        )
        return False
    except ClientError as e:
        if _code(e) != "PreconditionFailed":
            raise
    first = json.loads(s3.get_object(Bucket=RESULTS_BUCKET, Key=key)["Body"].read())
    return first["md5"] != md5


def _folder(doc, bucket: str) -> str:
    """
    The batch folder the sidecar's url names in the task's bucket, ending in /, or "" (the
    bucket's root, which folder_issues rejects) when the url names no folder of the bucket.
    """
    url = doc.get("url") if isinstance(doc, dict) else None
    base = f"s3://{bucket}/"
    if not isinstance(url, str) or not url.startswith(base):
        return ""
    prefix = url[len(base) :]
    return prefix if prefix.endswith("/") or not prefix else prefix + "/"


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
