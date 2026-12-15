import asyncio
import json
from types import SimpleNamespace

import pytest

import main

RID = f"{main.WIRE['record_prefix']}-1A2B3C"


@pytest.mark.parametrize("event", ["submitted", "approval_decided", "follow_up"])
def test_parse_pointer_accepts_supported_events(event):
    key = main.RECORD_ID_FIELD
    pointer = main.parse_pointer(json.dumps({key: RID, "event": event}))

    assert pointer == {key: RID, "event": event, "approvalId": None, "round": None}


def test_parse_pointer_defaults_missing_event_to_submission():
    assert main.parse_pointer(json.dumps({main.RECORD_ID_FIELD: RID}))["event"] == "submitted"


def test_parse_pointer_preserves_dispatch_run_token():
    token = "slot-2.0123456789abcdef0123456789abcdef"

    assert main.parse_pointer(
        json.dumps({main.RECORD_ID_FIELD: RID, "_dispatch_run_token": token})
    )["_dispatch_run_token"] == token


def test_parse_pointer_accepts_document_received_events():
    pointer = main.parse_pointer(json.dumps({
        main.RECORD_ID_FIELD: RID,
        "event": "document_received",
        "documentIds": ["DOC-EST-1"],
        "eventId": "cloud-event-1",
    }))

    assert pointer["event"] == "document_received"
    assert pointer["documentIds"] == ["DOC-EST-1"] and pointer["eventId"] == "cloud-event-1"


def test_parse_pointer_rejects_invalid_document_ids():
    with pytest.raises(ValueError, match="invalid document IDs"):
        main.parse_pointer(json.dumps({
            main.RECORD_ID_FIELD: RID,
            "event": "document_received",
            "documentIds": ["https://storage.example/file.pdf"],
        }))


def test_parse_pointer_rejects_unknown_events():
    with pytest.raises(ValueError, match="unsupported agent event"):
        main.parse_pointer(json.dumps({main.RECORD_ID_FIELD: RID, "event": "approval_decide"}))


def test_parse_pointer_keeps_a_watchdog_retry_attempt_and_rejects_others():
    assert main.parse_pointer(json.dumps({main.RECORD_ID_FIELD: RID, "attempt": 1}))["attempt"] == 1
    assert "attempt" not in main.parse_pointer(json.dumps({main.RECORD_ID_FIELD: RID, "attempt": 0}))
    for attempt in (2, "1", True):
        with pytest.raises(ValueError, match="invalid dispatch attempt"):
            main.parse_pointer(json.dumps({main.RECORD_ID_FIELD: RID, "attempt": attempt}))


def test_scheduled_reminder_preserves_dispatch_run_token(monkeypatch):
    token = "slot-2.0123456789abcdef0123456789abcdef"
    calls = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    def mcp_rpc(_client, _url, _token, method, params, _session, _extra=None):
        calls.append((method, params))
        if method == "tools/list":
            return {"tools": [{"name": "agent_reminder"}]}
        return {"content": [{"type": "text", "text": "Routine 'reminder-1'"}]}

    monkeypatch.setattr(main, "REMINDER_TOOLBOX_ENDPOINT", "https://example.test/mcp")
    monkeypatch.setattr(main.httpx, "Client", lambda **_: FakeClient())
    monkeypatch.setattr(main, "_cred", SimpleNamespace(get_token=lambda _: SimpleNamespace(token="token")))
    monkeypatch.setattr(main, "_mcp_rpc", mcp_rpc)
    monkeypatch.setattr(main, "_mcp_rpc_with_retry", mcp_rpc)
    api = SimpleNamespace(
        platform={"call_id": "call-1"}, run_token=token, tr=main.Tracer())

    result = main.schedule_reminder(api, 15, {main.RECORD_ID_FIELD: RID, "event": "follow_up", "round": 1})

    assert result["scheduled"]
    call = next(params for method, params in calls if method == "tools/call")
    pointer = json.loads(call["arguments"]["input"].split(": ", 1)[1])
    assert pointer["_dispatch_run_token"] == token


