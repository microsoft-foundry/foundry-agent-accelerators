"""Bounded watchdog for dispatched runs that never reach a terminal outcome (issue #5)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as api
import main
import scenarios

pytestmark = pytest.mark.reference_pack("claims")
AGENT = {"x-dev-kind": "agent"}
SLA_S = 600
OUTPUT = {
    "route": "standard_adjuster", "brief": {"summary": "Clean glass claim for human review."},
    "assessment": "Covered glass damage.", "confidence": 0.9, "priority": "P2",
    "rationale": ["The claim is eligible for the standard adjuster queue."], "policy_citations": [],
}


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class AgentApi:
    """The agent's API client, backed by the test client and carrying the run token like a dispatched run."""

    def __init__(self, client, run_token):
        self.client, self.run_token, self.platform = client, run_token, {}
        self.tr = SimpleNamespace(trace_id="watchdog-test")

    def call(self, method, path, body=None, key=None):
        headers = {**AGENT, "x-dispatch-run-token": self.run_token, **({"Idempotency-Key": key} if key else {})}
        response = self.client.request(method, path, json=body, headers=headers)
        return response.status_code, response.json()


@pytest.fixture()
def env(monkeypatch):
    clock = Clock()
    published, dispatched = [], []
    monkeypatch.setattr(api, "_utcnow", clock)
    monkeypatch.setattr(api, "publish", lambda type_, cid, **data: published.append((type_, data)) or "event-id")
    monkeypatch.setattr(api, "dispatch_to_routine", lambda _cid, payload: dispatched.append(payload) or {})
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", False)
    monkeypatch.setattr(main, "assess_with_langgraph", lambda *_: (OUTPUT, {"total": 12}, [], {"via": "bundled"}, 10))
    with TestClient(api.app) as client:
        client.post("/admin/reset")
        client.put("/admin/config", json={"kill_switch": False})
        plan = scenarios.build("s1_glass_clean")
        for policy in plan["policies"]:
            assert client.post("/policies", json=policy).status_code == 200
        claim_id = client.post("/claims", json={**plan["claims"][0], "scenario": "s1_glass_clean"}).json()["id"]
        published.clear()
        yield SimpleNamespace(client=client, clock=clock, published=published, dispatched=dispatched, id=claim_id)


def _dispatch(env, attempt=0, **data):
    token, = api.reserve_run_slots(1)
    event_type = data.pop("type", f"{api.EVENT_PREFIX}.Submitted")
    message = {"id": f"event-{attempt}", "type": event_type,
               "data": {api.RECORD_ID_FIELD: env.id, **({"attempt": attempt} if attempt else {}), **data}}
    return api.handle_message(message, token), token


def _sweep(env):
    return api.sweep_claim(api.get_claim(env.id), SLA_S)


def _recoveries(env):
    return [(e["kind"], e["detail"]) for e in api.get_claim(env.id).get("recovery_events", [])]


def _route(env, token):
    return env.client.post(f"/claims/{env.id}/route",
                           headers={**AGENT, "x-dispatch-run-token": token, "Idempotency-Key": f"late-{token}"},
                           json={"route": "standard_adjuster", "rationale": ["late"], "confidence": 0.5})


def test_run_that_outlives_the_deadline_is_escalated_and_fenced(env):
    outcome, token = _dispatch(env)
    assert outcome == "dispatched"
    env.client.get(f"/claims/{env.id}/context", headers={**AGENT, "x-dispatch-run-token": token})
    missing_active_token = env.client.post(
        f"/claims/{env.id}/route",
        headers={**AGENT, "Idempotency-Key": "missing-active-run-token"},
        json={"route": "standard_adjuster", "rationale": ["late"], "confidence": 0.5},
    )
    assert missing_active_token.status_code == 409 and missing_active_token.json()["status"] == "superseded"

    env.clock.advance(150)
    assert api.renew_run_slot(token)  # the run is alive and heartbeating, just not finishing
    assert not _sweep(env)
    env.clock.advance(api.AGENT_RUN_TIMEOUT_SECONDS - 149)
    assert api.renew_run_slot(token)
    assert _sweep(env)

    claim = api.get_claim(env.id)
    assert claim["status"] == "human_triage"
    assert _recoveries(env) == [("run_watchdog_escalated", {"event": "submitted", "attempt": 0, "reason": "timed_out"})]
    assert not api.renew_run_slot(token)  # its slot went back to the pool
    assert _route(env, token).json()["status"] == "superseded"
    missing_token = env.client.post(
        f"/claims/{env.id}/route",
        headers={**AGENT, "Idempotency-Key": "missing-run-token"},
        json={"route": "standard_adjuster", "rationale": ["late"], "confidence": 0.5},
    )
    assert missing_token.status_code == 409 and missing_token.json()["status"] == "superseded"
    env.client.get(f"/claims/{env.id}/context", headers={**AGENT, "x-dispatch-run-token": token})
    assert api.get_claim(env.id)["status"] == "human_triage"
    assert not _sweep(env) and len(_recoveries(env)) == 1


