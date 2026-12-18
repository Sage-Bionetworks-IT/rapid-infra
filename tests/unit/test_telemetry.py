import logging

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import telemetry

TRACE = "0af7651916cd43dd8448eb211c80319c"
PARENT = "b7ad6b7169203331"


def _tracer(exporter):
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("test")


def test_a_span_leaves_with_no_name_path_query_string_or_exception_text():
    exported = InMemorySpanExporter()
    provider = telemetry.provider(exported)
    rest = "https://repo-prod.prod.sagebase.org/repo/v1/entity/syn1/annotations2"
    try:
        with provider.get_tracer("test").start_as_current_span("Folder_Store: b01") as span:
            span.set_attributes(
                {
                    "synapse.id": "syn1",
                    "synapse.name": "b01",
                    "synapse.file.name": "intake-report source-a b01.csv",
                    "url.full": "https://s3.amazonaws.com/b/1/u/intake-report.csv?X-Amz-Signature=a",
                    "http.url": f"{rest}?limit=1",
                }
            )
            raise ValueError("source-a/b01/data/a.csv")
    except ValueError:
        pass
    provider.force_flush()
    (span,) = exported.get_finished_spans()
    assert span.name == "Folder_Store"
    assert dict(span.attributes) == {
        "synapse.id": "syn1",
        "url.full": "https://s3.amazonaws.com",
        "http.url": rest,
    }
    assert span.status.description is None
    # The exception's event keeps its type, not its text
    assert [e.attributes["exception.type"] for e in span.events] == ["ValueError"]
    assert not any(telemetry.EXCEPTION_TEXT & set(e.attributes) for e in span.events)


def test_each_stage_is_a_child_of_the_span_in_its_event_or_its_batch_input(monkeypatch):
    exported = InMemorySpanExporter()
    monkeypatch.setattr(telemetry, "tracer", _tracer(exported))
    handler = telemetry.traced("stage")(lambda event, context: telemetry.traceparent())
    parent = {"run_id": "run-1", "traceparent": f"00-{TRACE}-{PARENT}-01"}
    for event in (parent, {"Items": [], "BatchInput": parent}):
        assert handler(event, None).startswith(f"00-{TRACE}-")
    for span in exported.get_finished_spans():
        assert (span.context.trace_id, span.parent.span_id) == (int(TRACE, 16), int(PARENT, 16))
        assert span.attributes["rapid.run.id"] == "run-1"


def test_httpx_logs_each_request_without_its_query_string(caplog):
    url = "https://s3.amazonaws.com/b/k?X-Amz-Signature=abc&X-Amz-Security-Token=t"
    with caplog.at_level(logging.INFO, "httpx"):
        logging.getLogger("httpx").info('HTTP Request: %s %s "%s"', "PUT", url, "HTTP/1.1 200 OK")
    assert caplog.messages == ['HTTP Request: PUT https://s3.amazonaws.com/b/k "HTTP/1.1 200 OK"']
