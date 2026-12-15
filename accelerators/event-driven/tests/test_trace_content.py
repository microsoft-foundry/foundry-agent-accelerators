"""Native spans carry no message content unless content recording is turned on (Foundry guidance)."""
import pytest
import httpx
from opentelemetry.instrumentation.utils import is_http_instrumentation_enabled
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import main

SECRET = "Synthetic Person 4471"


@pytest.fixture()
def exported(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(main, "_otel", provider.get_tracer("test"))
    return exporter


def run_spans(tr):
    with tr.span("chat model", "llm", {"gen_ai.operation.name": "chat"}, input={"input": SECRET}) as s:
        s["output"] = {"route": "fast_track", "rationale": [SECRET]}
    with pytest.raises(RuntimeError):
        with tr.span("execute_tool lob-api GET /claims/{id}", "tool", input={"note": SECRET}):
            raise RuntimeError(f"GET -> 500: {SECRET}")


def native_text(exporter):
    return str([(s.attributes, s.status.description, [(e.name, e.attributes) for e in s.events])
                for s in exporter.get_finished_spans()])


def test_content_stays_off_native_spans_by_default(exported, monkeypatch):
    monkeypatch.setattr(main, "CAPTURE_CONTENT", False)
    tr = main.Tracer()
    run_spans(tr)

    spans = exported.get_finished_spans()
    assert len(spans) == 2 and SECRET not in native_text(exported)
    assert spans[1].status.description == "RuntimeError"
    assert any(e.name == "exception" and e.attributes["exception.type"] == "RuntimeError" for e in spans[1].events)
    assert all(s.attributes.get("triage.evidence.sha256") for s in spans)
    # The evidence copy for the system of record still has the content (readable only with read_personal).
    assert SECRET in str(tr.spans)


def test_content_recording_can_be_turned_on(exported, monkeypatch):
    monkeypatch.setattr(main, "CAPTURE_CONTENT", True)
    run_spans(main.Tracer())

    llm = exported.get_finished_spans()[0]
    assert SECRET in llm.attributes["gen_ai.input.messages"] and SECRET in llm.attributes["gen_ai.output.messages"]


def test_dispatch_run_credentials_and_idempotency_key_stay_out_of_native_spans(exported, monkeypatch):
    monkeypatch.setattr(main, "CAPTURE_CONTENT", False)
    api = main.Api()
    path = "/dispatch-runs/slot-1." + "a" * 32 + "/heartbeat"
    traceparent = api.tr.traceparent()
    monkeypatch.setattr(api, "_h", lambda key: {"Idempotency-Key": key, "traceparent": traceparent})

    def request(method, url, *, headers, **_):
        assert method == "POST" and url == path
        assert headers == {"Idempotency-Key": SECRET, "traceparent": traceparent}
        assert not is_http_instrumentation_enabled()
        return httpx.Response(200, json={})

    monkeypatch.setattr(api.c, "request", request)
    api.call("POST", path, key=SECRET)

    span, = exported.get_finished_spans()
    assert span.attributes["url.template"] == "/dispatch-runs/{token}/heartbeat"
    assert "slot-1" not in span.name + native_text(exported)
    assert SECRET not in native_text(exported)
