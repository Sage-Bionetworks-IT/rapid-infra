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


SECRET_A = "arn:aws:secretsmanager:us-east-1:111111111111:secret:pipeline/synapse-pat/1234567"
SOURCES = {
    "provider-a": {
        "project_name": "RAPID A",
        "service_account_id": "1234567",
        "pat_secret_arn": SECRET_A,
    },
    "provider-b": {
        "project_name": "RAPID B",
        "service_account_id": "7654321",
        "pat_secret_arn": SECRET_A.replace("1234567", "7654321"),
    },
}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SIDECAR_FILENAME", "sidecar.json")


def _event(key, bucket="provider-a"):
    # The state machine's payload
    return {
        "detail": {"bucket": {"name": bucket}, "object": {"key": key}},
        "runId": "run-1",
        "executionArn": "arn:aws:states:us-east-1:111111111111:execution:sync:run-1",
        "sources": SOURCES,
    }


def test_valid_sidecar(monkeypatch):
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "batch1/sidecar.json"): b"{}"}))
    assert prepare.handler(_event("batch1/sidecar.json"), None) == {
        "bucket": "provider-a",
        "prefix": "batch1/",
        "sidecar_key": "batch1/sidecar.json",
        "project_name": "RAPID A",
        "pat_secret_arn": SECRET_A,
    }


def test_settings_are_the_events_buckets(monkeypatch):
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-b", "b/sidecar.json"): b"{}"}))
    result = prepare.handler(_event("b/sidecar.json", bucket="provider-b"), None)
    assert result["project_name"] == "RAPID B"
    assert result["pat_secret_arn"] == SOURCES["provider-b"]["pat_secret_arn"]


def test_project_comes_from_config_not_sidecar(monkeypatch):
    body = json.dumps({"synapse_project_name": "Someone else's project"}).encode()
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "b/sidecar.json"): body}))
    assert prepare.handler(_event("b/sidecar.json"), None)["project_name"] == "RAPID A"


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


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b"\xff\xfe"])
def test_invalid_sidecar_content(monkeypatch, body):
    monkeypatch.setattr(prepare, "s3", FakeS3({("provider-a", "b/sidecar.json"): body}))
    with pytest.raises(prepare.InvalidSidecarError):
        prepare.handler(_event("b/sidecar.json"), None)
