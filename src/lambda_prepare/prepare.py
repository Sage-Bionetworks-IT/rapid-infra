"""
First step of an intake run (rapid-intake): read the run's Upload Task and submitted sidecar
from Synapse, check the sidecar and its folder, and build the run context, the only input that
later states read.

Input (the state machine's payload):
    {"invocation": {"taskId", "taskRunId", "tokenRef", "traceparent"},
     "runId", "executionArn", "startTime" (the execution's, for Finalize's run duration),
     "projects": {<bucket>: {"contributorId", "notify", "dataManagerId"}}}
Output, the run context:
    {"runId", "executionArn", "startTime", "taskId", "taskRunId", "bucket", "prefix",
     "sidecarKey", "sidecarEntityId", "sidecarEntityVersion", "sourceId",
     "contributorId", "batchId", "sidecarId", "sidecarVersion", "runAsPrincipalId", "tokenRef",
     "submitter", "storage": {"projectId", "dataStorageLocationId", "dataFolderId",
     "reportFolderId"}, "notify", "annotationKeys", "receiptKey", "itemsKey",
     "mapResultsPrefix", "itemCount", "rejected", "busy", "traceparent"}

1. Read the run context from Synapse with the run's token (GET /curation/task/{taskId}/run/
   {taskRunId}). Its task must be an Upload Task in a project its run-as user created, whose
   storage location is that user's, without STS, on a bucket of this environment (projects),
   whose data manager is that user: the bucket. Download the sidecar the run names
   (submissionEntityId at submissionVersionNumber), which must be a *_sidecar.json in the
   task's submissions folder: the executor holds no s3:GetObject on the bucket. Anything else
   raises InvalidSidecarError: a run never reads a sidecar from another project, whatever its
   invocation names. A sidecar larger than MOST_SIDECAR_BYTES, more than Prepare's memory can
   check, rejects the batch unread. The run's submittedBy is who submitted it.
2. The batch folder is the sidecar's `url`, s3://<the task's bucket>/<prefix>. Take the
   folder's lock. If a running execution holds it, return busy: true and do nothing else.
3. Run every sidecar-level and folder-level check (receipt.check_sidecar,
   receipt.validator_errors, receipt.folder_issues, receipt.crowded_folders), the
   one-sidecar-per-folder check included,
   and compare the sidecar with the batch's accepted one in Synapse (an accepted sidecar cannot
   change). Every issue is collected, and any issue rejects the batch: no file is registered.
4. List the folder's latest object versions (ListObjectVersions, no object read) and compare
   them with the sidecar's files: one report row per file, with the file's annotations.
5. Write runs/<runId>/receipt.json and runs/<runId>/items.json to the results bucket, then
   report the run's progress to Synapse. Until then, Prepare reports that it is preparing when
   it starts and every task_run.HEARTBEAT_SECONDS, so that Synapse never finds the run quiet.

sidecarId (the sidecar's @id) and sidecarVersion, with sourceId, batchId and contributorId,
are annotations on every file the run indexes; sidecarId and sidecarVersion are None for a
rejected batch. sidecarKey is <prefix><the sidecar file's name>, where the sidecar would be in
the folder; the sidecar itself is only in Synapse.

A rejected batch is an outcome, not an error. The project, the bucket and the IDs come from the
Upload Task, never from the sidecar or the invocation's body.

The handler's span is a child of Invoke's, itself the child of Synapse's span in the run's trace
(telemetry.py), and traceparent names it, so that each later state's span is its child. With
tracing off, traceparent is the one Invoke passed on: Synapse's.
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
import task_run
import telemetry
from synapseclient.core.exceptions import SynapseHTTPError
from synapseclient.models import File, Folder, Project, StorageLocation, StorageLocationType
from synapseclient.operations import find_entity_id

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("prepare")

s3 = boto3.client("s3")
sfn = boto3.client("stepfunctions")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]
SYNAPSE = os.environ["SYNAPSE_ENDPOINT"]
UPLOAD_TASK = "org.sagebionetworks.repo.model.curation.execution.UploadTaskProperties"

SIDECAR_SUFFIX = receipt.SIDECAR_SUFFIX

REJECTED = "not registered: the sidecar was rejected"
# Prepare's peak memory is about 15 times the sidecar's bytes, measured on make_fixtures sidecars
# (docs/how-it-works/index.md#prepares-memory): a larger sidecar is rejected before the validator
# or Prepare reads it, rather than crashing the function with no report
MEMORY_PER_SIDECAR_BYTE = 15
MOST_SIDECAR_BYTES = (
    int(os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "10240"))
    * 2**20
    // MEMORY_PER_SIDECAR_BYTE
)
# RDDC: once accepted, a sidecar cannot be edited. The same sidecar sent again resumes its batch
CHANGED = (
    "the sidecar differs from the one first accepted for this folder: an accepted sidecar cannot "
    "change, so upload the corrected batch with a new batchId"
)


class InvalidSidecarError(Exception):
    """
    The run is not for a sidecar in its Upload Task's submissions folder, on a bucket of this
    environment; retrying will not help.
    """


@telemetry.traced("prepare")
def handler(event, _context):
    invocation = event["invocation"]
    token = task_run.tokens(invocation["tokenRef"])["access_token"]
    task_id, run_id = invocation["taskId"], invocation["taskRunId"]
    with task_run.heartbeat(
        token, task_id, run_id, 0, "preparing: checking the sidecar and its folder"
    ):
        context, message = _prepare(event, token)
    task_run.status(token, task_id, run_id, 10, message)
    return context


def _prepare(event: dict, token: str) -> tuple[dict, str]:
    """The run context, and the message Prepare reports with it."""
    span = trace.get_current_span()
    invocation = event["invocation"]
    syn = _synapse(token)
    task_id, task_run_id = invocation["taskId"], invocation["taskRunId"]
    run_context = syn.restGET(task_run.path(task_id, task_run_id))
    task, run = run_context["task"], run_context["run"]
    properties = task["taskProperties"]
    bucket = _bucket(syn, task, event["projects"])
    settings = event["projects"][bucket]
    sidecar = _read_submission(syn, properties, run)
    body = sidecar["body"]
    if body is None:
        doc, issues = None, [
            f"the sidecar is {sidecar['size']} bytes, more than the {MOST_SIDECAR_BYTES} that "
            "Prepare's memory can check: split the batch into batches with smaller sidecars"
        ]
    else:
        doc, issues = _parse(body)
    prefix = _folder(doc, bucket)
    key = prefix + sidecar["name"]
    span.set_attributes(
        {
            "rapid.bucket": bucket,
            "rapid.sidecar.key": key,
            "rapid.sidecar.size": sidecar["size"],
            "rapid.source.id": properties["sourceId"],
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
        "sidecarEntityId": run["submissionEntityId"],
        "sidecarEntityVersion": run["submissionVersionNumber"],
        "sourceId": properties["sourceId"],
        "contributorId": settings["contributorId"],
        "batchId": None,
        "sidecarId": None,
        "sidecarVersion": None,
        "runAsPrincipalId": str(properties["runAsPrincipalId"]),
        "tokenRef": invocation["tokenRef"],
        "submitter": {"submittedBy": run["submittedBy"]},
        "storage": {
            "projectId": task["projectId"],
            "dataStorageLocationId": properties["dataStorageLocationId"],
            "dataFolderId": properties["dataFolderId"],
            "reportFolderId": properties["reportFolderId"],
        },
        "notify": settings["notify"],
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
        return {**context, "busy": True}, "not run: another run of this batch folder is running"

    issues += receipt.folder_issues(bucket, prefix)
    if doc is not None:
        issues += (
            receipt.check_sidecar(
                doc,
                bucket=bucket,
                prefix=prefix,
                source_id=properties["sourceId"],
                contributor_id=settings["contributorId"],
            )
            + sidecar["validatorErrors"]
        )
    files, listing = None, {}
    # A root-level sidecar's folder is the whole bucket: it is neither listed nor compared
    if prefix:
        # The sidecar is in Synapse: an object at its key in the bucket is another sidecar
        listing = _list_folder(bucket, prefix)
        issues += [
            f"another sidecar is in this folder or below it: `{path}`"
            for path in listing
            if path.endswith(SIDECAR_SUFFIX)
        ]
        accepted = _accepted_md5(syn, properties["dataFolderId"], prefix)
        if accepted not in (None, hashlib.md5(body).hexdigest()):
            issues.append(CHANGED)
        if doc is not None:
            files = receipt.declared_files(doc)
            issues += receipt.crowded_folders(files, prefix)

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
    # the batch is rejected
    sidecar_row = receipt.row(
        batchId=batch_id,
        relativePath=key[len(prefix) :],
        observedSize=sidecar["size"],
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
    return context, (
        "prepared: the sidecar was rejected" if rejected else f"prepared: {len(items)} files"
    )


def _synapse(token: str) -> synapseclient.Synapse:
    """A client logged in with the run's access token, the only credential a run has."""
    # Not synapseclient's cached default client: a call that left out synapse_client would run as
    # whichever user logged in last, instead of failing
    syn = synapseclient.Synapse(
        repoEndpoint=f"{SYNAPSE}/repo/v1",
        authEndpoint=f"{SYNAPSE}/auth/v1",
        fileHandleEndpoint=f"{SYNAPSE}/file/v1",
        skip_checks=True,
        silent=True,
        cache_client=False,
        cache_root_dir="/tmp/.synapseCache",
    )
    with telemetry.tracer.start_as_current_span("synapse login"):
        syn.login(authToken=token, silent=True)
    return syn


