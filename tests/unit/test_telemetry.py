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


def test_a_span_leaves_with_no_path_query_string_or_exception_text():
    exported = InMemorySpanExporter()
    tracer = _tracer(telemetry.CleanExporter(exported))
    try:
        with tracer.start_as_current_span("Folder_Store: source-a/b01/data") as span:
            span.set_attribute("url.full", "https://s3.amazonaws.com/b/k?X-Amz-Signature=abc")
            raise ValueError("source-a/b01/data/a.csv")
    except ValueError:
        pass
    (span,) = exported.get_finished_spans()
    assert span.name == "Folder_Store"
    assert span.attributes["url.full"] == "https://s3.amazonaws.com/b/k"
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
