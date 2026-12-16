"""
OpenTelemetry traces of the executors' Lambdas, to CloudWatch: one source, copied into the
invoke, prepare and sync bundles (infra/executor.py's _files()) and into the apply image.

Call setup(stage) once per process. Tracing is on only when OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is
set, which the stack does with TELEMETRY.enabled, to the region's X-Ray OTLP endpoint. Spans then
go there as OTLP/HTTP protobuf, each request signed with SigV4 for X-Ray with the Lambda's own
credentials, and X-Ray stores them in the aws/spans log group. Every TELEMETRY_REDACT
attribute's value is replaced with [REDACTED] and every URL's query string removed first
(RedactingExporter), and every AWS call (botocore) and synapseclient HTTP call is traced too.
Telemetry never fails a run: an error is logged, and tracing stays off. A failed export, or a
flush that did not finish, is logged as a span_export_failed warning.

traced(name) runs a Lambda handler in its stage span, the child of the span in its event's
traceparent; traceparent() returns the current span's, for the next state's input, and
add_traceparent() adds it to each call through task_run or the exchange (task_run.synapse,
invoke.exchange). A run is one trace, Synapse's: Invoke's span is the child of the span in the
traceparent header Synapse invokes it with (a new trace's root when the header is absent or
malformed), Prepare's span is Invoke's child, every later state's span (each Map batch's too) is
a child of Prepare's, and Cleanup's a child of Invoke's. Every span is sampled
(OTEL_TRACES_SAMPLER=always_on, infra/functions.py), whatever the flags of Synapse's traceparent.
With tracing off no span is made, and the current span is the handler's parent, so Synapse's
traceparent still reaches every state and every call through task_run or the exchange. Every
span started in a stage span gets its rapid.run.id (RunIdProcessor), so that each of a run's
spans can be found by the run's ID.

Importing this module removes every query string (a presigned URL's signature) from httpx's
line per HTTP request, `HTTP Request: <method> <url> "HTTP/1.1 <code> <reason>"`, which
synapseclient's calls log at INFO: in every Lambda, tracing on or off.
"""

import functools
import json
import logging
import os
import re
from collections import Counter
from threading import Timer

import requests
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

logger = logging.getLogger(__name__)

REDACTED = "[REDACTED]"
# Listed in TELEMETRY_REDACT, this name (not an attribute) cuts every span name at its first ": "
SPAN_NAME = "span.name"
# URL attributes, whose query strings are always removed: a presigned URL's is its signature
_URL_ATTRIBUTES = {"http.url", "url.full"}
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)[?#]\S*")
# Lambda freezes the process once the handler returns: spans not exported by then are not sent
FLUSH_MILLIS = 5000
# A stage's stage_timeout line is logged this long before its Lambda times out
TIMEOUT_WARNING_SECONDS = 10

# Run context keys (prepare.py) that each stage span records
_RUN_ATTRIBUTES = {
    "runId": "rapid.run.id",
    "taskId": "rapid.task.id",
    "taskRunId": "rapid.task_run.id",
    "executionArn": "rapid.execution.arn",
    "bucket": "rapid.bucket",
    "sourceId": "rapid.source.id",
    "batchId": "rapid.batch.id",
    "sidecarKey": "rapid.sidecar.key",
}

tracer = trace.get_tracer("rapid")
_propagator = TraceContextTextMapPropagator()
_provider = None
# True until this process's first invocation
_cold_start = True
# What the running stage is working on (sync.py's file key), for its stage_timeout line
in_flight = {}


class RedactingExporter(SpanExporter):
    """
    Exports each span with the value of every listed attribute, on the span and on its events,
    replaced with REDACTED. exception.message is also in exception.stacktrace and in the status
    description of a span that raised, so listing it redacts those too. Listing SPAN_NAME cuts
    each span name at its first ": " (synapseclient names spans like "Folder_Store: <name>").
    The query string of every _URL_ATTRIBUTES value is always removed, whatever is listed.
    """

    def __init__(self, exporter: SpanExporter, keys: set):
        self._exporter = exporter
        self._keys = keys | ({"exception.stacktrace"} if "exception.message" in keys else set())

    def export(self, spans):
        error = None
        try:
            result = self._exporter.export([self._redact(span) for span in spans])
        except Exception as e:
            result, error = SpanExportResult.FAILURE, error_text(e)
        if result is not SpanExportResult.SUCCESS:
            _log_export_failed(spans=len(spans), error=error)
        return result

    def shutdown(self):
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)

    def _attributes(self, attributes) -> dict:
        return {
            k: REDACTED if k in self._keys else _without_query(v) if k in _URL_ATTRIBUTES else v
            for k, v in (attributes or {}).items()
        }

    def _redact(self, span: ReadableSpan) -> ReadableSpan:
        status = span.status
        if status.description and "exception.message" in self._keys:
            status = Status(status.status_code, REDACTED)
        return ReadableSpan(
            name=span.name.split(": ", 1)[0] if SPAN_NAME in self._keys else span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=self._attributes(span.attributes),
            events=[
                Event(e.name, self._attributes(e.attributes), e.timestamp) for e in span.events
            ],
            links=span.links,
            kind=span.kind,
            status=status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )


