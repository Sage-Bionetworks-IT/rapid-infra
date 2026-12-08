"""
The sync execution's Synapse steps: two handlers in the sync bundle, which also holds finalize.py
and report.py (Finalize logs in with _synapse() too).

resolve_storage  once per execution, before the Map:
    Input:  the run context (prepare.py): {"bucket", "prefix", "sidecarKey", "sourceId",
            "batchId", "projectName", "runAsPrincipalId", "patSecretArn", "rejected", ...}
    Output: {"projectId", "dataStorageLocationId", "reportFolderId", "activityId"}
    The bucket's project and its storage location on the bucket (indexer.resolve_storage),
    looked up once rather than per file, and the project's intake-reports folder, where
    Finalize puts the run's report. None of them is created here:
    tools/setup_synapse_projects.py sets them up after every deploy. If one is missing, or the
    service account (runAsPrincipalId) did not create the project, it raises IndexingError (not
    retried).
    activityId is the run's own new provenance activity, which used the sidecar's https
    URL; None for a rejected batch.

handler          one batch of the Distributed Map (SYNC.files_per_batch files of items.json):
    Input:  {"Items": [{"relativePath", "key", "size", "md5", "contentType"?, "annotations",
                        ...}],
             "BatchInput": {"bucket", "prefix", "projectId", "dataStorageLocationId",
                            "patSecretArn", "activityId", "sourceId", "batchId",
                            "contributorId", "sidecarId", "sidecarVersion",
                            "submittedBy", "annotationKeys", "metadataSchema", "traceparent"}}
    Output: {"results": [{"relativePath", "status": "REGISTERED" | "METADATA_MISSING" | "ERROR",
                          "message", "missingMetadata"?, "fileHandleId", "entityId"}]}, in
             the order of Items
    Each file is indexed on its own (indexer.index_file), with the MD5, size, content type and
    annotations in its item, and the batch's attribution annotations: no S3 object is
    read. Only the annotations the run owns are compared and replaced: annotationKeys, the
    attribution annotations and every ext. annotation (indexer.py). Each file written is linked to
    the activity. When the project names a metadata schema (metadataSchema, a Synapse JSON
    Schema $id), a file whose annotations do not follow it is METADATA_MISSING and not written.
    A file's error is its ERROR result, and the other files go on. A failed login, a schema that
    cannot be read, or a Lambda timeout, fails the batch: Step Functions retries it (indexing is
    idempotent), then counts it against the map's tolerated failure percentage.

Both log in as the bucket's service account, with the PAT in the secret patSecretArn. Each file
is an `index file` span, a child of its batch's span (telemetry.py).
"""

import json
import logging
import posixpath
from urllib.parse import quote

import boto3
import synapseclient
from jsonschema import Draft7Validator
from jsonschema.validators import validator_for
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

# The project-root folder of batch reports, which tools/setup_synapse_projects.py creates
REPORT_FOLDER = "intake-reports"

# A Synapse call that keeps failing (5xx, 429, connection errors) is retried for about a minute,
# not synapseclient's 20-30 minutes, so it fails that file rather than its batch's whole Lambda.
# A call's own retry_policy (report.py's MESSAGE_RETRY) still overrides these.
synapseclient.client.STANDARD_RETRY_PARAMS["retries"] = 6
synapseclient.client.STANDARD_RETRY_ASYNC_PARAMS["retry_max_wait_before_failure"] = 60

# One login per PAT secret (service account) per warm container, not per file. A login is
# dropped after any error with it, so the next file or retry starts clean.
_clients = {}
# One validator per metadata schema $id per warm container
_validators = {}
# A file's schema errors all go in one report cell
_MAX_ERRORS = 50


@telemetry.traced("resolve storage")
def resolve_storage(event, _context):
    bucket, project_name = event["bucket"], event["projectName"]
    secret_arn = event["patSecretArn"]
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
            {"event": "storage_location", "bucket": bucket, "project_name": project_name, **result}
        )
    )
    return result


def _report_folder(syn, project_id: str) -> str:
    folder_id = find_entity_id(REPORT_FOLDER, project_id, synapse_client=syn)
    if folder_id is None:
        raise IndexingError(
            f"Project {project_id} has no '{REPORT_FOLDER}' folder. "
            "tools/setup_synapse_projects.py creates it (CI runs it after every deploy)"
        )
    return folder_id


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


@telemetry.traced("sync batch")
def handler(event, _context):
    batch = event["BatchInput"]
    span = trace.get_current_span()
    span.set_attribute("rapid.batch.size", len(event["Items"]))
    results = [_sync(batch, item) for item in event["Items"]]
    span.set_attributes(telemetry.status_counts(results))
    return {"results": results}


def _sync(batch: dict, item: dict) -> dict:
    secret_arn = batch["patSecretArn"]
    # Not caught: a login error fails the batch, which Step Functions retries
    syn = _synapse(secret_arn)
    annotations = {**item["annotations"], **{k: batch[k] for k in _ATTRIBUTION if batch.get(k)}}
    with telemetry.tracer.start_as_current_span("index file") as span:
        span.set_attributes(
            {
                "rapid.file.path": item["relativePath"],
                "rapid.file.name": posixpath.basename(item["key"]),
                "rapid.file.size": item["size"],
            }
        )
        schema_id = batch.get("metadataSchema")
        # Not caught: a schema that cannot be read fails the batch
        errors = schema_id and metadata_errors(_validator(syn, schema_id), item["annotations"])
        if errors:
            result = {
                "status": "METADATA_MISSING",
                **errors,
                "fileHandleId": None,
                "entityId": None,
            }
            logger.info(_log_line(item, result))
            return {"relativePath": item["relativePath"], **result}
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
                    annotations=annotations,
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
            span.record_exception(e)
            span.set_status(StatusCode.ERROR)
            result = {
                "status": "ERROR",
                # The exception's message stays in the log line below, out of the report
                "message": f"indexing failed ({type(e).__name__})",
                "fileHandleId": None,
                "entityId": None,
            }
            logger.exception(_log_line(item, result))
        else:
            span.set_attributes(
                {"rapid.file.result": result["message"], "rapid.entity.id": result["entityId"]}
            )
            logger.info(_log_line(item, result))
    return {"relativePath": item["relativePath"], **result}


def _validator(syn, schema_id: str):
    """A validator of the registered JSON Schema schema_id, read from Synapse once per container."""
    if schema_id not in _validators:
        # The validation schema has each of the schema's $refs resolved inline
        response = syn.service("json_schema").json_schema_validation(schema_id)
        schema = response["validationSchema"]
        _validators[schema_id] = validator_for(schema, default=Draft7Validator)(schema)
    return _validators[schema_id]


def metadata_errors(validator, annotations: dict) -> dict | None:
    """
    None if a file's annotations follow the metadata schema, else its missingMetadata (the
    top-level keys that fail, or that a required rule names) and its message (the errors).
    """
    errors = list(validator.iter_errors(annotations))
    if not errors:
        return None
    keys = []
    for error in errors:
        if error.path:
            keys.append(str(error.path[0]))
        elif error.validator == "required":
            keys += [key for key in error.validator_value if key not in annotations]
    messages = [
        f"metadata schema: {error.json_path}: "
        + (error.message if len(error.message) <= 300 else error.message[:300] + "…")
        for error in errors[:_MAX_ERRORS]
    ]
    if len(errors) > _MAX_ERRORS:
        messages.append(f"and {len(errors) - _MAX_ERRORS} more errors")
    return {"missingMetadata": list(dict.fromkeys(keys)), "message": "; ".join(messages)}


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
