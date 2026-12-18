import json

import pytest

import uploader

SESSION = "sts-7000001-syn7000002"
STS_ARN = f"arn:aws:sts::325565585839:assumed-role/SynapseTempCredentialsRole/{SESSION}"


class FakeLogs:
    """The uploads log group: the CloudTrail events EventBridge puts in it, in pages."""

    def __init__(self):
        self.events, self.calls = [], []

    def get_paginator(self, name):
        assert name == "filter_log_events"
        return self

    def paginate(self, logGroupName, filterPattern, startTime):
        self.calls.append((logGroupName, filterPattern))
        request_id = filterPattern.split('"')[1]
        # An empty page first, as FilterLogEvents can give
        yield {"events": []}
        yield {
            "events": [
                {"message": json.dumps(e)}
                for e in self.events
                if e["detail"]["requestID"] == request_id
            ]
        }


class Clock:
    def __init__(self, logs, arrives_after=None, event=None):
        self.now, self.sleeps = 0.0, []
        self.logs, self.arrives_after, self.event = logs, arrives_after, event

    def monotonic(self):
        return self.now

    def time(self):
        return 1_800_000_000.0

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if len(self.sleeps) == self.arrives_after:
            self.logs.events.append(self.event)


def _event(identity, request_id="req-7"):
    """The EventBridge event of a sidecar PutObject's CloudTrail data event."""
    return {"detail": {"requestID": request_id, "eventName": "PutObject", "userIdentity": identity}}


@pytest.fixture
def logs(monkeypatch):
    fake = FakeLogs()
    monkeypatch.setattr(uploader, "logs", fake)
    monkeypatch.setenv("UPLOADS_LOG_GROUP", "/aws/events/rapid-test-sidecar-uploads")
    monkeypatch.setenv("WAIT_SECONDS", "300")
    monkeypatch.setenv("SYNAPSE_AWS_ACCOUNT_IDS", "325565585839,222222222222")
    monkeypatch.setattr(uploader, "time", Clock(fake))
    return fake


def _wait(request_id="req-7"):
    return uploader.handler({"run_id": "run-1", "sidecar_request_id": request_id}, None)


def test_the_upload_sessions_synapse_user_is_the_uploader(logs):
    logs.events = [
        _event({"type": "AssumedRole", "arn": STS_ARN}, "req-6"),
        _event({"type": "AssumedRole", "arn": STS_ARN}),
    ]
    assert _wait() == {"submitted_by": "7000001", "recorded": True}
    assert logs.calls == [
        ("/aws/events/rapid-test-sidecar-uploads", '{ $.detail.requestID = "req-7" }')
    ]


def test_the_run_waits_for_cloudtrail_then_goes_on_without_an_uploader(logs, monkeypatch):
    clock = Clock(logs, arrives_after=3, event=_event({"type": "AssumedRole", "arn": STS_ARN}))
    monkeypatch.setattr(uploader, "time", clock)
    assert _wait() == {"submitted_by": "7000001", "recorded": True}
    assert clock.sleeps == [15, 15, 15]
    clock = Clock(logs)
    monkeypatch.setattr(uploader, "time", clock)
    assert _wait("never-recorded") == {"submitted_by": None, "recorded": False}
    assert sum(clock.sleeps) == 300


@pytest.mark.parametrize(
    "identity, user",
    [
        # The bucket owner's view of Synapse's role session
        (
            {"type": "AWSAccount", "accountId": "222222222222", "principalId": f"AROAX:{SESSION}"},
            "7000001",
        ),
        # A session named like Synapse's, in another account
        ({"type": "AssumedRole", "arn": STS_ARN.replace("325565585839", "999999999999")}, None),
        ({"type": "AssumedRole", "arn": STS_ARN.replace(SESSION, "admin")}, None),
        ({"type": "IAMUser", "arn": "arn:aws:iam::325565585839:user/sts-1-syn2"}, None),
        ({}, None),
    ],
)
def test_only_a_synapse_upload_session_names_a_user(logs, identity, user):
    assert uploader.submitted_by(identity) == user
