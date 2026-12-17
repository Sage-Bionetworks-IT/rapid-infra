# Uploading a batch

Synapse issues [upload credentials][upload-credentials] from your project's [`sts`][sts] folder, through [`GET /entity/{id}/sts`](https://rest-docs.synapse.org/rest/GET/entity/id/sts.html), to anyone the folder's sharing settings give [`edit_delete`](../reference/schemas.md#acl.edit_delete).
The credentials last 12 hours and cover the whole bucket.
Any S3 client works with them, as long as every write carries the two settings the bucket requires, and the batch's [sidecar][sidecar] goes up last.
The sidecar's arrival indexes the batch into your project, at the same path as in the bucket.

**Before starting:** every row of the [preconditions](index.md#preconditions) holds, and you have [your values](index.md#your-values).

## What every write needs

| Setting | Without it | AWS CLI v2 | boto3 |
|---|---|---|---|
| The [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL | Synapse's STS session policy denies the write. | [`--acl bucket-owner-full-control`][cp] | [`ACL="bucket-owner-full-control"`][put_object] |
| [`If-None-Match: *`][conditional], so that S3 refuses a key that holds an object (`412 Precondition Failed`) | The bucket denies the write. | [`--no-overwrite`][cp] | [`IfNoneMatch="*"`][conditional] on [`put_object`][put_object], or on [`complete_multipart_upload`][complete] for a file sent in parts |

[Storage and access](../how-it-works/access.md#what-the-bucket-allows-an-upload) explains why the bucket requires both settings.
Three details catch uploads out:

- **boto3's [`upload_file`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/upload_file.html)** cannot send [`If-None-Match`][conditional], so use [`put_object`][put_object] or a multipart upload.
- **AWS CLI v2's [`--no-overwrite`][cp]** skips a key that already exists without saying so.
- **Hidden files**, such as `.DS_Store`, go up with a plain recursive upload, and [upload credentials][upload-credentials] cannot delete one afterwards. The commands below leave out every file or folder whose name starts with `.`.

## Write the sidecar last { #write-the-sidecar-last }

The sidecar is the file `<sourceId>/<batchId>/_sidecar.json`, named by [`SYNC.sidecar_filename`](../reference/schemas.md#awsconfig.sync.sidecar_filename).
Its arrival starts the [sync pipeline](../how-it-works/sync.md)'s run, which indexes every file under the batch's folder into the project.

- **Last.** The run lists the batch's folder when it starts, and the bucket refuses a second sidecar at the same key, so a file that goes up after the sidecar stays out of Synapse.
- **A JSON object.** The sidecar needs no fields: the project comes from config, never from the sidecar, so a sidecar cannot point a run at another project. A sidecar that is not a JSON object fails the run.
- **At the batch's root, once.** A sidecar at the bucket's root starts no run. A sidecar in a subfolder starts a run of its own for that subfolder, so a batch has one sidecar, at the root of its folder.
- **Never in Synapse.** The run indexes every file of the batch but its sidecars.

## What the bucket refuses

| An upload session that tries to | Gets |
|---|---|
| read or download any object | Access Denied (403) |
| delete any object | Access Denied (403) |
| write without `If-None-Match: *` | Access Denied (403) |
| write a key that holds an object already | `412 Precondition Failed` |
| write without the `bucket-owner-full-control` ACL | Access Denied (403), from Synapse's STS session policy |
| write or delete [`owner.txt`][owner-txt], at the root or under any prefix | Access Denied (403) |

Do not upload through the Synapse website into the [`sts`][sts] folder: Synapse would store those files at keys of its own choosing, outside any batch's folder.

## Upload the files

Write only inside the batch's folder, [`s3://<bucket>/<sourceId>/<batchId>/`][rddc-batch], and write its sidecar last.

=== "contribute.py"

    [`tools/contribute.py`][contribute.py] gets the credentials and uploads every file of a local folder with both settings, then the folder's `_sidecar.json`. It leaves out hidden files, skips a file already in the bucket, and sends a large file in parts.
    It stops before getting the credentials when the folder has no `_sidecar.json` holding a JSON object, or has a file named [`owner.txt`][owner-txt], which the bucket refuses from any upload.

    1. Download [`contribute.py`][contribute.py] and [`requirements.txt`][requirements], then install what the script needs:

        ```shell
        pip install -r requirements.txt
        ```

    2. Upload the batch's local folder to the batch's folder in the bucket, with your token and the `sts` folder's Synapse ID:

        ```shell
        export SYNAPSE_AUTH_TOKEN=<personal access token>
        python contribute.py --sts-folder syn123 ./batch-01 example-source/batch-01
        ```

        **Result:** the script prints `uploaded s3://<bucket>/<key>` for each file it sends, the sidecar last, and `skipped s3://<bucket>/<key>` for each file already in the bucket.

    Without `SYNAPSE_AUTH_TOKEN`, the script signs in with `~/.synapseConfig`. Its `--endpoint` option names another Synapse stack's base URL, such as `https://repo-prod.dev.sagebase.org`.

=== "boto3"

    The script gets the credentials with [`Folder.get_sts_storage_token`][get_sts].
    It uploads each file with [`put_object`][put_object], or in parts if the file is larger than `PART_SIZE`, skips a file already in the bucket, and uploads the sidecar last:

    ```python
    import base64
    import hashlib
    import os
    from pathlib import Path

    import boto3
    import synapseclient
    from botocore.exceptions import ClientError
    from synapseclient.models import Folder

    STS_FOLDER_ID = "syn123"  # your sts folder's Synapse ID (Your values, in Before you start)
    BUCKET = "rapid-dev-provider-example"  # your bucket's name
    FOLDER = "example-source/batch-01/"  # the batch's folder in the bucket, <sourceId>/<batchId>/
    BATCH = Path("./batch-01")  # your local batch folder
    SIDECAR = BATCH / "_sidecar.json"  # the batch's sidecar, which rddc-sidecar writes, uploaded last
    PART_SIZE = 64 * 1024 * 1024  # a file larger than this goes up in parts; no need to change it

    syn = synapseclient.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
    credentials = Folder(id=STS_FOLDER_ID).get_sts_storage_token(
        permission="read_write", output_format="boto", synapse_client=syn
    )
    s3 = boto3.client("s3", **credentials)


    def part_size(path):
        return max(PART_SIZE, -(-path.stat().st_size // 10_000))  # S3 takes at most 10,000 parts


    def etag(path):
        """The ETag S3 gives the file as this script uploads it: its MD5, or its parts' MD5s'."""
        with path.open("rb") as f:
            if path.stat().st_size <= PART_SIZE:
                return hashlib.file_digest(f, "md5").hexdigest()
            digests = [hashlib.md5(c).digest() for c in iter(lambda: f.read(part_size(path)), b"")]
        return f"{hashlib.md5(b''.join(digests)).hexdigest()}-{len(digests)}"


    def upload_in_parts(path, key):
        size = part_size(path)
        # The file's MD5, which the sync pipeline otherwise reads the whole object to compute
        with path.open("rb") as f:
            md5 = base64.b64encode(hashlib.file_digest(f, "md5").digest()).decode()
        upload_id = s3.create_multipart_upload(
            Bucket=BUCKET,
            Key=key,
            ACL="bucket-owner-full-control",
            Metadata={"content-md5": md5},
        )["UploadId"]
        try:
            parts = []
            with path.open("rb") as f:
                for number, chunk in enumerate(iter(lambda: f.read(size), b""), 1):
                    part = s3.upload_part(
                        Bucket=BUCKET, Key=key, UploadId=upload_id, PartNumber=number, Body=chunk
                    )
                    parts.append({"PartNumber": number, "ETag": part["ETag"]})
            s3.complete_multipart_upload(
                Bucket=BUCKET,
                Key=key,
                UploadId=upload_id,
                MultipartUpload={"Parts": parts},
                IfNoneMatch="*",
            )
        except BaseException:
            s3.abort_multipart_upload(Bucket=BUCKET, Key=key, UploadId=upload_id)
            raise


    # Every file but hidden ones, such as .DS_Store, which no upload session can delete; the
    # sidecar last
    paths = sorted(
        path
        for path in BATCH.rglob("*")
        if path.is_file()
        and path != SIDECAR
        and not any(part.startswith(".") for part in path.relative_to(BATCH).parts)
    ) + [SIDECAR]
    # Each _sidecar.json that arrives starts a run of its own folder
    if any(path.name == SIDECAR.name for path in paths[:-1]):
        raise SystemExit("Rename each _sidecar.json but the batch's own: each one starts a run")
    # The batch's files already in the bucket, with their ETags, skipped before any of their bytes
    # are sent
    existing = {
        o["Key"]: o["ETag"].strip('"')
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=FOLDER)
        for o in page.get("Contents", [])
    }
    keys = {path: FOLDER + path.relative_to(BATCH).as_posix() for path in paths}
    # A batch whose sidecar is in the bucket is indexed already: a file added to it is never indexed
    if keys[SIDECAR] in existing and not existing.keys() >= set(keys.values()):
        raise SystemExit(f"{FOLDER} has its sidecar already: upload the batch under a new batchId")
    # A file removed from BATCH after an upload cut short is still in the bucket: the sidecar
    # would index it
    if keys[SIDECAR] not in existing and existing.keys() - set(keys.values()):
        raise SystemExit(f"{FOLDER} holds files that {BATCH} does not: upload under a new batchId")
    # A file in the bucket never changes, and the sidecar would index the bucket's copy
    if any(key in existing and existing[key] != etag(path) for path, key in keys.items()):
        raise SystemExit(f"A file in {FOLDER} differs from {BATCH}'s: upload under a new batchId")
    for path, key in keys.items():
        if key in existing:
            print(f"skipped {path}: it is in the bucket")
            continue
        try:
            if path.stat().st_size > PART_SIZE:
                upload_in_parts(path, key)
                continue
            with path.open("rb") as f:
                s3.put_object(
                    Bucket=BUCKET,
                    Key=key,
                    Body=f,
                    ACL="bucket-owner-full-control",
                    IfNoneMatch="*",
                )
        except ClientError as e:
            if e.response["Error"]["Code"] != "PreconditionFailed":
                raise
            print(f"skipped {path}: it is in the bucket")
    ```

    A single [`put_object`][put_object] takes at most 5 GB, so a file larger than `PART_SIZE` goes up in parts, with its MD5 in its `content-md5` metadata: a file in parts has an ETag that is not its MD5.
    Only [`complete_multipart_upload`][complete] takes `IfNoneMatch="*"`, so S3 refuses a file that another upload creates meanwhile at the end of its upload, and the script then aborts the upload so that no parts are left behind.

=== "AWS CLI v2"

    1. Print the credentials with [`Folder.get_sts_storage_token`][get_sts]:

        ```python
        import os

        import synapseclient
        from synapseclient.models import Folder

        STS_FOLDER_ID = "syn123"  # your sts folder's Synapse ID (Your values, in Before you start)

        syn = synapseclient.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
        print(Folder(id=STS_FOLDER_ID).get_sts_storage_token(
            permission="read_write", output_format="shell", synapse_client=syn
        ))
        ```

    2. Run the `export` lines it prints, for the AWS access key, secret key and session token, in the shell where you run the AWS CLI.
    3. Upload every file but the sidecar with [`aws s3 cp`][cp], then the sidecar:

        ```console
        BATCH=./batch-01  # your local batch folder
        DEST=s3://rapid-dev-provider-example/example-source/batch-01/  # the batch's folder in the bucket

        ! find "$BATCH" -mindepth 2 -name _sidecar.json | grep . &&
        aws s3 cp "$BATCH" "$DEST" --recursive \
          --exclude ".*" --exclude "*/.*" --exclude _sidecar.json \
          --acl bucket-owner-full-control --no-overwrite &&
        aws s3 cp "$BATCH/_sidecar.json" "${DEST}_sidecar.json" \
          --acl bucket-owner-full-control --no-overwrite
        ```

        The `find` line stops before any upload when a subfolder holds a `_sidecar.json`, and prints its path: each `_sidecar.json` that arrives starts a run of its own folder.
        The first `aws s3 cp` exits with an error when a file fails to go up, and `&&` then leaves the sidecar out, so a batch is never indexed without a file. A file skipped as already in the bucket is no error.

**Running it again.** Each command skips a file already in the bucket, so an upload cut short, such as by the credentials' 12 hours, carries on where it stopped with new credentials, and uploads the sidecar once.
A batch whose sidecar is in the bucket takes no new file, since its run has indexed the batch already: [`contribute.py`][contribute.py] and the boto3 script refuse one before any upload, and new files go up as a new batch, under a new `batchId`.
A file removed from the local folder after an upload cut short stays in the bucket, since upload credentials delete nothing, and the sidecar would index it, as it would a file in the bucket that differs from its local file, which the bucket never replaces: [`contribute.py`][contribute.py] and the boto3 script refuse to go on, and the batch goes up under a new `batchId`.
They compare each file in the bucket with its local file by its ETag, since upload credentials read no object.
[`contribute.py`][contribute.py] and the boto3 script list the batch's folder first, and send no byte of a file already there. A large file cut short goes up again from its first part.

## After the upload

The sidecar's run indexes each file at `<sourceId>/<batchId>/…` in the project, as [The sync pipeline](../how-it-works/sync.md) describes.
The files appear in Synapse to everyone that [`project_acl`](../reference/schemas.md#project.project_acl) gives [`view`](../reference/schemas.md#acl.view) or more.
Access to the [`sts`][sts] folder alone shows no file of the project.

## Try it in `dev`

[`tools/contribute_mock_data.py`][mock] contributes a mock FHIR dataset to `dev`'s project, `RAPID dev provider examples`, with [`contribute.py`][contribute.py], under `<Synapse username>/<timestamp>/`, so that two runs never share a batch's folder:

```shell
export SYNAPSE_AUTH_TOKEN=<personal access token>
python tools/contribute_mock_data.py
```

The script needs the same access as any upload to the project: [`edit_delete`](../reference/schemas.md#acl.edit_delete) on its [`sts`][sts] folder, and [`view`](../reference/schemas.md#acl.view) on the project, where the script finds the folder.

[complete]: https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/complete_multipart_upload.html
[conditional]: https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html
[contribute.py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[cp]: https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html
[get_sts]: https://python-docs.synapse.org/en/stable/reference/experimental/sync/folder/#synapseclient.models.Folder.get_sts_storage_token
[mock]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute_mock_data.py
[owner-txt]: ../reference/glossary.md#owner-txt
[put_object]: https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html
[rddc-batch]: https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar
[requirements]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/requirements.txt
[sidecar]: ../reference/glossary.md#sidecar
[sts]: ../reference/glossary.md#sts-folder
[upload-credentials]: ../reference/glossary.md#upload-credentials
