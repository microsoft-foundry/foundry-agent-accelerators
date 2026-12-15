"""Characterize persisted state and recovery behavior at each triage write boundary."""

from datetime import datetime, timedelta, timezone

import pytest

import app as api
import main
import scenarios
from fastapi.testclient import TestClient

pytestmark = pytest.mark.reference_pack("claims")
AGENT = {"x-dev-kind": "agent"}


class InjectedCrash(RuntimeError):
    pass


class CrashAPI:
    def __init__(self, client, crash_point):
        self.client = client
        self.crash_point = crash_point
        self.crashed = False
        self.last_write = None
        self.tr = type("Trace", (), {"trace_id": "crash-test"})()
        self.platform = {}

    def call(self, method, path, body=None, key=None):
        target = {
            "before_route": "/route",
            "after_route": "/route",
            "after_ticket": "/tickets",
            "after_decision": "/decision",
        }[self.crash_point]
        is_target = path.endswith(target)
        if is_target:
            self.last_write = method, path, body, key
            if self.crash_point == "before_route" and not self.crashed:
                self.crashed = True
                raise InjectedCrash("crash before route request")

        response = self.client.request(
            method,
            path,
            json=body,
            headers={**AGENT, **({"Idempotency-Key": key} if key else {})},
        )
        if is_target and self.crash_point != "before_route" and not self.crashed:
            self.crashed = True
            raise InjectedCrash("crash after persisted write")
        return response.status_code, response.json()

    def replay_last_write(self):
        method, path, body, key = self.last_write
        return self.client.request(
            method,
            path,
            json=body,
            headers={**AGENT, "Idempotency-Key": key},
        )


@pytest.fixture()
def client():
    with TestClient(api.app) as test_client:
        test_client.post("/admin/reset")
        test_client.put("/admin/config", json={"kill_switch": False})
        yield test_client


def _submit_clean_claim(client):
    plan = scenarios.build("s1_glass_clean")
    for policy in plan["policies"]:
        assert client.post("/policies", json=policy).status_code == 200
    for history in plan["history"]:
        client.post("/claims", json={**history, "history_only": True})
    return client.post("/claims", json={**plan["claims"][0], "scenario": "s1_glass_clean"}).json()["id"]


def _persisted_state(claim_id):
    claim = api.get_claim(claim_id)
    tickets = [ticket for ticket in api.store.query("ticket") if ticket["claim_id"] == claim_id]
    return claim, tickets, claim.get("decisions", [])


def _event_count(client, claim_id, kind):
    events = client.get(f"/claims/{claim_id}/audit").json()["events"]
    return sum(event["kind"] == kind for event in events)


def _crash_run(client, monkeypatch, crash_point):
    claim_id = _submit_clean_claim(client)
    output = {
        "route": "standard_adjuster",
        "brief": {"summary": "Clean glass claim for human review."},
        "assessment": "Covered glass damage.",
        "confidence": 0.9,
        "priority": "P2",
        "rationale": ["The claim is eligible for the standard adjuster queue."],
        "policy_citations": [],
    }
    monkeypatch.setattr(
        main,
        "assess_with_langgraph",
        lambda *_args: (output, {"total": 12}, [], {"via": "bundled"}, 10),
    )
    agent_api = CrashAPI(client, crash_point)
    pointer = {main.RECORD_ID_FIELD: claim_id, "event": "submitted"}
    with pytest.raises(InjectedCrash):
        main.triage(agent_api, pointer, "response-before-crash")
    return claim_id, agent_api, pointer


def _age_route(claim_id):
    old_route = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    api.mutate_claim(claim_id, lambda current: current["timings"].update(routed_at=old_route))


@pytest.mark.parametrize(
    ("crash_point", "expected_status", "expected_route", "expected_tickets", "expected_decisions"),
    [
        ("before_route", "triaging", None, 0, 0),
        ("after_route", "routed", "standard_adjuster", 0, 0),
        ("after_ticket", "routed", "standard_adjuster", 1, 0),
        ("after_decision", "routed", "standard_adjuster", 1, 1),
    ],
)
def test_crash_after_partial_triage_writes_preserves_auditable_state(
    client, monkeypatch, crash_point, expected_status, expected_route, expected_tickets, expected_decisions
):
    claim_id, agent_api, pointer = _crash_run(client, monkeypatch, crash_point)

    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == expected_status
    assert claim["triage"].get("route") == expected_route
    assert len(tickets) == expected_tickets
    assert len(decisions) == expected_decisions
    assert _event_count(client, claim_id, "routed") == int(expected_route is not None)
    assert _event_count(client, claim_id, "ticket_created") == expected_tickets
    assert _event_count(client, claim_id, "decision_recorded") == expected_decisions

    if crash_point == "before_route":
        old_submission = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        api.mutate_claim(claim_id, lambda current: current["timings"].update(submitted_at=old_submission))
        assert api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)
        assert _event_count(client, claim_id, "sla_sweeper_to_human") == 1
    else:
        _age_route(claim_id)
        expected_reconciled = crash_point in {"after_route", "after_ticket"}
        assert api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60) is expected_reconciled
        assert _event_count(client, claim_id, "recovered_partial") == int(expected_reconciled)
        assert agent_api.last_write is not None
        first_replay = agent_api.replay_last_write()
        second_replay = agent_api.replay_last_write()
        assert first_replay.headers.get("Idempotent-Replay") == "true"
        assert second_replay.headers.get("Idempotent-Replay") == "true"

    claim, tickets, decisions = _persisted_state(claim_id)
    expected_status_after_recovery = (
        "human_triage" if crash_point in {"before_route", "after_route", "after_ticket"} else "routed"
    )
    assert claim["status"] == expected_status_after_recovery
    assert len(tickets) == expected_tickets
    assert len(decisions) == expected_decisions
    assert _event_count(client, claim_id, "routed") == int(expected_route is not None)
    assert _event_count(client, claim_id, "ticket_created") == expected_tickets
    assert _event_count(client, claim_id, "decision_recorded") == expected_decisions

    # Re-dispatching the pointer does not resume a routed (or swept) claim or duplicate business writes.
    first_retry = main.triage(agent_api, pointer, "response-retry-1")
    second_retry = main.triage(agent_api, pointer, "response-retry-2")
    assert first_retry["outcome"] == second_retry["outcome"] == "skipped"
    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == expected_status_after_recovery
    assert len(tickets) == expected_tickets
    assert len(decisions) == expected_decisions


