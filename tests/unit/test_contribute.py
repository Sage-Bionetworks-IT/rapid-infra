import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import contribute  # noqa: E402

TOKEN = {
    "accessKeyId": "AK",
    "secretAccessKey": "secret",
    "sessionToken": "session",
    "bucket": "provider-a",
}


class FakeS3:
    def __init__(self):
        self.uploads = []

    def upload_file(self, path, bucket, key, ExtraArgs):
        self.uploads.append((bucket, key, ExtraArgs))

    def put_object(self, Bucket, Key, Body, **extra):
        self.uploads.append((Bucket, Key, {**extra, "Body": Body}))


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


def test_the_sidecar_is_one_put_object_and_the_other_files_are_not(s3, batch):
    contribute.contribute(None, "syn123", batch)
    assert s3.uploads[-1][2]["Body"] == (batch / "batch1_sidecar.json").read_bytes()
    assert all("Body" not in extra for _, _, extra in s3.uploads[:-1])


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
