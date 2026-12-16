"""
The sync execution's Synapse steps: two handlers in the sync bundle, which also holds finalize.py
and report.py (Finalize logs in with _synapse() too).

resolve_storage  once per execution, before the Map:
    Input:  the run context (prepare.py): {"runId", "taskId", "taskRunId", "sourceId",
            "batchId", "sidecarEntityId", "sidecarEntityVersion", "tokenRef", "rejected",
            "itemCount", "storage", ...}
    Output: the run's storage.activityId: its own new provenance activity, which used the
            submitted sidecar's version; None for a rejected batch. The run context's storage
            (the Upload Task's project, location and folders) is Prepare's.

handler          one batch of the Distributed Map (SYNC.files_per_batch files of items.json):
    Input:  {"Items": [{"relativePath", "key", "size", "md5", "contentType"?, "annotations",
                        ...}],
             "BatchInput": {"runId", "taskId", "taskRunId", "itemCount", "bucket", "prefix",
                            "dataFolderId", "dataStorageLocationId", "tokenRef", "activityId",
                            "sourceId", "batchId", "contributorId", "sidecarId",
                            "sidecarVersion", "submittedBy", "annotationKeys", "traceparent"}}
    Output: {"results": [{"relativePath", "status": "REGISTERED" | "ERROR", "message",
                          "fileHandleId", "entityId", "error"?}]}, in the order of Items
    Each file is indexed on its own (indexer.index_file), with the MD5, size, content type and
    annotations in its item, and the batch's attribution annotations, under the Upload Task's
    data folder: no S3 object is read. Only the annotations the run owns are compared and
    replaced: annotationKeys, the attribution annotations and every ext. annotation (indexer.py).
    Each file written is linked to the activity. A file that raises gets an ERROR result, with
    its exception's type and message in error (at most 500 characters), and the other files go
    on. A failed login, or a Lambda timeout, fails the batch: Step Functions retries it
    (indexing is idempotent), then counts it against the map's tolerated failure percentage.

Both log in as the Upload Task's run-as user, with the run's token in the secret tokenRef. Each
file is an `index file` span, a child of its batch's span (telemetry.py). Each reports
`registering <itemCount> files` to Synapse when it starts, unless its container reported it less
than task_run.HEARTBEAT_SECONDS ago, and every HEARTBEAT_SECONDS until it ends (a rejected
batch's resolve_storage, which does nothing, reports nothing), so the run is never quiet while
its Map runs.
"""

import contextlib
import json
import logging
import os
import posixpath

import synapseclient
from opentelemetry import trace
from opentelemetry.trace import StatusCode

import task_run
import telemetry
from indexer import create_activity, folder_ids, index_file

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("sync")

SYNAPSE = os.environ["SYNAPSE_ENDPOINT"]

# A file's submittedBy is the uploader of its batch's first sidecar: a run sets it only on a file
# without one, so whoever later sends the same sidecar again does not replace it
_SET_ONCE = {"submittedBy"}
# The run's own annotations on every file it indexes; one with no value is left out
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
# A call's own retry_policy (report.py's MESSAGE_RETRY) still overrides these.
synapseclient.client.STANDARD_RETRY_PARAMS["retries"] = 6
synapseclient.client.STANDARD_RETRY_ASYNC_PARAMS["retry_max_wait_before_failure"] = 60

# One login per run (its token secret) per warm container, not per file: a new run's login
# replaces the last, so no other run's token stays in memory. A login is dropped after any error
# with it, so the next file or retry starts clean.
_clients = {}


@telemetry.traced("resolve storage")
def resolve_storage(event, _context):
    secret_arn = event["tokenRef"]
    try:
        if event["rejected"]:
            activity_id = None
        else:
            with _heartbeat(event):
                activity_id = _activity(_synapse(secret_arn), event)
    except Exception:
        _clients.pop(secret_arn, None)
        raise
    project_id = event["storage"]["projectId"]
    trace.get_current_span().set_attribute("rapid.project.id", project_id)
    logger.info(
        json.dumps(
            {
                "event": "storage_location",
                "runId": event["runId"],
                "bucket": event["bucket"],
                **event["storage"],
                "activityId": activity_id,
            }
        )
    )
    return activity_id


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
    with _heartbeat(batch):
        results = [_sync(batch, item) for item in event["Items"]]
    span.set_attributes(telemetry.status_counts(results))
    return {"results": results}


def _heartbeat(run: dict):
    """
    The run's heartbeat while it registers files (task_run.heartbeat), with the T2 of the run's
    logged-in client. None for the BatchInput of an execution started before the Map passed each
    batch the run's IDs: Step Functions runs it on the definition it started with.
    """
    if "taskRunId" not in run:
        return contextlib.nullcontext()
    token = _synapse(run["tokenRef"]).credentials.secret
    return task_run.heartbeat(
        token, run["taskId"], run["taskRunId"], 50, f"registering {run['itemCount']} files"
    )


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
                    data_folder_id=batch["dataFolderId"],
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
        token = task_run.tokens(secret_arn)["access_token"]
        # Not synapseclient's cached default client: a call that left out synapse_client would
        # run as whichever account logged in last, instead of failing
        syn = synapseclient.Synapse(
            repoEndpoint=f"{SYNAPSE}/repo/v1",
            authEndpoint=f"{SYNAPSE}/auth/v1",
            fileHandleEndpoint=f"{SYNAPSE}/file/v1",
            skip_checks=True,
            cache_root_dir="/tmp/.synapseCache",
            silent=True,
            cache_client=False,
        )
        with telemetry.tracer.start_as_current_span("synapse login"):
            syn.login(authToken=token, silent=True)
        _clients[secret_arn] = syn
    return _clients[secret_arn]


def _log_line(batch: dict, item: dict, result: dict) -> str:
    return json.dumps({"event": "file_sync", "runId": batch["runId"], "key": item["key"], **result})
