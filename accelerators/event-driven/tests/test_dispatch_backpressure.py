import json
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import app as api
import scenarios

AGENT = {"x-dev-kind": "agent"}


@pytest.fixture()
def client():
    with TestClient(api.app) as test_client:
        test_client.post("/admin/reset")
        yield test_client


def _report_throttle(client, token, retry_after=None):
    body = {} if retry_after is None else {"retry_after_seconds": retry_after}
    return client.post(f"/dispatch-runs/{token}/throttle", headers=AGENT, json=body)


@pytest.mark.reference_pack("claims")
@pytest.mark.parametrize("early_completion", [False, True])
def test_dispatch_passes_run_token_and_agent_completion_releases_slot(client, monkeypatch, early_completion):
    plan = scenarios.build("s1_glass_clean")
    for policy in plan["policies"]:
        assert client.post("/policies", json=policy).status_code == 200
    for history in plan["history"]:
        client.post("/claims", json={**history, "history_only": True})
    claim_id = client.post(
        "/claims", json={**plan["claims"][0], "scenario": "s1_glass_clean"}
    ).json()["id"]
    message = {"id": "burst-event", "type": f"{api.EVENT_PREFIX}.Submitted", "data": {"claimId": claim_id}}
    dispatched = []

    def dispatch(_cid, payload):
        dispatched.append(payload)
        if early_completion:
            assert api.release_run_slot(payload["_dispatch_run_token"])
        return {}

    monkeypatch.setattr(api, "dispatch_to_routine", dispatch)
    token = api.reserve_run_slots(1)[0]

    assert api.handle_message(message, token) == "dispatched"
    assert dispatched[0]["_dispatch_run_token"] == token
    assert api.store.get("dispatch", f"{claim_id}|submitted|")["state"] == "dispatched"
    if not early_completion:
        assert client.get("/metrics").json()["backpressure"]["active_agent_runs"] == 1
        assert client.post(f"/dispatch-runs/{token}/complete", headers=AGENT).json() == {"released": True}
    assert client.get("/metrics").json()["backpressure"]["active_agent_runs"] == 0


def test_dispatch_failure_keeps_status_without_upstream_body(client, monkeypatch, caplog):
    class EndReceive(BaseException):
        pass

    secret = "Synthetic Person 4471"
    record_id = f"{api.RECORD_PREFIX}-1A2B3C"
    body = {"id": "event-1", "data": {api.RECORD_ID_FIELD: record_id}}
    message = SimpleNamespace(body=[json.dumps(body).encode()], delivery_count=2)
    received = iter([[message]])
    abandoned = []
    released = []

    def receive(**_):
        messages = next(received, None)
        if messages is None:
            raise EndReceive
        return messages

    receiver = SimpleNamespace(receive_messages=receive, abandon_message=abandoned.append)
    service = SimpleNamespace(get_queue_receiver=lambda *a, **k: nullcontext(receiver))
    monkeypatch.setattr(api, "ServiceBusClient", lambda *a, **k: nullcontext(service))
    monkeypatch.setattr(api, "reserve_run_slots", lambda _: ["slot-test"])
    monkeypatch.setattr(api, "release_run_slot", released.append)
    monkeypatch.setattr(api, "worker_state", dict(api.worker_state))
    monkeypatch.setattr(api, "cred", SimpleNamespace(get_token=lambda _: SimpleNamespace(token="test-token")))
    monkeypatch.setattr(api.httpx, "post", lambda *a, **k: httpx.Response(503, text=secret))
    monkeypatch.setattr(api, "handle_message", lambda _, __: api.dispatch_to_routine(record_id, body["data"]))

    with pytest.raises(EndReceive):
        api.dispatcher_loop()

    failure, = api.store.query(f"ev|{record_id}")
    health = client.get("/healthz").json()["workers"]["last_dispatch_error"]
    assert failure["detail"] == {"delivery_count": 2, "error_code": "ROUTINE_DISPATCH_REJECTED", "http_status": 503}
    assert "ROUTINE_DISPATCH_REJECTED (HTTP 503)" in health and "delivery_count=2" in caplog.text
    assert secret not in json.dumps(failure) + health + caplog.text
    assert abandoned == [message] and released


