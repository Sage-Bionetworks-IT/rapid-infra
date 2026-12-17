"""
First step of a sync run: check a sidecar and its folder, and turn the sidecar's S3 "Object
Created" event into the run context, the only input the later steps read.

Input:  {"detail": <the event's detail: {"bucket": {"name"}, "object": {"key"}, "request-id",
         ...}>, "run_id", "execution_arn", "start_time"}
Output, the run context: {"run_id", "execution_arn", "start_time", "traceparent", "bucket",
         "prefix", "sidecar_key",
         "sidecar_request_id", "source_id", "contributor_id", "batch_id", "project_name",
         "pat_secret", "notify", "receipt_key", "items_key", "results_prefix", "rejected",
         "busy"}

1. Take the batch folder's lock (take_lock). While another running run holds it, return
   busy: true and do nothing else.
2. Check the sidecar (check_sidecar), with rddc-sidecar's validator. Any issue rejects the batch:
   no file is registered.
3. List the folder and compare it with the sidecar's files: one report row per file (file_rows).
4. Write runs/<run_id>/receipt.json (the run context, the issues and the rows) and
   runs/<run_id>/items.json (the files to register, each with its content type and
   annotations; none when the batch is rejected) to the results bucket.

A rejected batch is an outcome, not an error: only an infrastructure error raises. The project,
the secret of the service account's token, the source, the contributor and the notify lists come
from the bucket's SSM parameter, BUCKET_PARAMETERS/<bucket>, which the deploy writes from config, never
from the sidecar: anyone who can write to the bucket could otherwise point a service account at
any project it can edit.
"""

import json
import logging
import os
import posixpath
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup()

s3 = boto3.client("s3")
ssm = boto3.client("ssm")
sfn = boto3.client("stepfunctions")

RESULTS_BUCKET = os.environ["RESULTS_BUCKET"]
# The validator, which infra/deploy.sh puts beside this module (infra/rddc-sidecar.sh)
VALIDATOR = Path(__file__).with_name("rddc-sidecar")
# A batch's folder and files are mirrored into Synapse, whose entity names allow only these
SYNAPSE_NAME = re.compile(r"[A-Za-z0-9 _.+'()-]{1,256}")
NAME_RULE = "(Synapse names allow letters, digits, spaces and _ . + ' ( ) -)"
SIZE = re.compile(r"([0-9]+) B")
# A rejected sidecar's issues all go in one report cell, and a large sidecar can have one per file
MAX_ISSUES = 50
REJECTED = "not registered: the sidecar was rejected"
COLUMNS = ("status", "expectedSize", "observedSize", "expectedMd5", "entityId", "message")
# A file's fields that are no annotation of the same name: its identity, which rddcFileId and
# rddcClass annotate, its file handle's fields, free text, and subjectIds, which can outnumber
# Synapse's values per annotation
NOT_ANNOTATED = {
    "@id", "@type", "additionalType", "contentUrl", "contentSize", "md5", "sha256",
    "encodingFormat", "name", "description", "subjectIds",
}  # fmt: skip
SIDECAR_VERSION = "https://w3id.org/rddc/sidecar/"


class InvalidSidecarError(Exception):
    """The event is not a configured bucket's sidecar in a folder; retrying will not help."""


