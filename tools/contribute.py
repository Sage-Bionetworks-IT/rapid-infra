"""
Upload a directory of files to a RAPID provider bucket with Synapse STS credentials:

    pip install -r tools/requirements.txt
    export SYNAPSE_AUTH_TOKEN=<personal access token>
    python tools/contribute.py --sts-folder syn123 ./my-batch <sourceId>/<batchId>

Uploads every file under ./my-batch to s3://<bucket>/<sourceId>/<batchId>/<relative path>, the
RDDC batch location (https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar), and
leaves out hidden files. ./my-batch/_sidecar.json goes last: its arrival indexes the batch into
the bucket's Synapse project. Needs edit and delete access to the project's STS folder (syn123),
which Synapse requires for read-write STS credentials. Logs in with SYNAPSE_AUTH_TOKEN, else
~/.synapseConfig.

Uploads never replace a file: each is created only where no object is (If-None-Match: *), as the
bucket requires. Run again, the command skips the files already in the bucket without sending them,
the sidecar included, so a batch is indexed once. A folder without a _sidecar.json that holds a JSON
object, with a _sidecar.json in a subfolder (which would start a run of its own), or with a file
named owner.txt (which the bucket refuses from any upload), fails before anything is uploaded, as
does a batch location with an empty path segment, such as <sourceId>//<batchId>, under which the
sync pipeline indexes no file, or a new file for a batch whose sidecar is in the bucket, which its
finished run never indexes. So does a batch whose sidecar is not in the bucket yet and that holds a
file the folder no longer has, which the sidecar would index, or a file whose ETag in the bucket
is not the local file's, since the sidecar would index the bucket's copy.
"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path

import boto3
import synapseclient
from botocore.exceptions import ClientError
from synapseclient.models import Folder

SIDECAR = "_sidecar.json"  # the batch's completion sentinel: its arrival indexes the batch
ACL = "bucket-owner-full-control"  # Synapse's STS credentials require it on every write
PART_SIZE = 64 * 1024 * 1024  # a larger file goes up in parts of this size
MAX_PARTS = 10_000  # S3's limit, which a very large file's parts grow to stay under
ATTEMPTS = 3  # for a write that conflicts with another in flight (409)


def contribute(syn, sts_folder_id: str, local_dir, prefix: str) -> str:
    """Upload local_dir to prefix in the STS folder's bucket. Returns the batch's S3 URL."""
    local_dir, prefix = Path(local_dir), prefix.strip("/")
    if not prefix:
        raise ValueError("The batch location must not be the bucket root")
    if "" in prefix.split("/"):
        raise ValueError(
            f"The batch location {prefix} has an empty path segment: nothing is indexed"
        )
    if not local_dir.is_dir():
        raise ValueError(f"{local_dir} is not a folder")

    # 1. Find every file, keeping its relative path, but no hidden file such as .DS_Store. The
    #    sidecar goes last, once every file it indexes is in the bucket
    sidecar = local_dir / SIDECAR
    if not sidecar.is_file():
        raise ValueError(f"{local_dir} has no {SIDECAR}, without which the batch is not indexed")
    if not isinstance(json.loads(sidecar.read_text()), dict):
        raise ValueError(f"{sidecar} must hold a JSON object")
    files = sorted(
        p
        for p in local_dir.rglob("*")
        if p.is_file()
        and p != sidecar
        and not any(part.startswith(".") for part in p.relative_to(local_dir).parts)
    ) + [sidecar]
    # Each _sidecar.json that arrives starts a run of its own folder, so a nested one would index
    # part of the batch before the rest is uploaded
    nested = [str(p) for p in files[:-1] if p.name == SIDECAR]
    if nested:
        raise ValueError(
            f"Only the batch's own {SIDECAR} may have that name: rename {', '.join(nested)}"
        )
    # owner.txt names who may create a storage location on the bucket or a prefix of it, so the
    # bucket refuses an upload of owner.txt under any prefix
    owner_files = [str(p) for p in files if p.name == "owner.txt"]
    if owner_files:
        raise ValueError(
            f"The bucket refuses any upload named owner.txt: rename {', '.join(owner_files)}"
        )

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

    # 3. Upload each file not in the bucket yet: one listing of the batch location finds the
    #    files already there, and If-None-Match: * refuses a file that another upload creates
    #    meanwhile
    existing = {
        o["Key"]: o["ETag"].strip('"')
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{prefix}/")
        for o in page.get("Contents", [])
    }
    keys = {path: f"{prefix}/{path.relative_to(local_dir).as_posix()}" for path in files}
    _check_against_the_bucket(existing, keys, keys[sidecar], f"s3://{bucket}/{prefix}/", local_dir)
    for path, key in keys.items():
        if key not in existing and _create(s3, path, bucket, key):
            print(f"uploaded s3://{bucket}/{key}")
        else:
            print(f"skipped s3://{bucket}/{key}: it is in the bucket, and uploads never replace it")
    return f"s3://{bucket}/{prefix}/"


def _check_against_the_bucket(existing: dict, keys: dict, sidecar_key: str, url: str, local_dir):
    """
    Raise ValueError unless the batch, once the files missing from it are uploaded, holds exactly
    the local files, which its sidecar indexes. keys is {local path: key}, existing {key: ETag}.
    """
    # The sidecar's run indexed the batch already, so a file added to it now is never indexed
    if sidecar_key in existing and not existing.keys() >= set(keys.values()):
        raise ValueError(
            f"{url} has its {SIDECAR} already, so it takes no new file: "
            "upload the batch under a new batchId"
        )
    # A file removed from local_dir after an upload cut short is still in the bucket, and upload
    # credentials cannot delete it, so the sidecar would index it
    removed = sorted(existing.keys() - set(keys.values()))
    if sidecar_key not in existing and removed:
        raise ValueError(
            f"{url} holds files that {local_dir} does not, which its "
            f"{SIDECAR} would index: {', '.join(removed)}. Upload the batch under a new batchId"
        )
    # A file in the bucket never changes, so a local file changed since it went up would leave the
    # bucket's copy, which the sidecar indexes. Upload credentials read no object, so the listing's
    # ETag stands for its content
    changed = sorted(k for path, k in keys.items() if k in existing and existing[k] != _etag(path))
    if changed:
        raise ValueError(
            f"{', '.join(changed)} differ from the files in {local_dir}, and uploads never "
            "replace a file: upload the batch under a new batchId"
        )


def _part_size(path: Path) -> int:
    """The size of each part of path, which goes up in parts: larger for a very large file."""
    return max(PART_SIZE, -(-path.stat().st_size // MAX_PARTS))


def _etag(path: Path) -> str:
    """
    The ETag S3 gives path uploaded as _create uploads it to the bucket, whose encryption is SSE-S3:
    its MD5, or for a file in parts the MD5 of its parts' MD5s and their number.
    """
    with path.open("rb") as f:
        if path.stat().st_size <= PART_SIZE:
            return hashlib.file_digest(f, "md5").hexdigest()
        digests = [hashlib.md5(c).digest() for c in iter(lambda: f.read(_part_size(path)), b"")]
    return f"{hashlib.md5(b''.join(digests)).hexdigest()}-{len(digests)}"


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
    size = _part_size(path)
    # A multipart object's ETag is not its MD5, so the sync pipeline takes it from content-md5
    # rather than read the whole object
    with path.open("rb") as f:
        md5 = base64.b64encode(hashlib.file_digest(f, "md5").digest()).decode()
    upload_id = s3.create_multipart_upload(
        Bucket=bucket, Key=key, ACL=ACL, Metadata={"content-md5": md5}
    )["UploadId"]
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
    parser.add_argument(
        "--endpoint",
        default="https://repo-prod.prod.sagebase.org",
        help="the Synapse stack's base URL",
    )
    parser.add_argument("local_dir", help="the directory to upload")
    parser.add_argument("prefix", help="the batch location in the bucket: <sourceId>/<batchId>")
    args = parser.parse_args()

    syn = synapseclient.Synapse(
        repoEndpoint=f"{args.endpoint}/repo/v1",
        authEndpoint=f"{args.endpoint}/auth/v1",
        fileHandleEndpoint=f"{args.endpoint}/file/v1",
    )
    # An exported SYNAPSE_AUTH_TOKEN wins: synapseclient would otherwise use ~/.synapseConfig
    syn.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
    print(f"uploaded the batch to {contribute(syn, args.sts_folder, args.local_dir, args.prefix)}")


if __name__ == "__main__":
    main()
