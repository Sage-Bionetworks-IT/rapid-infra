import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from synapseclient.core.exceptions import SynapseHTTPError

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
    If-None-Match: * (DenyStsOverwrite), and S3 answers 412 where the key exists, or 409 to a
    write that conflicts with another in flight.
    """

    def __init__(self):
        self.objects = {}  # key → bytes
        self.uploads = []  # (bucket, key, the write's settings), in order
        self.parts = {}  # upload ID → {part number: bytes}
        self.aborted = []
        self.conflicts = 0  # the number of writes to answer 409

    def _create(self, operation, bucket, key, body, acl, if_none_match):
        if acl != contribute.ACL or if_none_match is None:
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


RUN = {"runId": 7, "taskId": 42, "state": "PENDING", "batchId": "batch1"}
JOB = "/curation/task/42/submission/async"
SUBMISSION = "org.sagebionetworks.repo.model.curation.execution.TaskSubmissionRequest"


class FakeSynapse:
    """
    The logged-in client every Synapse call must be made with: each submission job it starts,
    and each read of the job, which answers the job's status (Synapse's 202) while it is
    processing, then its response, or raises its error. Calls take synapseclient's own headers.
    """

    def __init__(self):
        self.posts, self.gets = [], []
        self.processing, self.error = 1, None

    def restPOST(self, uri, body):
        self.posts.append((uri, json.loads(body)))
        return {"token": "job-1"}

    def restGET(self, uri):
        self.gets.append(uri)
        if self.processing:
            self.processing -= 1
            return {"jobState": "PROCESSING", "jobId": "job-1"}
        if self.error:
            raise self.error
        return {
            "concreteType": "org.sagebionetworks.repo.model.curation.execution."
            "TaskSubmissionResponse",
            "run": RUN,
        }


class FakeClock:
    """contribute's time: each sleep only adds to the seconds slept."""

    def __init__(self):
        self.slept = 0

    def sleep(self, seconds):
        self.slept += seconds


SYN = FakeSynapse()