@telemetry.traced("prepare")
def handler(event, _context):
    bucket, key = event["detail"]["bucket"]["name"], event["detail"]["object"]["key"]
    sidecar_name = os.environ["SIDECAR_FILENAME"]
    try:
        parameter = ssm.get_parameter(Name=f"{os.environ['BUCKET_PARAMETERS']}/{bucket}")
    except ssm.exceptions.ParameterNotFound as e:
        raise InvalidSidecarError(f"Bucket '{bucket}' has no Synapse project configured") from e
    config = json.loads(parameter["Parameter"]["Value"])
    folder, _, name = key.rpartition("/")
    if name != sidecar_name or not folder:
        # The rule only matches */<sidecar_name>
        raise InvalidSidecarError(f"'{key}' is not a {sidecar_name} inside a folder")

    key, sidecar = _open(bucket, key)
    prefix = key.rpartition("/")[0] + "/"
    run_id = event["run_id"]
    context = {
        "run_id": run_id,
        "execution_arn": event["execution_arn"],
        "start_time": event["start_time"],
        # Prepare's span, the parent of each later step's (telemetry.py)
        "traceparent": telemetry.traceparent(),
        "bucket": bucket,
        "prefix": prefix,
        "sidecar_key": key,
        # The upload's S3 request ID, which its CloudTrail record has too (uploader.py)
        "sidecar_request_id": event["detail"]["request-id"],
        "source_id": config["source_id"],
        "contributor_id": config["contributor_id"],
        "batch_id": None,
        "project_name": config["project_name"],
        "pat_secret": config["pat_secret"],
        "notify": config["notify"],
        "receipt_key": f"runs/{run_id}/receipt.json",
        "items_key": f"runs/{run_id}/items.json",
        # Where the Distributed Map writes each file's result, which Finalize reads
        "results_prefix": f"runs/{run_id}/map",
        "rejected": False,
        "busy": False,
    }
    if not take_lock(bucket, prefix, event["execution_arn"], run_id):
        sidecar["Body"].close()
        logger.info(json.dumps({"event": "batch_busy", "run_id": run_id, "prefix": prefix}))
        return {**context, "busy": True}

    body = sidecar["Body"].read()
    try:
        doc = json.loads(body)
    except ValueError:  # JSONDecodeError, UnicodeDecodeError: the validator reports it
        doc = None
    doc = doc if isinstance(doc, dict) else {}
    listing = _list_folder(bucket, prefix, key)
    issues = check_sidecar(doc, body, bucket=bucket, prefix=prefix, config=config)
    issues += [
        f"another {sidecar_name} is in this folder or below it: `{path}`"
        for path in listing
        if posixpath.basename(path) == sidecar_name
    ]
    if len(issues) > MAX_ISSUES:
        issues = [*issues[:MAX_ISSUES], f"and {len(issues) - MAX_ISSUES} more issues"]
    rows, items = file_rows(declared_files(doc), listing, prefix=prefix)
    rejected = bool(issues)
    if rejected:
        items = []
        for row in rows:
            row.update(status=row["status"] or "ERROR", message=row["message"] or REJECTED)
        sidecar_row = row_of(key[len(prefix) :], status="ERROR", message="; ".join(issues))
        rows.insert(0, {**sidecar_row, "observedSize": sidecar["ContentLength"]})
    else:
        _annotate(items, doc, body, prefix)
    # A rejected sidecar's batchId can be another batch's, so it names no batch
    context.update(batch_id=None if rejected else doc["batchId"], rejected=rejected)
    _put_json(context["items_key"], items)
    _put_json(context["receipt_key"], {"run_context": context, "issues": issues, "rows": rows})
    logger.info(
        json.dumps(
            {
                "event": "batch_prepared",
                **{k: context[k] for k in ("run_id", "bucket", "prefix", "rejected")},
                "files": len(items),
                # An issue can quote a path, so the log has only the first few, each cut short
                "issues": [issue[:200] for issue in issues[:5]],
            }
        )
    )
    return context


def check_sidecar(doc: dict, body: bytes, *, bucket: str, prefix: str, config: dict) -> list:
    """
    The issues of the sidecar doc, parsed from its uploaded bytes body: it must be an add batch
    of the bucket's source and contributor, in its batch folder <source_id>/<batchId>/, with
    names Synapse allows; then the validator's errors.
    """
    issues = []
    # A notice (withdrawal, restriction, consent) has no files to register. No interaction is add
    if doc.get("interaction", "add") != "add":
        issues.append(f"`interaction` `{doc['interaction']}` is not supported")
    folder = f"s3://{bucket}/{prefix}"
    if doc.get("url") != folder:
        issues.append(f"`url` `{doc.get('url')}` is not the sidecar's folder `{folder}`")
    for field, key in (("sourceId", "source_id"), ("contributorId", "contributor_id")):
        if doc.get(field) != config[key]:
            issues.append(f"`{field}` `{doc.get(field)}` is not the bucket's `{config[key]}`")
    batch_id = doc.get("batchId")
    expected = f"{config['source_id']}/{batch_id}/"
    if (
        not isinstance(batch_id, str)
        or not SYNAPSE_NAME.fullmatch(batch_id)
        or batch_id in (".", "..")
    ):
        issues.append(f"`batchId` `{batch_id}` cannot name a Synapse folder {NAME_RULE}")
    elif prefix != expected:
        # The RDDC batch location: the source's folder, then the batch's
        issues.append(
            f"the sidecar is in `{folder}`, not its batch's folder `s3://{bucket}/{expected}`"
        )
    issues += [
        f"`contentUrl` `{path}` cannot name a Synapse file {NAME_RULE}"
        for path in declared_files(doc)
        if not all(SYNAPSE_NAME.fullmatch(part) for part in path.split("/"))
    ]
    return issues + validator_errors(body)


