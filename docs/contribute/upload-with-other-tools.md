# Uploading with other tools

[`contribute.py`][contribute-py] is one way to upload the data files.
Any S3 client works with the same [upload credentials][upload-credentials], as long as every write carries the two settings the bucket requires.
The sidecar still goes to Synapse: [`contribute.py`][contribute-py] then submits it, and skips every file already in the bucket.

**Before starting:** every row of the [preconditions](index.md#preconditions) holds, and the batch's local folder and sidecar are ready and validated, as steps 1 to 4 of [Sending a batch](send-a-batch.md) describe.

## What every write needs

| Setting | Without it | AWS CLI v2 | boto3 |
|---|---|---|---|
| The [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL | Synapse's STS session policy denies the write. | [`--acl bucket-owner-full-control`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html) | [`ACL="bucket-owner-full-control"`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html) |
| [`If-None-Match: *`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), so that S3 refuses a key that holds an object (`412 Precondition Failed`) | The bucket denies the write. | [`--no-overwrite`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html) | [`IfNoneMatch="*"`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) on [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html), or on [`complete_multipart_upload`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/complete_multipart_upload.html) for a file sent in parts |

[Storage and access](../how-it-works/access.md#what-the-bucket-allows-an-upload) explains why the bucket requires both settings.
Three details catch uploads out:

- **boto3's [`upload_file`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/upload_file.html)** cannot send [`If-None-Match`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), so use [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html) or a multipart upload.
- **AWS CLI v2's [`--no-overwrite`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html)** skips a key that already exists without saying so.
- **Hidden files**, such as `.DS_Store`, go up with a plain recursive upload. Each one is [`UNEXPECTED`](../reference/schemas.md#filestatus.unexpected) in every run of the batch, since [upload credentials][upload-credentials] cannot delete it. The commands below leave out every file or folder whose name starts with `.`, as [`contribute.py`](send-a-batch.md#what-contributepy-does) does.

## Upload the data files

Synapse issues the credentials from your project's [`sts`](../reference/glossary.md#sts-folder) folder, to anyone the folder's sharing gives [`edit_delete`](../reference/schemas.md#acl.edit_delete).
They last 12 hours and cover the whole bucket.
Write only inside the batch's folder, the one that the sidecar's [`url`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar) names, and leave the sidecar out.

=== "AWS CLI v2"

    1. Print the credentials with [`Folder.get_sts_storage_token`](https://python-docs.synapse.org/en/stable/reference/experimental/sync/folder/#synapseclient.models.Folder.get_sts_storage_token):

        ```python
        import os

        import synapseclient
        from synapseclient.models import Folder

        STS_FOLDER_ID = "syn9602621"  # your sts folder's Synapse ID (Your values, in Before you start)

        syn = synapseclient.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
        print(Folder(id=STS_FOLDER_ID).get_sts_storage_token(
            permission="read_write", output_format="shell", synapse_client=syn
        ))
        ```

    2. Run the `export` lines it prints, for the AWS access key, secret key and session token, in the shell where you run the AWS CLI.
    3. Upload the data files with [`aws s3 cp`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html):

        ```console
        BATCH=/tmp/fixtures/good  # your local batch folder, with _sidecar.json at its top
        DEST=s3://rapid-local-provider/example-source-local/local-08/  # your sidecar's url

        aws s3 cp "$BATCH" "$DEST" --recursive \
          --exclude "*_sidecar.json*" --exclude ".*" --exclude "*/.*" \
          --acl bucket-owner-full-control --no-overwrite
        ```

=== "boto3"

    The script gets the credentials with [`Folder.get_sts_storage_token`](https://python-docs.synapse.org/en/stable/reference/experimental/sync/folder/#synapseclient.models.Folder.get_sts_storage_token).
    It uploads each data file with [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html), or in parts if the file is larger than `PART_SIZE`, and skips a file already in the bucket:

    ```python
    import os
    from pathlib import Path

    import boto3
    import synapseclient
    from botocore.exceptions import ClientError
    from synapseclient.models import Folder

    STS_FOLDER_ID = "syn9602621"  # your sts folder's Synapse ID (Your values, in Before you start)
    BUCKET = "rapid-local-provider"  # your bucket's name
    FOLDER = "example-source-local/local-08/"  # the batch's folder in the bucket, <sourceId>/<batchId>/
    BATCH = Path("/tmp/fixtures/good")  # your local batch folder, with _sidecar.json at its top
    PART_SIZE = 64 * 1024 * 1024  # a file larger than this goes up in parts; no need to change it

    syn = synapseclient.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
    credentials = Folder(id=STS_FOLDER_ID).get_sts_storage_token(
        permission="read_write", output_format="boto", synapse_client=syn
    )
    s3 = boto3.client("s3", **credentials)


    def upload_in_parts(path, key):
        size = max(PART_SIZE, -(-path.stat().st_size // 10_000))  # S3 takes at most 10,000 parts
        upload_id = s3.create_multipart_upload(
            Bucket=BUCKET, Key=key, ACL="bucket-owner-full-control"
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


    for path in sorted(BATCH.rglob("*")):
        relative = path.relative_to(BATCH)
        if not path.is_file() or "_sidecar.json" in path.name:
            continue  # the sidecar goes to Synapse, not to the bucket
        if any(part.startswith(".") for part in relative.parts):
            continue  # a hidden file, such as .DS_Store, would be UNEXPECTED in every run
        key = FOLDER + relative.as_posix()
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

    A single [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html) takes at most 5 GB, so a file larger than `PART_SIZE` goes up in parts, as [`contribute.py`][contribute-py] does.
    Only [`complete_multipart_upload`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/complete_multipart_upload.html) takes `IfNoneMatch="*"`, so S3 refuses a file already in the bucket at the end of its upload, and the script then aborts the upload so that no parts are left behind.

## Submit the sidecar

Run [`contribute.py`][contribute-py] on the same local folder, with the options of [Upload and submit the batch](send-a-batch.md#upload-and-submit-the-batch).
It finds every data file in the bucket already, skips each one, and submits the sidecar to the [Upload Task](../reference/glossary.md#upload-task), which starts the run.

!!! warning "The sidecar goes last"
    The run checks the folder as it is when the run starts, so a file still uploading then is reported [`MISSING`](../reference/schemas.md#filestatus.missing).

## Next

[Watch the run](send-a-batch.md#watch-the-run), as for an upload with [`contribute.py`][contribute-py] alone.

[contribute-py]: https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py
[upload-credentials]: ../reference/glossary.md#upload-credentials