@pytest.fixture
def clock(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(contribute, "time", clock)
    return clock


@pytest.fixture
def s3(monkeypatch, clock):
    s3, folders, submitted = FakeS3(), [], []
    SYN.__init__()

    class FakeFolder:
        def __init__(self, id):
            folders.append(id)

        def get_sts_storage_token(self, permission, output_format, synapse_client):
            assert permission == "read_write" and synapse_client is SYN
            return TOKEN

    async def fake_upload(syn, file_path, content_type, preview):
        """A file handle of the file, in Synapse's storage, named after it."""
        assert syn is SYN and (content_type, preview) == ("application/json", False)
        # What was uploaded to the bucket when the sidecar was
        uploaded = [key for _, key, _ in s3.uploads]
        path = Path(file_path)
        submitted.append((path.name, path.read_bytes(), uploaded))
        return f"fh{len(submitted)}"

    monkeypatch.setattr(contribute, "Folder", FakeFolder)
    monkeypatch.setattr(contribute, "multipart_upload_file_async", fake_upload)
    monkeypatch.setattr(contribute.boto3, "client", lambda *a, **kw: s3)
    s3.folders, s3.submitted = folders, submitted
    return s3


URL = "s3://provider-a/src-1/batch1/"


def _sidecar(**fields):
    return json.dumps({"name": "batch", "url": URL, "batchId": "batch1", **fields})


@pytest.fixture
def batch(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "nested" / "b.txt").write_text("b")
    (tmp_path / "batch1_sidecar.json").write_text(_sidecar())
    return tmp_path


def test_uploads_every_file_then_submits_the_sidecar_last_under_its_name(s3, batch):
    # call under test
    run = contribute.contribute(SYN, "syn123", 42, "v1", batch)

    assert s3.folders == ["syn123"]
    files = ["src-1/batch1/a.txt", "src-1/batch1/nested/b.txt"]
    assert [key for _, key, _ in s3.uploads] == files
    assert all(b == "provider-a" and x["ACL"] == contribute.ACL for b, _, x in s3.uploads)
    # The sidecar goes to Synapse as a file handle, after every file, never to S3
    ((name, _, uploaded),) = s3.submitted
    assert (name, uploaded) == ("batch1_sidecar.json", files)
    # Then the submission job names it, with the contributor's attestation, and its run is the
    # job's once it is done
    assert SYN.posts == [
        (
            f"{JOB}/start",
            {
                "concreteType": SUBMISSION,
                "sidecarFileHandleId": "fh1",
                "attestation": {"accepted": True, "textVersion": "v1"},
            },
        )
    ]
    assert SYN.gets == [f"{JOB}/get/job-1"] * 2
    assert run == RUN


def test_a_failed_submission_job_raises_synapses_error_and_reports_no_run(s3, batch, capsys):
    # Synapse answers a failed job's read with the job's error
    SYN.error = SynapseHTTPError(
        "400 Client Error: #/distribution/1: required key [contentUrl] not found",
        response=SimpleNamespace(status_code=400),
    )

    with pytest.raises(SynapseHTTPError, match="#/distribution/1"):
        # call under test
        contribute.contribute(SYN, "syn123", 42, "v1", batch)

    assert "submitted" not in capsys.readouterr().out


def test_a_submission_still_running_after_its_timeout_names_its_job_and_says_not_to_submit_again(
    s3, batch, clock, capsys
):
    SYN.processing = math.inf

    with pytest.raises(TimeoutError) as raised:
        # call under test
        contribute.contribute(SYN, "syn123", 42, "v1", batch)

    # An hour of polls, whatever each read takes
    assert clock.slept == contribute.SUBMISSION_TIMEOUT
    assert len(SYN.gets) == contribute.SUBMISSION_TIMEOUT // contribute.POLL_SECONDS
    assert "do not submit again" in str(raised.value)
    assert f"GET {JOB}/get/job-1" in str(raised.value)
    assert "submitted" not in capsys.readouterr().out


def test_leaves_out_what_the_rddc_generator_does_not_describe(s3, batch):
    # rddc-sidecar confirm keeps the sidecar's earlier text beside it; a Mac writes .DS_Store
    (batch / "batch1_sidecar.json.bak").write_text(_sidecar())
    (batch / ".DS_Store").write_text("x")
    (batch / "nested" / ".hidden").mkdir()
    (batch / "nested" / ".hidden" / "c.txt").write_text("c")
    contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert [key for _, key, _ in s3.uploads] == ["src-1/batch1/a.txt", "src-1/batch1/nested/b.txt"]
    assert [name for name, _, _ in s3.submitted] == ["batch1_sidecar.json"]


def test_each_file_and_the_sidecar_arrive_with_their_bytes(s3, batch):
    contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.objects == {"src-1/batch1/a.txt": b"a", "src-1/batch1/nested/b.txt": b"b"}
    assert [body for _, body, _ in s3.submitted] == [(batch / "batch1_sidecar.json").read_bytes()]


def test_run_again_it_skips_the_files_in_the_bucket_and_submits_the_same_sidecar(s3, batch, capsys):
    # The contributor runs the command again after a failure: what is in the bucket stays, and
    # the same sidecar resumes the batch
    s3.objects["src-1/batch1/a.txt"] = b"a, as uploaded earlier"
    contribute.contribute(SYN, "syn123", 42, "v1", batch)

    assert s3.objects["src-1/batch1/a.txt"] == b"a, as uploaded earlier"
    assert [key for _, key, _ in s3.uploads] == ["src-1/batch1/nested/b.txt"]
    assert [(n, b) for n, b, _ in s3.submitted] == [
        ("batch1_sidecar.json", (batch / "batch1_sidecar.json").read_bytes())
    ]
    assert (
        "skipped s3://provider-a/src-1/batch1/a.txt: it is in the bucket" in capsys.readouterr().out
    )


def test_a_large_file_goes_up_in_parts_and_is_created_only_where_none_is(s3, batch, monkeypatch):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    contribute.contribute(SYN, "syn123", 42, "v1", batch)

    assert s3.objects["src-1/batch1/large.bin"] == b"0123456789"
    (parts,) = [p for p in s3.parts.values() if len(p) > 1]
    assert parts == {"ACL": contribute.ACL, 1: b"0123", 2: b"4567", 3: b"89"}
    (write,) = [w for _, key, w in s3.uploads if key == "src-1/batch1/large.bin"]
    assert write["operation"] == "CompleteMultipartUpload"


def test_a_large_file_in_the_bucket_is_skipped_and_its_parts_abandoned(s3, batch, monkeypatch):
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    (batch / "large.bin").write_bytes(b"0123456789")
    s3.objects["src-1/batch1/large.bin"] = b"earlier"
    contribute.contribute(SYN, "syn123", 42, "v1", batch)

    assert s3.objects["src-1/batch1/large.bin"] == b"earlier"
    assert s3.aborted == ["src-1/batch1/large.bin"]


def test_a_write_that_conflicts_with_another_is_tried_again(s3, batch):
    s3.conflicts = 1
    contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.objects["src-1/batch1/a.txt"] == b"a"


def test_a_write_that_conflicts_on_every_attempt_fails(s3, batch):
    s3.conflicts = contribute.ATTEMPTS
    with pytest.raises(ClientError, match="ConditionalRequestConflict"):
        contribute.contribute(SYN, "syn123", 42, "v1", batch)


def test_a_file_too_large_for_its_parts_gets_larger_parts(s3, batch, monkeypatch):
    # S3 takes at most MAX_PARTS parts
    monkeypatch.setattr(contribute, "PART_SIZE", 4)
    monkeypatch.setattr(contribute, "MAX_PARTS", 2)
    (batch / "large.bin").write_bytes(b"0123456789")
    contribute.contribute(SYN, "syn123", 42, "v1", batch)
    (parts,) = [p for p in s3.parts.values() if len(p) > 1]
    assert parts == {"ACL": contribute.ACL, 1: b"01234", 2: b"56789"}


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
        contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.folders == [] and s3.uploads == [] and s3.submitted == []


def test_sidecar_must_be_a_json_object(s3, batch):
    (batch / "batch1_sidecar.json").write_text("[]")
    with pytest.raises(ValueError, match="JSON object"):
        contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.uploads == [] and s3.submitted == []


@pytest.mark.parametrize("batch_id", [None, 7, " "], ids=["none", "not a string", "blank"])
def test_sidecar_must_have_a_batch_id(s3, batch, batch_id):
    (batch / "batch1_sidecar.json").write_text(_sidecar(batchId=batch_id))
    with pytest.raises(ValueError, match="must have a string batchId"):
        # call under test
        contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.folders == [] and s3.uploads == [] and s3.submitted == []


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
        contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.folders == [] and s3.uploads == [] and s3.submitted == []


def test_url_bucket_must_be_the_sts_tokens(s3, batch):
    (batch / "batch1_sidecar.json").write_text(_sidecar(url="s3://provider-b/src-1/batch1/"))
    with pytest.raises(ValueError, match="bucket provider-b.*credentials for provider-a"):
        contribute.contribute(SYN, "syn123", 42, "v1", batch)
    assert s3.uploads == [] and s3.submitted == []


@pytest.mark.parametrize("token", ["a-pat", None], ids=["exported", "not set: ~/.synapseConfig"])
def test_logs_in_with_an_exported_token_before_the_config_file(monkeypatch, token):
    logins, calls = [], []

    class LoggingIn:
        def __init__(self, **endpoints):
            # The stack named, prod by default
            assert endpoints["repoEndpoint"] == "https://repo-prod.prod.sagebase.org/repo/v1"

        def login(self, **kwargs):
            logins.append(kwargs)

    monkeypatch.setattr(contribute.synapseclient, "Synapse", LoggingIn)
    monkeypatch.setattr(contribute, "contribute", lambda *args: calls.append(args[1:]))
    monkeypatch.setattr(
        sys,
        "argv",
        ["contribute.py", "--sts-folder", "syn1", "--task", "42", "--attest", "v1", "./batch"],
    )
    if token:
        monkeypatch.setenv("SYNAPSE_AUTH_TOKEN", token)
    else:
        monkeypatch.delenv("SYNAPSE_AUTH_TOKEN", raising=False)

    contribute.main()

    assert logins == [{"authToken": token}]
    assert calls == [("syn1", 42, "v1", "./batch")]
