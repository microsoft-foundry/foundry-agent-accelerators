from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("replay_eventgrid_dlq", ROOT / "scripts" / "ops" / "replay_eventgrid_dlq.py")
replay = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = replay
SPEC.loader.exec_module(replay)


def event(**overrides):
    value = {
        "specversion": "1.0",
        "id": "delivery-123",
        "source": "/contoso/claims",
        "type": "Contoso.Claims.Submitted",
        "subject": "claims/CLM-ABC123",
        "data": {"claimId": "CLM-ABC123"},
        "deadletterProperties": {"deadletterreason": "Undeliverable"},
    }
    value.update(overrides)
    return value


def test_validate_events_strips_deadletter_metadata_and_preserves_delivery_id():
    [clean] = replay.validate_events([event()])

    assert clean["id"] == "delivery-123"
    assert "deadletterProperties" not in clean


def test_validate_events_removes_basic_topic_deadletter_fields():
    original = event(deadletterreason="MaxDeliveryAttemptsExceeded", deliveryattempts=1,
                     lastdeliveryoutcome="NotFound", publishtime="2026-12-03T00:00:00Z",
                     lastDeliveryAttemptTime="2026-12-03T00:01:00Z")
    [clean] = replay.validate_events([original])

    assert clean == {k: v for k, v in event().items() if k != "deadletterProperties"}
    assert clean["id"] == original["id"]


@pytest.mark.parametrize("bad", [
    event(id=123),
    event(id="  "),
    event(source="/another/source"),
    event(type="Contoso.Claims.Other"),
    event(subject="claims/CLM-DEF456"),
    event(data={"claimId": "not-a-claim"}),
    event(type="Contoso.Claims.ApprovalDecided", data={"claimId": "CLM-ABC123"}),
    event(type="Contoso.Claims.ApprovalDecided", data={"claimId": "CLM-ABC123", "approvalId": 123}),
])
def test_validate_events_refuses_invalid_or_unrelated_events(bad):
    with pytest.raises(ValueError):
        replay.validate_events([bad])


def test_confirmed_publish_keeps_event_id_and_reports_success(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(replay, "download_blob", lambda *_: json.dumps([event()]).encode())
    monkeypatch.setattr(replay, "topic_endpoint", lambda topic_id: "https://topic.eventgrid.azure.net/api/events")
    monkeypatch.setattr(replay, "run_az", lambda *args: calls.append(args) or "access-token")
    monkeypatch.setattr(replay, "publish_events",
                        lambda endpoint, token, events: calls.append((endpoint, token, events)) or 200)

    assert replay.main(["--storage-account", "storage", "--blob-name", "path/event.json",
                        "--topic-id", "/subscriptions/sub/topics/topic", "--confirm"]) == 0

    sent = calls[-1][2]
    assert sent[0]["id"] == "delivery-123"
    assert "deadletterProperties" not in sent[0]
    assert "source blob retained" in capsys.readouterr().out


def test_preview_never_resolves_topic_or_publishes(monkeypatch, capsys):
    monkeypatch.setattr(replay, "download_blob", lambda *_: json.dumps([event()]).encode())

    with patch.object(replay, "topic_endpoint", side_effect=AssertionError("preview contacted Event Grid")):
        assert replay.main(["--storage-account", "storage", "--blob-name", "path/event.json",
                            "--topic-id", "topic"]) == 0
    assert "Contoso.Claims.Submitted claims/CLM-ABC123" in capsys.readouterr().out


def test_publish_uses_batch_content_type_for_cloud_event_array():
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    requests = []

    def open_request(request, timeout):
        requests.append(request)
        return Response()

    with patch.object(replay.urllib.request, "urlopen", side_effect=open_request):
        assert replay.publish_events("https://topic.example/api/events", "token", [event()]) == 200

    assert requests[0].get_header("Content-type") == "application/cloudevents-batch+json; charset=utf-8"
    assert json.loads(requests[0].data)[0]["id"] == "delivery-123"


def test_run_az_uses_the_resolved_executable(monkeypatch):
    calls = []
    monkeypatch.setattr(replay.shutil, "which", lambda name: "C:\\Azure\\az.cmd")
    monkeypatch.setattr(replay.subprocess, "run",
                        lambda args, **kwargs: calls.append(args) or
                        replay.subprocess.CompletedProcess(args, 0, stdout="ok\n", stderr=""))

    assert replay.run_az("version") == "ok"
    assert calls == [["C:\\Azure\\az.cmd", "version"]]


def test_run_az_reports_missing_cli(monkeypatch):
    monkeypatch.setattr(replay.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="Azure CLI"):
        replay.run_az("version")


def test_publish_failure_is_explicit_and_never_deletes_the_deadletter():
    failure = HTTPError("https://topic.example/api/events", 403, "forbidden", {}, None)
    failure.read = lambda: b"identity is missing EventGrid Data Sender"
    with patch.object(replay.urllib.request, "urlopen", side_effect=failure):
        with pytest.raises(RuntimeError, match="DLQ blob was retained"):
            replay.publish_events("https://topic.example/api/events", "token", [event()])
