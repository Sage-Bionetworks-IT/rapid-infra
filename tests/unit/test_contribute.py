"""tools/contribute.py: a directory uploaded to a provider bucket with STS credentials."""

import hashlib
import sys
from pathlib import Path

import pytest
import yaml
from botocore.exceptions import ClientError

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import contribute  # noqa: E402
import contribute_mock_data  # noqa: E402

TOKEN = {
    "accessKeyId": "AK",
    "secretAccessKey": "secret",
    "sessionToken": "session",
    "bucket": "provider-a",
}
SYN = object()
# Synapse's STS credentials require it on every write
STS_ACL = "bucket-owner-full-control"


def client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeS3:
    """
    A provider bucket as upload credentials see it: an object is created only with
    If-None-Match: * (DenyStsOverwrite), and S3 answers 412 where the key exists, or 409 to a
    write that conflicts with another in flight.
    """

    def __init__(self):
        self.objects = {}  # key → bytes
        self.etags = {}  # key → the ETag of a file uploaded in parts; others' is their MD5
        self.uploads = []  # (bucket, key, the write's settings), in order
        self.parts = {}  # upload ID → {part number: bytes}
        self.aborted = []
        self.metadata = {}  # key → the metadata of its multipart upload
        self.conflicts = 0  # the number of writes to answer 409

    def _create(self, operation, bucket, key, body, acl, if_none_match):
        if acl != STS_ACL or if_none_match is None:
            raise client_error("AccessDenied", operation)
        if self.conflicts:
            self.conflicts -= 1
            raise client_error("ConditionalRequestConflict", operation)
        if if_none_match == "*" and key in self.objects:
            raise client_error("PreconditionFailed", operation)
        self.objects[key] = body
        self.uploads.append((bucket, key, {"operation": operation, "ACL": acl}))

    def put_object(self, Bucket, Key, Body, ACL=None, IfNoneMatch=None):
        body = Body if isinstance(Body, bytes) else Body.read()
        self._create("PutObject", Bucket, Key, body, ACL, IfNoneMatch)

    def create_multipart_upload(self, Bucket, Key, ACL=None, Metadata=None):
        upload_id = f"upload-{len(self.parts) + 1}"
        self.parts[upload_id] = {"ACL": ACL}
        self.metadata[Key] = Metadata
        return {"UploadId": upload_id}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):
        self.parts[UploadId][PartNumber] = Body
        return {"ETag": f"etag-{PartNumber}"}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload, IfNoneMatch=None):
        parts = [self.parts[UploadId][p["PartNumber"]] for p in MultipartUpload["Parts"]]
        body = b"".join(parts)
        self._create(
            "CompleteMultipartUpload", Bucket, Key, body, self.parts[UploadId]["ACL"], IfNoneMatch
        )
        digests = b"".join(hashlib.md5(part).digest() for part in parts)
        self.etags[Key] = f"{hashlib.md5(digests).hexdigest()}-{len(parts)}"

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.aborted.append(Key)

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        objects, etags = self.objects, self.etags

        class Paginator:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in objects if k.startswith(Prefix))
                contents = [
                    {"Key": k, "ETag": f'"{etags.get(k) or hashlib.md5(objects[k]).hexdigest()}"'}
                    for k in keys
                ]
                yield {"Contents": contents} if keys else {}

        return Paginator()


@pytest.fixture
def s3(monkeypatch):
    s3 = FakeS3()

    class FakeFolder:
        def __init__(self, id):
            assert id == "syn123"

        def get_sts_storage_token(self, permission, output_format, synapse_client):
            assert permission == "read_write" and synapse_client is SYN
            return TOKEN

    monkeypatch.setattr(contribute, "Folder", FakeFolder)
    monkeypatch.setattr(contribute.boto3, "client", lambda *a, **kw: s3)
    return s3


@pytest.fixture
def no_credentials(monkeypatch):
    """Fails the test if contribute() asks Synapse for upload credentials."""
    monkeypatch.setattr(contribute, "Folder", lambda id: pytest.fail("got upload credentials"))


@pytest.fixture
def batch(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "nested" / "b.txt").write_text("b")
    # Smaller than any part size a test sets, so it always goes up in one write
    (tmp_path / "_sidecar.json").write_text("{}")
    return tmp_path


