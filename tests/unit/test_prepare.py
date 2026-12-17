import io
import json

import pytest

import prepare


class FakeS3:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise self.exceptions.NoSuchKey(Key)
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


class FakeSSM:
    class exceptions:
        class ParameterNotFound(Exception):
            pass

    def __init__(self, parameters):
        self.parameters = parameters

    def get_parameter(self, Name):
        if Name not in self.parameters:
            raise self.exceptions.ParameterNotFound(Name)
        return {"Parameter": {"Name": Name, "Value": self.parameters[Name]}}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SIDECAR_FILENAME", "sidecar.json")
    monkeypatch.setenv("BUCKET_PARAMETERS", "/rapid-test-sync/buckets")
    value = json.dumps({"project_name": "RAPID A", "pat_secret": "rapid-test-synapse-pat-3"})
    monkeypatch.setattr(prepare, "ssm", FakeSSM({"/rapid-test-sync/buckets/provider-a": value}))


def _event(key, bucket="provider-a"):
    return {"bucket": {"name": bucket}, "object": {"key": key}}


def test_valid_sidecar(monkeypatch):
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "batch1/sidecar.json"): b"{}"}))
    assert prepare.handler(_event("batch1/sidecar.json"), None) == {
        "bucket": "provider-a",
        "prefix": "batch1/",
        "sidecar_key": "batch1/sidecar.json",
        "project_name": "RAPID A",
        "pat_secret": "rapid-test-synapse-pat-3",
    }


def test_project_and_service_account_come_from_config_not_sidecar(monkeypatch):
    body = json.dumps(
        {"synapse_project_name": "Someone else's project", "pat_secret": "another account's"}
    ).encode()
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "b/sidecar.json"): body}))
    result = prepare.handler(_event("b/sidecar.json"), None)
    assert result["project_name"] == "RAPID A"
    assert result["pat_secret"] == "rapid-test-synapse-pat-3"


def test_url_encoded_key_falls_back_to_decoded(monkeypatch):
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "my batch/sidecar.json"): b"{}"}))
    result = prepare.handler(_event("my+batch/sidecar.json"), None)
    assert result["prefix"] == "my batch/"
    assert result["sidecar_key"] == "my batch/sidecar.json"


@pytest.mark.parametrize(
    "event, message",
    [
        (_event("b/sidecar.json", bucket="unknown"), "no Synapse project"),
        (_event("sidecar.json"), "inside a folder"),
        (_event("b/other.json"), "inside a folder"),
    ],
)
def test_rejected_events(monkeypatch, event, message):
    monkeypatch.setattr(prepare, "s3", FakeS3({}))
    with pytest.raises(prepare.InvalidSidecarError, match=message):
        prepare.handler(event, None)


@pytest.mark.parametrize(
    "event_key", ["a//b/sidecar.json", "/b/sidecar.json", "a%2F%2Fb/sidecar.json"]
)
def test_a_sidecar_under_an_empty_path_segment_fails_its_run(monkeypatch, event_key):
    # Sync indexes no file under a//b, the encoded key's decoded folder too
    sidecars = {("provider-a", k): b"{}" for k in ("a//b/sidecar.json", "/b/sidecar.json")}
    monkeypatch.setattr(prepare, "s3", FakeS3(sidecars))
    with pytest.raises(prepare.InvalidSidecarError, match="empty path segment"):
        prepare.handler(_event(event_key), None)


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b"\xff\xfe"])
def test_invalid_sidecar_content(monkeypatch, body):
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "b/sidecar.json"): body}))
    with pytest.raises(prepare.InvalidSidecarError):
        prepare.handler(_event("b/sidecar.json"), None)