@telemetry.tracer.start_as_current_span("check task")
def _bucket(syn, task: dict, projects: dict) -> str:
    """
    The bucket of the Upload Task's storage location. Raises InvalidSidecarError unless the task
    is an Upload Task, in a project its run-as user created, whose storage location is that
    user's (Synapse lets only a location's creator read it), without STS, on a bucket of this
    environment whose data manager is that user.
    """
    properties = task["taskProperties"]
    if properties.get("concreteType") != UPLOAD_TASK:
        raise InvalidSidecarError(f"task {task['taskId']} is not an Upload Task")
    run_as = str(properties["runAsPrincipalId"])
    project = Project(id=task["projectId"]).get(synapse_client=syn)
    if str(project.created_by) != run_as:
        raise InvalidSidecarError(
            f"The project {task['projectId']} was not created by the run-as user {run_as}: run "
            "the bucket's config task"
        )
    location_id = properties["dataStorageLocationId"]
    try:
        location = StorageLocation(storage_location_id=location_id).get(synapse_client=syn)
    except SynapseHTTPError as e:
        if getattr(e.response, "status_code", None) != 403:
            raise
        location = None
    if (
        location is None
        or location.storage_type is not StorageLocationType.EXTERNAL_S3
        or location.sts_enabled
        or location.bucket not in projects
    ):
        raise InvalidSidecarError(
            f"Storage location {location_id} is not the run-as user's, without STS, on a bucket "
            "of this environment"
        )
    if run_as != projects[location.bucket]["dataManagerId"]:
        raise InvalidSidecarError(
            f"The run-as user {run_as} is not {location.bucket}'s data manager"
        )
    return location.bucket


