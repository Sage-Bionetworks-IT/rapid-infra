import io
import json
import logging
import threading
import urllib.error
import urllib.request
import urllib.response

import pytest
from opentelemetry.instrumentation.urllib import URLLibInstrumentor
from opentelemetry.sdk.trace import TracerProvider

import task_run
from tests.unit.fakes import ACCESS_TOKEN, SynapseServer, traceparents

TASK_ID, RUN_ID = 42, 7
RUN = "/curation/task/42/run/7"


@pytest.fixture
def synapse(monkeypatch):
    server = SynapseServer({})
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    monkeypatch.setattr(task_run.time, "sleep", lambda seconds: None)
    return server


@pytest.mark.parametrize(
    "first", [503, 429, urllib.error.URLError("timed out")], ids=["503", "429", "no answer"]
)
def test_complete_with_a_failure_synapse_retries_tries_again(synapse, monkeypatch, first):
    answer, failures, tries = synapse.urlopen, [first], []

    def once_failing(request, timeout):
        tries.append(request)
        failure = failures.pop() if failures else None
        if isinstance(failure, Exception):
            raise failure
        synapse.complete_status = failure
        return answer(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", once_failing)

    # call under test
    task_run.complete(ACCESS_TOKEN, TASK_ID, RUN_ID, "SUCCEEDED", "fh1")

    assert len(tries) == 2
    assert synapse.completions == [(RUN, {"outcome": "SUCCEEDED", "resultFileHandleId": "fh1"})]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_complete_with_an_error_synapse_will_not_change_raises_at_once(synapse, status):
    synapse.complete_status = status

    with pytest.raises(task_run.SynapseError, match=f"Synapse answered {status}"):
        # call under test
        task_run.complete(ACCESS_TOKEN, TASK_ID, RUN_ID, "FAILED")

    assert len(synapse.requests) == 1


def test_status_that_fails_is_logged_and_the_run_goes_on(synapse, caplog):
    caplog.set_level(logging.INFO)

    # call under test: with a token Synapse refuses
    task_run.status("not-the-runs-token", TASK_ID, RUN_ID, 10, "prepared: 3 files")

    [line] = [json.loads(m) for m in caplog.messages if "heartbeat_failed" in m]
    assert line == {
        "event": "heartbeat_failed",
        "taskId": TASK_ID,
        "taskRunId": RUN_ID,
        "error": f"SynapseError: Synapse answered 401 to PUT {RUN}/status",
    }
    assert synapse.statuses == []


def test_a_call_to_synapse_carries_one_traceparent_when_urllib_is_traced_too(monkeypatch):
    # synapseclient's tracing instruments urllib (telemetry._instrument), whose instrumentor adds
    # its own client span's traceparent to the same request
    sent = []

    class Synapse(urllib.request.BaseHandler):
        handler_order = 100  # before urllib's own HTTPSHandler

        def https_open(self, request):
            sent.append(request)
            response = urllib.response.addinfourl(io.BytesIO(b"{}"), {}, request.full_url, 200)
            response.msg = "OK"
            return response

    monkeypatch.setattr(urllib.request, "_opener", urllib.request.build_opener(Synapse))
    provider = TracerProvider()
    instrumentor = URLLibInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        with provider.get_tracer("test").start_as_current_span("finalize") as span:
            # call under test
            task_run.synapse(ACCESS_TOKEN, "GET", RUN)
    finally:
        instrumentor.uninstrument()

    (request,) = sent
    [traceparent] = traceparents(request)
    assert traceparent.split("-")[1] == format(span.context.trace_id, "032x")


def test_a_call_to_synapse_outside_any_trace_carries_no_traceparent(synapse):
    synapse.contexts[RUN] = {"run": {"runId": RUN_ID}}

    # call under test
    task_run.synapse(ACCESS_TOKEN, "GET", RUN)

    (request,) = synapse.requests
    assert traceparents(request) == []


def test_the_heartbeat_interval_is_at_most_5_minutes():
    # Half Synapse's default and least heartbeatSeconds, 600, so one late report stops no run
    assert 0 < task_run.HEARTBEAT_SECONDS <= 300


def test_heartbeat_reports_at_once_then_every_interval_until_its_block_ends(synapse, monkeypatch):
    monkeypatch.setattr(task_run, "HEARTBEAT_SECONDS", 0.01)
    answer, senders = synapse.urlopen, []

    def urlopen(request, timeout):
        senders.append(threading.get_ident())
        return answer(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    provider = TracerProvider()
    waiting = threading.Event()

    with provider.get_tracer("test").start_as_current_span("sync batch") as span:
        # call under test
        with task_run.heartbeat(ACCESS_TOKEN, TASK_ID, RUN_ID, 50, "registering 3 files"):
            # A stage still working after two more intervals (at most 5 s)
            for _ in range(1000):
                if len(synapse.statuses) >= 3:
                    break
                waiting.wait(0.005)
            assert len(synapse.statuses) >= 3

    beats = len(synapse.statuses)
    waiting.wait(0.05)
    # None once the block has ended
    assert len(synapse.statuses) == beats
    assert {(path, json.dumps(status)) for path, status in synapse.statuses} == {
        (RUN, json.dumps({"progress": 50, "message": "registering 3 files"}))
    }
    # The first report from the caller, before the block ran; every beat from the heartbeat's
    # thread
    assert senders[0] == threading.get_ident()
    assert threading.get_ident() not in senders[1:]
    # Each beat, the thread's too, in the block's trace
    trace_id = format(span.context.trace_id, "032x")
    assert {traceparents(r)[0].split("-")[1] for r in synapse.requests} == {trace_id}


def test_heartbeat_stops_beating_when_its_block_raises(synapse, monkeypatch):
    monkeypatch.setattr(task_run, "HEARTBEAT_SECONDS", 0.01)

    with pytest.raises(RuntimeError, match="the stage failed"):
        # call under test
        with task_run.heartbeat(ACCESS_TOKEN, TASK_ID, RUN_ID, 50, "registering 3 files"):
            raise RuntimeError("the stage failed")

    reported = len(synapse.statuses)
    # Five intervals: no beat carries on into the container's next invocation
    threading.Event().wait(0.05)
    assert len(synapse.statuses) == reported


def test_heartbeat_after_a_recent_report_beats_an_interval_after_it(synapse, monkeypatch):
    monkeypatch.setattr(task_run, "HEARTBEAT_SECONDS", 1.0)
    task_run._reported[RUN_ID, "registering 3 files"] = task_run.time.monotonic() - 0.9
    waiting = threading.Event()

    # call under test
    with task_run.heartbeat(ACCESS_TOKEN, TASK_ID, RUN_ID, 50, "registering 3 files"):
        # Not reported at once; then within 0.6 s, not the block's whole interval
        assert synapse.statuses == []
        for _ in range(120):
            if synapse.statuses:
                break
            waiting.wait(0.005)
        assert len(synapse.statuses) == 1


def test_heartbeat_skips_its_first_report_within_an_interval_of_the_same_report(synapse):
    def block(run_id=RUN_ID, message="registering 3 files", token=ACCESS_TOKEN):
        with task_run.heartbeat(token, TASK_ID, run_id, 50, message):
            pass

    # call under test
    block()
    block()
    block(message="publishing the report")
    block(run_id=8)
    # A report that failed is not remembered
    block(run_id=9, token="revoked")
    block(run_id=9)
    # Nor one an interval old
    task_run._reported[RUN_ID, "registering 3 files"] -= task_run.HEARTBEAT_SECONDS
    block()

    assert [(path, status["message"]) for path, status in synapse.statuses] == [
        (RUN, "registering 3 files"),
        (RUN, "publishing the report"),
        ("/curation/task/42/run/8", "registering 3 files"),
        ("/curation/task/42/run/9", "registering 3 files"),
        (RUN, "registering 3 files"),
    ]
