"""
The sync execution's Synapse steps: two handlers in the sync bundle, which also holds finalize.py
and report.py (Finalize logs in with _synapse() too).

resolve_storage  once per execution, before the Map:
    Input:  the run context (prepare.py): {"bucket", "prefix", "sidecarKey", "sourceId",
            "batchId", "projectName", "runAsPrincipalId", "tokenRef", "rejected", ...}
    Output: {"projectId", "dataStorageLocationId", "reportFolderId", "activityId"}
    The bucket's project and its storage location on the bucket (indexer.resolve_storage),
    looked up once rather than per file, and the project's intake-reports folder, where
    Finalize puts the run's report. None of them is created here: the apply executor sets them
    up. If one is missing, or the data manager (runAsPrincipalId) did not create the project, it
    raises IndexingError (not retried).
    activityId is the run's own new provenance activity, which used the submitted sidecar's
    version; None for a rejected batch.

handler          one batch of the Distributed Map (SYNC.files_per_batch files of items.json):
    Input:  {"Items": [{"relativePath", "key", "size", "md5", "contentType"?, "annotations",
                        ...}],
             "BatchInput": {"runId", "bucket", "prefix", "projectId", "dataStorageLocationId",
                            "tokenRef", "activityId", "sourceId", "batchId",
                            "contributorId", "sidecarId", "sidecarVersion",
                            "submittedBy", "annotationKeys", "traceparent"}}
    Output: {"results": [{"relativePath", "status": "REGISTERED" | "ERROR", "message",
                          "fileHandleId", "entityId", "error"?}]}, in the order of Items
    Each file is indexed on its own (indexer.index_file), with the MD5, size, content type and
    annotations in its item, and the batch's attribution annotations: no S3 object is
    read. Only the annotations the run owns are compared and replaced: annotationKeys, the
    attribution annotations and every ext. annotation (indexer.py). Each file written is linked to
    the activity. A file that raises gets an ERROR result, with its exception's type and
    message in error (at most 500 characters), and the other files go on. A failed login, or a
    Lambda timeout, fails the batch: Step Functions retries it (indexing is
    idempotent), then counts it against the map's tolerated failure percentage.

Both log in as the bucket's data manager, with the run's token in the secret tokenRef. Each file
is an `index file` span, a child of its batch's span (telemetry.py).
"""

import json
import logging
import posixpath

import boto3
import synapseclient
from opentelemetry import trace
from opentelemetry.trace import StatusCode
from synapseclient.operations import find_entity_id

import telemetry
from indexer import IndexingError, create_activity, folder_ids, index_file
from indexer import resolve_storage as resolve_synapse_storage

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("sync")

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

# The project-root folder of batch reports, which the apply executor creates
REPORT_FOLDER = "intake-reports"

# A Synapse call that keeps failing (5xx, 429, connection errors) is retried for about a minute,
# not synapseclient's 20-30 minutes, so it fails that file rather than its batch's whole Lambda.
# A call's own retry_policy (report.py's MESSAGE_RETRY) still overrides these.
synapseclient.client.STANDARD_RETRY_PARAMS["retries"] = 6
synapseclient.client.STANDARD_RETRY_ASYNC_PARAMS["retry_max_wait_before_failure"] = 60

# One login per run (its token secret) per warm container, not per file: a new run's login
# replaces the last, so no other run's token stays in memory. A login is dropped after any error
# with it, so the next file or retry starts clean.
_clients = {}