def test_partial_route_handoff_fences_ticket_follow_up_and_decision_writes(env, monkeypatch):
    monkeypatch.setattr(api, "RUN_SLOT_LEASE_SECONDS", 3600)
    monkeypatch.setattr(api, "AGENT_RUN_TIMEOUT_SECONDS", 1200)
    _, token = _dispatch(env)
    env.client.get(f"/claims/{env.id}/context", headers={**AGENT, "x-dispatch-run-token": token})
    assert _route(env, token).json()["accepted"]
    api.mutate_claim(env.id, lambda c: c["timings"].update(
        routed_at=(datetime.now(timezone.utc) - timedelta(seconds=SLA_S + 1)).isoformat()))

    assert _sweep(env)
    claim = api.get_claim(env.id)
    assert claim["status"] == "human_triage"
    assert claim["run"]["state"] == "escalated" and claim["run"]["token"] is None
    assert not api.renew_run_slot(token)

    headers = {**AGENT, "x-dispatch-run-token": token}
    ticket = env.client.post(f"/claims/{env.id}/tickets", headers={**headers, "Idempotency-Key": "late-ticket"},
                             json={"route": "standard_adjuster", "brief": {"summary": "Late ticket"}})
    follow_up = env.client.post(
        f"/claims/{env.id}/follow-ups", headers={**headers, "Idempotency-Key": "late-follow-up"},
        json={"round": 1, "minutes": 2, "missing": ["photos"], "message": "Need photos"},
    )
    decision = env.client.post(
        f"/claims/{env.id}/decision", headers={**headers, "Idempotency-Key": "late-decision"},
        json={"record": {"event": "submitted", "prompt_version": "p1", "agent_version": "a1"}},
    )

    assert all(response.status_code == 409 for response in (ticket, follow_up, decision)), [
        (response.status_code, response.text) for response in (ticket, follow_up, decision)
    ]
    assert not [item for item in api.store.query("ticket") if item["claim_id"] == env.id]
    claim = api.get_claim(env.id)
    assert not claim.get("follow_up") and not claim["decisions"]


def test_crashed_run_is_retried_once_then_escalated_when_the_retry_also_fails(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _, first = _dispatch(env)
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)  # no heartbeat: the agent crashed

    assert _sweep(env)
    assert not _sweep(env)  # a repeated pass does not schedule a second retry
    assert env.published == [(f"{api.EVENT_PREFIX}.Submitted", {"attempt": 1})]
    assert api.get_claim(env.id)["run"]["state"] == "retry_pending"

    outcome, second = _dispatch(env, attempt=1)
    assert outcome == "dispatched"
    assert env.dispatched[-1]["attempt"] == 1 and env.dispatched[-1]["_dispatch_run_token"] == second
    assert api.store.get("dispatch", f"{env.id}|submitted||a1")["state"] == "dispatched"
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)

    assert _sweep(env)
    assert api.get_claim(env.id)["status"] == "human_triage"
    assert _recoveries(env) == [
        ("run_redispatched", {"event": "submitted", "attempt": 0, "reason": "run_ended"}),
        ("run_watchdog_escalated", {"event": "submitted", "attempt": 1, "reason": "run_ended"}),
    ]
    assert len(env.published) == 1


def test_retry_attempt_survives_kill_switch_hold_and_release(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _dispatch(env)
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)
    assert _sweep(env)

    event_type = f"{api.EVENT_PREFIX}.Submitted"
    retry_message = {"id": "retry-event", "type": event_type,
                     "data": {api.RECORD_ID_FIELD: env.id, "attempt": 1}}
    env.client.put("/admin/config", json={"kill_switch": True})
    assert api.handle_message(retry_message) == "held"
    assert api.get_claim(env.id)["held_events"][0]["data"]["attempt"] == 1

    env.client.put("/admin/config", json={"kill_switch": False})
    assert env.client.post("/admin/release-held").status_code == 200
    assert env.published[-1] == (event_type, {"attempt": 1, "released": True})

    outcome, _ = _dispatch(env, attempt=1)
    assert outcome == "dispatched"
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)
    assert _sweep(env)
    assert api.get_claim(env.id)["status"] == "human_triage"
    assert len(env.published) == 2
    assert len(env.dispatched) == 2

    outcome, _ = _dispatch(env, attempt=1)
    assert outcome in ("stale_retry", "duplicate")
    assert len(env.dispatched) == 2


def test_late_original_run_cannot_override_the_retry(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _, first = _dispatch(env)
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)
    assert _sweep(env)
    _, second = _dispatch(env, attempt=1)

    late = main.triage(AgentApi(env.client, first), {api.RECORD_ID_FIELD: env.id, "event": "submitted"}, "resp-1")
    retry = main.triage(AgentApi(env.client, second),
                        {api.RECORD_ID_FIELD: env.id, "event": "submitted", "attempt": 1}, "resp-2")

    claim = api.get_claim(env.id)
    tickets = [t for t in api.store.query("ticket") if t["claim_id"] == env.id]
    assert late["outcome"] == "route_rejected" and retry["outcome"] == "routed:standard_adjuster"
    assert claim["status"] == "routed" and len(tickets) == 1
    assert [d["response_id"] for d in claim["decisions"]] == ["resp-2"]
    rejected = [e["detail"] for e in api.store.query(f"ev|{env.id}") if e["kind"] == "rejected_by_api"]
    assert {(d["action"], d["current_status"]) for d in rejected} == {("route", "superseded"),
                                                                       ("decision", "superseded")}


