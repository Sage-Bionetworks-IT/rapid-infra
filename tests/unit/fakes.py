"""Stand-ins for the AWS clients the Lambda functions use."""

import hashlib
import io
import json

from botocore.exceptions import ClientError


def client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, "operation")


class FakeS3:
    """S3 buckets as {(bucket, key): bytes}, with conditional writes and ETags."""

    class exceptions:
        class NoSuchKey(ClientError):
            def __init__(self):
                super().__init__({"Error": {"Code": "NoSuchKey"}}, "GetObject")

    def __init__(self, objects=None):
        self.objects = dict(objects or {})

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise self.exceptions.NoSuchKey()
        body = self.objects[(Bucket, Key)]
        return {"Body": io.BytesIO(body), "ContentLength": len(body), "ETag": self._etag(body)}

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None, ContentType=None):
        held = self.objects.get((Bucket, Key))
        if IfNoneMatch and held is not None:
            raise client_error("PreconditionFailed")
        if IfMatch and held is None:
            raise client_error("NoSuchKey")
        if IfMatch and self._etag(held) != IfMatch:
            raise client_error("PreconditionFailed")
        self.objects[(Bucket, Key)] = Body if isinstance(Body, bytes) else Body.encode()

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)

    def list_objects_v2(self, Bucket, Prefix):
        return next(self.paginate(Bucket, Prefix))

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket, Prefix):
        yield {
            "Contents": [
                {"Key": key, "Size": len(body)}
                for (bucket, key), body in sorted(self.objects.items())
                if bucket == Bucket and key.startswith(Prefix)
            ]
        }

    def json(self, bucket, key):
        return json.loads(self.objects[(bucket, key)])

    @staticmethod
    def _etag(body: bytes) -> str:
        return f'"{hashlib.md5(body).hexdigest()}"'