def test_dispatcher_does_not_receive_at_the_cap_and_resumes_when_a_slot_frees(client, monkeypatch):
    class EndLoop(BaseException):
        pass

    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 1)
    monkeypatch.setattr(api, "worker_state", dict(api.worker_state))
    running, = api.reserve_run_slots(1)  # a run admitted earlier holds the only slot
    message = SimpleNamespace(body=[json.dumps({"id": "event-1", "data": {}}).encode()], delivery_count=1)
    steps, handled, completed = [], [], []

    def receive(max_message_count, max_wait_time):
        steps.append(("receive", max_message_count))
        return [message]

    def sleep(_seconds):
        steps.append(("sleep",))
        if handled:
            raise EndLoop
        if len(steps) == 3:
            assert api.release_run_slot(running)  # that run completes

    receiver = SimpleNamespace(receive_messages=receive, complete_message=completed.append,
                               peek_messages=lambda **_: [])
    service = SimpleNamespace(get_queue_receiver=lambda *a, **k: nullcontext(receiver))
    monkeypatch.setattr(api, "ServiceBusClient", lambda *a, **k: nullcontext(service))
    monkeypatch.setattr(api, "time", SimpleNamespace(sleep=sleep, monotonic=api.time.monotonic, time=api.time.time))
    monkeypatch.setattr(api, "handle_message", lambda _body, token: handled.append(token) or "dispatched")

    with pytest.raises(EndLoop):
        api.dispatcher_loop()

    assert steps[:4] == [("sleep",), ("sleep",), ("sleep",), ("receive", 1)]
    assert handled and handled[0] != running and completed == [message]
    assert api.reserve_run_slots(1) == []  # the newly dispatched run now holds the slot


def test_metrics_report_cap_utilization_and_oldest_queued_message_age(client, monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    monkeypatch.setattr(api, "worker_state", dict(api.worker_state))
    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 4)
    peeks = []

    def peek_messages(**kwargs):
        peeks.append(kwargs)
        return [SimpleNamespace(enqueued_time_utc=now - timedelta(seconds=90))]

    api.reserve_run_slots(1)  # a reserved slot without an associated run is not an active agent run
    api.sample_queue_age(SimpleNamespace(peek_messages=peek_messages))

    backpressure = client.get("/metrics").json()["backpressure"]
    assert peeks[0]["sequence_number"] == 1
    assert backpressure["active_agent_runs"] == 0
    assert backpressure["inflight_utilization"] == 0
    assert backpressure["queue"]["oldest_message_age_s"] == 90
    assert backpressure["queue"]["empty"] is False

    api.sample_queue_age(SimpleNamespace(peek_messages=lambda **_: (_ for _ in ()).throw(TimeoutError())))
    assert client.get("/metrics").json()["backpressure"]["queue"]["error"] == "TimeoutError"


def test_queue_sampler_uses_an_independent_receiver(client, monkeypatch):
    class EndLoop(BaseException):
        pass

    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    monkeypatch.setattr(api, "SB_NAMESPACE", "namespace")
    monkeypatch.setattr(api, "worker_state", dict(api.worker_state))
    peek_timeout = []

    def peek_messages(**kwargs):
        peek_timeout.append(kwargs["timeout"])
        return [SimpleNamespace(enqueued_time_utc=now - timedelta(seconds=45))]

    receiver = SimpleNamespace(peek_messages=peek_messages)
    service = SimpleNamespace(get_queue_receiver=lambda *a, **k: nullcontext(receiver))
    monkeypatch.setattr(api, "ServiceBusClient", lambda *a, **k: nullcontext(service))

    def sleep(seconds):
        assert seconds == api.QUEUE_SAMPLE_SECONDS
        raise EndLoop

    monkeypatch.setattr(api, "time", SimpleNamespace(
        sleep=sleep, monotonic=api.time.monotonic, time=api.time.time))

    with pytest.raises(EndLoop):
        api.queue_sampler_loop()

    assert peek_timeout == [5]
    assert client.get("/metrics").json()["backpressure"]["queue"] == {
        "sampled_at": now.isoformat(), "oldest_message_age_s": 45, "empty": False,
    }


def test_queue_age_peeking_does_not_block_dispatch(client, monkeypatch):
    class EndLoop(BaseException):
        pass

    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 1)
    monkeypatch.setattr(api, "worker_state", dict(api.worker_state))
    message = SimpleNamespace(body=[json.dumps({"id": "event-1", "data": {}}).encode()], delivery_count=1)
    received_at = []
    peeked = []

    def peek_messages(**kwargs):
        peeked.append(True)
        time.sleep(2)
        return []

    def receive_messages(**_kwargs):
        received_at.append(time.perf_counter())
        return [message]

    def complete_message(_message):
        raise EndLoop

    receiver = SimpleNamespace(peek_messages=peek_messages, receive_messages=receive_messages,
                               complete_message=complete_message)
    service = SimpleNamespace(get_queue_receiver=lambda *a, **k: nullcontext(receiver))
    monkeypatch.setattr(api, "ServiceBusClient", lambda *a, **k: nullcontext(service))
    monkeypatch.setattr(api, "handle_message", lambda _body, _token: "ignored:no-record")
    started_at = time.perf_counter()

    with pytest.raises(EndLoop):
        api.dispatcher_loop()

    assert not peeked
    assert received_at and received_at[0] - started_at < 1


