"""
Contribute a directory of files to a RAPID provider bucket with Synapse STS credentials, then
submit its sidecar to the project's Upload Task:

    pip install synapseclient boto3
    python tools/contribute.py --sts-folder syn123 --task 42 --attest <version> ./my-batch

./my-batch holds exactly one *_sidecar.json, at its top level, whose url
(s3://<bucket>/<folder>/) is where the batch goes. Uploads every other file under ./my-batch to
s3://<bucket>/<folder>/<relative path>, then the sidecar last: as a file handle in Synapse, which
the submission to the Upload Task (42) names, with the contributor's acceptance of that version
of the attestation text. The submission is an asynchronous job, which this waits for: Synapse
checks the whole sidecar against the task's schema, naming the first invalid entry if any,
stores it in the task's submissions folder, and starts the intake executor's run, which this
prints. Needs edit and delete access to the STS folder (syn123) of that bucket's project, which
Synapse requires for read-write STS credentials, and to be the task's assignee. Logs in with
SYNAPSE_AUTH_TOKEN, else ~/.synapseConfig.

Uploads never replace a file: each is created only where no object is (If-None-Match: *), as the
bucket requires. Run again, the command skips the files already in the bucket and submits the
same sidecar again: a new run, which resumes the batch. A submission still running after
SUBMISSION_TIMEOUT stops this with its job's token, and may yet start its run: read the job
rather than submit again.
"""

import argparse
import json
import os
import re
import time
from pathlib import Path

import boto3
import synapseclient
from botocore.exceptions import ClientError
from synapseclient.core.async_utils import wrap_async_to_sync
from synapseclient.core.upload.multipart_upload_async import multipart_upload_file_async
from synapseclient.models import Folder

SIDECAR_SUFFIX = "_sidecar.json"
ACL = "bucket-owner-full-control"  # Synapse's STS credentials require it on every write
PART_SIZE = 64 * 1024 * 1024  # a larger file goes up in parts of this size
MAX_PARTS = 10_000  # S3's limit, which a very large file's parts grow to stay under
ATTEMPTS = 3  # for a write that conflicts with another in flight (409)
SUBMISSION = "org.sagebionetworks.repo.model.curation.execution.TaskSubmissionRequest"
POLL_SECONDS = 2  # between reads of the submission job
# Seconds of polling, an hour, in which Synapse validates a sidecar of up to 1 GiB
SUBMISSION_TIMEOUT = 3600


def contribute(syn, sts_folder_id: str, task_id: int, attestation: str, local_dir) -> dict:
    """
    Upload local_dir to its sidecar's url, then submit the sidecar to the Upload Task, accepting
    that version of the attestation text. Returns the run (TaskRun) Synapse started.
    """
    local_dir = Path(local_dir)

    # 1. Check up front what the pipeline would otherwise reject only after the whole upload
    sidecars = sorted(p for p in local_dir.rglob(f"*{SIDECAR_SUFFIX}") if p.is_file())
    if len(sidecars) != 1 or sidecars[0].parent != local_dir:
        found = ", ".join(p.relative_to(local_dir).as_posix() for p in sidecars) or "none"
        raise ValueError(
            f"{local_dir} must hold exactly one *{SIDECAR_SUFFIX}, at its top level; found: {found}"
        )
    sidecar = sidecars[0]
    # Only the two keys this reads are kept while parsing: a sidecar can be up to 1 GiB, and its
    # entries would take several times that in memory, through the whole upload
    doc = json.loads(
        sidecar.read_text(),
        object_pairs_hook=lambda pairs: {k: v for k, v in pairs if k in ("batchId", "url")},
    )
    if not isinstance(doc, dict):
        raise ValueError(f"{sidecar} must hold a JSON object")
    # Synapse refuses a submission whose sidecar has no batchId
    if not isinstance(doc.get("batchId"), str) or not doc["batchId"].strip():
        raise ValueError(f"{sidecar} must have a string batchId")
    url = re.fullmatch(r"s3://([^/]+)/(.+)/", str(doc.get("url", "")))
    if not url:
        raise ValueError(f"{sidecar}'s url must be s3://<bucket>/<folder>/, got {doc.get('url')!r}")
    url_bucket, prefix = url.groups()

    # 2. Get read-write STS credentials from the STS folder (valid 12 hours)
    token = Folder(id=sts_folder_id).get_sts_storage_token(
        permission="read_write", output_format="json", synapse_client=syn
    )
    s3 = boto3.client(
        "s3",
        aws_access_key_id=token["accessKeyId"],
        aws_secret_access_key=token["secretAccessKey"],
        aws_session_token=token["sessionToken"],
    )
    bucket = token["bucket"]
    if url_bucket != bucket:
        raise ValueError(
            f"{sidecar}'s url is in bucket {url_bucket}, but {sts_folder_id} gives credentials "
            f"for {bucket}"
        )

    # 3. Upload every file the RDDC generator describes, keeping each file's relative path: not
    # the sidecar, the backup of it that `rddc-sidecar confirm` keeps beside it, or a hidden file
    files = sorted(
        p
        for p in local_dir.rglob("*")
        if p.is_file()
        and p not in (sidecar, sidecar.with_name(sidecar.name + ".bak"))
        and not any(part.startswith(".") for part in p.relative_to(local_dir).parts)
    )
    for path in files:
        key = f"{prefix}/{path.relative_to(local_dir).as_posix()}"
        if _create(s3, path, bucket, key):
            print(f"uploaded s3://{bucket}/{key}")
        else:
            print(f"skipped s3://{bucket}/{key}: it is in the bucket, and uploads never replace it")

    # 4. Submit the sidecar last, through Synapse: it tells the executor the folder is complete.
    # Synapse names the stored sidecar after its file handle's file name
    file_handle_id = wrap_async_to_sync(
        multipart_upload_file_async(
            syn, str(sidecar), content_type="application/json", preview=False
        )
    )
    run = submit(syn, task_id, file_handle_id, attestation)
    print(f"submitted {sidecar.name}: {json.dumps(run)}")
    return run