def test_uploads_every_file_at_its_relative_path_under_the_batch_location_the_sidecar_last(
    s3, batch
):
    (batch / "z.txt").write_text("z")
    url = contribute.contribute(SYN, "syn123", batch, "/src-1/batch1/")
    assert url == "s3://provider-a/src-1/batch1/"
    assert [key for _, key, _ in s3.uploads] == [
        "src-1/batch1/a.txt",
        "src-1/batch1/nested/b.txt",
        "src-1/batch1/z.txt",
        "src-1/batch1/_sidecar.json",
    ]
    assert s3.objects["src-1/batch1/_sidecar.json"] == b"{}"
    assert {(bucket, write["ACL"]) for bucket, _, write in s3.uploads} == {("provider-a", STS_ACL)}


def test_leaves_out_hidden_files(s3, batch):
    (batch / ".DS_Store").write_text("x")
    (batch / "nested" / ".hidden").mkdir()
    (batch / "nested" / ".hidden" / "c.txt").write_text("c")
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    assert [key for _, key, _ in s3.uploads] == [
        "src-1/batch1/a.txt",
        "src-1/batch1/nested/b.txt",
        "src-1/batch1/_sidecar.json",
    ]


def test_a_missing_folder_fails_before_any_credentials(no_credentials, tmp_path):
    with pytest.raises(ValueError, match="is not a folder"):
        contribute.contribute(SYN, "syn123", tmp_path / "missing", "src-1/batch1")


def test_a_folder_without_a_sidecar_fails_before_any_credentials(no_credentials, batch):
    (batch / "_sidecar.json").unlink()
    with pytest.raises(ValueError, match="has no _sidecar.json"):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")


@pytest.mark.parametrize("body", ["[]", "not json"])
def test_a_sidecar_that_is_not_a_json_object_fails_before_any_credentials(
    no_credentials, batch, body
):
    (batch / "_sidecar.json").write_text(body)
    with pytest.raises(ValueError):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")


def test_a_file_named_owner_txt_fails_the_batch_before_any_credentials(no_credentials, batch):
    (batch / "nested" / "owner.txt").write_text("someone")
    (batch / "study_owner.txt").write_text("a name that only ends in owner.txt")
    with pytest.raises(ValueError, match="refuses any upload named owner.txt") as raised:
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    assert "nested/owner.txt" in str(raised.value)
    assert "study_owner.txt" not in str(raised.value)


def test_a_sidecar_in_a_subfolder_fails_the_batch_before_any_credentials(no_credentials, batch):
    # It would start a run of nested/ before the rest of the batch is up
    (batch / "nested" / "_sidecar.json").write_text("{}")
    with pytest.raises(ValueError, match="rename .*nested/_sidecar.json"):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")


def test_the_mock_data_goes_to_the_dev_project_its_service_account_made():
    project = yaml.safe_load((ROOT / "config/synapse/dev.yaml").read_text())["projects"][0]
    [bucket] = yaml.safe_load((ROOT / "config/aws/dev.yaml").read_text())["BUCKETS"]
    assert contribute_mock_data.PROJECT == project["name"]
    assert contribute_mock_data.SERVICE_ACCOUNT == bucket["service_account_id"]


def test_the_batch_location_must_not_be_the_bucket_root(s3, batch):
    with pytest.raises(ValueError, match="must not be the bucket root"):
        contribute.contribute(SYN, "syn123", batch, "/")
    assert s3.uploads == []


def test_a_batch_location_with_an_empty_path_segment_fails_before_any_credentials(
    no_credentials, batch
):
    # The sync pipeline indexes no file under src-1//batch1
    with pytest.raises(ValueError, match="empty path segment"):
        contribute.contribute(SYN, "syn123", batch, "src-1//batch1")


def test_run_again_it_skips_the_files_in_the_bucket(s3, batch, capsys):
    s3.objects["src-1/batch1/a.txt"] = b"a"  # as an upload cut short left it
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")

    assert [key for _, key, _ in s3.uploads] == [
        "src-1/batch1/nested/b.txt",
        "src-1/batch1/_sidecar.json",
    ]
    assert (
        "skipped s3://provider-a/src-1/batch1/a.txt: it is in the bucket" in capsys.readouterr().out
    )


def test_a_new_file_for_a_batch_whose_sidecar_is_in_the_bucket_fails_before_any_upload(s3, batch):
    for name in ("a.txt", "nested/b.txt", "_sidecar.json"):
        s3.objects[f"src-1/batch1/{name}"] = (batch / name).read_bytes()
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    (batch / "c.txt").write_text("c, never indexed")
    with pytest.raises(ValueError, match="has its _sidecar.json already"):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    assert s3.uploads == []


def test_a_file_changed_locally_after_an_upload_cut_short_fails_before_the_sidecar(s3, batch):
    # The bucket's copy never changes, and the sidecar would index it
    s3.objects["src-1/batch1/a.txt"] = b"a, before its correction"
    with pytest.raises(ValueError, match="src-1/batch1/a.txt differ"):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    assert s3.uploads == []