def test_throttle_cooldown_survives_worker_restart_and_resumes(client, monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 2)
    token = api.reserve_run_slots(1)[0]

    response = _report_throttle(client, token, retry_after=45)
    assert response.status_code == 200
    assert api.release_run_slot(token)

    monkeypatch.setattr(api, "worker_state", {
        "dispatcher": "restarted", "cooldown_resumes": 0, "cooldown_pause_total_s": 0,
    })
    assert api.reserve_run_slots(2) == []
    cooldown = api.store.get("dispatch_control", "model_cooldown")
    assert cooldown["throttle_events"] == 1
    assert cooldown["until"] == (now + timedelta(seconds=45)).isoformat()

    backpressure = client.get("/metrics").json()["backpressure"]
    assert backpressure["model_throttle_events"] == 1
    assert backpressure["model_cooldown_remaining_s"] == 45

    now += timedelta(seconds=45)
    resumed_tokens = api.reserve_run_slots(2)
    assert len(resumed_tokens) == 2
    cooldown = api.store.get("dispatch_control", "model_cooldown")
    assert cooldown["resume_count"] == 1
    assert cooldown["last_pause_duration_seconds"] == 45


def test_repeated_throttles_extend_but_never_shorten_cooldown(client, monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    token = api.reserve_run_slots(1)[0]

    assert _report_throttle(client, token, retry_after=20).status_code == 200
    original_until = api.store.get("dispatch_control", "model_cooldown")["until"]
    now += timedelta(seconds=5)
    assert _report_throttle(client, token, retry_after=2).status_code == 200
    assert api.store.get("dispatch_control", "model_cooldown")["until"] == original_until

    assert _report_throttle(client, token, retry_after=40).status_code == 200
    cooldown = api.store.get("dispatch_control", "model_cooldown")
    assert cooldown["throttle_events"] == 3
    assert cooldown["until"] == (now + timedelta(seconds=40)).isoformat()
    assert api.reserve_run_slots(1) == []


def test_missing_retry_after_uses_bounded_fallback(client, monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    token = api.reserve_run_slots(1)[0]

    assert _report_throttle(client, token).status_code == 200

    cooldown = api.store.get("dispatch_control", "model_cooldown")
    assert cooldown["until"] == (now + timedelta(seconds=api.MODEL_THROTTLE_FALLBACK_SECONDS)).isoformat()


def test_retry_after_is_capped_to_a_bounded_cooldown(client, monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    token = api.reserve_run_slots(1)[0]

    assert _report_throttle(
        client, token, retry_after=api.MODEL_THROTTLE_MAX_RETRY_AFTER_SECONDS * 2
    ).status_code == 200

    cooldown = api.store.get("dispatch_control", "model_cooldown")
    assert cooldown["until"] == (
        now + timedelta(seconds=api.MODEL_THROTTLE_MAX_RETRY_AFTER_SECONDS)
    ).isoformat()
    assert cooldown["last_retry_after_seconds"] == api.MODEL_THROTTLE_MAX_RETRY_AFTER_SECONDS


def test_concurrent_workers_cannot_reserve_more_than_the_shared_run_cap(client, monkeypatch):
    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 3)

    with ThreadPoolExecutor(max_workers=12) as pool:
        batches = list(pool.map(lambda _: api.reserve_run_slots(1), range(12)))

    tokens = [token for batch in batches for token in batch]
    assert len(tokens) == 3
    assert len(set(tokens)) == 3
    assert sum(bool(slot.get("token")) for slot in api.store.query("run_slot")) == 3


def test_expired_slot_can_be_reclaimed_without_stale_completion_releasing_it(client, monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api, "_utcnow", lambda: now)
    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 1)
    old_token = api.reserve_run_slots(1)[0]

    now += timedelta(seconds=api.RUN_SLOT_LEASE_SECONDS + 1)
    new_token = api.reserve_run_slots(1)[0]

    assert new_token != old_token
    assert not api.release_run_slot(old_token)
    assert api.renew_run_slot(new_token)


def test_burst_keeps_queued_work_until_slots_free_then_drains(client, monkeypatch):
    monkeypatch.setattr(api, "MAX_INFLIGHT_AGENT_RUNS", 3)
    messages = deque(range(17))
    active = []
    completed = []
    maximum_active = 0

    while messages or active:
        tokens = api.reserve_run_slots(min(api.MAX_CONCURRENT_DISPATCH, len(messages)))
        for token in tokens:
            if messages:
                active.append((messages.popleft(), token))
        maximum_active = max(maximum_active, len(active))
        assert len(active) <= api.MAX_INFLIGHT_AGENT_RUNS

        if messages and not tokens:
            remaining = tuple(messages)
            item, token = active.pop(0)
            assert tuple(messages) == remaining
            assert api.release_run_slot(token)
            completed.append(item)
        elif active and (len(active) == api.MAX_INFLIGHT_AGENT_RUNS or not messages):
            item, token = active.pop(0)
            assert api.release_run_slot(token)
            completed.append(item)

    assert maximum_active == api.MAX_INFLIGHT_AGENT_RUNS
    assert completed == list(range(17))