class RunIdProcessor(SpanProcessor):
    """Gives each span its parent's rapid.run.id, when its parent is this process's and has one."""

    def on_start(self, span, parent_context=None):
        parent = trace.get_current_span(parent_context)
        run_id = getattr(parent, "attributes", {}).get(_RUN_ATTRIBUTES["runId"])
        if run_id:
            span.set_attribute(_RUN_ATTRIBUTES["runId"], run_id)


def _without_query(url):
    return url.split("?", 1)[0] if isinstance(url, str) else url


def _without_queries(record: logging.LogRecord) -> bool:
    record.msg, record.args = re.sub(r"\?\S*", "", record.getMessage()), ()
    return True


logging.getLogger("httpx").addFilter(_without_queries)


def setup(stage: str) -> bool:
    """
    Turn tracing on for this process if OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set, and return
    whether tracing is on. stage is the service name when OTEL_SERVICE_NAME is not set.
    """
    global _provider
    if _provider is not None:
        return True
    if not os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return False
    try:
        provider = TracerProvider(
            resource=Resource.create({SERVICE_NAME: os.environ.get("OTEL_SERVICE_NAME", stage)})
        )
        redact = {name for name in os.environ.get("TELEMETRY_REDACT", "").split(",") if name}
        # The exporter reads the endpoint from OTEL_EXPORTER_OTLP_TRACES_ENDPOINT.
        # BatchSpanProcessor does not enforce force_flush's timeout: each export's timeout bounds
        # a flush
        exporter = OTLPSpanExporter(timeout=FLUSH_MILLIS / 1000, session=_signed_session())
        provider.add_span_processor(RunIdProcessor())
        provider.add_span_processor(BatchSpanProcessor(RedactingExporter(exporter, redact)))
        # Set before synapseclient sets its own provider, so that one is never used: only the
        # first provider set gets spans, and only this one redacts and signs them
        trace.set_tracer_provider(provider)
        _provider = provider
        _instrument()
    except Exception:
        logger.exception("Telemetry setup failed")
    return _provider is not None


def _signed_session() -> requests.Session:
    """A session that signs each request with SigV4 for X-Ray, with this process's credentials."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.session import get_session

    signer = SigV4Auth(get_session().get_credentials(), "xray", os.environ["AWS_REGION"])

    def sign(request):
        signed = AWSRequest(
            method=request.method,
            url=request.url,
            data=request.body,
            headers={"Content-Type": request.headers["Content-Type"]},
        )
        signer.add_auth(signed)
        request.headers.update(signed.headers)
        return request

    session = requests.Session()
    session.auth = sign
    return session


def _instrument() -> None:
    """Trace every AWS call, and synapseclient's HTTP calls where synapseclient is installed."""
    try:
        from synapseclient import Synapse
    except ImportError:
        pass
    else:
        # Also instruments httpx, requests, urllib and threading
        Synapse.enable_open_telemetry()
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor

    BotocoreInstrumentor().instrument()


