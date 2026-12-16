# Uploading a batch

Synapse issues [upload credentials][upload-credentials] from your project's [`sts`](../reference/glossary.md#sts-folder) folder, through [`GET /entity/{id}/sts`](https://rest-docs.synapse.org/rest/GET/entity/id/sts.html), to anyone the folder's sharing gives [`edit_delete`](../reference/schemas.md#acl.edit_delete).
They last 12 hours and cover the whole bucket.
Any S3 client works with them, as long as every write carries the two settings the bucket requires.
The uploaded files stay objects in the bucket.

**Before starting:** every row of the [preconditions](index.md#preconditions) holds, and you have [your values](index.md#your-values).

## What every write needs

| Setting | Without it | AWS CLI v2 | boto3 |
|---|---|---|---|
| The [`bucket-owner-full-control`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/acl-overview.html#canned-acl) ACL | Synapse's STS session policy denies the write. | [`--acl bucket-owner-full-control`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html) | [`ACL="bucket-owner-full-control"`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html) |
| [`If-None-Match: *`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), so that S3 refuses a key that holds an object (`412 Precondition Failed`) | The bucket denies the write. | [`--no-overwrite`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html) | [`IfNoneMatch="*"`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) on [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html), or on [`complete_multipart_upload`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/complete_multipart_upload.html) for a file sent in parts |

[Storage and access](../how-it-works/access.md#what-the-bucket-allows-an-upload) explains why the bucket requires both settings.
Three details catch uploads out:

- **boto3's [`upload_file`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/upload_file.html)** cannot send [`If-None-Match`](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), so use [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html) or a multipart upload.
- **AWS CLI v2's [`--no-overwrite`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html)** skips a key that already exists without saying so.
- **Hidden files**, such as `.DS_Store`, go up with a plain recursive upload, and [upload credentials][upload-credentials] cannot delete one afterwards. The commands below leave out every file or folder whose name starts with `.`.

## What the bucket refuses

| An upload session that tries to | Gets |
|---|---|
| read or download any object | Access Denied (403) |
| delete any object | Access Denied (403) |
| write without `If-None-Match: *` | Access Denied (403) |
| write a key that holds an object already | `412 Precondition Failed` |
| write without the `bucket-owner-full-control` ACL | Access Denied (403), from Synapse's STS session policy |
| write or delete [`owner.txt`](../reference/glossary.md#owner-txt), at the root or under any prefix | Access Denied (403) |

## Upload the files

Write only inside the batch's folder, [`s3://<bucket>/<sourceId>/<batchId>/`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).

=== "contribute.py"

    [`tools/contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) gets the credentials and uploads every file of a local folder with both settings. It leaves out hidden files, skips a file already in the bucket, and sends a large file in parts.
    It stops before getting the credentials when the folder has no file to upload, or has a file named [`owner.txt`](../reference/glossary.md#owner-txt), which the bucket refuses from any upload.

    1. Download [`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) and [`requirements.txt`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/requirements.txt), then install what the script needs:

        ```shell
        pip install -r requirements.txt
        ```

    2. Upload the batch's local folder to the batch's folder in the bucket, with your token and the `sts` folder's Synapse ID:

        ```shell
        export SYNAPSE_AUTH_TOKEN=<personal access token>
        python contribute.py --sts-folder syn123 ./my-batch example-source/batch-01
        ```

        **Result:** the script prints `uploaded s3://<bucket>/<key>` for each file it sends, and `skipped s3://<bucket>/<key>` for each file already in the bucket.

=== "AWS CLI v2"

    1. Print the credentials with [`Folder.get_sts_storage_token`](https://python-docs.synapse.org/en/stable/reference/experimental/sync/folder/#synapseclient.models.Folder.get_sts_storage_token):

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
    3. Upload the files with [`aws s3 cp`](https://docs.aws.amazon.com/cli/latest/reference/s3/cp.html):

        ```console
        BATCH=./batch-01  # your local batch folder
        DEST=s3://rapid-dev-provider-example/example-source/batch-01/  # the batch's folder in the bucket

        aws s3 cp "$BATCH" "$DEST" --recursive \
          --exclude ".*" --exclude "*/.*" \
          --acl bucket-owner-full-control --no-overwrite
        ```

=== "boto3"

    The script gets the credentials with [`Folder.get_sts_storage_token`](https://python-docs.synapse.org/en/stable/reference/experimental/sync/folder/#synapseclient.models.Folder.get_sts_storage_token).
    It uploads each file with [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html), or in parts if the file is larger than `PART_SIZE`, and skips a file already in the bucket:

    ```python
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


    # The batch's files already in the bucket, skipped before any of their bytes are sent
    existing = {
        o["Key"]
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=FOLDER)
        for o in page.get("Contents", [])
    }
    for path in sorted(BATCH.rglob("*")):
        relative = path.relative_to(BATCH)
        if not path.is_file():
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue  # a hidden file, such as .DS_Store, which no upload session can delete
        key = FOLDER + relative.as_posix()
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

    A single [`put_object`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/put_object.html) takes at most 5 GB, so a file larger than `PART_SIZE` goes up in parts.
    Only [`complete_multipart_upload`](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/complete_multipart_upload.html) takes `IfNoneMatch="*"`, so S3 refuses a file that another upload creates meanwhile at the end of its upload, and the script then aborts the upload so that no parts are left behind.

**Running it again.** Each command skips a file already in the bucket, so an upload cut short, such as by the credentials' 12 hours, carries on where it stopped with new credentials.
[`contribute.py`](https://github.com/Sage-Bionetworks-IT/rapid-infra/blob/dev/tools/contribute.py) and the boto3 script list the batch's folder first, and send no byte of a file already there. A large file cut short goes up again from its first part.

[upload-credentials]: ../reference/glossary.md#upload-credentials