def validator_errors(body: bytes) -> list:
    """
    The errors rddc-sidecar finds in the sidecar's bytes: its JSON Schema and its model rules,
    without the files (--no-data: Prepare reads none). Its findings name rules and JSON
    pointers, never data values, and its warnings reject nothing. It reads the sidecar on stdin
    and runs with an empty environment, so it gets none of the function's AWS credentials. Exit
    status 0 is no errors and 1 errors; any other is a failure of the validator itself.
    """
    result = subprocess.run(
        [str(VALIDATOR), "validate", "/dev/stdin", "--no-data", "--format", "json"],
        input=body,
        capture_output=True,
        env={},
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"rddc-sidecar exited {result.returncode}: {result.stderr.decode()}")
    return [
        f"{f['rule']} at `{f['path'] or '/'}`: {f['message']}"
        for f in json.loads(result.stdout)["findings"]
        if f["severity"] == "error"
    ]


def _annotate(items: list, doc: dict, body: bytes, prefix: str) -> None:
    """
    Give each file to register its content type, the sidecar's encodingFormat, and its
    annotations: the batch's attribution, then annotations().
    """
    files, inspected = declared_files(doc), inspect_files(body)
    attribution = {
        "sourceId": doc["sourceId"],
        "contributorId": doc["contributorId"],
        "batchId": doc["batchId"],
        "sidecarId": doc.get("@id"),
        "sidecarVersion": next(
            url.removeprefix(SIDECAR_VERSION)
            for url in doc["conformsTo"]
            if url.startswith(SIDECAR_VERSION)
        ),
    }
    for item in items:
        path = item["key"][len(prefix) :]
        item["content_type"] = files[path]["encodingFormat"]
        item["annotations"] = attribution | annotations(files[path], inspected[path])


def annotations(item: dict, inspected: dict) -> dict:
    """
    A file's annotations, from its sidecar item and what rddc-sidecar's inspect --files resolves
    for it (inspected): its modality, its rddcFileId and rddcClass, each sensitivity flag, the
    file sets it is in (fileSetId) and the standards they conform to (conformsTo); each field of
    the item that holds a string, a number, a boolean or a list of strings, under its own name;
    and each extension ext:<namespace>:<key> as ext.<namespace>.<key>, since Synapse allows only
    letters, digits, _ and . in an annotation's name. A key with no value is left out: Synapse
    drops an empty one.
    """
    sets = inspected["fileSets"]
    values = {
        "modality": inspected["modality"],
        "rddcFileId": item["@id"],
        "rddcClass": item["additionalType"].removeprefix("rddc:"),
        **inspected["sensitivity"],
        "fileSetId": [s["@id"] for s in sets],
        "conformsTo": sorted({standard for s in sets for standard in s["conformsTo"]}),
        **{k: v for k, v in item.items() if k not in NOT_ANNOTATED and _annotatable(v)},
    }
    for extension in item.get("additionalProperty") or []:
        values.setdefault(extension["propertyID"].replace(":", "."), []).append(extension["value"])
    return {k: v for k, v in values.items() if v not in (None, "", [])}


def _annotatable(value) -> bool:
    if isinstance(value, list):
        return all(isinstance(v, str) for v in value)
    return isinstance(value, (str, int, float, bool))


def inspect_files(body: bytes) -> dict:
    """By contentUrl, each file's class, modality, sensitivity and file sets, as rddc-sidecar resolves them."""
    result = subprocess.run(
        [str(VALIDATOR), "inspect", "--files", "/dev/stdin"],
        input=body,
        capture_output=True,
        env={},
        check=True,
    )
    return {f["contentUrl"]: f for f in json.loads(result.stdout)["files"]}


def declared_files(doc: dict) -> dict:
    """
    The sidecar's files by contentUrl, the path in the batch folder: its cr:FileObject items with
    a string contentUrl. Of two at one path, which the validator rejects, the last.
    """
    distribution = doc.get("distribution")
    return {
        item["contentUrl"]: item
        for item in (distribution if isinstance(distribution, list) else [])
        if isinstance(item, dict)
        and item.get("@type") == "cr:FileObject"
        and isinstance(item.get("contentUrl"), str)
    }