def test_a_file_removed_locally_after_an_upload_cut_short_fails_before_the_sidecar(s3, batch):
    # Upload credentials cannot delete it, so the sidecar would index it
    s3.objects["src-1/batch1/removed.txt"] = b"uploaded, then removed from the folder"
    with pytest.raises(ValueError, match="src-1/batch1/removed.txt"):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    assert s3.uploads == []


def test_a_large_file_goes_up_in_parts_and_is_created_only_where_none_is(s3, batch, monkeypatch):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")

    assert s3.objects["src-1/batch1/large.bin"] == b"0123456789"
    (parts,) = [p for p in s3.parts.values() if len(p) > 1]
    assert parts == {"ACL": STS_ACL, 1: b"0123", 2: b"4567", 3: b"89"}
    (write,) = [w for _, key, w in s3.uploads if key == "src-1/batch1/large.bin"]
    assert write["operation"] == "CompleteMultipartUpload"
    # Its ETag is not its MD5, so the sync pipeline reads its content-md5 instead
    assert s3.metadata["src-1/batch1/large.bin"] == {"content-md5": "eB5eJF1ptWaXm4bijSPyxw=="}


def test_a_large_file_in_the_bucket_is_skipped_before_any_part_is_sent(s3, batch, monkeypatch):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    # As an upload cut short before the sidecar left it: its ETag is that of its 3 parts
    s3.objects["src-1/batch1/large.bin"] = b"0123456789"
    digests = b"".join(hashlib.md5(p).digest() for p in (b"0123", b"4567", b"89"))
    s3.etags["src-1/batch1/large.bin"] = f"{hashlib.md5(digests).hexdigest()}-3"
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")

    assert s3.parts == {}
    assert "src-1/batch1/_sidecar.json" in s3.objects


def test_a_large_file_uploaded_meanwhile_by_another_is_skipped_and_its_parts_abandoned(
    s3, batch, monkeypatch
):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    create = s3.create_multipart_upload

    def created_meanwhile(Bucket, Key, **settings):
        s3.objects[Key] = b"another upload's"
        return create(Bucket, Key, **settings)

    s3.create_multipart_upload = created_meanwhile
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")

    assert s3.objects["src-1/batch1/large.bin"] == b"another upload's"
    assert s3.aborted == ["src-1/batch1/large.bin"]


def test_a_write_that_conflicts_with_another_is_tried_again(s3, batch):
    s3.conflicts = 1
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    assert s3.objects["src-1/batch1/a.txt"] == b"a"


def test_a_write_that_conflicts_on_every_attempt_fails_before_the_sidecar_goes_up(s3, batch):
    s3.conflicts = contribute.ATTEMPTS
    with pytest.raises(ClientError, match="ConditionalRequestConflict"):
        contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    # The batch is not indexed while a file is missing
    assert "src-1/batch1/_sidecar.json" not in s3.objects


def test_a_file_too_large_for_its_parts_gets_larger_parts(s3, batch, monkeypatch):
    # S3 takes at most MAX_PARTS parts
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    monkeypatch.setattr(contribute, "MAX_PARTS", 2)
    (batch / "large.bin").write_bytes(b"0123456789")
    contribute.contribute(SYN, "syn123", batch, "src-1/batch1")
    (parts,) = [p for p in s3.parts.values() if len(p) > 1]
    assert parts == {"ACL": STS_ACL, 1: b"01234", 2: b"56789"}


@pytest.mark.parametrize("token", ["a-pat", None], ids=["exported", "not set: ~/.synapseConfig"])
def test_logs_in_with_an_exported_token_before_the_config_file(monkeypatch, token):
    logins, calls = [], []

    class LoggingIn:
        def __init__(self, **endpoints):
            # The Synapse stack --endpoint names: prod by default
            assert endpoints["repoEndpoint"] == "https://repo-prod.prod.sagebase.org/repo/v1"

        def login(self, **kwargs):
            logins.append(kwargs)

    monkeypatch.setattr(contribute.synapseclient, "Synapse", LoggingIn)
    monkeypatch.setattr(contribute, "contribute", lambda *args: calls.append(args[1:]) or "url")
    monkeypatch.setattr(
        sys, "argv", ["contribute.py", "--sts-folder", "syn1", "./batch", "src-1/batch1"]
    )
    if token:
        monkeypatch.setenv("SYNAPSE_AUTH_TOKEN", token)
    else:
        monkeypatch.delenv("SYNAPSE_AUTH_TOKEN", raising=False)

    contribute.main()

    assert logins == [{"authToken": token}]
    assert calls == [("syn1", "./batch", "src-1/batch1")]
