import json
import logging
import re
from types import SimpleNamespace

import httpx
import pytest
import requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

import telemetry
from dashboard import SYNAPSE_STATUSES

ENDPOINT = "https://xray.us-east-1.amazonaws.com/v1/traces"


class LambdaContext:
    aws_request_id = "request-1"


def _exporter(keys=frozenset()):
    """
    A tracer whose spans end up, redacted of keys, in the returned in-memory exporter, with
    setup()'s run ID processor.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(telemetry.RunIdProcessor())
    provider.add_span_processor(SimpleSpanProcessor(telemetry.RedactingExporter(exporter, keys)))
    return provider.get_tracer("test"), exporter


@pytest.fixture
def spans(monkeypatch):
    """
    telemetry.tracer's spans, in memory; no global tracer provider is set. The process's next
    invocation is its first.
    """
    tracer, exporter = _exporter()
    monkeypatch.setattr(telemetry, "tracer", tracer)
    monkeypatch.setattr(telemetry, "_cold_start", True)
    return exporter


@pytest.fixture
def off(monkeypatch):
    """No endpoint, the Lambda's region, and telemetry not set up; restored after the test."""
    for name in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "TELEMETRY_REDACT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setattr(telemetry, "_provider", None)


@pytest.fixture
def on(off, monkeypatch):
    """The stack's endpoint; setup() sets no global provider and instruments nothing."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", ENDPOINT)
    providers = []
    monkeypatch.setattr(telemetry.trace, "set_tracer_provider", providers.append)
    monkeypatch.setattr(telemetry, "_instrument", lambda: None)
    return providers


def test_off_without_an_endpoint(off):
    assert telemetry.setup("prepare") is False
    assert telemetry._provider is None

    @telemetry.traced("prepare")
    def handler(event, context):
        return {"traceparent": telemetry.traceparent(), **event}

    assert handler({"runId": "run-1"}, LambdaContext()) == {"traceparent": "", "runId": "run-1"}


def test_on_with_an_endpoint(on):
    assert telemetry.setup("prepare") is True
    assert on == [telemetry._provider]
    # Once per process
    assert telemetry.setup("prepare") is True
    assert len(on) == 1


def test_spans_go_to_the_endpoint_signed_for_xray(on, monkeypatch):
    monkeypatch.setenv("AWS_SESSION_TOKEN", "token-1")
    sent = []

    def send(adapter, request, **kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = 200
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    telemetry.setup("prepare")
    with telemetry._provider.get_tracer("test").start_as_current_span("prepare"):
        pass
    telemetry._provider.force_flush()
    telemetry._provider.shutdown()

    (request,) = sent
    assert request.url == ENDPOINT
    assert request.headers["Content-Type"] == "application/x-protobuf"
    assert request.headers["X-Amz-Security-Token"] == "token-1"
    scope, signed_headers, signature = request.headers["Authorization"].split(", ")
    date = request.headers["X-Amz-Date"]
    # conftest's credentials, for X-Ray in the Lambda's region
    assert scope == f"AWS4-HMAC-SHA256 Credential=testing/{date[:8]}/us-east-1/xray/aws4_request"
    assert signed_headers == "SignedHeaders=content-type;host;x-amz-date;x-amz-security-token"
    # The signature covers the body that was sent
    check = AWSRequest(
        method="POST",
        url=ENDPOINT,
        data=request.body,
        headers={
            "Content-Type": "application/x-protobuf",
            "X-Amz-Date": date,
            "X-Amz-Security-Token": "token-1",
        },
    )
    check.context["timestamp"] = date
    signer = SigV4Auth(Credentials("testing", "testing", "token-1"), "xray", "us-east-1")
    expected = signer.signature(
        signer.string_to_sign(check, signer.canonical_request(check)), check
    )
    assert signature == f"Signature={expected}"


def test_a_setup_error_leaves_telemetry_off(on, monkeypatch):
    monkeypatch.delenv("AWS_REGION")
    assert telemetry.setup("prepare") is False
    assert telemetry._provider is None
    assert on == []


def test_a_stages_spans_are_exported_before_its_handler_returns(on, monkeypatch):
    sent = []

    def send(adapter, request, **kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = 200
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    telemetry.setup("prepare")
    monkeypatch.setattr(telemetry, "tracer", telemetry._provider.get_tracer("test"))

    @telemetry.traced("prepare")
    def handler(event, context):
        with telemetry.tracer.start_as_current_span("read sidecar"):
            return len(sent)

    # Lambda freezes the process once the handler returns: a span not sent by then may never
    # be sent
    assert handler({"runId": "run-1"}, LambdaContext()) == 0
    assert len(sent) == 1
    telemetry._provider.shutdown()


@pytest.mark.parametrize(
    "export, error",
    [
        (lambda spans: SpanExportResult.FAILURE, None),
        (lambda spans: 1 / 0, "ZeroDivisionError: division by zero"),
    ],
)
def test_a_failed_export_is_logged(export, error, caplog):
    tracer, exported = _exporter()
    with tracer.start_as_current_span("prepare"):
        pass
    failing = telemetry.RedactingExporter(SimpleNamespace(export=export), set())
    assert failing.export(exported.get_finished_spans()) is SpanExportResult.FAILURE
    assert caplog.messages == [
        json.dumps({"event": "span_export_failed", "spans": 1, "error": error})
    ]


def test_a_flush_that_does_not_finish_is_logged(spans, monkeypatch, caplog):
    class Provider:
        def force_flush(self, timeout_millis):
            return False

    monkeypatch.setattr(telemetry, "_provider", Provider())

    @telemetry.traced("prepare")
    def handler(event, context):
        return "done"

    assert handler({"runId": "run-1"}, LambdaContext()) == "done"
    assert caplog.messages == [
        '{"event": "span_export_failed", "stage": "prepare", "runId": "run-1", "batchId": null,'
        ' "error": "flush did not finish"}'
    ]


def test_listed_attributes_are_redacted_on_spans_and_events():
    tracer, exporter = _exporter({"rapid.file.path"})
    with tracer.start_as_current_span("index file") as span:
        span.set_attributes({"rapid.file.path": "a/b.csv", "rapid.file.size": 3})
        span.add_event("checked", {"rapid.file.path": "a/b.csv", "rapid.batch.id": "b-1"})

    (exported,) = exporter.get_finished_spans()
    assert dict(exported.attributes) == {"rapid.file.path": "[REDACTED]", "rapid.file.size": 3}
    (event,) = exported.events
    assert dict(event.attributes) == {"rapid.file.path": "[REDACTED]", "rapid.batch.id": "b-1"}


def test_a_redacted_exception_message_is_redacted_wherever_it_is_repeated():
    tracer, exporter = _exporter({"exception.message"})
    with pytest.raises(ValueError):
        with tracer.start_as_current_span("index file"):
            raise ValueError("a/b.csv is missing")

    (exported,) = exporter.get_finished_spans()
    assert exported.status.status_code is StatusCode.ERROR
    assert exported.status.description == "[REDACTED]"
    (event,) = exported.events
    assert event.attributes["exception.type"] == "ValueError"
    assert event.attributes["exception.message"] == "[REDACTED]"
    assert event.attributes["exception.stacktrace"] == "[REDACTED]"


@pytest.mark.parametrize("keys", [set(), {"rapid.file.path"}])
def test_a_urls_query_string_is_never_exported(keys):
    tracer, exporter = _exporter(keys)
    signed = "https://b.s3.amazonaws.com/a/b.csv?X-Amz-Signature=abc&X-Amz-Credential=AKIA"
    with tracer.start_as_current_span("GET") as span:
        span.set_attributes({"http.url": signed, "url.full": signed, "rapid.file.size": 3})
        span.add_event("sent", {"url.full": signed})

    (exported,) = exporter.get_finished_spans()
    plain = "https://b.s3.amazonaws.com/a/b.csv"
    assert dict(exported.attributes) == {"http.url": plain, "url.full": plain, "rapid.file.size": 3}
    assert dict(exported.events[0].attributes) == {"url.full": plain}


def test_an_errors_text_drops_url_query_strings_and_is_cut_at_500_characters():
    signed = "https://b.s3.amazonaws.com/k?X-Amz-Signature=abc"
    text = telemetry.error_text(RuntimeError(f"PUT {signed} failed " + "x" * 600))
    assert text.startswith("RuntimeError: PUT https://b.s3.amazonaws.com/k failed x")
    assert len(text) == 500 and "Signature" not in text


def test_a_logged_urls_query_string_is_removed(caplog):
    signed = (
        "https://s3.amazonaws.com/proddata.sagebase.org/a/b.csv"
        "?X-Amz-Security-Token=token-1&X-Amz-Signature=abc"
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    with caplog.at_level(logging.INFO):
        client.put(signed, content=b"a")

    (line,) = caplog.messages
    assert line == (
        'HTTP Request: PUT https://s3.amazonaws.com/proddata.sagebase.org/a/b.csv "HTTP/1.1 200 OK"'
    )
    # The dashboard's parse of the status code
    parse = re.search(r"/(.*)/", SYNAPSE_STATUSES[1])[1].replace("(?<", "(?P<")
    assert re.search(parse, line)["code"] == "200"


def test_listing_span_name_cuts_each_span_name_at_its_first_colon():
    tracer, exporter = _exporter({telemetry.SPAN_NAME})
    for name in ("Folder_Store: a person's name", "index file", "GET: a: b"):
        with tracer.start_as_current_span(name):
            pass

    assert [s.name for s in exporter.get_finished_spans()] == ["Folder_Store", "index file", "GET"]


def test_span_names_are_kept_unless_span_name_is_listed():
    tracer, exporter = _exporter({"rapid.file.path"})
    with tracer.start_as_current_span("Folder_Store: batch1"):
        pass
    assert exporter.get_finished_spans()[0].name == "Folder_Store: batch1"


def test_the_traceparent_makes_each_later_stage_a_child_of_the_first(spans):
    @telemetry.traced("prepare")
    def prepare(event, context):
        return {**event, "bucket": "provider-a", "traceparent": telemetry.traceparent()}

    @telemetry.traced("finalize")
    def finalize(event, context):
        pass

    @telemetry.traced("sync batch")
    def sync_batch(event, context):
        pass

    run = prepare({"runId": "run-1", "executionArn": "arn:execution"}, LambdaContext())
    finalize(run, LambdaContext())
    sync_batch({"Items": [], "BatchInput": run}, LambdaContext())

    root, *children = spans.get_finished_spans()
    assert root.name == "prepare" and root.parent is None
    assert run["traceparent"].split("-")[1:3] == [
        format(root.context.trace_id, "032x"),
        format(root.context.span_id, "016x"),
    ]
    assert [child.name for child in children] == ["finalize", "sync batch"]
    for child in children:
        assert child.context.trace_id == root.context.trace_id
        assert child.parent.span_id == root.context.span_id
        assert child.attributes["rapid.bucket"] == "provider-a"
        assert child.attributes["faas.coldstart"] is False
    assert dict(root.attributes) == {
        "faas.invocation_id": "request-1",
        "faas.coldstart": True,
        "rapid.run.id": "run-1",
        "rapid.execution.arn": "arn:execution",
    }


def test_an_event_without_a_traceparent_starts_a_trace(spans):
    @telemetry.traced("record submitter")
    def record(event, context):
        pass

    record({"detail": {}}, LambdaContext())
    (span,) = spans.get_finished_spans()
    assert span.parent is None


def test_every_span_in_a_stage_span_has_the_runs_id(spans):
    @telemetry.traced("sync batch")
    def sync_batch(event, context):
        with telemetry.tracer.start_as_current_span("index file"):
            with telemetry.tracer.start_as_current_span("POST"):
                pass

    sync_batch({"Items": [], "BatchInput": {"runId": "run-1"}}, LambdaContext())
    assert [(s.name, s.attributes.get("rapid.run.id")) for s in spans.get_finished_spans()] == [
        ("POST", "run-1"),
        ("index file", "run-1"),
        ("sync batch", "run-1"),
    ]


def test_the_handler_flushes_after_its_span_ends_then_raises(spans, monkeypatch):
    flushes = []

    class Provider:
        def force_flush(self, timeout_millis):
            # (spans ended so far, timeout)
            flushes.append((len(spans.get_finished_spans()), timeout_millis))

    monkeypatch.setattr(telemetry, "_provider", Provider())

    @telemetry.traced("finalize")
    def handler(event, context):
        if event["fail"]:
            raise RuntimeError("Synapse 503")
        return "done"

    assert handler({"fail": False}, LambdaContext()) == "done"
    with pytest.raises(RuntimeError, match="Synapse 503"):
        handler({"fail": True}, LambdaContext())

    assert flushes == [(1, 5000), (2, 5000)]
    ok, failed = spans.get_finished_spans()
    assert ok.status.status_code is StatusCode.UNSET
    assert failed.status.status_code is StatusCode.ERROR
    (event,) = failed.events
    assert event.attributes["exception.type"] == "RuntimeError"


def test_status_counts():
    rows = [{"status": "MISSING"}, {"status": None}, {"status": "MISSING"}, {"status": "ERROR"}]
    assert telemetry.status_counts(rows) == {"rapid.status.MISSING": 2, "rapid.status.ERROR": 1}


def test_a_stages_error_is_logged_with_the_runs_ids_with_tracing_off(off, caplog):
    @telemetry.traced("sync batch")
    def sync_batch(event, context):
        raise RuntimeError("Synapse 503")

    with pytest.raises(RuntimeError):
        sync_batch({"Items": [], "BatchInput": {"runId": "run-1", "batchId": "fx-01"}}, None)

    assert caplog.messages == [
        '{"event": "stage_failed", "stage": "sync batch", "runId": "run-1", "batchId": "fx-01",'
        ' "error": "RuntimeError: Synapse 503"}'
    ]


def test_a_stage_about_to_time_out_logs_what_it_is_working_on(off, caplog, monkeypatch):
    timers = []

    class Timer:
        """threading.Timer, fired by hand."""

        def __init__(self, interval, function):
            self.interval, self.function, self.cancelled = interval, function, False
            timers.append(self)

        def start(self):
            # A daemon timer never keeps the process alive
            assert self.daemon

        def cancel(self):
            self.cancelled = True

    class Context(LambdaContext):
        def get_remaining_time_in_millis(self):
            return 900_000

    monkeypatch.setattr(telemetry, "Timer", Timer)

    @telemetry.traced("sync batch")
    def sync_batch(event, context):
        if event["key"]:
            telemetry.in_flight["key"] = event["key"]
        # 10 s before the Lambda's timeout
        timers[-1].function()
        if event["fail"]:
            raise RuntimeError("Synapse 503")

    batch = {"runId": "run-1", "batchId": "fx-01"}
    sync_batch({"BatchInput": batch, "key": "src-01/fx-01/a.csv", "fail": False}, Context())
    with pytest.raises(RuntimeError):
        sync_batch({"BatchInput": batch, "key": None, "fail": True}, Context())

    assert [(t.interval, t.cancelled) for t in timers] == [(890, True), (890, True)]
    timeout = (
        '{"event": "stage_timeout", "stage": "sync batch", "runId": "run-1", "batchId": "fx-01"'
    )
    # The second invocation's line does not name the first's file
    assert caplog.messages[:2] == [f'{timeout}, "key": "src-01/fx-01/a.csv"}}', f"{timeout}}}"]


# Synapse's span: the parent of Invoke's, from the traceparent header Synapse invokes with
SYNAPSE_TRACE, SYNAPSE_SPAN = "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"
SYNAPSE_TRACEPARENT = f"00-{SYNAPSE_TRACE}-{SYNAPSE_SPAN}-01"


def _url_event(headers: dict) -> dict:
    """A function URL's event for Synapse's POST of an invocation, with these headers."""
    return {"headers": {"content-type": "application/json", **headers}, "body": "{}"}


@pytest.mark.parametrize("name", ["traceparent", "Traceparent"])
def test_a_function_urls_traceparent_header_makes_the_stage_span_synapses_child(spans, name):
    @telemetry.traced("invoke")
    def invoke(event, context):
        return telemetry.traceparent()

    # call under test
    passed_on = invoke(_url_event({name: SYNAPSE_TRACEPARENT}), LambdaContext())

    (span,) = spans.get_finished_spans()
    assert format(span.context.trace_id, "032x") == SYNAPSE_TRACE
    assert format(span.parent.span_id, "016x") == SYNAPSE_SPAN and span.parent.is_remote
    assert passed_on == f"00-{SYNAPSE_TRACE}-{format(span.context.span_id, '016x')}-01"


@pytest.mark.parametrize(
    "header",
    [
        "",
        "garbage",
        f"00-{'0' * 32}-{SYNAPSE_SPAN}-01",
        f"ff-{SYNAPSE_TRACE}-{SYNAPSE_SPAN}-01",
    ],
    ids=["empty", "garbage", "all-zero trace ID", "version ff"],
)
def test_a_malformed_traceparent_header_starts_a_trace_and_the_handler_runs(spans, header):
    @telemetry.traced("invoke")
    def invoke(event, context):
        return "accepted"

    # call under test
    assert invoke(_url_event({"traceparent": header}), LambdaContext()) == "accepted"

    (span,) = spans.get_finished_spans()
    assert span.parent is None
    assert format(span.context.trace_id, "032x") != SYNAPSE_TRACE


def test_with_tracing_off_the_traceparent_passed_on_is_synapses(off):
    @telemetry.traced("invoke")
    def invoke(event, context):
        return telemetry.traceparent()

    # call under test
    passed_on = invoke(_url_event({"traceparent": SYNAPSE_TRACEPARENT}), LambdaContext())

    assert passed_on == SYNAPSE_TRACEPARENT


@pytest.mark.parametrize(
    "sampler, sampled",
    [("always_on", True), (None, False)],
    ids=["always_on keeps them", "the SDK default drops them"],
)
def test_the_stacks_sampler_keeps_the_spans_of_a_run_synapse_did_not_sample(
    on, monkeypatch, sampler, sampled
):
    # infra/functions.py sets always_on; the SDK's default follows the parent's flags
    if sampler:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER", sampler)
    else:
        monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    exports = []

    def send(adapter, request, **kwargs):
        exports.append(request)
        response = requests.Response()
        response.status_code = 200
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    telemetry.setup("invoke")
    monkeypatch.setattr(telemetry, "tracer", telemetry._provider.get_tracer("test"))

    @telemetry.traced("invoke")
    def invoke(event, context):
        return telemetry.trace.get_current_span().get_span_context().trace_flags.sampled

    # call under test
    result = invoke(_url_event({"traceparent": SYNAPSE_TRACEPARENT[:-2] + "00"}), LambdaContext())

    assert result is sampled
    assert len(exports) == int(sampled)
    telemetry._provider.shutdown()
