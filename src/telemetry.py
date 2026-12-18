"""
OpenTelemetry traces of the sync pipeline's run functions, one trace per run, to CloudWatch: one
source, which infra/deploy.sh copies into the prepare and sync bundles.

Each function's module calls setup() once. Tracing is on where OTEL_EXPORTER_OTLP_TRACES_ENDPOINT
is set, which modules/sync-pipeline sets to the region's X-Ray OTLP endpoint for each run function.
Spans go there as OTLP/HTTP protobuf, each request signed with SigV4 for X-Ray with the function's
own credentials, and X-Ray keeps them in the log group aws/spans
(modules/sync-pipeline/tracing.tf). Every AWS call (botocore) and every Synapse call (httpx, where
it is installed) is traced too. The resource's service.name is OTEL_SERVICE_NAME, the function's
name.

traced(name) runs a handler in its stage span, the child of the span in its event's traceparent:
a Map batch's is in its BatchInput. Prepare's span is a new trace's root, and Prepare puts
traceparent() in the run context, so each run is one trace.

No span carries a path, a file name or the sidecar's key. CleanExporter cuts each span name at its
first ": " (synapseclient names spans like "Folder_Store: <name>"), keeps only synapseclient's
attributes that hold no name, cuts each URL to its origin unless it is a Synapse REST call (a
presigned URL's path names its file, and its query string is its signature), and drops each
exception's message and stack trace. Importing this module also removes the query string from
httpx's line per request, in every function's log. Tracing never fails a run: a setup error is
logged, and tracing stays off.
"""

import functools
import logging
import os
import re
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import SpanKind, Status
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

logger = logging.getLogger(__name__)

tracer = trace.get_tracer("rapid")
_propagator = TraceContextTextMapPropagator()
_provider = None
# Lambda freezes the process once the handler returns: spans not exported by then are not sent
FLUSH_MILLIS = 5000
URLS = {"http.url", "url.full"}
# An exception's message and stack trace can quote a path
EXCEPTION_TEXT = {"exception.message", "exception.stacktrace"}
# synapseclient's attributes that hold no name. Its others, such as synapse.name and
# synapse.file.name, can hold a folder's or a file's name
SYNAPSE_KEPT = {
    "synapse.id",
    "synapse.concrete_type",
    "synapse.retries",
    "synapse.operation.category",
    "synapse.transfer.direction",
    "synapse.file_handle_id",
    "synapse.file.size_bytes",
    "synapse.upload_id",
}
# The Synapse REST API's paths, which hold IDs, not names
SYNAPSE_REST = re.compile(r"/(repo|file|auth)/v1/")


def _without_queries(record: logging.LogRecord) -> bool:
    record.msg, record.args = re.sub(r"\?\S*", "", record.getMessage()), ()
    return True


logging.getLogger("httpx").addFilter(_without_queries)


class CleanExporter(SpanExporter):
    """Exports each span without a path, a URL's query string or an exception's text."""

    def __init__(self, exporter: SpanExporter):
        self._exporter = exporter

    def export(self, spans):
        return self._exporter.export([_clean(span) for span in spans])

    def shutdown(self):
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)


def _kept(key: str) -> bool:
    return key not in EXCEPTION_TEXT and (not key.startswith("synapse.") or key in SYNAPSE_KEPT)


def _url(url: str) -> str:
    """The URL without its query string, and without its path unless it is a Synapse REST call."""
    parts = urlsplit(url)
    path = parts.path if SYNAPSE_REST.match(parts.path) else ""
    return f"{parts.scheme}://{parts.netloc}{path}"


def _attributes(attributes) -> dict:
    return {
        k: _url(v) if k in URLS and isinstance(v, str) else v
        for k, v in (attributes or {}).items()
        if _kept(k)
    }


def _clean(span: ReadableSpan) -> ReadableSpan:
    return ReadableSpan(
        name=span.name.split(": ", 1)[0],
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_attributes(span.attributes),
        events=[Event(e.name, _attributes(e.attributes), e.timestamp) for e in span.events],
        links=span.links,
        kind=span.kind,
        # A status's description is its exception's message
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def provider(exporter: SpanExporter) -> TracerProvider:
    """A tracer provider that exports each span through exporter, cleaned by CleanExporter."""
    tracer_provider = TracerProvider(resource=Resource.create())
    tracer_provider.add_span_processor(BatchSpanProcessor(CleanExporter(exporter)))
    return tracer_provider


def setup() -> None:
    """Turn tracing on for this process, where OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set."""
    global _provider
    if _provider is not None or not os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.botocore import BotocoreInstrumentor

        # The exporter reads its endpoint from the environment. Each export's timeout bounds a
        # flush, which BatchSpanProcessor does not
        exporter = OTLPSpanExporter(timeout=FLUSH_MILLIS / 1000, session=_signed_session())
        _provider = provider(exporter)
        trace.set_tracer_provider(_provider)
        BotocoreInstrumentor().instrument()
        try:
            from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        except ImportError:  # the prepare bundle, which calls no Synapse
            return
        HTTPXClientInstrumentor().instrument()
    except Exception:
        logger.exception("Tracing setup failed")


def _signed_session():
    """A requests session that signs each request with SigV4 for X-Ray."""
    import requests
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


def traced(name: str):
    """
    Run a handler in the stage span name, the child of the span in the event's traceparent (a
    Map batch's is in its BatchInput), else a new trace's root, with the run's ID. Spans are
    flushed before the handler returns or raises.
    """

    def decorate(handler):
        @functools.wraps(handler)
        def wrapper(event, context):
            carrier = event.get("BatchInput", event)
            run_id = carrier.get("run_id")
            try:
                with tracer.start_as_current_span(
                    name,
                    context=_propagator.extract(carrier),
                    kind=SpanKind.SERVER,
                    attributes={"rapid.run.id": run_id} if isinstance(run_id, str) else None,
                ):
                    return handler(event, context)
            finally:
                if _provider is not None:
                    _provider.force_flush(FLUSH_MILLIS)

        return wrapper

    return decorate


def traceparent() -> str:
    """The current span's W3C traceparent, for the next state's input; "" when tracing is off."""
    carrier = {}
    _propagator.inject(carrier)
    return carrier.get("traceparent", "")
