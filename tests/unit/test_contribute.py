import json
import sys
from pathlib import Path

import pytest

from tests.unit.fakes import client_error

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import contribute  # noqa: E402

TOKEN = {
    "accessKeyId": "AK",
    "secretAccessKey": "secret",
    "sessionToken": "session",
    "bucket": "provider-a",
}


class FakeS3:
    """
    A provider bucket as upload credentials see it: an object is created only with
    If-None-Match: * (DenyStsOverwrite), except a sidecar, and S3 answers 412 where the key
    exists, or 409 to a write that conflicts with another in flight.
    """

    def __init__(self):
        self.objects = {}  # key → bytes
        self.uploads = []  # (bucket, key, the write's settings), in order
        self.parts = {}  # upload ID → {part number: bytes}
        self.aborted = []
        self.conflicts = 0  # the number of writes to answer 409

    def _create(self, operation, bucket, key, body, acl, if_none_match):
        if acl != contribute.ACL or (if_none_match is None and not key.endswith("_sidecar.json")):
            raise client_error("AccessDenied", operation)
        if self.conflicts:
            self.conflicts -= 1
            raise client_error("ConditionalRequestConflict", operation)
        if if_none_match == "*" and key in self.objects:
            raise client_error("PreconditionFailed", operation)
        self.objects[key] = body
        self.uploads.append((bucket, key, {"operation": operation, "ACL": acl}))

    def put_object(self, Bucket, Key, Body, ACL=None, IfNoneMatch=None, ContentType=None):
        body = Body if isinstance(Body, bytes) else Body.read()
        self._create("PutObject", Bucket, Key, body, ACL, IfNoneMatch)
        self.uploads[-1][2]["ContentType"] = ContentType

    def create_multipart_upload(self, Bucket, Key, ACL=None):
        upload_id = f"upload-{len(self.parts) + 1}"
        self.parts[upload_id] = {"ACL": ACL}
        return {"UploadId": upload_id}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):
        self.parts[UploadId][PartNumber] = Body
        return {"ETag": f"etag-{PartNumber}"}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload, IfNoneMatch=None):
        parts = self.parts[UploadId]
        body = b"".join(parts[p["PartNumber"]] for p in MultipartUpload["Parts"])
        self._create("CompleteMultipartUpload", Bucket, Key, body, parts["ACL"], IfNoneMatch)

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.aborted.append(Key)


@pytest.fixture
def s3(monkeypatch):
    s3, folders = FakeS3(), []

    class FakeFolder:
        def __init__(self, id):
            folders.append(id)

        def get_sts_storage_token(self, permission, output_format, synapse_client):
            assert permission == "read_write"
            return TOKEN

    monkeypatch.setattr(contribute, "Folder", FakeFolder)
    monkeypatch.setattr(contribute.boto3, "client", lambda *a, **kw: s3)
    s3.folders = folders
    return s3


URL = "s3://provider-a/src-1/batch1/"


def _sidecar(**fields):
    return json.dumps({"name": "batch", "url": URL, **fields})


@pytest.fixture
def batch(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "nested" / "b.txt").write_text("b")
    (tmp_path / "batch1_sidecar.json").write_text(_sidecar())
    return tmp_path


def test_uploads_every_file_then_the_sidecar_last_under_its_name(s3, batch):
    url = contribute.contribute(None, "syn123", batch)
    assert s3.folders == ["syn123"]
    assert [key for _, key, _ in s3.uploads] == [
        "src-1/batch1/a.txt",
        "src-1/batch1/nested/b.txt",
        "src-1/batch1/batch1_sidecar.json",
    ]
    assert all(b == "provider-a" and x["ACL"] == contribute.ACL for b, _, x in s3.uploads)
    assert s3.uploads[-1][2]["ContentType"] == "application/json"
    assert url == URL


def test_leaves_out_what_the_rddc_generator_does_not_describe(s3, batch):
    # rddc-sidecar confirm keeps the sidecar's earlier text beside it; a Mac writes .DS_Store
    (batch / "batch1_sidecar.json.bak").write_text(_sidecar())
    (batch / ".DS_Store").write_text("x")
    (batch / "nested" / ".hidden").mkdir()
    (batch / "nested" / ".hidden" / "c.txt").write_text("c")
    contribute.contribute(None, "syn123", batch)
    assert [key for _, key, _ in s3.uploads] == [
        "src-1/batch1/a.txt",
        "src-1/batch1/nested/b.txt",
        "src-1/batch1/batch1_sidecar.json",
    ]


def test_each_file_and_the_sidecar_arrive_with_their_bytes(s3, batch):
    contribute.contribute(None, "syn123", batch)
    assert s3.objects == {
        "src-1/batch1/a.txt": b"a",
        "src-1/batch1/nested/b.txt": b"b",
        "src-1/batch1/batch1_sidecar.json": (batch / "batch1_sidecar.json").read_bytes(),
    }