def test_retry_delivered_after_escalation_is_not_dispatched(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _dispatch(env)
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)
    assert _sweep(env)
    env.clock.advance(api.AGENT_RUN_TIMEOUT_SECONDS)  # the retry waited behind the cap until its deadline
    assert _sweep(env)
    dispatched = len(env.dispatched)

    outcome, _ = _dispatch(env, attempt=1)

    assert outcome == "stale_retry" and len(env.dispatched) == dispatched
    assert api.get_claim(env.id)["status"] == "human_triage"
    assert [kind for kind, _ in _recoveries(env)] == ["run_redispatched", "run_watchdog_escalated"]


def test_expired_sla_escalates_instead_of_retrying(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _dispatch(env)
    env.clock.advance(SLA_S + 1)

    assert _sweep(env)
    assert api.get_claim(env.id)["status"] == "human_triage" and not env.published


def test_finished_run_is_left_alone(env):
    _, token = _dispatch(env)
    main.triage(AgentApi(env.client, token), {api.RECORD_ID_FIELD: env.id, "event": "submitted"}, "resp-1")
    api.release_run_slot(token)
    env.clock.advance(api.AGENT_RUN_TIMEOUT_SECONDS + 1)

    assert not _sweep(env)
    assert api.get_claim(env.id)["status"] == "routed" and not _recoveries(env)


def test_retry_that_fails_before_acceptance_is_dispatched_on_redelivery(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _dispatch(env)
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)
    assert _sweep(env)

    def rejected(_cid, _payload):
        raise api.RoutineDispatchRejected(503)
    with monkeypatch.context() as patch:
        patch.setattr(api, "dispatch_to_routine", rejected)
        with pytest.raises(api.RoutineDispatchRejected):
            _dispatch(env, attempt=1)

    outcome, token = _dispatch(env, attempt=1)  # Service Bus redelivers the abandoned message

    assert outcome == "dispatched"
    run = api.get_claim(env.id)["run"]
    assert (run["attempt"], run["state"], run["token"]) == (1, "accepted", token)


def test_approval_resume_retry_is_not_blocked_by_the_late_original(env, monkeypatch):
    monkeypatch.setattr(api, "AGENT_RUN_RETRY", True)
    _dispatch(env)
    api.store.put("approval", "APR-ABC123", {
        "id": "APR-ABC123", "claim_id": env.id, "kind": "routing", "status": "approved", "decision": "approve",
        "proposed_route": "complex_large_loss", "decided_route": "complex_large_loss", "decided_by": "reviewer",
        "requested_by": "agent", "requested_at": env.clock.now.isoformat(), "decided_at": env.clock.now.isoformat()})

    def decided(claim):
        claim.update(status="approval_decided")
        claim["timings"]["approval_decided_at"] = env.clock.now.isoformat()
    api.mutate_claim(env.id, decided)
    approval = {"type": f"{api.EVENT_PREFIX}.ApprovalDecided", "approvalId": "APR-ABC123"}
    _, first = _dispatch(env, **approval)
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)
    assert _sweep(env)
    _, second = _dispatch(env, attempt=1, **approval)
    pointer = {api.RECORD_ID_FIELD: env.id, "event": "approval_decided", "approvalId": "APR-ABC123"}

    late = main.triage(AgentApi(env.client, first), pointer, "resp-1")
    retry = main.triage(AgentApi(env.client, second), {**pointer, "attempt": 1}, "resp-2")

    assert late["status"] == 409 and retry["status"] == 200
    claim = api.get_claim(env.id)
    assert claim["status"] == "routed" and claim["triage"]["route"] == "complex_large_loss"


def test_stalled_approval_resume_is_escalated(env):
    _dispatch(env)

    def decided(claim):
        claim.update(status="approval_decided")
        claim["timings"]["approval_decided_at"] = env.clock.now.isoformat()
    api.mutate_claim(env.id, decided)
    outcome, _ = _dispatch(env, type=f"{api.EVENT_PREFIX}.ApprovalDecided", approvalId="APR-ABC123")
    assert outcome == "dispatched"
    assert api.get_claim(env.id)["run"]["kind"] == "approval_decided"
    env.clock.advance(api.RUN_SLOT_LEASE_SECONDS + 1)

    assert _sweep(env)
    assert api.get_claim(env.id)["status"] == "human_triage"
    assert _recoveries(env)[-1] == ("run_watchdog_escalated",
                                    {"event": "approval_decided", "attempt": 0, "reason": "run_ended"})