@pytest.mark.parametrize("fails", [False, True])
def test_run_diagnostics_do_not_include_raw_content(monkeypatch, capsys, fails):
    secret = "Synthetic Person 4471"
    writes = []
    api = SimpleNamespace(tr=main.Tracer(), flush_trace=lambda _: None,
                          call=lambda *args: (writes.append(args) or 200, {}))
    stream = SimpleNamespace(emit_created=lambda: None, emit_in_progress=lambda: None,
                             output_item_message=lambda msg: [json.loads(msg)], emit_completed=lambda: None)

    async def input_text():
        return json.dumps({main.RECORD_ID_FIELD: RID}) + " " + secret

    def triage(*_):
        if fails:
            raise RuntimeError(secret)
        return {"outcome": "routed", "route": main.FALLBACK["default"], "follow_up": {"note": secret}}

    async def run():
        ctx = SimpleNamespace(response_id="response-1", get_input_text=input_text)
        return [item async for item in main.handler(None, ctx, asyncio.Event()) if item is not None]

    monkeypatch.setattr(main, "_otel_ready", True)
    monkeypatch.setattr(main, "get_request_context", None)
    monkeypatch.setattr(main, "Api", lambda: api)
    monkeypatch.setattr(main, "ResponseEventStream", lambda **_: stream)
    monkeypatch.setattr(main, "triage", triage)
    result, = asyncio.run(run())
    logs = [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    assert secret not in json.dumps(logs)
    assert logs[-1]["response_id"] == "response-1"
    if fails:
        assert result["error"] == "AGENT_RUN_FAILED"
        assert any(log.get("error_type") == "RuntimeError" for log in logs)
        assert writes[0][2]["detail"] == {"error_code": "AGENT_RUN_FAILED", "response_id": "response-1"}
        assert writes[1][2]["route"] == main.FALLBACK["default"]
        assert secret not in json.dumps([result, writes])
    else:
        assert logs[-1]["route"] == main.FALLBACK["default"]
        assert result["follow_up"]["note"] == secret


@pytest.mark.parametrize(("follow_up", "expected_round"), [(None, 0), ({"round": 1}, 1)])
def test_document_received_retriages_from_current_diary_round(monkeypatch, follow_up, expected_round):
    class FakeAPI:
        tr = type("Trace", (), {"trace_id": "trace-1"})()

        def __init__(self):
            self.platform = {}

        def call(self, method, path, body=None, key=None):
            if path.endswith("/context"):
                return 200, {main.RECORD_CONTEXT_KEY: {"id": RID, "status": "triaging", "follow_up": follow_up}}
            return 201, {}

    monkeypatch.setattr(main, "decide", lambda _api, _ctx, _response_id, **kwargs: kwargs)
    pointer = {
        main.RECORD_ID_FIELD: RID,
        "event": "document_received",
        "documentIds": ["DOC-EST-1"],
    }

    result = main.triage(FakeAPI(), pointer, "response-1")

    assert result["round_"] == expected_round
    assert result["event"] == "document_received"
    assert result["tag"].startswith("docs-")


def test_put_on_diary_uses_attempt_tag_for_idempotency(monkeypatch):
    class FakeAPI:
        def __init__(self):
            self.calls = []

        def call(self, method, path, body=None, key=None):
            self.calls.append((method, path, body, key))
            return 201, {"due_at": "2026-01-01T00:00:00+00:00"}

    api = FakeAPI()
    monkeypatch.setattr(main, "FOLLOW_UP", {"minutes": 2, "max_requests": 3})
    monkeypatch.setattr(main, "schedule_reminder", lambda *_args: {"scheduled": True})

    main.put_on_diary(api, RID, 2, ["photos"], "Please send photos.", "docs-ab12")

    assert api.calls[0][3] == f"{RID}:followup:2:docs-ab12"


def test_ungrounded_citation_prevents_auto_resolution(monkeypatch):
    out = {
        "route": "auto_resolve",
        "brief": {},
        "assessment": "clean",
        "confidence": 0.99,
        "priority": "P2",
        "rationale": ["The model proposed automatic resolution."],
        "policy_citations": [{"section_id": "CM-FAKE-999.1"}],
    }
    monkeypatch.setattr(main, "assess_with_langgraph", lambda *_args: (
        out, {"total": 12}, [{"section_id": "CM-CLM-100.1"}], {"via": "bundled"}, 10))

    class FakeAPI:
        tr = type("Trace", (), {"trace_id": "trace-1"})()

        def __init__(self):
            self.calls = []

        def call(self, method, path, body=None, key=None):
            self.calls.append((method, path, body, key))
            if path.endswith("/route"):
                return 200, {"accepted": True}
            if path.endswith("/tickets"):
                return 201, {"id": "TKT-1"}
            return 201, {}

    api = FakeAPI()
    result = main.decide(api, {
        main.RECORD_CONTEXT_KEY: {"id": "CLM-1A2B3C"},
        "mode": "agent_driven",
        "rule_flags": {},
    }, "response-1")

    assert result["route"] == "supervisor_review"
    assert not any(path.endswith("/resolve") for _, path, _, _ in api.calls)
    route_body = next(body for _, path, body, _ in api.calls if path.endswith("/route"))
    assert route_body["route"] == "supervisor_review"
    decision = next(body["record"] for _, path, body, _ in api.calls if path.endswith("/decision"))
    assert decision["ungrounded_citations"] == ["CM-FAKE-999.1"]