def test_run_again_it_skips_the_files_in_the_bucket_and_sends_the_same_sidecar(s3, batch, capsys):
    # The contributor runs the command again after a failure: what is in the bucket stays, and
    # the same sidecar resumes the batch
    s3.objects["src-1/batch1/a.txt"] = b"a, as uploaded earlier"
    contribute.contribute(None, "syn123", batch)

    assert s3.objects["src-1/batch1/a.txt"] == b"a, as uploaded earlier"
    assert [key for _, key, _ in s3.uploads] == [
        "src-1/batch1/nested/b.txt",
        "src-1/batch1/batch1_sidecar.json",
    ]
    assert (
        "skipped s3://provider-a/src-1/batch1/a.txt: it is in the bucket" in capsys.readouterr().out
    )


def test_a_large_file_goes_up_in_parts_and_is_created_only_where_none_is(s3, batch, monkeypatch):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    contribute.contribute(None, "syn123", batch)

    assert s3.objects["src-1/batch1/large.bin"] == b"0123456789"
    (parts,) = [p for p in s3.parts.values() if len(p) > 1]
    assert parts == {"ACL": contribute.ACL, 1: b"0123", 2: b"4567", 3: b"89"}
    (write,) = [w for _, key, w in s3.uploads if key == "src-1/batch1/large.bin"]
    assert write["operation"] == "CompleteMultipartUpload"


def test_a_large_file_in_the_bucket_is_skipped_and_its_parts_abandoned(s3, batch, monkeypatch):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    s3.objects["src-1/batch1/large.bin"] = b"earlier"
    contribute.contribute(None, "syn123", batch)

    assert s3.objects["src-1/batch1/large.bin"] == b"earlier"
    assert s3.aborted == ["src-1/batch1/large.bin"]


def test_a_write_that_conflicts_with_another_is_tried_again(s3, batch):
    s3.conflicts = 1
    contribute.contribute(None, "syn123", batch)
    assert s3.objects["src-1/batch1/a.txt"] == b"a"


@pytest.mark.parametrize(
    "sidecars, found",
    [
        ([], "none"),
        (["one_sidecar.json", "two_sidecar.json"], "one_sidecar.json, two_sidecar.json"),
        (["nested/x_sidecar.json"], "nested/x_sidecar.json"),
        (["sidecar.json"], "none"),
    ],
)
def test_needs_exactly_one_sidecar_at_the_top(s3, batch, sidecars, found):
    (batch / "batch1_sidecar.json").unlink()
    for name in sidecars:
        (batch / name).write_text(_sidecar())
    with pytest.raises(ValueError, match=f"exactly one \\*_sidecar.json.*found: {found}$"):
        contribute.contribute(None, "syn123", batch)
    assert s3.folders == [] and s3.uploads == []


def test_sidecar_must_be_a_json_object(s3, batch):
    (batch / "batch1_sidecar.json").write_text("[]")
    with pytest.raises(ValueError, match="JSON object"):
        contribute.contribute(None, "syn123", batch)
    assert s3.uploads == []


@pytest.mark.parametrize(
    "url",
    [
        None,
        "s3://provider-a/",  # the bucket root
        "s3://provider-a/src-1/batch1",  # no trailing slash
        "https://provider-a.s3.amazonaws.com/src-1/batch1/",
    ],
)
def test_url_must_be_an_s3_folder(s3, batch, url):
    (batch / "batch1_sidecar.json").write_text(_sidecar(url=url))
    with pytest.raises(ValueError, match="url must be"):
        contribute.contribute(None, "syn123", batch)
    assert s3.folders == [] and s3.uploads == []


def test_url_bucket_must_be_the_sts_tokens(s3, batch):
    (batch / "batch1_sidecar.json").write_text(_sidecar(url="s3://provider-b/src-1/batch1/"))
    with pytest.raises(ValueError, match="bucket provider-b.*credentials for provider-a"):
        contribute.contribute(None, "syn123", batch)
    assert s3.uploads == []


@pytest.mark.parametrize("token", ["a-pat", None], ids=["exported", "not set: ~/.synapseConfig"])
def test_logs_in_with_an_exported_token_before_the_config_file(monkeypatch, token):
    logins = []

    class FakeSynapse:
        def login(self, **kwargs):
            logins.append(kwargs)

    monkeypatch.setattr(contribute.synapseclient, "Synapse", FakeSynapse)
    monkeypatch.setattr(contribute, "contribute", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["contribute.py", "--sts-folder", "syn1", "./batch"])
    if token:
        monkeypatch.setenv("SYNAPSE_AUTH_TOKEN", token)
    else:
        monkeypatch.delenv("SYNAPSE_AUTH_TOKEN", raising=False)

    contribute.main()

    assert logins == [{"authToken": token}]