@telemetry.tracer.start_as_current_span("read sidecar")
def _read_submission(syn, properties: dict, run: dict) -> dict:
    """
    The bytes, size, name and validatorErrors (receipt.validator_errors) of the sidecar the run
    names; its bytes are None, and it is neither validated nor read, when it is larger than
    MOST_SIDECAR_BYTES. Raises InvalidSidecarError, before anything is downloaded, unless the
    sidecar is a *_sidecar.json in the task's submissions folder.
    """
    entity_id, version = run["submissionEntityId"], run["submissionVersionNumber"]
    found = File(id=entity_id, version_number=version, download_file=False).get(synapse_client=syn)
    if found.parent_id != properties["submissionsFolderId"]:
        raise InvalidSidecarError(
            f"{entity_id} is not in the task's submissions folder {properties['submissionsFolderId']}"
        )
    if not found.name.endswith(SIDECAR_SUFFIX):
        raise InvalidSidecarError(f"'{found.name}' is not a *{SIDECAR_SUFFIX}")
    with tempfile.TemporaryDirectory() as directory:
        sidecar = File(
            id=entity_id, version_number=version, download_file=True, path=directory
        ).get(synapse_client=syn)
        size = os.path.getsize(sidecar.path)
        if size > MOST_SIDECAR_BYTES:
            return {"name": found.name, "body": None, "size": size, "validatorErrors": []}
        # On the download itself, before Prepare reads or parses it: no second copy in /tmp,
        # and the validator's memory and Prepare's are never in use at once
        # (docs/how-it-works/index.md#limits)
        errors = receipt.validator_errors(sidecar.path)
        with open(sidecar.path, "rb") as f:
            body = f.read()
    return {"name": found.name, "body": body, "size": size, "validatorErrors": errors}


@telemetry.tracer.start_as_current_span("find the accepted sidecar")
def _accepted_md5(syn, data_folder_id: str, prefix: str) -> str | None:
    """
    The MD5 of the batch's accepted sidecar, from Synapse: the submitted version whose run
    registered the batch's files. Sync links each file it registers to its run's provenance
    activity, which used that version (sync.py), so the first file under the batch's Synapse
    folder (data/<prefix>) with an activity names it. None while no file there has one: only an
    accepted batch registers files, so a rejected sidecar never claims its folder. The rule is
    the folder's, not the submitted file's: a sidecar is a version of whichever
    submissions-folder file it was uploaded as.
    """
    folder_id = data_folder_id
    for name in filter(None, prefix.split("/")):
        folder_id = find_entity_id(name, folder_id, synapse_client=syn)
        if folder_id is None:
            return None
    folder = Folder(id=folder_id, name=prefix.rstrip("/").rpartition("/")[2])
    for _, _, files in folder.walk(include_types=["folder", "file"], synapse_client=syn):
        for f in files:
            used = _used(syn, f.id)
            if used is not None:
                sidecar = File(
                    id=used["targetId"],
                    version_number=used["targetVersionNumber"],
                    download_file=False,
                ).get(synapse_client=syn)
                return sidecar.file_handle.content_md5
    return None


def _used(syn, entity_id: str) -> dict | None:
    """The entity reference that the current version's provenance activity used, or None."""
    try:
        activity = syn.restGET(f"/entity/{entity_id}/generatedBy")
    except SynapseHTTPError as e:
        if getattr(e.response, "status_code", None) != 404:
            raise
        return None
    return next((u["reference"] for u in activity.get("used", []) if "reference" in u), None)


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
def _list_folder(bucket: str, prefix: str) -> dict:
    """
    {relative path: {"size", "versionId"}} of the latest version of every object under the
    folder, without folder markers (zero-byte keys ending in /). A deleted key's latest version
    is a delete marker, which is not in Versions.
    """
    objects = {}
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=prefix):
        for version in page.get("Versions", []):
            key = version["Key"]
            if not version["IsLatest"]:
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