def file_rows(files: dict, listing: dict, *, prefix: str):
    """
    One report row per declared file and per object in the folder, by relative path, and the
    items.json entry of each file that qualifies, whose row's status is None. listing is
    {relative path: size} of the folder's objects but the sidecar. The schema requires each file's
    contentSize ("<n> B") and md5, so only a rejected sidecar can lack them.
    """
    rows, items = [], []
    for path in sorted(files.keys() | listing.keys()):
        item, observed = files.get(path), listing.get(path)
        status = message = size = md5 = None
        if item is None:
            status, message = "UNEXPECTED", "not in the sidecar"
        else:
            md5, content_size = item.get("md5"), item.get("contentSize")
            size = int(m[1]) if (m := SIZE.fullmatch(str(content_size))) else None
            if observed is None:
                status, message = "MISSING", "not in S3"
            elif size != observed:
                status, message = (
                    "SIZE_MISMATCH",
                    f"S3 has {observed} bytes, the sidecar {content_size}",
                )
            else:
                items.append({"key": prefix + path, "size": size, "md5": md5})
        rows.append(
            row_of(
                path,
                status=status,
                expectedSize=size,
                observedSize=observed,
                expectedMd5=md5,
                message=message,
            )
        )
    return rows, items


def row_of(path: str, **columns) -> dict:
    """A report row: the file's path in the batch folder, then every column, None unless given."""
    return {"relativePath": path, **dict.fromkeys(COLUMNS), **columns}


def lock_key(bucket: str, prefix: str) -> str:
    """The batch's lock in the results bucket, which finalize.py releases."""
    return f"locks/{bucket}/{prefix}lock.json"


def take_lock(bucket: str, prefix: str, execution_arn: str, run_id: str) -> bool:
    """
    Take the batch's lock: an object naming the run that holds it, written only where none is
    (If-None-Match). A lock this run holds already, after a retried invocation, is kept. A lock
    whose run is no longer running (it timed out, was aborted, or failed before Finalize) is
    taken over, only if unchanged since it was read (If-Match). False while a running run holds
    it.
    """
    key = lock_key(bucket, prefix)
    body = json.dumps({"execution_arn": execution_arn})
    while True:
        try:
            s3.put_object(Bucket=RESULTS_BUCKET, Key=key, Body=body, IfNoneMatch="*")
            return True
        except ClientError as e:
            # 409: a delete of the lock raced this write
            if _code(e) not in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise
        try:
            held = s3.get_object(Bucket=RESULTS_BUCKET, Key=key)
        except ClientError as e:
            if _code(e) != "NoSuchKey":
                raise
            continue  # released after the write failed
        holder = json.loads(held["Body"].read())["execution_arn"]
        if holder == execution_arn:
            return True
        if _running(holder):
            return False
        if _take_over(key, body, held["ETag"]):
            logger.warning(
                json.dumps(
                    {"event": "lock_taken_over", "run_id": run_id, "key": key, "holder": holder}
                )
            )
            return True


def _take_over(key: str, body: str, etag: str) -> bool:
    """Write the lock if it is unchanged; False when another run took it or released it first."""
    try:
        s3.put_object(Bucket=RESULTS_BUCKET, Key=key, Body=body, IfMatch=etag)
        return True
    except ClientError as e:
        if _code(e) not in ("PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey"):
            raise
        return False


def _running(execution_arn: str) -> bool:
    try:
        return sfn.describe_execution(executionArn=execution_arn)["status"] == "RUNNING"
    except sfn.exceptions.ExecutionDoesNotExist:
        return False


def _open(bucket: str, key: str):
    """
    The key and the sidecar's GetObject response, its body not yet read: the event's key, or
    the URL-decoded key when the event's is encoded.
    """
    try:
        return key, s3.get_object(Bucket=bucket, Key=key)
    except ClientError as e:
        decoded = unquote_plus(key)
        if _code(e) != "NoSuchKey" or decoded == key:
            raise
        return decoded, s3.get_object(Bucket=bucket, Key=decoded)


def _list_folder(bucket: str, prefix: str, sidecar_key: str) -> dict:
    """{relative path: size} of every object under the folder, but the sidecar and folder markers."""
    return {
        obj["Key"][len(prefix) :]: obj["Size"]
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
        for obj in page.get("Contents", [])
        if obj["Key"] != sidecar_key and not obj["Key"].endswith("/")
    }


def _put_json(key: str, value) -> None:
    s3.put_object(
        Bucket=RESULTS_BUCKET,
        Key=key,
        Body=json.dumps(value).encode(),
        ContentType="application/json",
    )


def _code(error: ClientError) -> str:
    return error.response["Error"]["Code"]