def traced(name: str):
    """
    Decorates a Lambda handler to run in the stage span `name`: the child of the span in the
    event's traceparent (a Map batch's is in its BatchInput, a run's first state's in the
    executor's invocation, a stopped execution's in its input, and a function URL's in the
    headers Synapse sent), else a new trace's root: an absent or malformed traceparent is never
    an error. The span records the run's IDs from the event, the Lambda request ID (on every log
    line of the invocation), whether it is the process's first invocation, and any error. Spans
    are flushed before the handler returns or raises.

    Tracing on or off, an error is logged as a stage_failed line, and a stage_timeout line with
    in_flight is logged TIMEOUT_WARNING_SECONDS before the Lambda times out: each names the
    stage and the event's runId and batchId.
    """

    def decorate(handler):
        @functools.wraps(handler)
        def wrapper(event, context):
            global _cold_start
            carrier = event.get("BatchInput", event)
            ids = {"stage": name, "runId": carrier.get("runId"), "batchId": carrier.get("batchId")}
            in_flight.clear()
            timer = None
            if hasattr(context, "get_remaining_time_in_millis"):
                seconds = context.get_remaining_time_in_millis() / 1000 - TIMEOUT_WARNING_SECONDS
                timer = Timer(seconds, lambda: _log_error("stage_timeout", **ids, **in_flight))
                # A daemon timer never keeps the process alive
                timer.daemon = True
                timer.start()
            try:
                with tracer.start_as_current_span(
                    name, context=_propagator.extract(_parent(event, carrier)), kind=SpanKind.SERVER
                ) as span:
                    span.set_attributes(
                        {
                            "faas.invocation_id": getattr(context, "aws_request_id", ""),
                            "faas.coldstart": _cold_start,
                            **{
                                attribute: carrier[key]
                                for key, attribute in _RUN_ATTRIBUTES.items()
                                if isinstance(carrier.get(key), (str, int))
                            },
                        }
                    )
                    _cold_start = False
                    return handler(event, context)
            except Exception as e:
                _log_error("stage_failed", **ids, error=error_text(e))
                raise
            finally:
                if timer:
                    timer.cancel()
                if _provider is not None and not _provider.force_flush(FLUSH_MILLIS):
                    _log_export_failed(**ids, error="flush did not finish")

        return wrapper

    return decorate


def _parent(event: dict, carrier: dict) -> dict:
    """
    What holds the handler's parent traceparent: carrier, the invocation, a stopped execution's
    input (EventBridge's event, for Cleanup), or the headers.
    """
    if "traceparent" in carrier:
        return carrier
    if event.get("invocation"):
        return event["invocation"]
    detail = event.get("detail")
    if isinstance(detail, dict) and detail.get("input"):
        # Invoke's input to the execution, which names Invoke's span
        return json.loads(detail["input"])
    # Header names are case-insensitive, and the propagator reads "traceparent"
    return {k.lower(): v for k, v in (event.get("headers") or {}).items()}


def error_text(error: Exception) -> str:
    """
    An error's type and message, for a log line: at most 500 characters, every URL's query string
    removed (a presigned URL's signature, or a token a caller put in a URL).
    """
    return _URL_QUERY.sub(r"\1", f"{type(error).__name__}: {error}")[:500]


def _log_error(event: str, **fields) -> None:
    logger.error(json.dumps({"event": event, **fields}))


def _log_export_failed(**fields) -> None:
    """Log a span_export_failed warning: spans that were not, or may not have been, exported."""
    logger.warning(json.dumps({"event": "span_export_failed", **fields}))


def traceparent() -> str:
    """
    The current span's W3C traceparent, for the next state's input. With tracing off, the
    handler's parent's (the no-op tracer's span is its parent's), and "" when it has none.
    """
    carrier = {}
    add_traceparent(carrier)
    return carrier.get("traceparent", "")


def add_traceparent(headers) -> None:
    """
    Add the current span's traceparent, as traceparent() gives it, to a request's headers, under
    the lower-case key that the urllib instrumentor (on with synapseclient's tracing) writes its
    own to, so the request holds one: urllib.request.Request's constructor would capitalize the
    key, and keep both. Nothing is added when there is none.
    """
    _propagator.inject(headers)


def status_counts(rows: list) -> dict:
    """{"rapid.status.<status>": count} of the report rows (or results) that have a status."""
    counts = Counter(row["status"] for row in rows)
    return {f"rapid.status.{status}": n for status, n in counts.items() if status}