def submit(syn, task_id: int, file_handle_id: str, attestation: str) -> dict:
    """
    The run that Synapse's submission job starts. A job that fails raises Synapse's error, which
    names the first invalid entry of the sidecar; one still running after SUBMISSION_TIMEOUT
    seconds of polling raises TimeoutError, naming the job's token.
    """
    path = f"/curation/task/{task_id}/submission/async"
    job = syn.restPOST(
        f"{path}/start",
        body=json.dumps(
            {
                "concreteType": SUBMISSION,
                "sidecarFileHandleId": file_handle_id,
                "attestation": {"accepted": True, "textVersion": attestation},
            }
        ),
    )
    # Bounded by polls, not the clock: each read can take longer than POLL_SECONDS when
    # synapseclient retries it
    for _ in range(SUBMISSION_TIMEOUT // POLL_SECONDS):
        # Synapse answers 202 with the job's status while it runs, and its error once it fails
        result = syn.restGET(f"{path}/get/{job['token']}")
        if result.get("jobState") != "PROCESSING":
            return result["run"]
        time.sleep(POLL_SECONDS)
    raise TimeoutError(
        f"The submission to task {task_id} is still running after {SUBMISSION_TIMEOUT} seconds, "
        "and may yet start its run: do not submit again, which would start another, but read "
        f"its job, token {job['token']}, with GET {path}/get/{job['token']} (syn.restGET) until "
        "it answers with the run"
    )


def _create(s3, path: Path, bucket: str, key: str) -> bool:
    """Upload path to key only where no object is; False if one is (412)."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            if path.stat().st_size <= PART_SIZE:
                with path.open("rb") as f:
                    s3.put_object(Bucket=bucket, Key=key, Body=f, ACL=ACL, IfNoneMatch="*")
            else:
                _create_in_parts(s3, path, bucket, key)
            return True
        except ClientError as e:
            code = e.response["Error"]["Code"]
            if code == "PreconditionFailed":
                return False
            if code != "ConditionalRequestConflict" or attempt == ATTEMPTS:
                raise


def _create_in_parts(s3, path: Path, bucket: str, key: str) -> None:
    """
    A multipart upload whose completion carries If-None-Match: * (CreateMultipartUpload and
    UploadPart take no such header). A failed one is abandoned, so no parts are left behind.
    """
    # ponytail: parts go up one at a time; send them from a thread pool if large files are slow
    size = max(PART_SIZE, -(-path.stat().st_size // MAX_PARTS))
    upload_id = s3.create_multipart_upload(Bucket=bucket, Key=key, ACL=ACL)["UploadId"]
    try:
        parts = []
        with path.open("rb") as f:
            for number, chunk in enumerate(iter(lambda: f.read(size), b""), 1):
                part = s3.upload_part(
                    Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=number, Body=chunk
                )
                parts.append({"PartNumber": number, "ETag": part["ETag"]})
        s3.complete_multipart_upload(
            Bucket=bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts},
            IfNoneMatch="*",
        )
    except BaseException:
        s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--sts-folder", required=True, help="the project's STS folder synID")
    parser.add_argument("--task", required=True, type=int, help="the project's Upload Task ID")
    parser.add_argument(
        "--attest", required=True, help="the version of the attestation text you accept"
    )
    parser.add_argument(
        "--endpoint",
        default="https://repo-prod.prod.sagebase.org",
        help="the Synapse stack's base URL (SYNAPSE.endpoint)",
    )
    parser.add_argument(
        "local_dir", help=f"the directory to upload, with one *{SIDECAR_SUFFIX} at its top level"
    )
    args = parser.parse_args()

    syn = synapseclient.Synapse(
        repoEndpoint=f"{args.endpoint}/repo/v1",
        authEndpoint=f"{args.endpoint}/auth/v1",
        fileHandleEndpoint=f"{args.endpoint}/file/v1",
    )
    # An exported SYNAPSE_AUTH_TOKEN wins: synapseclient would otherwise use ~/.synapseConfig
    syn.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
    contribute(syn, args.sts_folder, args.task, args.attest, args.local_dir)


if __name__ == "__main__":
    main()