@telemetry.traced("resolve storage")
def resolve_storage(event, _context):
    bucket, project_name = event["bucket"], event["projectName"]
    secret_arn = event["tokenRef"]
    try:
        syn = _synapse(secret_arn)
        project_id, location_id = resolve_synapse_storage(
            syn, project_name, bucket, event["runAsPrincipalId"]
        )
        report_folder_id = _report_folder(syn, project_id)
        activity_id = None if event["rejected"] else _activity(syn, event)
    except Exception:
        _clients.pop(secret_arn, None)
        raise
    result = {
        "projectId": project_id,
        "dataStorageLocationId": location_id,
        "reportFolderId": report_folder_id,
        "activityId": activity_id,
    }
    trace.get_current_span().set_attribute("rapid.project.id", project_id)
    logger.info(
        json.dumps(
            {
                "event": "storage_location",
                "runId": event["runId"],
                "bucket": bucket,
                "project_name": project_name,
                **result,
            }
        )
    )
    return result


def _report_folder(syn, project_id: str) -> str:
    folder_id = find_entity_id(REPORT_FOLDER, project_id, synapse_client=syn)
    if folder_id is None:
        raise IndexingError(
            f"Project {project_id} has no '{REPORT_FOLDER}' folder. "
            "The apply executor creates it: run the project's apply task"
        )
    return folder_id


def _activity(syn, run: dict) -> str:
    # The sidecar version the run read, in the project's submissions folder: a sidecar sent again
    # later, even a rejected one, is a newer version
    return create_activity(
        syn,
        name=f"intake {run['sourceId']} {run['batchId']}",
        description=f"RAPID intake run {run['runId']}",
        entity_id=run["sidecarEntityId"],
        version=run["sidecarEntityVersion"],
    )


@telemetry.traced("sync batch")
def handler(event, _context):
    batch = event["BatchInput"]
    span = trace.get_current_span()
    span.set_attribute("rapid.batch.size", len(event["Items"]))
    results = [_sync(batch, item) for item in event["Items"]]
    span.set_attributes(telemetry.status_counts(results))
    return {"results": results}


def _sync(batch: dict, item: dict) -> dict:
    secret_arn = batch["tokenRef"]
    # The file that the stage_timeout line names if the Lambda times out
    telemetry.in_flight["key"] = item["key"]
    # Not caught: a login error fails the batch, which Step Functions retries
    syn = _synapse(secret_arn)
    with telemetry.tracer.start_as_current_span("index file") as span:
        span.set_attributes(
            {
                "rapid.file.path": item["relativePath"],
                "rapid.file.name": posixpath.basename(item["key"]),
                "rapid.file.size": item["size"],
            }
        )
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
            error = telemetry.error_text(e)
            span.record_exception(e)
            # The status description repeats exception.message, and is redacted along with it
            span.set_status(StatusCode.ERROR, error)
            result = {
                "status": "ERROR",
                # The report's message has the exception's type only; error, with its type
                # and message, is for the log line, outcome.json and the run's cause
                "message": f"indexing failed ({type(e).__name__})",
                "fileHandleId": None,
                "entityId": None,
                "error": error,
            }
            logger.exception(_log_line(batch, item, result))
        else:
            span.set_attributes(
                {"rapid.file.result": result["message"], "rapid.entity.id": result["entityId"]}
            )
            logger.info(_log_line(batch, item, result))
        span.set_attribute("rapid.file.status", result["status"])
    return {"relativePath": item["relativePath"], **result}


def _synapse(secret_arn: str) -> synapseclient.Synapse:
    if secret_arn not in _clients:
        _clients.clear()
        token = secrets.get_secret_value(SecretId=secret_arn)["SecretString"]
        # Not synapseclient's cached default client: a call that left out synapse_client would
        # run as whichever account logged in last, instead of failing
        syn = synapseclient.Synapse(
            skip_checks=True, cache_root_dir="/tmp/.synapseCache", silent=True, cache_client=False
        )
        with telemetry.tracer.start_as_current_span("synapse login"):
            syn.login(authToken=token, silent=True)
        _clients[secret_arn] = syn
    return _clients[secret_arn]


def _log_line(batch: dict, item: dict, result: dict) -> str:
    return json.dumps({"event": "file_sync", "runId": batch["runId"], "key": item["key"], **result})
