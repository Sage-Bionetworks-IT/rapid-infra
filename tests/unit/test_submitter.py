import io
import json
from datetime import datetime

import pytest
from botocore.exceptions import ClientError

import submitter

SIDECAR = "src-01/b-01/_sidecar.json"
RECORD = f"submitters/provider-a/{SIDECAR}/req-7.json"
SESSION = "sts-7000001-syn7000002"
STS_ARN = f"arn:aws:sts::325565585839:assumed-role/SynapseTempCredentialsRole/{SESSION}"


class FakeS3:
    """The results bucket: key → bytes."""

    def __init__(self):
        self.objects = {}
        self.error = None  # raised by get_object, if set

    def put_object(self, Bucket, Key, Body, ContentType):
        assert Bucket == "results"
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        assert Bucket == "results"
        if self.error:
            raise ClientError({"Error": {"Code": self.error}}, "GetObject")
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(submitter, "s3", fake)
    monkeypatch.setenv("SYNAPSE_AWS_ACCOUNT_ID", "325565585839")
    return fake


@pytest.fixture
def clock(monkeypatch):
    """A fake clock: sleep() moves it on, and calls on_sleep(the number of sleeps so far)."""

    class Clock:
        def __init__(self):
            self.now, self.sleeps, self.on_sleep = 0.0, [], None

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.now += seconds
            if self.on_sleep:
                self.on_sleep(len(self.sleeps))

    fake = Clock()
    monkeypatch.setattr(submitter, "time", fake)
    monkeypatch.setenv("SUBMITTER_WAIT_SECONDS", "300")
    return fake


def _event(identity):
    """The EventBridge event of a sidecar PutObject's CloudTrail data event."""
    return {
        "source": "aws.s3",
        "detail-type": "AWS API Call via CloudTrail",
        "detail": {
            "requestID": "req-7",
            "eventTime": "2026-12-08T00:00:00Z",
            "eventSource": "s3.amazonaws.com",
            "eventName": "PutObject",
            "userIdentity": identity,
            "requestParameters": {"bucketName": "provider-a", "key": SIDECAR},
        },
    }


def test_the_recorder_logs_how_late_cloudtrail_delivered_the_record(s3, caplog, monkeypatch):
    class Clock:
        def time(self):
            return datetime.fromisoformat("2026-12-08T00:00:00Z").timestamp() + 90.5

    monkeypatch.setattr(submitter, "time", Clock())
    caplog.set_level("INFO")
    submitter.record(_event({"type": "AssumedRole", "arn": STS_ARN}), None)
    (line,) = [json.loads(m) for m in caplog.messages if "submitter_recorded" in m]
    assert line["lagSeconds"] == 90.5


@pytest.mark.parametrize(
    "identity, submitted_by",
    [
        (
            {"type": "AssumedRole", "principalId": f"AROAEXAMPLE:{SESSION}", "arn": STS_ARN},
            "7000001",
        ),
        # The bucket owner's copy of another account's event may lack the arn or the accountId
        (
            {
                "type": "AssumedRole",
                "principalId": f"AROAEXAMPLE:{SESSION}",
                "accountId": "325565585839",
            },
            "7000001",
        ),
        ({"type": "AssumedRole", "arn": STS_ARN}, "7000001"),
        # It may also name only the account the request came from
        (
            {
                "type": "AWSAccount",
                "principalId": f"AROAEXAMPLE:{SESSION}",
                "accountId": "325565585839",
            },
            "7000001",
        ),
        (
            {
                "type": "AWSAccount",
                "principalId": f"AROAEXAMPLE:{SESSION}",
                "accountId": "111111111111",
            },
            None,
        ),
        ({"type": "AWSAccount", "principalId": f"AROAEXAMPLE:{SESSION}"}, None),
        (
            {
                "type": "AWSAccount",
                "principalId": "AROAEXAMPLE:botocore-session-1",
                "accountId": "325565585839",
            },
            None,
        ),
        # A Synapse-like session name in a role of any other account, or of no known account
        (
            {
                "type": "AssumedRole",
                "principalId": f"AROAEXAMPLE:{SESSION}",
                "arn": f"arn:aws:sts::111111111111:assumed-role/fake/{SESSION}",
            },
            None,
        ),
        ({"type": "AssumedRole", "principalId": f"AROAEXAMPLE:{SESSION}"}, None),
        # Not a Synapse STS session
        (
            {
                "type": "AssumedRole",
                "principalId": "AROAEXAMPLE:botocore-session-1",
                "arn": "arn:aws:sts::111111111111:assumed-role/provider-a/botocore-session-1",
            },
            None,
        ),
        ({"type": "AssumedRole", "principalId": f"AROAEXAMPLE:{SESSION}-x"}, None),
        (
            {
                "type": "IAMUser",
                "principalId": "AIDAEXAMPLE",
                "arn": "arn:aws:iam::111111111111:user/sts-1-syn2",
            },
            None,
        ),
        ({}, None),
    ],
)
def test_the_recorder_takes_the_user_from_the_sts_session_name(s3, identity, submitted_by):
    submitter.record(_event(identity), None)
    assert json.loads(s3.objects[RECORD]) == {
        "submittedBy": submitted_by,
        "eventTime": "2026-12-08T00:00:00Z",
        "principalType": identity.get("type"),
    }


def _run():
    """Part of the run context."""
    return {
        "runId": "run-1",
        "bucket": "provider-a",
        "sidecarKey": SIDECAR,
        "sidecarRequestId": "req-7",
    }


def test_the_waiter_returns_the_uploader_of_the_upload_that_started_the_run(s3, clock):
    # An earlier upload of the same key
    s3.objects[f"submitters/provider-a/{SIDECAR}/req-6.json"] = b'{"submittedBy": "1111111"}'
    s3.objects[RECORD] = b'{"submittedBy": "7000001"}'
    assert submitter.wait(_run(), None) == {"submittedBy": "7000001", "recorded": True}
    assert clock.sleeps == []


def test_the_waiter_polls_until_the_record_arrives(s3, clock, caplog):
    def arrive(sleeps):
        if sleeps == 3:
            s3.objects[RECORD] = b'{"submittedBy": "7000001"}'

    clock.on_sleep = arrive
    caplog.set_level("INFO")
    assert submitter.wait(_run(), None) == {"submittedBy": "7000001", "recorded": True}
    assert clock.sleeps == [submitter.POLL_SECONDS] * 3
    # The line says how long the run waited
    (line,) = [json.loads(m) for m in caplog.messages if "submitter_found" in m]
    assert line == {
        "event": "submitter_found",
        "runId": "run-1",
        "waitedSeconds": 30,
        "known": True,
    }


def test_a_record_of_no_synapse_user_is_returned_at_once(s3, clock):
    s3.objects[RECORD] = b'{"submittedBy": null}'
    assert submitter.wait(_run(), None) == {"submittedBy": None, "recorded": True}
    assert clock.sleeps == []


def test_the_waiter_gives_up_after_submitter_wait_seconds(s3, clock):
    assert submitter.wait(_run(), None) == {"submittedBy": None, "recorded": False}
    assert clock.now == 300
    assert clock.sleeps == [submitter.POLL_SECONDS] * (300 // submitter.POLL_SECONDS)


def test_the_waiter_raises_any_other_error(s3, clock):
    s3.error = "AccessDenied"
    with pytest.raises(ClientError):
        submitter.wait(_run(), None)
