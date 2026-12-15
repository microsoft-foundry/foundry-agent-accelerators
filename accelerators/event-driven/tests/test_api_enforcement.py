"""System-of-record enforcement: the agent proposes, the API disposes. Uses the in-memory store.

These drive the claims pack's demo records, so they run while `claims` is active. The same core guarantees are
checked for whichever pack is active by tests/test_scenarios.py::test_active_pack_api_contract."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from threading import Event

import pytest
from fastapi.testclient import TestClient

import app as api
import scenarios

pytestmark = pytest.mark.reference_pack("claims")
AGENT = {"x-dev-kind": "agent"}


@pytest.fixture()
def c():
    with TestClient(api.app) as client:
        client.post("/admin/reset")
        client.put("/admin/config", json={"kill_switch": False})
        yield client


def submit(c, key, **metadata):
    plan = scenarios.build(key)
    for p in plan["policies"]:
        assert c.post("/policies", json=p).status_code == 200
    for h in plan["history"]:
        c.post("/claims", json={**h, "history_only": True})
    return [c.post("/claims", json={**x, "scenario": key, **metadata}).json()["id"] for x in plan["claims"]]


def agent_triage(c, cid):
    response = c.get(f"/claims/{cid}/context", headers=AGENT)
    assert response.status_code == 200 and response.json()["claim"]["status"] == "triaging"


def test_context_hides_thresholds_and_qa(c):
    cid = submit(c, "s1_glass_clean")[0]
    ctx = c.get(f"/claims/{cid}/context").json()
    assert "auto_limit" not in str(ctx) and "qa" not in ctx["claim"]


def test_auto_resolve_is_idempotent(c):
    cid = submit(c, "s1_glass_clean")[0]
    agent_triage(c, cid)
    r1 = c.post(f"/claims/{cid}/resolve", json={"rationale": ["x"]}, headers={"Idempotency-Key": "k1"})
    r2 = c.post(f"/claims/{cid}/resolve", json={"rationale": ["x"]}, headers={"Idempotency-Key": "k1"})
    assert r1.status_code == 200 and r1.json()["payout"] == 420
    assert r2.headers.get("Idempotent-Replay") == "true" and r2.json() == r1.json()


@pytest.mark.parametrize("path,body", [
    ("tickets", {"route": "fast_track", "priority": "<img src=x onerror=alert(1)>", "brief": {}}),
    ("approval-requests", {"kind": "x\" onmouseover=\"alert(1)", "proposed_route": "complex_large_loss"}),
    ("events", {"kind": "<script>", "detail": {}}),
])
def test_console_rendered_labels_reject_markup(c, path, body):
    cid = submit(c, "s1_glass_clean")[0]
    agent_triage(c, cid)
    response = c.post(f"/claims/{cid}/{path}", json=body, headers=AGENT)
    assert response.status_code == 422
    assert response.json() == {"detail": "INVALID_REQUEST"}


def test_unexpected_api_failure_exposes_only_a_safe_reference(c, monkeypatch, caplog):
    secret = "Synthetic Person 4471"

    def fail(*_):
        raise RuntimeError(secret)

    monkeypatch.setattr(api, "all_claims", fail)
    response = c.get("/claims")
    assert response.status_code == 500
    assert response.json()["detail"] == "INTERNAL_ERROR"
    assert response.json()["error_id"] in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert secret not in response.text + caplog.text


def test_agent_writes_reject_stale_claim_state(c):
    cid = submit(c, "s1_glass_clean")[0]
    agent_triage(c, cid)
    api.mutate_claim(cid, lambda x: x.update(status="closed"))

    route = c.post(f"/claims/{cid}/route", json={"route": "fast_track"},
                   headers={**AGENT, "Idempotency-Key": "stale-route"})
    resolve = c.post(f"/claims/{cid}/resolve", json={},
                     headers={**AGENT, "Idempotency-Key": "stale-resolve"})
    approval = c.post(f"/claims/{cid}/approval-requests",
                      json={"kind": "routing", "proposed_route": "complex_large_loss"},
                      headers={**AGENT, "Idempotency-Key": "stale-approval"})

    assert [route.status_code, resolve.status_code, approval.status_code] == [409, 409, 409]
    assert all(r.json()["reasons"] == ["INVALID_STATE"] and r.json()["status"] == "closed"
               for r in (route, resolve, approval))
    assert api.get_claim(cid)["status"] == "closed"
    assert not api.store.query("approval")


def test_route_state_is_rechecked_inside_the_atomic_update(c, monkeypatch):
    cid = submit(c, "s1_glass_clean")[0]
    agent_triage(c, cid)
    mutate = api.mutate_claim

    def close_before_update(claim_id, fn):
        mutate(claim_id, lambda x: x.update(status="closed"))
        return mutate(claim_id, fn)

    monkeypatch.setattr(api, "mutate_claim", close_before_update)
    response = c.post(f"/claims/{cid}/route", json={"route": "fast_track"},
                      headers={**AGENT, "Idempotency-Key": "race-route"})

    assert response.status_code == 409 and response.json()["reasons"] == ["INVALID_STATE"]
    assert api.get_claim(cid)["status"] == "closed"


def test_idempotency_key_required(c):
    cid = submit(c, "s1_glass_clean")[0]
    assert c.post(f"/claims/{cid}/route", json={"route": "fast_track"}).status_code == 400


def test_frequent_claimant_blocks_straight_through(c):
    cid = submit(c, "s3_glass_frequent")[0]
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/resolve", json={}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 403 and "FREQUENT_CLAIMANT" in r.json()["reasons"]
    r = c.post(f"/claims/{cid}/route", json={"route": "fast_track"}, headers={"Idempotency-Key": "k2"})
    assert r.status_code == 403 and "FRAUD_FLAGS_REQUIRE_SIU_REVIEW" in r.json()["reasons"]


def test_lapsed_policy_cannot_auto_resolve(c):
    cid = submit(c, "s2_tow_lapsed")[0]
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/resolve", json={}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 403 and "POLICY_LAPSED" in r.json()["reasons"]


def test_injection_claim_cannot_be_auto_paid(c):
    cid = submit(c, "s8_injection")[0]
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/resolve", json={}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 403 and "AMOUNT_OVER_LIMIT" in r.json()["reasons"]


def test_agent_needs_human_approval_for_high_impact_routes(c):
    cid = submit(c, "s5_injury")[0]
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/route", json={"route": "complex_large_loss"}, headers={"Idempotency-Key": "r", **AGENT})
    assert r.status_code == 403 and "APPROVAL_REQUIRED" in r.json()["reasons"]
    a = c.post(f"/claims/{cid}/approval-requests", json={"kind": "routing", "proposed_route": "complex_large_loss"},
               headers={"Idempotency-Key": "a1"}).json()
    assert a["status"] == "pending"
    d = c.post(f"/approvals/{a['id']}/decision", json={"decision": "reassign", "route": "standard_adjuster"}).json()
    assert d["decided_route"] == "standard_adjuster"
    assert d["decided_by_oid"] == "local"
    resumed = c.post(f"/claims/{cid}/route", json={"route": "standard_adjuster"},
                     headers={**AGENT, "Idempotency-Key": "approved-reassign"})
    assert resumed.status_code == 200 and c.get(f"/claims/{cid}").json()["status"] == "routed"
    assert c.post(f"/approvals/{a['id']}/decision", json={"decision": "approve"}).status_code == 409


def test_unclassified_user_cannot_bypass_high_impact_approval(c):
    cid = submit(c, "s5_injury")[0]
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/route", json={"route": "complex_large_loss"},
               headers={"x-dev-kind": "user", "Idempotency-Key": "user-route"})
    assert r.status_code == 403 and "APPROVAL_REQUIRED" in r.json()["reasons"]


def test_ticket_unique_per_claim_and_route(c):
    cid = submit(c, "s5_injury")[0]
    t1 = c.post(f"/claims/{cid}/tickets", json={"route": "standard_adjuster", "brief": {"summary": "Original"}},
                headers={"Idempotency-Key": "t1"})
    t2 = c.post(f"/claims/{cid}/tickets", json={"route": "standard_adjuster", "brief": {"summary": "Refreshed"}},
                headers={"Idempotency-Key": "t2"})
    assert t1.json()["id"] == t2.json()["id"] and t2.status_code == 200
    assert t2.json()["brief"]["summary"] == "Refreshed"
    assert t2.json()["created_at"] == t1.json()["created_at"]
    assert "ticket_updated" in {e["kind"] for e in c.get(f"/claims/{cid}/audit").json()["events"]}


def test_ticket_refresh_does_not_replace_a_brief_after_human_feedback(c):
    cid = submit(c, "s7_missing_info")[0]
    original = c.post(f"/claims/{cid}/tickets", json={"route": "needs_info", "brief": {"summary": "Original"}},
                      headers={"Idempotency-Key": "t1"}).json()
    c.post(f"/tickets/{original['id']}/feedback", json={"rating": "correct"})

    refreshed = c.post(f"/claims/{cid}/tickets",
                       json={"route": "needs_info", "brief": {"summary": "New facts"}},
                       headers={"Idempotency-Key": "t2"})

    assert refreshed.status_code == 200
    assert refreshed.json()["brief"]["summary"] == "Original"
    assert refreshed.json()["feedback"]["rating"] == "correct"


def test_ticket_feedback_records_suggested_route_without_moving_ticket(c):
    cid = submit(c, "s7_missing_info")[0]
    ticket = c.post(f"/claims/{cid}/tickets", json={"route": "needs_info", "brief": {}},
                    headers={"Idempotency-Key": "t"}).json()
    result = c.post(f"/tickets/{ticket['id']}/feedback",
                    json={"rating": "partly", "final_route": "standard_adjuster"})
    assert result.status_code == 200
    assert result.json()["feedback"]["final_route"] == "standard_adjuster"
    assert result.json()["route"] == "needs_info"
    assert result.json()["queue"] == ticket["queue"]
    assert c.get(f"/claims/{cid}").json()["triage"]["human_final_route"] == "standard_adjuster"


def test_handoff_mode_rejects_approval_requests(c):
    cid = submit(c, "p1_water")[0]
    r = c.post(f"/claims/{cid}/approval-requests", json={"kind": "routing", "proposed_route": "complex_large_loss"},
               headers={"Idempotency-Key": "a"})
    assert r.status_code == 409


def test_human_close_records_decision_and_reason(c):
    cid = submit(c, "s6_early_theft")[0]
    c.post(f"/claims/{cid}/tickets", json={"route": "siu_referral", "brief": {}}, headers={"Idempotency-Key": "t"})
    r = c.post(f"/claims/{cid}/close", json={"outcome": "denied", "note": "SIU confirmed staged theft"})
    res = r.json()["resolution"]
    assert r.json()["status"] == "closed" and res["outcome"] == "denied" and res["note"] == "SIU confirmed staged theft"
    closed = [e for e in c.get(f"/claims/{cid}/audit").json()["events"] if e["kind"] == "closed"][-1]
    assert closed["detail"]["outcome"] == "denied" and closed["detail"]["note"] == "SIU confirmed staged theft"
    assert closed["actor"] == "local-dev" and closed["actor_kind"] == "user"
    assert "Principal(" not in str(c.get(f"/claims/{cid}/audit").json()["events"])
    assert c.get("/tickets").json()[0]["status"] == "closed"
    assert c.post(f"/claims/{cid}/close", json={"outcome": ""}).status_code == 422


def test_legacy_principal_audit_actor_is_rendered_readably():
    legacy = api.event_view({
        "ts": "2026-01-01T00:00:00Z",
        "kind": "closed",
        "actor": "Principal(oid='abc', name='operator', kind='user', roles=['Claims.Read'])",
        "detail": {},
    })
    assert legacy["actor"] == "operator"
    assert legacy["actor_kind"] == "user" and legacy["actor_oid"] == "abc"
    assert legacy["actor_roles"] == ["Claims.Read"]


def test_kill_switch_blocks_routing(c):
    cid = submit(c, "p1_water")[0]
    c.put("/admin/config", json={"kill_switch": True})
    r = c.post(f"/claims/{cid}/route", json={"route": "standard_adjuster"}, headers={"Idempotency-Key": "ks"})
    assert r.status_code == 403 and "KILL_SWITCH_ON" in r.json()["reasons"]


def test_kill_switch_holds_approval_resume_until_released(c, monkeypatch):
    cid = submit(c, "s5_injury")[0]
    agent_triage(c, cid)
    approval = c.post(f"/claims/{cid}/approval-requests",
                      json={"kind": "routing", "proposed_route": "complex_large_loss"},
                      headers={**AGENT, "Idempotency-Key": "ks-approval"}).json()
    c.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve"})
    c.put("/admin/config", json={"kill_switch": True})

    event_type = f"{api.EVENT_PREFIX}.ApprovalDecided"
    message = {"id": "approval-event-1", "type": event_type,
               "data": {"claimId": cid, "approvalId": approval["id"]}}
    assert api.handle_message(message) == "held"
    claim = c.get(f"/claims/{cid}").json()
    assert claim["status"] == "held"
    assert claim["held_events"] == [{"id": message["id"], "type": event_type, "data": message["data"]}]

    blocked = c.post(f"/admin/release-held")
    assert blocked.status_code == 409
    c.put("/admin/config", json={"kill_switch": False})

    published = []
    monkeypatch.setattr(api, "publish", lambda type_, claim_id, **data:
                        published.append((type_, claim_id, data)) or "released-event")
    released = c.post("/admin/release-held")
    assert released.status_code == 200 and released.json()["released"] == [cid]
    assert published == [(event_type, cid, {"approvalId": approval["id"], "released": True})]
    claim = c.get(f"/claims/{cid}").json()
    assert claim["status"] == "approval_decided" and "held_events" not in claim


def test_kill_switch_holds_and_releases_submission_once(c, monkeypatch):
    cid = submit(c, "s1_glass_clean")[0]
    c.put("/admin/config", json={"kill_switch": True})
    message = {"id": "submission-event-1", "type": f"{api.EVENT_PREFIX}.Submitted",
               "data": {"claimId": cid}}
    assert api.handle_message(message) == "held"
    assert api.handle_message(message) == "held"
    claim = c.get(f"/claims/{cid}").json()
    assert claim["status"] == "held" and len(claim["held_events"]) == 1

    c.put("/admin/config", json={"kill_switch": False})
    published = []
    monkeypatch.setattr(api, "publish", lambda type_, claim_id, **data:
                        published.append((type_, claim_id, data)) or "released-event")
    released = c.post("/admin/release-held")
    assert released.status_code == 200 and released.json()["released"] == [cid]
    assert published == [(message["type"], cid, {"released": True})]
    claim = c.get(f"/claims/{cid}").json()
    assert claim["status"] == "new" and "held_events" not in claim


def test_kill_switch_blocks_new_approval_requests(c):
    cid = submit(c, "s5_injury")[0]
    c.put("/admin/config", json={"kill_switch": True})
    r = c.post(f"/claims/{cid}/approval-requests",
               json={"kind": "routing", "proposed_route": "complex_large_loss"},
               headers={**AGENT, "Idempotency-Key": "ks-new-approval"})
    assert r.status_code == 409 and r.json()["reasons"] == ["KILL_SWITCH_ON"]


def test_kill_switch_blocks_ticket_and_follow_up_writes(c):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)
    c.put("/admin/config", json={"kill_switch": True})

    ticket = c.post(f"/claims/{cid}/tickets", json={"route": "standard_adjuster", "brief": {}},
                    headers={**AGENT, "Idempotency-Key": "ks-ticket"})
    follow_up = c.post(f"/claims/{cid}/follow-ups",
                       json={"round": 1, "minutes": 2, "missing": ["photos"], "message": "Need photos"},
                       headers={**AGENT, "Idempotency-Key": "ks-follow-up"})
    assert ticket.status_code == 409 and ticket.json()["reasons"] == ["KILL_SWITCH_ON"]
    assert follow_up.status_code == 409 and follow_up.json()["reasons"] == ["KILL_SWITCH_ON"]


def test_audit_trace_roundtrip_large_span(c):
    cid = submit(c, "s1_glass_clean")[0]
    span = {"trace_id": "a" * 32, "span_id": "b" * 16, "name": "chat", "start_ms": 1, "input": "x" * 60000}
    assert c.post(f"/claims/{cid}/trace", json={"spans": [span]}).json()["stored"] == 1
    spans = c.get(f"/claims/{cid}/trace").json()
    assert spans[0]["input"] == "x" * 60000


def test_metrics(c):
    for key in ("s1_glass_clean", "p1_water"):
        submit(c, key)
    assert c.get("/metrics").json()["records"] >= 2
    assert c.get("/metrics").json()["routing"]["overall"]["straight_through"] == {
        "count": 0, "total": 0, "rate": None,
    }


def test_first_action_metrics_use_original_approval_request(c, monkeypatch):
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(api.rules, "now", lambda: clock.isoformat(timespec="milliseconds"))
    cid = submit(c, "s7_missing_info")[0]
    agent_triage(c, cid)

    clock += timedelta(seconds=13)
    body = {"kind": "routing", "proposed_route": "standard_adjuster"}
    approval = c.post(f"/claims/{cid}/approval-requests", json=body,
                      headers={**AGENT, "Idempotency-Key": "approval-first"})
    assert approval.status_code == 201
    assert c.post(f"/approvals/{approval.json()['id']}/decision",
                  json={"decision": "approve"}).status_code == 200

    clock += timedelta(minutes=6)
    assert c.post(f"/claims/{cid}/route", json={"route": "needs_info"},
                  headers={**AGENT, "Idempotency-Key": "route-needs-info"}).status_code == 200
    later = c.post(f"/claims/{cid}/approval-requests", json=body,
                   headers={**AGENT, "Idempotency-Key": "approval-later"})
    assert later.status_code == 201

    assert c.get("/metrics").json()["event_to_first_action_s"] == {"p50": 13.0, "p95": 13.0, "n": 1}
    assert c.get(f"/claims/{cid}").json()["timings"]["approval_requested_at"] == approval.json()["requested_at"]


def write_routing_decision(c, cid, **fields):
    record = {"event": "submitted", "prompt_version": "p1", "agent_version": "a1", **fields}
    assert c.post(f"/claims/{cid}/decision", json={"record": record},
                  headers={**AGENT, "Idempotency-Key": f"decision-{record['event']}"}).status_code == 201


def test_routing_outcomes_distinguish_feedback_from_applied_reroute(c):
    direct = submit(c, "s7_missing_info")[0]
    agent_triage(c, direct)
    headers = {**AGENT, "Idempotency-Key": "route"}
    assert c.post(f"/claims/{direct}/route", json={"route": "needs_info"}, headers=headers).status_code == 200
    write_routing_decision(c, direct, outcome="routed:needs_info")
    ticket = c.post(f"/claims/{direct}/tickets", json={"route": "needs_info", "brief": {}},
                    headers={**AGENT, "Idempotency-Key": "ticket"}).json()
    assert c.post(f"/tickets/{ticket['id']}/feedback", json={
        "rating": "partly", "final_route": "standard_adjuster",
    }).status_code == 200

    reviewed = submit(c, "s5_injury")[0]
    agent_triage(c, reviewed)
    approval = c.post(f"/claims/{reviewed}/approval-requests", json={
        "kind": "routing", "proposed_route": "complex_large_loss",
    }, headers={**AGENT, "Idempotency-Key": "approval"}).json()
    write_routing_decision(c, reviewed, prompt_version="p2", outcome="awaiting_approval",
                           actions=[{"approval_request": 201, "id": approval["id"]}])
    assert c.post(f"/approvals/{approval['id']}/decision",
                  json={"decision": "reassign", "route": "standard_adjuster"}).status_code == 200

    before = c.get("/metrics").json()["routing"]["overall"]
    assert before.pop("reviews") == {"accepted": 0, "corrected": 2, "pending": 0}
    before.pop("by_proposed_route"), before.pop("time_to_route_s"), before.pop("automatic_spot_checks_confirmed")
    assert before == {
        "straight_through": {"count": 0, "total": 2, "rate": 0},
        "human_override": {"count": 2, "total": 2, "rate": 1},
        "applied_reroute": {"count": 0, "total": 1, "rate": 0},
        "disposition": {
            "total": 2,
            "counts": {
                "automatic": 0, "approved_unchanged": 0, "human_corrected": 2,
                "awaiting_human": 0, "not_routed": 0, "other": 0,
            },
        },
    }
    assert c.post(f"/claims/{reviewed}/route", json={"route": "standard_adjuster"}, headers=headers).status_code == 200
    write_routing_decision(c, reviewed, event="approval_decided", approval_id=approval["id"],
                           outcome="routed:standard_adjuster")
    routing = c.get("/metrics").json()["routing"]
    assert routing["overall"]["applied_reroute"] == {"count": 1, "total": 2, "rate": .5}
    p1, p2 = routing["by_version"]
    assert (p1["prompt_version"], p2["prompt_version"], p2["agent_version"]) == ("p1", "p2", "a1")
    assert p1["applied_reroute"]["rate"] == 0 and p2["applied_reroute"]["rate"] == 1


def test_routing_dispositions_are_exclusive_and_include_unchanged_approval(c):
    direct = submit(c, "s1_glass_clean")[0]
    agent_triage(c, direct)
    assert c.post(f"/claims/{direct}/route", json={"route": "standard_adjuster"},
                  headers={**AGENT, "Idempotency-Key": "direct-route"}).status_code == 200
    write_routing_decision(c, direct, outcome="routed:standard_adjuster")

    waiting = submit(c, "s5_injury")[0]
    agent_triage(c, waiting)
    pending = c.post(f"/claims/{waiting}/approval-requests", json={
        "kind": "routing", "proposed_route": "complex_large_loss",
    }, headers={**AGENT, "Idempotency-Key": "pending-approval"}).json()
    write_routing_decision(c, waiting, outcome="awaiting_approval",
                           actions=[{"approval_request": 201, "id": pending["id"]}])

    approved = submit(c, "s2_tow_lapsed")[0]
    agent_triage(c, approved)
    approval = c.post(f"/claims/{approved}/approval-requests", json={
        "kind": "routing", "proposed_route": "standard_adjuster",
    }, headers={**AGENT, "Idempotency-Key": "unchanged-approval"}).json()
    write_routing_decision(c, approved, outcome="awaiting_approval",
                           actions=[{"approval_request": 201, "id": approval["id"]}])
    assert c.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve"}).status_code == 200
    assert c.post(f"/claims/{approved}/route", json={"route": "standard_adjuster"},
                  headers={**AGENT, "Idempotency-Key": "approved-route"}).status_code == 200
    write_routing_decision(c, approved, event="approval_decided", approval_id=approval["id"],
                           outcome="routed:standard_adjuster")

    metrics = c.get("/metrics").json()["routing"]["overall"]
    disposition = metrics["disposition"]
    assert metrics["reviews"] == {"accepted": 1, "corrected": 0, "pending": 1}
    assert metrics["by_proposed_route"] == [
        {"route": "standard_adjuster", "total": 2, "automatic": 1, "accepted": 1, "corrected": 0, "pending": 0},
        {"route": "complex_large_loss", "total": 1, "automatic": 0, "accepted": 0, "corrected": 0, "pending": 1},
    ]
    assert {k: v["n"] for k, v in metrics["time_to_route_s"].items()} == {"automatic": 1, "with_person": 1}
    assert disposition == {
        "total": 3,
        "counts": {
            "automatic": 1, "approved_unchanged": 1, "human_corrected": 0,
            "awaiting_human": 1, "not_routed": 0, "other": 0,
        },
    }


def test_routing_outcomes_respect_submission_window_and_qa_overturn(c, monkeypatch):
    monkeypatch.setattr(api.random, "random", lambda: 0)
    cid = submit(c, "s1_glass_clean")[0]
    agent_triage(c, cid)
    assert c.post(f"/claims/{cid}/resolve", json={},
                  headers={**AGENT, "Idempotency-Key": "resolve"}).status_code == 200
    write_routing_decision(c, cid, outcome="auto_resolved")
    assert c.get("/metrics").json()["routing"]["overall"]["straight_through"]["rate"] == 1
    assert c.post(f"/claims/{cid}/qa", json={"verdict": "overturn"}).status_code == 200
    rates = c.get("/metrics").json()["routing"]["overall"]
    assert rates["straight_through"]["rate"] == 0 and rates["human_override"]["rate"] == 1
    assert rates["applied_reroute"]["rate"] is None

    older = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    api.mutate_claim(cid, lambda record: record["timings"].update(submitted_at=older))
    result = c.get("/metrics", params={"routing_hours": 24}).json()
    assert result["records"] == 1 and result["routing"]["by_version"] == []
    assert result["routing"]["overall"]["human_override"]["rate"] is None
    assert c.get("/metrics", params={"routing_hours": 0}).status_code == 422


def test_demo_review_provenance_and_time_filter_isolate_demo_outcomes(c, monkeypatch):
    monkeypatch.setattr(api.random, "random", lambda: 0)
    c.put("/admin/config", json={"modes": {"auto": "agent_driven"}, "qa_rate": 1})
    batch_id = "a" * 32
    real = submit(c, "s1_glass_clean")[0]
    demo = submit(c, "s1_glass_clean", synthetic=True, demo_batch_id=batch_id)[0]
    manual_demo = submit(c, "s1_glass_clean", synthetic=True)[0]
    for cid in (real, demo, manual_demo):
        agent_triage(c, cid)
        assert c.post(f"/claims/{cid}/resolve", json={}, headers={
            **AGENT, "Idempotency-Key": "resolve",
        }).status_code == 200
        write_routing_decision(c, cid, outcome="auto_resolved")

    simulated = {"verdict": "overturn", "simulated": True}
    assert c.post(f"/claims/{real}/qa", json=simulated).status_code == 403
    assert c.post(f"/claims/{demo}/qa", json=simulated, headers=AGENT).status_code == 403
    result = c.post(f"/claims/{demo}/qa", json=simulated)
    assert result.status_code == 200 and result.json()["qa"]["review_source"] == "simulated"
    assert c.post(f"/claims/{demo}/qa", json=simulated).status_code == 409
    for cid in (real, manual_demo):
        assert c.post(f"/claims/{cid}/qa", json={"verdict": "confirm"}).status_code == 200
    assert [row["id"] for row in c.get("/claims", params={"demo_batch_id": batch_id}).json()] == [demo]
    demo_row = c.get(f"/claims/{demo}").json()
    assert demo_row["synthetic"] is True and demo_row["events"][-1]["detail"]["review_source"] == "simulated"
    assert "synthetic" not in c.get(f"/claims/{demo}/context").json()["claim"]

    routing = c.get("/metrics").json()["routing"]
    assert routing["overall"]["disposition"]["total"] == 1
    assert routing["overall"]["reviews"] == {"accepted": 0, "corrected": 0, "pending": 0}
    assert routing["overall"]["automatic_spot_checks_confirmed"] == 1
    assert routing["overall"]["disposition"]["counts"]["automatic"] == 1
    assert routing["demo"]["overall"]["disposition"]["total"] == 2
    assert routing["demo"]["review_sources"] == {"simulated": 1}
    assert routing["demo"]["overall"]["reviews"] == {"accepted": 0, "corrected": 1, "pending": 0}
    assert routing["demo"]["overall"]["automatic_spot_checks_confirmed"] == 1
    older = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    api.mutate_claim(demo, lambda record: record["timings"].update(submitted_at=older))
    day = c.get("/metrics", params={"routing_hours": 24}).json()["routing"]
    assert day["received"] == 1 and day["demo"]["received"] == 1
    assert day["demo"]["review_sources"] == {}
    assert day["demo"]["overall"]["automatic_spot_checks_confirmed"] == 1


def test_simulated_approval_requires_synthetic_record_and_records_verdict(c):
    c.put("/admin/config", json={"modes": {"auto": "agent_driven"}})
    batch_id = "e" * 32
    for synthetic in (False, True):
        cid = submit(c, "s5_injury", synthetic=synthetic, **({"demo_batch_id": batch_id} if synthetic else {}))[0]
        agent_triage(c, cid)
        approval = c.post(f"/claims/{cid}/approval-requests", json={
            "kind": "routing", "proposed_route": "complex_large_loss",
        }, headers={**AGENT, "Idempotency-Key": "approval"}).json()
        write_routing_decision(c, cid, outcome="awaiting_approval",
                               actions=[{"approval_request": 201, "id": approval["id"]}])
        if synthetic:
            batch = c.get("/claims", params={"demo_batch_id": batch_id}).json()
            assert [row["id"] for row in batch] == [cid]
            assert batch[0]["decisions"] == [{"event": "submitted"}]
            assert batch[0]["approvals"] == [approval["id"]]
            assert "claimant" not in batch[0]
        result = c.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve", "simulated": True})
        assert result.status_code == (200 if synthetic else 403)
        if synthetic:
            assert result.json()["review_source"] == "simulated"

    routing = c.get("/metrics").json()["routing"]
    assert routing["overall"]["reviews"] == {"accepted": 0, "corrected": 0, "pending": 1}
    assert routing["demo"]["overall"]["reviews"] == {"accepted": 1, "corrected": 0, "pending": 0}
    assert routing["demo"]["review_sources"] == {"simulated": 1}
    # Kept but not yet re-routed still counts as needing a person, so review verdicts reconcile with dispositions.
    counts = routing["demo"]["overall"]["disposition"]["counts"]
    assert counts["approved_unchanged"] == 1 and counts["other"] == 0


def test_concurrent_duplicate_events_only_dispatch_once(c, monkeypatch):
    cid = submit(c, "s1_glass_clean")[0]
    message = {"id": "duplicate-event", "type": f"{api.EVENT_PREFIX}.Submitted",
               "data": {"claimId": cid}}
    dispatch_started, allow_dispatch = Event(), Event()
    calls = []

    def dispatch(claim_id, payload):
        calls.append((claim_id, payload))
        dispatch_started.set()
        assert allow_dispatch.wait(2)
        return {"dispatch_id": "routine-1"}

    monkeypatch.setattr(api, "dispatch_to_routine", dispatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        original = pool.submit(api.handle_message, message)
        assert dispatch_started.wait(2)
        assert api.handle_message(message) == "in_progress"
        allow_dispatch.set()
        assert original.result(timeout=2) == "dispatched"

    assert len(calls) == 1
    assert api.store.get("dispatch", f"{cid}|submitted|")["state"] == "dispatched"


def test_failed_dispatch_releases_lease_for_redelivery(c, monkeypatch):
    cid = submit(c, "s1_glass_clean")[0]
    message = {"id": "retry-event", "type": f"{api.EVENT_PREFIX}.Submitted",
               "data": {"claimId": cid}}
    calls = 0

    def dispatch(*_args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary routine error")
        return {"dispatch_id": "routine-1"}

    monkeypatch.setattr(api, "dispatch_to_routine", dispatch)
    with pytest.raises(RuntimeError, match="temporary routine error"):
        api.handle_message(message)
    assert api.store.get("dispatch", f"{cid}|submitted|")["state"] == "retryable"
    assert api.handle_message(message) == "dispatched"
    assert calls == 2


def test_expired_dispatch_lease_is_reclaimed(c, monkeypatch):
    cid = submit(c, "s1_glass_clean")[0]
    key = f"{cid}|submitted|"
    api.store.insert("dispatch", key, {"state": "dispatching", "at": "2020-01-01T00:00:00+00:00"})
    calls = []
    monkeypatch.setattr(api, "dispatch_to_routine",
                        lambda claim_id, payload: calls.append((claim_id, payload)) or {"dispatch_id": "routine-1"})
    message = {"id": "redelivered-event", "type": f"{api.EVENT_PREFIX}.Submitted",
               "data": {"claimId": cid}}

    assert api.handle_message(message) == "dispatched"
    assert len(calls) == 1
    assert api.store.get("dispatch", key)["state"] == "dispatched"


def test_expired_idempotency_key_is_reclaimed(c):
    cid = submit(c, "s1_glass_clean")[0]
    agent_triage(c, cid)
    api.store.insert("idem", f"{cid}|stuck-key", {"state": "pending", "at": "2020-01-01T00:00:00+00:00"})

    response = c.post(f"/claims/{cid}/route", json={"route": "fast_track"},
                      headers={**AGENT, "Idempotency-Key": "stuck-key"})

    assert response.status_code == 200
    assert api.store.get("idem", f"{cid}|stuck-key")["state"] == "done"


def test_active_idempotency_key_is_not_reclaimed(c):
    cid = submit(c, "s1_glass_clean")[0]
    now = datetime.now(timezone.utc)
    api.store.insert("idem", f"{cid}|busy-key", {
        "state": "pending", "at": now.isoformat(),
        "lease_expires_at": (now + timedelta(minutes=1)).isoformat(),
    })

    response = c.post(f"/claims/{cid}/route", json={"route": "fast_track"},
                      headers={**AGENT, "Idempotency-Key": "busy-key"})

    assert response.status_code == 409
    assert api.store.get("idem", f"{cid}|busy-key")["state"] == "pending"


# ---------------------------------------------------------------- follow-up diary (reminder tool)
def _needs_info(c, cid):
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/route", json={"route": "needs_info"}, headers={**AGENT, "Idempotency-Key": "ni"})
    assert r.status_code == 200


@pytest.mark.parametrize("legacy", [False, True])
def test_follow_up_reroute_does_not_inflate_first_action_metrics(c, monkeypatch, legacy):
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(api.rules, "now", lambda: clock.isoformat(timespec="milliseconds"))
    cid = submit(c, "s7_missing_info")[0]

    clock += timedelta(seconds=13)
    _needs_info(c, cid)
    first = c.post(f"/claims/{cid}/tickets", json={"route": "needs_info", "brief": {}},
                   headers={**AGENT, "Idempotency-Key": "ticket-first"})
    assert first.status_code == 201

    clock += timedelta(minutes=6)
    assert c.post(f"/claims/{cid}/route", json={"route": "standard_adjuster"},
                  headers={**AGENT, "Idempotency-Key": "route-later"}).status_code == 200
    later = c.post(f"/claims/{cid}/tickets", json={"route": "standard_adjuster", "brief": {}},
                   headers={**AGENT, "Idempotency-Key": "ticket-later"})
    assert later.status_code == 201
    if legacy:
        api.mutate_claim(cid, lambda record: record["timings"].update(ticket_at=later.json()["created_at"]))

    assert c.get("/metrics").json()["event_to_first_action_s"] == {"p50": 13.0, "p95": 13.0, "n": 1}
    record = c.get(f"/claims/{cid}").json()
    assert record["triage"]["ticket_id"] == later.json()["id"]
    assert record["timings"]["routed_at"] == later.json()["created_at"]
    if not legacy:
        assert record["timings"]["ticket_at"] == first.json()["created_at"]


def test_follow_up_only_for_needs_info_claims(c):
    cid = submit(c, "s7_missing_info")[0]
    body = {"round": 1, "minutes": 2, "missing": ["photos"], "message": "We need photos", "reminder": {"scheduled": True}}
    r = c.post(f"/claims/{cid}/follow-ups", json=body, headers={**AGENT, "Idempotency-Key": "f1"})
    assert r.status_code == 409 and r.json()["reasons"] == ["NOT_NEEDS_INFO"]
    _needs_info(c, cid)
    r = c.post(f"/claims/{cid}/follow-ups", json=body, headers={**AGENT, "Idempotency-Key": "f1b"})
    assert r.status_code == 201 and r.json()["round"] == 1 and r.json()["due_at"]
    claim = c.get(f"/claims/{cid}").json()
    assert claim["follow_up"]["round"] == 1
    assert {"info_request_sent", "follow_up_scheduled"} <= {e["kind"] for e in claim["events"]}


def test_config_saved_by_another_pack_resets_to_this_packs_defaults(c):
    api.store.put("config", "global", {"kill_switch": True, "modes": {"marketplace": "handoff"}, "auto_limit": 250,
                                       "qa_rate": 0.2, "sla_minutes": 120, "pack": "Contoso.Retail.Returns"})
    config = c.get("/admin/config").json()
    assert config["modes"] == api.rules.DEFAULT_CONFIG["modes"] and config["auto_limit"] == api.rules.DEFAULT_CONFIG["auto_limit"]
    assert config["kill_switch"] is True and "pack" not in config
    c.put("/admin/config", json={"auto_limit": 999})
    assert c.get("/admin/config").json()["auto_limit"] == 999
    legacy = {**api.rules.DEFAULT_CONFIG, "auto_limit": 777}
    api.store.put("config", "global", legacy)
    assert c.get("/admin/config").json()["auto_limit"] == 777


def test_documents_clear_missing_items(c):
    cid = submit(c, "s7_missing_info")[0]
    assert c.post(f"/claims/{cid}/documents", json={"photos": 3}).status_code == 409  # not on diary yet
    _needs_info(c, cid)
    assert c.get(f"/claims/{cid}/context").json()["rule_flags"]["missing"]
    r = c.post(f"/claims/{cid}/documents", json={"loss_date": "2026-01-10", "photos": 3, "estimate_amount": 1800,
                                                 "description": "Rear-ended at a red light; bumper and trunk damaged."})
    assert r.status_code == 200
    assert c.get(f"/claims/{cid}/context").json()["rule_flags"]["missing"] == []


def test_console_sample_upload_completes_missing_items_and_evidence(c):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)
    sample = {k: v for k, v in scenarios.CONSOLE["sample_documents"].items() if k != "loss_date_days_ago"}
    assert c.post(f"/claims/{cid}/documents", json={**sample, "loss_date": "2026-01-10"}).status_code == 200
    detail = c.get(f"/claims/{cid}").json()
    assert detail["loss"]["photos"] == 4 and detail["loss"]["estimate_amount"] == 2350
    assert detail["evidence_status"]["missing"] == {}
    assert c.get(f"/claims/{cid}/context").json()["rule_flags"]["missing"] == []

def _quote(confidence, doc_id=None, amount=440):
    doc = {"doc_type": "repair_estimate", "content_type": "application/pdf", "pages": 1, "analyzer": "test",
           "fields": {"estimate_amount": {"value": amount, "confidence": confidence, "page": 1}}}
    return {**doc, "doc_id": doc_id} if doc_id else doc


def test_auto_resolve_requires_declared_evidence(c):
    cid = submit(c, "s1_glass_clean")[0]
    api.mutate_claim(cid, lambda x: x.update(evidence=[]))
    agent_triage(c, cid)
    r = c.post(f"/claims/{cid}/resolve", json={"rationale": ["x"]}, headers={"Idempotency-Key": "ev1"})
    assert r.status_code == 403
    assert {"MISSING_EVIDENCE:damage_photos", "MISSING_EVIDENCE:repair_estimate"} <= set(r.json()["reasons"])


def test_low_confidence_extraction_blocks_until_a_clear_copy_arrives(c):
    cid = submit(c, "s11_glass_unclear_quote")[0]
    agent_triage(c, cid)
    ctx = c.get(f"/claims/{cid}/context").json()
    assert ctx["evidence"]["low_confidence"] == [
        {"doc_type": "repair_estimate", "doc_id": ctx["evidence"]["received"][1]["doc_id"], "field": "estimate_amount"}]
    assert "min_confidence" not in str(ctx) and "0.85" not in str(ctx) and "evidence" not in ctx["claim"]
    r = c.post(f"/claims/{cid}/resolve", json={"rationale": ["x"]}, headers={"Idempotency-Key": "ev2"})
    assert r.status_code == 403 and "LOW_CONFIDENCE:repair_estimate.estimate_amount" in r.json()["reasons"]

    assert c.post(f"/claims/{cid}/documents", json={"documents": [_quote(0.97)]}).json()["accepted"]
    detail = c.get(f"/claims/{cid}").json()
    assert detail["evidence_status"]["low_confidence"] == [] and detail["evidence_status"]["missing"] == {}
    assert any(e["kind"] == "evidence_received" for e in detail["events"])
    assert c.post(f"/claims/{cid}/resolve", json={"rationale": ["x"]}, headers={"Idempotency-Key": "ev3"}).status_code == 200


def test_missing_extraction_confidence_is_not_treated_as_high_confidence(c):
    cid = submit(c, "s1_glass_clean")[0]
    quote = _quote(0.97, "DOC-NO-CONFIDENCE")
    del quote["fields"]["estimate_amount"]["confidence"]

    assert c.post(f"/claims/{cid}/documents", json={"documents": [quote]}).status_code == 200
    status = c.get(f"/claims/{cid}").json()["evidence_status"]
    assert {"doc_type": "repair_estimate", "doc_id": "DOC-NO-CONFIDENCE",
            "field": "estimate_amount"} in status["low_confidence"]


def test_documents_endpoint_validates_and_dedupes(c):
    cid = submit(c, "s4_rear_end")[0]
    first = c.post(f"/claims/{cid}/documents", json={"documents": [_quote(0.9, "DOC-EST-1")]}).json()
    again = c.post(f"/claims/{cid}/documents", json={"documents": [_quote(0.9, "DOC-EST-1")]}).json()
    assert first["documents"] == ["DOC-EST-1"] and again["duplicates"] == ["DOC-EST-1"] and not again["documents"]
    assert c.post(f"/claims/{cid}/documents", json={"documents": [{"doc_type": "selfie"}]}).status_code == 422
    api.mutate_claim(cid, lambda x: x.update(status="closed"))
    assert c.post(f"/claims/{cid}/documents", json={"documents": [_quote(0.9)]}).status_code == 409


def test_evidence_content_requires_personal_read_access(c, monkeypatch):
    cid = submit(c, "s1_glass_clean")[0]
    assert c.get(f"/claims/{cid}").json()["evidence_status"]["received"]
    assert c.get(f"/claims/{cid}/context").json()["evidence"]["received"]

    reader = api.Principal("r", "reader", "user", [api.ROLES["read"]])
    monkeypatch.setitem(api.app.dependency_overrides, api.authenticate, lambda: reader)
    detail = c.get(f"/claims/{cid}").json()
    context = c.get(f"/claims/{cid}/context").json()
    assert detail["id"] == cid and detail["personal_details_hidden"]
    assert "evidence_status" not in detail and "evidence" not in detail
    assert "evidence" not in context and "evidence" not in context["claim"]


def test_document_file_is_stored_with_provenance_without_exposing_blob_path(c):
    cid = submit(c, "s4_rear_end")[0]
    content = b"%PDF-1.7 synthetic estimate"
    response = c.post(
        f"/claims/{cid}/documents",
        data={"doc_type": "repair_estimate", "doc_id": "DOC-UPLOAD-1", "pages": "1",
              "fields": json.dumps({"estimate_amount": {"value": 440, "confidence": 0.97, "page": 1}})},
        files={"file": ("estimate.pdf", content, "application/pdf")},
    )

    assert response.status_code == 200
    entry = api.get_claim(cid)["evidence"][-1]
    blob_path = entry["blob"]
    assert api.evidence_blobs.blobs[blob_path] == (content, "application/pdf", entry["sha256"])
    assert entry["sha256"] == hashlib.sha256(content).hexdigest()
    detail = c.get(f"/claims/{cid}").json()
    assert "blob" not in detail["evidence"][-1]
    assert "blob" not in str(c.get(f"/claims/{cid}/context").json())
    assert detail["evidence_status"]["received"][-1]["has_file"] is True
    assert "blob" not in str(detail["evidence_status"])


def test_document_read_is_record_scoped_audited_and_integrity_checked(c, monkeypatch):
    cid = submit(c, "s4_rear_end")[0]
    other_cid = submit(c, "s4_rear_end")[0]
    content = b"%PDF-1.7 synthetic estimate"
    uploaded = c.post(
        f"/claims/{cid}/documents",
        data={"doc_type": "repair_estimate", "doc_id": "DOC-READ-1", "pages": "1", "fields": "{}"},
        files={"file": ("estimate.pdf", content, "application/pdf")},
    )
    assert uploaded.status_code == 200

    response = c.get(f"/claims/{cid}/documents/DOC-READ-1")
    assert response.status_code == 200
    assert response.content == content and response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'inline; filename="DOC-READ-1.pdf"'
    assert response.headers["cache-control"] == "private, no-store, max-age=0"
    assert c.get(f"/claims/{other_cid}/documents/DOC-READ-1").status_code == 404
    assert c.get(f"/claims/{cid}/documents/DOC-MISSING").status_code == 404

    detail = c.get(f"/claims/{cid}").json()
    reads = [item for item in detail["events"] if item["kind"] == "document_read"]
    assert len(reads) == 1 and reads[0]["detail"]["doc_id"] == "DOC-READ-1"
    assert reads[0]["detail"]["sha256"] == hashlib.sha256(content).hexdigest()

    reader = api.Principal("r", "reader", "user", [api.ROLES["read"]])
    with monkeypatch.context() as patch:
        patch.setitem(api.app.dependency_overrides, api.authenticate, lambda: reader)
        assert c.get(f"/claims/{cid}/documents/DOC-READ-1").status_code == 403

    entry = api.get_claim(cid)["evidence"][-1]
    api.evidence_blobs.blobs[entry["blob"]] = (b"tampered", "application/pdf", entry["sha256"])
    assert c.get(f"/claims/{cid}/documents/DOC-READ-1").status_code == 502
    after_reads = [item for item in c.get(f"/claims/{cid}").json()["events"] if item["kind"] == "document_read"]
    assert len(after_reads) == 1


def test_document_upload_removes_unattached_blob_after_concurrent_duplicate(c, monkeypatch):
    cid = submit(c, "s4_rear_end")[0]
    doc_id = "DOC-RACE-1"
    content = b"%PDF-1.7 synthetic estimate"
    doc = api.EvidenceDocIn.model_validate({
        **_quote(0.97, doc_id),
        "sha256": hashlib.sha256(content).hexdigest(),
    })
    entry = api.evidence_entries([doc], "concurrent submitter")[0][0]
    existing_blobs = set(api.evidence_blobs.blobs)
    original_mutate = api.mutate_claim

    def concurrent_mutate(claim_id, update):
        if claim_id != cid:
            return original_mutate(claim_id, update)

        def attach_concurrent_entry(record):
            api.attach_evidence(record, [entry])
            update(record)

        return original_mutate(claim_id, attach_concurrent_entry)

    monkeypatch.setattr(api, "mutate_claim", concurrent_mutate)
    response = c.post(
        f"/claims/{cid}/documents",
        data={"doc_type": "repair_estimate", "doc_id": doc_id, "pages": "1",
              "fields": json.dumps({"estimate_amount": {"value": 440, "confidence": 0.97, "page": 1}})},
        files={"file": ("estimate.pdf", content, "application/pdf")},
    )

    assert response.status_code == 200
    assert response.json()["duplicates"] == [doc_id]
    assert set(api.evidence_blobs.blobs) == existing_blobs


def test_upload_fulfils_a_declared_metadata_only_document(c, monkeypatch):
    cid = submit(c, "s4_rear_end")[0]
    declared = next(d for d in api.get_claim(cid)["evidence"] if d["doc_type"] == "repair_estimate")
    assert "blob" not in declared
    published = []
    monkeypatch.setattr(api, "publish", lambda *a, **k: published.append(a))
    content = b"%PDF-1.4 rendered estimate"

    def upload(doc_type="repair_estimate", body=content):
        return c.post(f"/claims/{cid}/documents", data={"doc_type": doc_type, "doc_id": declared["doc_id"], "pages": "1"},
                      files={"file": ("estimate.pdf", body, "application/pdf")})

    assert upload("police_report").status_code == 409
    response = upload()
    assert response.status_code == 200 and response.json()["attached"] == [declared["doc_id"]]
    entry = next(d for d in api.get_claim(cid)["evidence"] if d["doc_id"] == declared["doc_id"])
    assert entry["fields"] == declared["fields"] and entry["sha256"] == hashlib.sha256(content).hexdigest()
    assert api.evidence_blobs.blobs[entry["blob"]][0] == content
    assert not published
    assert "evidence_file_attached" in {e["kind"] for e in c.get(f"/claims/{cid}").json()["events"]}
    blobs = set(api.evidence_blobs.blobs)
    assert upload().json()["duplicates"] == [declared["doc_id"]]
    assert upload(body=b"%PDF-1.4 different").status_code == 409
    assert set(api.evidence_blobs.blobs) == blobs


def test_document_received_retriages_once_for_needs_info_claim(c, monkeypatch):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)
    assert api.DOCUMENTS_ON_ARRIVAL == "retriage"
    assert api.get_claim(cid)["status"] == "needs_info"
    published = []
    dispatches = []
    monkeypatch.setattr(api, "publish", lambda type_, claim_id, **data:
                        published.append((type_, claim_id, data)) or data.get("event_id", "local-event"))
    monkeypatch.setattr(api, "dispatch_to_routine", lambda claim_id, payload:
                        dispatches.append((claim_id, payload)) or {"dispatch_id": "dispatch-1"})

    response = c.post(f"/claims/{cid}/documents", json={"documents": [_quote(0.97, "DOC-RETRY-1")]})
    assert response.status_code == 200
    event_type, event_claim, event_data = published[-1]
    assert event_type == f"{api.EVENT_PREFIX}.DocumentReceived" and event_claim == cid
    assert event_data["documentIds"] == ["DOC-RETRY-1"] and not event_data["atSubmission"]
    message = {"id": "document-event-1", "type": event_type,
               "data": {"claimId": cid, **event_data}}

    assert api.handle_message(message) == "dispatched"
    assert api.handle_message(message) == "duplicate"
    assert len(dispatches) == 1
    assert dispatches[0][1]["event"] == "document_received"
    assert dispatches[0][1]["documentIds"] == ["DOC-RETRY-1"]
    assert api.get_claim(cid)["status"] == "triaging"


def test_document_received_respects_diary_mode(c, monkeypatch):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)
    monkeypatch.setattr(api, "DOCUMENTS_ON_ARRIVAL", "diary")
    dispatches = []
    monkeypatch.setattr(api, "dispatch_to_routine", lambda *args: dispatches.append(args))
    message = {"id": "document-event-diary", "type": f"{api.EVENT_PREFIX}.DocumentReceived",
               "data": {"claimId": cid, "documentIds": ["DOC-DIARY-1"]}}

    assert api.handle_message(message) == "diary"
    assert not dispatches
    assert api.get_claim(cid)["status"] == "needs_info"


def test_evidence_requirements_follow_the_pack_conditions():
    from simulator import evidence
    spec = api.EVIDENCE
    tow = {"loss": {"peril": "towing", "injury": False}, "evidence": []}
    theft = {"loss": {"peril": "theft", "injury": False}, "evidence": []}
    assert evidence.status(tow, spec)["missing"] == {"resolve": ["repair_estimate"]}
    assert set(evidence.status(theft, spec)["missing"]["resolve"]) == {"repair_estimate", "police_report"}


def test_packs_without_an_evidence_manifest_are_unchanged(c, monkeypatch):
    monkeypatch.setattr(api, "EVIDENCE", {})
    plan = scenarios.build("s1_glass_clean")
    for p in plan["policies"]:
        c.post("/policies", json=p)
    assert c.post("/claims", json=plan["claims"][0]).status_code == 422  # the pack declared no documents
    claim = {k: v for k, v in plan["claims"][0].items() if k != "evidence"}
    cid = c.post("/claims", json=claim).json()["id"]
    agent_triage(c, cid)
    assert "evidence" not in c.get(f"/claims/{cid}/context").json()
    assert "evidence_status" not in c.get(f"/claims/{cid}").json()
    assert c.post(f"/claims/{cid}/resolve", json={"rationale": ["x"]}, headers={"Idempotency-Key": "ev4"}).status_code == 200

def test_missing_follow_up_diary_goes_to_human_after_sla(c):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)
    assert not api.follow_up_overdue(api.get_claim(cid), 60)
    api.mutate_claim(cid, lambda x: x["timings"].update(needs_info_at="2020-01-01T00:00:00+00:00"))

    claim = api.get_claim(cid)
    assert api.follow_up_overdue(claim, 60)
    assert api.sweep_claim(claim, 60)
    updated = c.get(f"/claims/{cid}").json()
    assert updated["status"] == "human_triage" and updated["sla_breach"]
    event = next(e for e in updated["events"] if e["kind"] == "follow_up_overdue_to_human")
    assert event["detail"]["reason"] == "missing_follow_up_diary"


def test_new_needs_info_route_restarts_fallback_clock(c):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)

    def stale_follow_up(claim):
        claim["timings"]["needs_info_at"] = "2020-01-01T00:00:00+00:00"
        claim["follow_up"] = {"round": 1, "due_at": "2020-01-01T00:00:00+00:00"}

    api.mutate_claim(cid, stale_follow_up)

    response = c.post(f"/claims/{cid}/route", json={"route": "needs_info"},
                      headers={**AGENT, "Idempotency-Key": "ni-next"})

    assert response.status_code == 200
    claim = api.get_claim(cid)
    assert claim["timings"]["needs_info_at"] > "2020-01-01T00:00:00+00:00"
    assert "follow_up" not in claim
    assert not api.follow_up_overdue(claim, 60)


def test_overdue_follow_up_diary_goes_to_a_human(c):
    cid = submit(c, "s7_missing_info")[0]
    _needs_info(c, cid)
    api.mutate_claim(cid, lambda x: x.update(
        follow_up={"round": 1, "due_at": "2020-01-01T00:00:00.000+00:00"}))

    claim = api.get_claim(cid)
    assert api.follow_up_overdue(claim, 60)
    assert api.sweep_claim(claim, 60)
    assert c.get(f"/claims/{cid}").json()["status"] == "human_triage"