def test_repeated_sweeps_escalate_one_routed_partial_and_audit_reason(client, monkeypatch):
    claim_id, _, _ = _crash_run(client, monkeypatch, "after_route")
    _age_route(claim_id)

    assert api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)
    assert not api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)

    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == "human_triage" and claim["sla_breach"]
    assert not tickets and not decisions
    recovered = [event for event in client.get(f"/claims/{claim_id}/audit").json()["events"]
                 if event["kind"] == "recovered_partial"]
    assert len(recovered) == 1
    assert recovered[0]["id"] == f"{claim_id}:recovered_partial:{claim['timings']['routed_at']}"
    assert recovered[0]["detail"] == {
        "previous_status": "routed",
        "route": "standard_adjuster",
        "missing_artifacts": ["ticket", "decision"],
        "ticket_ids": [],
        "action": "escalated_to_human",
    }


def test_concurrent_sweeps_escalate_a_routed_partial_once(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    claim_id, _, _ = _crash_run(client, monkeypatch, "after_ticket")
    _age_route(claim_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: api.sweep_claim(api.get_claim(claim_id), 10 * 60), range(2)))

    assert sum(results) == 1
    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == "human_triage" and len(tickets) == 1 and not decisions
    assert _event_count(client, claim_id, "recovered_partial") == 1


def test_human_feedback_prevents_partial_reconciliation(client, monkeypatch):
    claim_id, _, _ = _crash_run(client, monkeypatch, "after_ticket")
    claim, tickets, _ = _persisted_state(claim_id)
    ticket_id = tickets[0]["id"]
    feedback = client.post(f"/tickets/{ticket_id}/feedback", json={"rating": "partly", "note": "Reviewed by an adjuster"})
    assert feedback.status_code == 200
    _age_route(claim_id)

    assert not api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)
    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == "routed"
    assert claim["triage"]["human_feedback_at"]
    assert tickets[0]["feedback"]["note"] == "Reviewed by an adjuster"
    assert not decisions
    assert _event_count(client, claim_id, "recovered_partial") == 0


def test_human_approval_is_preserved_when_partial_escalates(client, monkeypatch):
    claim_id, _, _ = _crash_run(client, monkeypatch, "after_route")
    approval = {
        "id": "approval-human-review",
        "claim_id": claim_id,
        "status": "approved",
        "decision": "approve",
        "proposed_route": "standard_adjuster",
        "decided_route": "standard_adjuster",
        "decided_by": "adjuster",
        "decided_at": api.rules.now(),
    }
    api.store.put("approval", approval["id"], approval)
    api.mutate_claim(
        claim_id,
        lambda current: current["timings"].update(
            approval_decided_at=approval["decided_at"]
        ),
    )
    _age_route(claim_id)

    assert api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)

    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == "human_triage"
    assert claim["triage"]["route"] == "standard_adjuster"
    persisted_approval = api.store.get("approval", approval["id"])
    assert persisted_approval["status"] == "approved"
    assert persisted_approval["decision"] == "approve"
    assert persisted_approval["decided_route"] == "standard_adjuster"
    assert not tickets and not decisions
    assert _event_count(client, claim_id, "recovered_partial") == 1


def test_recent_routed_partial_waits_for_sla_window(client, monkeypatch):
    claim_id, _, _ = _crash_run(client, monkeypatch, "after_route")

    assert not api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)
    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == "routed" and not tickets and not decisions
    assert _event_count(client, claim_id, "recovered_partial") == 0


def test_concurrent_human_close_wins_over_partial_reconciliation(client, monkeypatch):
    claim_id, _, _ = _crash_run(client, monkeypatch, "after_route")
    _age_route(claim_id)
    mutate = api.mutate_claim

    def close_before_recovery(claim_id, update):
        mutate(claim_id, lambda current: current.update(
            status="closed", resolution={"outcome": "withdrawn", "closed_by": "adjuster"}
        ))
        return mutate(claim_id, update)

    monkeypatch.setattr(api, "mutate_claim", close_before_recovery)
    assert not api.sweep_claim(api.get_claim(claim_id), limit_s=10 * 60)

    claim, tickets, decisions = _persisted_state(claim_id)
    assert claim["status"] == "closed"
    assert claim["resolution"]["closed_by"] == "adjuster"
    assert not tickets and not decisions
    assert _event_count(client, claim_id, "recovered_partial") == 0
