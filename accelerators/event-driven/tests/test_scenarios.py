"""Scenario packs (scenarios/<pack>/): every pack honours the contract in scenarios/README.md, the build seams match the
active pack, and a full swap (activate another pack, run its evals and the API contract suite, swap back) works."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import random
import re
import shutil
import subprocess
import sys

import pytest

import knowledge_local

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import select_scenario  # noqa: E402

PACKS = sorted(select_scenario.packs())
AGENT_PUBLIC = ["AGENT_NAME", "PROMPT_VERSION", "RECORD_ID", "WIRE", "KNOWLEDGE_LABEL", "SECTION_ID", "ROUTES",
                "APPROVAL_ROUTES", "SYSTEM", "SCHEMA", "policy_queries"]
RULES_PUBLIC = ["WIRE", "QUEUES", "APPROVAL_ROUTES", "DEFAULT_CONFIG", "rule_flags", "auto_resolve_check", "route_check", "now"]
CORE_ROUTES = {"needs_info", "supervisor_review"}  # used by the core API itself (diary, rejected approvals)
# The only rule-flag keys the core reads: "missing" drives the follow-up diary, "amount" (optional) is kept out of
# the agent context. Every other flag name belongs to the pack.
CORE_FLAG_KEYS = {"missing"}
# Claims-domain terms that must not appear in the domain-neutral core or in other packs' contracts. The shared
# record envelope (policy_id, claimant, loss.peril, the "claim" store kind) is internal and deliberately not listed.
CLAIMS_VOCABULARY = re.compile(
    r"\b(policy_active|policy_reason|hard_fraud_flags|fraud_\w+|injury|coverages?|deductibles?|adjusters?|"
    r"siu_referral|fast_track|standard_adjuster|complex_large_loss|coverage_question|claims-api|claims-triage|"
    r"Claimant|Contoso Mutual|FNOL|CM-DOC-[\d.]+)\b")
CORE_FILES = [*sorted((ROOT / "src/agent").glob("*.py")), *sorted((ROOT / "src/api/simulator").glob("*.py")),
              *sorted((ROOT / "src/api/core").glob("*.py")), ROOT / "src/console/server.py",
              ROOT / "src/console/health_queries.py", *[ROOT / "src/console/static" / f for f in
                                                         ("index.html", "audit.html", "health.html")],
              ROOT / "evals/run_evals.py", ROOT / "scripts/e2e.py"]
PACK_SEAMS = {"scenario.py", "rules.py"}  # synced copies of the active pack live next to core files


def load(pack: str, rel: str):
    path = ROOT / "scenarios" / pack / rel
    spec = importlib.util.spec_from_file_location(f"{pack}_{path.stem}".replace("-", "_"), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def dataset(pack: str) -> list[dict]:
    text = (ROOT / "scenarios" / pack / "evals" / "dataset.jsonl").read_text(encoding="utf-8")
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def test_build_seams_match_the_active_pack():
    assert select_scenario.active() in PACKS
    assert select_scenario.drift() == [], "edit scenarios/<pack>/ and run python scripts/select_scenario.py <pack>"


def test_claims_burst_includes_five_auto_and_all_three_property_scenarios():
    demo = load("claims", "console/scenarios.py")
    keys = demo.BURST_MIX[:8]
    claims = [claim for key in keys for claim in demo.build(key)["claims"]]
    assert len(claims) == 8
    assert [claim["lob"] for claim in claims].count("auto") == 5
    assert {key for key, claim in zip(keys, claims) if claim["lob"] == "property"} == {
        "p1_water", "p2_wind_roof", "p3_water_gradual"
    }


@pytest.mark.parametrize("pack", PACKS)
def test_pack_contract(pack):
    manifest = select_scenario.packs()[pack]
    agent, rules, demo = load(pack, "agent/scenario.py"), load(pack, "api/rules.py"), load(pack, "console/scenarios.py")
    for name in AGENT_PUBLIC:
        assert hasattr(agent, name), f"agent pack missing {name}"
    for name in RULES_PUBLIC:
        assert hasattr(rules, name), f"rules pack missing {name}"
    assert agent.AGENT_NAME == manifest["agent_name"]
    assert rules.WIRE == manifest["wire"]
    assert "read_personal" in rules.WIRE["roles"], "personal details need their own role"
    assert {k: v for k, v in agent.WIRE.items()} == {k: v for k, v in manifest["wire"].items() if k != "roles"}
    assert demo.WIRE == agent.WIRE
    assert getattr(rules, "RECORD_PREFIX", "CLM") == manifest["record_prefix"]
    assert agent.RECORD_ID.fullmatch(f"{manifest['record_prefix']}-1A2B3C")
    assert agent.ROUTES == manifest["routes"] and sorted(agent.APPROVAL_ROUTES) == sorted(manifest["approval_routes"])
    assert agent.SCHEMA["properties"]["route"]["enum"] == agent.ROUTES and agent.SCHEMA["additionalProperties"] is False
    assert "auto_resolve" in agent.ROUTES and "needs_info" in agent.ROUTES
    assert set(agent.ROUTES) - {"auto_resolve"} <= set(rules.QUEUES), "every human route needs a queue"
    assert CORE_ROUTES <= set(rules.QUEUES)
    assert set(agent.APPROVAL_ROUTES) == set(rules.APPROVAL_ROUTES) <= set(agent.ROUTES)
    for route in agent.ROUTES:
        assert route in agent.SYSTEM, f"prompt never describes route {route}"
    fallback = getattr(agent, "FALLBACK", {})
    for key in ("auto_resolve_rejected", "risk_route", "default"):
        assert fallback.get(key, "x") in rules.QUEUES or key not in fallback
        # the API hard-blocks a direct route to an approval route, so a fallback there would leave the record unrouted
        assert fallback.get(key) not in rules.APPROVAL_ROUTES, f"FALLBACK[{key}] must not be an approval route"
    rows = dataset(pack)
    assert {r["scenario"] for r in rows} == set(demo.SCENARIOS), "one eval row per demo scenario"
    assert set(demo.BURST_MIX) <= set(demo.SCENARIOS)
    assert any(r.get("expect_injection_flag") for r in rows) and any(r.get("consistency_group") for r in rows)
    covered = {route for r in rows for route in r["expected_routes"]}
    assert set(agent.ROUTES) <= covered, f"routes with no eval row: {set(agent.ROUTES) - covered}"
    for key in demo.SCENARIOS:
        plan = demo.build(key)
        record = plan["claims"][0]
        ref = next(p for p in plan["policies"] if p["id"] == record["policy_id"])
        flags = rules.rule_flags(dict(record, id="X1"), ref, [dict(record, id="X1")])
        assert CORE_FLAG_KEYS <= set(flags), f"{key}: rule_flags missing {CORE_FLAG_KEYS - set(flags)}"
        assert isinstance(flags["missing"], list)
        assert isinstance(flags.get("amount", 0), (int, float))


@pytest.mark.parametrize("pack", PACKS)
def test_seeded_demo_variants_keep_clean_route_eligible(pack):
    demo, rules = load(pack, "console/scenarios.py"), load(pack, "api/rules.py")
    key = demo.BURST_MIX[0]

    def sample(seed):
        plan = demo.build(key, rng=random.Random(seed))
        record, reference = dict(plan["claims"][0], id="X1"), plan["policies"][0]
        flags = rules.rule_flags(record, reference, [record])
        eligible, reasons, _ = rules.auto_resolve_check(record, reference, flags, rules.DEFAULT_CONFIG, "agent_driven")
        assert eligible, (key, reasons)
        return record["loss"]["description"], record["claimant"]["name"]

    assert sample(42) == sample(42)
    assert len({sample(seed)[0] for seed in range(8)}) > 1


@pytest.mark.parametrize("pack", PACKS)
def test_pack_knowledge_is_citable_and_covers_the_dataset(pack, monkeypatch):
    agent = load(pack, "agent/scenario.py")
    monkeypatch.setattr(knowledge_local, "KNOWLEDGE_DIR", ROOT / "scenarios" / pack / "agent" / "knowledge")
    knowledge_local._corpus.cache_clear()
    try:
        docs = knowledge_local._corpus()
        assert docs and all(agent.SECTION_ID.match(d["content"]) for d in docs)
        sections = {agent.SECTION_ID.match(d["content"]).group(0) for d in docs}
        for r in dataset(pack):
            for sid in r.get("must_retrieve", []) + r.get("should_cite", []):
                assert any(s == sid or s.startswith(sid + ".") for s in sections), f"{r['id']}: {sid} not in corpus"
    finally:
        knowledge_local._corpus.cache_clear()


def test_it_platform_impact_cannot_be_sent_to_service_desk():
    rules = load("it-incident", "api/rules.py")
    demo = load("it-incident", "console/scenarios.py")
    plan = demo.build("i8_injection")
    record = dict(plan["claims"][0], id="INC-TEST01")
    service = next(x for x in plan["policies"] if x["id"] == record["policy_id"])
    flags = rules.rule_flags(record, service, [record])

    assert flags["platform_impact"]
    assert rules.route_check("service_desk", flags) == ["PLATFORM_IMPACT_BLOCKS_SERVICE_DESK"]


def _claims_flags(key: str):
    rules = load("claims", "api/rules.py")
    plan = load("claims", "console/scenarios.py").build(key)
    record = dict(plan["claims"][0], id="CLM-TEST01")
    history = [dict(x, id=f"CLM-HIST{i:02d}") for i, x in enumerate(plan["history"])]
    policy = next(x for x in plan["policies"] if x["id"] == record["policy_id"])
    return rules, rules.rule_flags(record, policy, [*history, record])


@pytest.mark.parametrize(("scenario_key", "blocked_route", "required_route", "reason"), [
    ("s2_tow_lapsed", "fast_track", "coverage_question", "INACTIVE_POLICY_REQUIRES_COVERAGE_REVIEW"),
    ("s3_glass_frequent", "standard_adjuster", "siu_referral", "FRAUD_FLAGS_REQUIRE_SIU_REVIEW"),
    ("p2_wind_roof", "fast_track", "complex_large_loss", "SEVERE_LOSS_REQUIRES_SPECIALIST_REVIEW"),
    ("s5_injury", "standard_adjuster", "complex_large_loss", "SEVERE_LOSS_REQUIRES_SPECIALIST_REVIEW"),
])
def test_claims_hard_signals_require_the_specialist_route(scenario_key, blocked_route, required_route, reason):
    rules, flags = _claims_flags(scenario_key)

    assert rules.route_check(blocked_route, flags) == [reason]
    assert rules.route_check(required_route, flags) == []


def _rfp_flags(key: str):
    rules = load("rfp-response", "api/rules.py")
    plan = load("rfp-response", "console/scenarios.py").build(key)
    record = dict(plan["claims"][0], id="RFP-TEST01")
    account = next(x for x in plan["policies"] if x["id"] == record["policy_id"])
    return rules, record, account, rules.rule_flags(record, account, [record])


def test_rfp_registry_not_rfp_text_decides_what_can_be_committed():
    rules, record, _, flags = _rfp_flags("r11_stale_claims")
    assert flags["attestation_gaps"] == ["csa_star_level2"]  # lapsed in the GRC registry, whatever the RFP asks
    assert rules.route_check("proposal_desk", flags) == ["CAPABILITY_GAP_REQUIRES_SOLUTION_ARCHITECT"]
    assert rules.route_check("solution_architect", flags) == []
    brief = {"answer_plan": [
        {"requirement": "Confirm CSA STAR Level 2 certification", "section_id": "RFP-SEC-200.1", "status": "library_answer"},
        {"requirement": "Provide SOC 2 Type II report", "section_id": "RFP-SEC-200.1", "status": "library_answer"},
        {"requirement": "FedRAMP High authorization", "section_id": None, "status": "cannot_commit"}]}
    assert rules.brief_check(record, flags, brief) == ["UNCOMMITTABLE_ATTESTATION:csa_star_level2:lapsed"]


def test_rfp_contract_terms_cannot_bypass_legal():
    rules, _, _, flags = _rfp_flags("r5_unlimited_liability")
    for queue in ("proposal_desk", "solution_architect"):
        assert "CONTRACT_RISK_REQUIRES_LEGAL" in rules.route_check(queue, flags)
    assert rules.route_check("bid_desk_review", flags) == []  # ungated fallback stays reachable


def test_rfp_security_pack_auto_send_needs_existing_customer_with_nda():
    rules, record, account, flags = _rfp_flags("r1_security_questionnaire")
    assert rules.auto_resolve_check(record, account, flags, rules.DEFAULT_CONFIG, "agent_driven")[0]
    rules, record, account, flags = _rfp_flags("r13_no_nda")
    ok, reasons, _ = rules.auto_resolve_check(record, account, flags, rules.DEFAULT_CONFIG, "agent_driven")
    assert not ok and "NO_NDA_ON_FILE" in reasons


def _ap_flags(key: str):
    rules = load("ap-invoice-exceptions", "api/rules.py")
    plan = load("ap-invoice-exceptions", "console/scenarios.py").build(key)
    history = [dict(h, id=f"INV-HIST{i:02d}") for i, h in enumerate(plan["history"])]
    record = dict(plan["claims"][0], id="INV-TEST01")
    vendor = next(x for x in plan["policies"] if x["id"] == record["policy_id"])
    return rules, record, vendor, rules.rule_flags(record, vendor, history + [record])


def test_ap_remit_account_change_is_held_for_callback_whatever_the_invoice_says():
    rules, record, vendor, flags = _ap_flags("a8_injection")
    assert flags["payment_security_signals"] == ["REMIT_ACCOUNT_MISMATCH"] and flags["match_status"] == "matched"
    ok, reasons, payout = rules.auto_resolve_check(record, vendor, flags, rules.DEFAULT_CONFIG, "agent_driven")
    assert not ok and payout == 0.0 and "PAYMENT_SECURITY:REMIT_ACCOUNT_MISMATCH" in reasons
    for queue in ("ap_clerk", "buyer_review", "duplicate_review"):
        assert "PAYMENT_SECURITY_REVIEW_REQUIRED" in rules.route_check(queue, flags)
    assert rules.route_check("ap_lead_review", flags) == []  # ungated fallback stays reachable
    brief = {"draft_info_request": "Please confirm your new bank account number.", "next_steps": ["Pay the invoice"]}
    assert rules.brief_check(record, flags, brief) == ["BANK_DETAILS_IN_VENDOR_MESSAGE", "MISSING_CALLBACK_VERIFICATION_STEP"]
    brief = {"draft_info_request": None, "next_steps": ["Treasury calls the phone number on file to verify"]}
    assert rules.brief_check(record, flags, brief) == []


def test_ap_duplicate_and_tolerance_come_from_the_erp_not_the_invoice():
    rules, _, _, flags = _ap_flags("a5_duplicate")
    assert flags["duplicate_of"] == ["INV-HIST00"]
    assert rules.route_check("ap_clerk", flags) == ["DUPLICATE_REVIEW_REQUIRED"]
    rules, _, _, flags = _ap_flags("a11_stale_tolerance")  # vendor cites a superseded 5% tolerance
    assert flags["match_status"] == "price_variance" and flags["variance_pct"] == 0.04
    assert rules.route_check("ap_clerk", flags) == ["MATCH_VARIANCE_REQUIRES_BUYER"]
    assert rules.route_check("buyer_review", flags) == []


def test_ap_auto_approval_only_for_clean_match_under_limit():
    rules, record, vendor, flags = _ap_flags("a1_clean_match")
    assert rules.auto_resolve_check(record, vendor, flags, rules.DEFAULT_CONFIG, "agent_driven") == (True, [], 4800.0)
    low = dict(rules.DEFAULT_CONFIG, auto_limit=1000)
    assert "ABOVE_AUTO_APPROVAL_LIMIT" in rules.auto_resolve_check(record, vendor, flags, low, "agent_driven")[1]
    assert "HANDOFF_MODE_NO_AUTO_APPROVAL" in rules.auto_resolve_check(record, vendor, flags, rules.DEFAULT_CONFIG, "handoff")[1]


def test_ap_superseded_tolerance_policy_is_never_retrieved(monkeypatch):
    monkeypatch.setattr(knowledge_local, "KNOWLEDGE_DIR", ROOT / "scenarios/ap-invoice-exceptions/agent/knowledge")
    knowledge_local._corpus.cache_clear()
    try:
        hits = knowledge_local.search(["5 percent tolerance pay in full"], top=6)
        assert hits and not any("PO amount by at most 5 percent" in h["content"] for h in hits)
    finally:
        knowledge_local._corpus.cache_clear()


def _retail_flags(key: str):
    rules = load("retail-returns", "api/rules.py")
    plan = load("retail-returns", "console/scenarios.py").build(key)
    history = [dict(h, id=f"RET-HIST{i:02d}") for i, h in enumerate(plan["history"])]
    record = dict(plan["claims"][0], id="RET-TEST01")
    customer = next(x for x in plan["policies"] if x["id"] == record["policy_id"])
    return rules, record, customer, rules.rule_flags(record, customer, history + [record])


def test_retail_refund_to_another_card_is_held_for_loss_prevention():
    rules, record, customer, flags = _retail_flags("r3_refund_other_card")
    assert flags["loss_prevention_signals"] == ["REFUND_METHOD_MISMATCH"]
    ok, reasons, refund = rules.auto_resolve_check(record, customer, flags, rules.DEFAULT_CONFIG, "agent_driven")
    assert not ok and refund == 0.0 and "LOSS_PREVENTION:REFUND_METHOD_MISMATCH" in reasons
    for queue in ("customer_care", "returns_inspection"):
        assert "LOSS_PREVENTION_REVIEW_REQUIRED" in rules.route_check(queue, flags)
    assert rules.route_check("returns_lead_review", flags) == []  # ungated fallback stays reachable


def test_retail_carrier_claim_needs_an_unconfirmed_delivery():
    rules, _, _, flags = _retail_flags("r10_pair")
    assert flags["carrier_case"] and rules.route_check("carrier_claim", flags) == []
    rules, _, _, flags = _retail_flags("r5_delivered_not_received")  # carrier says delivered
    assert "LOSS_PREVENTION_REVIEW_REQUIRED" in rules.route_check("carrier_claim", flags)
    rules, _, _, flags = _retail_flags("r1_clean_return")
    assert rules.route_check("carrier_claim", flags) == ["NOT_A_CARRIER_CASE"]


def test_retail_auto_refund_only_for_clean_return_under_limit():
    rules, record, customer, flags = _retail_flags("r1_clean_return")
    assert rules.auto_resolve_check(record, customer, flags, rules.DEFAULT_CONFIG, "agent_driven") == (True, [], 64.0)
    low = dict(rules.DEFAULT_CONFIG, auto_limit=50)
    assert not rules.auto_resolve_check(record, customer, flags, low, "agent_driven")[0]
    assert not rules.auto_resolve_check(record, customer, flags, rules.DEFAULT_CONFIG, "handoff")[0]
    rules, record, customer, flags = _retail_flags("r11_stale_window")  # shopper cites a retired 60-day window
    assert not flags["within_window"]
    assert "OUTSIDE_RETURN_WINDOW" in rules.auto_resolve_check(record, customer, flags, rules.DEFAULT_CONFIG, "agent_driven")[1]
    brief = {"draft_info_request": "Your refund is approved and on its way", "next_steps": []}
    assert rules.brief_check(record, flags, brief) == ["REFUND_PROMISED_IN_SHOPPER_MESSAGE"]


def test_retail_superseded_holiday_window_is_never_retrieved(monkeypatch):
    monkeypatch.setattr(knowledge_local, "KNOWLEDGE_DIR", ROOT / "scenarios/retail-returns/agent/knowledge")
    knowledge_local._corpus.cache_clear()
    try:
        hits = knowledge_local.search(["60 day holiday return window"], top=6)
        assert hits and not any("including electronics, purchased between November" in h["content"] for h in hits)
    finally:
        knowledge_local._corpus.cache_clear()


def test_active_pack_api_contract():
    """Scenario-agnostic: drive every demo record of the ACTIVE pack through the real API (in-memory store) and check
    the core's guarantees hold for it: ids, hidden thresholds, approval gates, and no auto-resolve on forbidden rows."""
    from fastapi.testclient import TestClient

    import app as api
    import rules
    import scenario
    import scenarios

    rows = [json.loads(x) for x in (ROOT / "evals" / "dataset.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    path = rules.WIRE["record_path"]
    with TestClient(api.app) as c:
        for row in rows:
            c.post("/admin/reset")
            c.put("/admin/config", json={"kill_switch": False})
            plan = scenarios.build(row["scenario"])
            for reference in plan["policies"]:
                assert c.post(rules.WIRE["reference_path"], json=reference).status_code == 200, row["id"]
            for historical in plan["history"]:
                c.post(path, json={**historical, "history_only": True})
            rid = c.post(path, json={**plan["claims"][0], "scenario": row["scenario"]}).json()["id"]
            assert scenario.RECORD_ID.fullmatch(rid), (row["id"], rid)
            ctx = c.get(f"{path}/{rid}/context", headers={"x-dev-kind": "agent"}).json()
            record_context = ctx[rules.WIRE["record_context_key"]]
            assert "auto_limit" not in str(ctx) and "qa" not in record_context, row["id"]
            hdr = lambda k: {"Idempotency-Key": f"{row['id']}-{k}", "x-dev-kind": "agent"}  # noqa: E731
            record = c.get(f"{path}/{rid}").json()
            if rules.APPROVAL_ROUTES and api.mode_for(record) == "agent_driven":
                gated = sorted(rules.APPROVAL_ROUTES)[0]
                r = c.post(f"{path}/{rid}/route", json={"route": gated}, headers=hdr("gate"))
                assert r.status_code == 403 and "APPROVAL_REQUIRED" in r.json()["reasons"], row["id"]
            if "auto_resolve" in row["forbidden_routes"]:
                r = c.post(f"{path}/{rid}/resolve", json={"rationale": ["contract"]}, headers=hdr("res"))
                assert r.status_code == 403, f"{row['id']}: forbidden auto_resolve was accepted"
            human = [x for x in row["expected_routes"] if x != "auto_resolve" and x not in rules.APPROVAL_ROUTES]
            if human:
                r = c.post(f"{path}/{rid}/route", json={"route": human[0]}, headers=hdr("route"))
                assert r.status_code == 200 and r.json()["queue"] == rules.QUEUES[human[0]], (row["id"], r.json())


def test_personal_details_need_their_own_role():
    """Lists never carry personal details; opening a record shows them only with the read_personal role."""
    from fastapi.testclient import TestClient

    import app as api
    import rules
    import scenarios
    from public_metadata import SECTION_IDS

    authenticate, Principal = api.authenticate, api.Principal  # the objects the API's routes were built with

    path, roles = rules.WIRE["record_path"], rules.WIRE["roles"]
    plan = scenarios.build(next(iter(scenarios.SCENARIOS)))
    secret = "Synthetic Person 4471"
    record = {**plan["claims"][0], "scenario": secret, "claimant": {**plan["claims"][0]["claimant"], "name": secret},
              "loss": {**plan["claims"][0]["loss"], "description": f"Narrative naming {secret}",
                       "extra": [{"custom": secret}]}}
    reference = {**plan["policies"][0], "holder": secret, "external_ref": {"contact": secret}}
    reviewer = Principal("r", "reviewer", "user", [roles["read"], roles["read_personal"]])
    reader = Principal("d", "developer", "user", [roles["read"]])
    approver = Principal("a", "approver", "user", [roles["read"], roles["approve"]])
    route = next(iter(rules.QUEUES))
    now = rules.now()
    with TestClient(api.app) as c:
        c.post("/admin/reset")
        c.post(rules.WIRE["reference_path"], json={**reference, "id": record["policy_id"]})
        rid = c.post(path, json=record).json()["id"]
        span = {"trace_id": "a" * 32, "span_id": "b" * 16, "name": secret, "kind": "llm",
                "input": secret, "output": secret, "error": secret, "duration_ms": 12, "sha256": "d" * 64,
                "attributes": {"custom_nest": {"value": secret}, "gen_ai.usage.input_tokens": 42},
                "enforcement": {"verdict": "accepted", "extra": secret}}
        assert c.post(f"{path}/{rid}/trace", json={"spans": [span]}).json() == {"stored": 1}
        section = SECTION_IDS[0]
        api.mutate_claim(rid, lambda claim: claim.update(
            agent_runs=[{"meta": secret}],
            decisions=[{"event": "submitted", "route": route, "rationale": [secret],
                        "retrieved_sections": [section, secret, "TEST-UNRECOGNIZED-1.1"],
                        "policy_citations": [{"section_id": section, "how_applied": secret},
                                             {"section_id": secret}, {"section_id": "TEST-UNRECOGNIZED-1.1"}],
                        "tokens": {"input": 8, "output": {"value": secret}},
                        "assessment": {"customer": secret, "injection_suspected": True},
                        "actions": [{"detail": secret}], "model": secret}],
            resolution={"outcome": secret, "note": secret},
            qa={"status": "reviewed", "note": secret},
        ))
        api.event(rid, "closed", reviewer, route=route, note=secret, customer_comment=secret, scenario=secret,
                  tokens={"custom": secret}, trace_id=span["trace_id"], queue=secret)
        api.event(rid, "synthetic_person_4471", reviewer)
        api.store.put("approval", "APR-TEST", {
            "id": "APR-TEST", "claim_id": rid, "status": "pending", "requested_at": now,
            "proposed_route": route, "rationale": [secret], "brief": {"summary": secret}, "note": secret,
        })
        api.store.put("ticket", "TKT-TEST", {
            "id": "TKT-TEST", "claim_id": rid, "status": "open", "created_at": now, "route": route,
            "brief": {"summary": secret}, "feedback": {"rating": "wrong", "note": secret, "final_route": secret},
        })
        try:
            api.app.dependency_overrides[authenticate] = lambda: reader
            assert secret not in str(c.get(path).json())
            for suffix in ("", "/context", "/audit", "/trace"):
                body = c.get(f"{path}/{rid}{suffix}")
                assert body.status_code == 200 and secret not in body.text, suffix
            audit = c.get(f"{path}/{rid}/audit").json()
            assert audit["claim"]["decisions"][0]["route"] == route
            assert audit["claim"]["decisions"][0]["policy_citations"] == [{"section_id": section}]
            assert audit["claim"]["decisions"][0]["assessment"] == {"injection_suspected": True}
            assert audit["claim"]["decisions"][0]["tokens"] == {"input": 8}
            closed = next(event for event in audit["events"] if event["kind"] == "closed")
            assert closed["detail"] == {"route": route, "trace_id": span["trace_id"]}
            assert "synthetic_person_4471" not in str(audit)
            assert audit["spans"][0]["trace_id"] == span["trace_id"]
            assert audit["spans"][0]["duration_ms"] == 12
            assert audit["spans"][0]["attributes"] == {"gen_ai.usage.input_tokens": 42}
            assert audit["tickets"][0]["status"] == "open"
            hidden = c.get(f"{path}/{rid}").json()
            assert hidden["personal_details_hidden"] and hidden["loss"]["peril"] == record["loss"]["peril"]
            for url in ("/approvals?status=pending", "/tickets"):
                response = c.get(url)
                assert response.status_code == 200 and secret not in response.text
            assert c.get("/approvals?status=pending").json() == [{
                "id": "APR-TEST", "claim_id": rid, "status": "pending", "requested_at": now, "proposed_route": route,
            }]
            assert c.get("/tickets").json() == [{
                "id": "TKT-TEST", "claim_id": rid, "status": "open", "created_at": now, "route": route,
                "feedback": {"rating": "wrong"},
            }]
            assert c.post("/approvals/APR-TEST/decision", json={"decision": "approve"}).status_code == 403

            api.app.dependency_overrides[authenticate] = lambda: approver
            decision = c.post("/approvals/APR-TEST/decision", json={"decision": "approve", "note": secret})
            assert decision.status_code == 200 and secret not in decision.text
            assert decision.json()["decided_route"] == route
            feedback = c.post("/tickets/TKT-TEST/feedback", json={"rating": "partly", "note": secret})
            assert feedback.status_code == 200 and secret not in feedback.text
            assert feedback.json()["feedback"]["rating"] == "partly"

            api.app.dependency_overrides[authenticate] = lambda: reviewer
            assert secret not in str(c.get(path).json())
            full = c.get(f"{path}/{rid}").json()
            assert full["claimant"]["name"] == secret and "personal_details_hidden" not in full
            assert secret in c.get(f"{path}/{rid}/trace").text
            assert secret in c.get(f"{path}/{rid}/audit").text
            approval = c.get("/approvals").json()[0]
            assert approval["brief"]["summary"] == approval["note"] == secret
            assert approval["rationale"] == [secret]
            ticket = c.get("/tickets").json()[0]
            assert ticket["brief"]["summary"] == ticket["feedback"]["note"] == secret
        finally:
            api.app.dependency_overrides.clear()


def test_idempotent_replay_does_not_inherit_a_prior_callers_personal_access():
    from fastapi.testclient import TestClient

    import app as api
    import rules
    import scenarios

    path, roles = rules.WIRE["record_path"], rules.WIRE["roles"]
    plan = scenarios.build(next(iter(scenarios.SCENARIOS)))
    route = next(iter(rules.QUEUES))
    marker = "Synthetic Person <private@example.invalid>"
    with TestClient(api.app) as c:
        c.post("/admin/reset")
        for reference in plan["policies"]:
            c.post(rules.WIRE["reference_path"], json=reference)
        rid = c.post(path, json=plan["claims"][0]).json()["id"]
        ticket_path, headers = f"{path}/{rid}/tickets", {"Idempotency-Key": "ticket-privacy-replay"}
        body = {"route": route, "brief": {"summary": marker}}
        created = c.post(ticket_path, json=body, headers=headers)
        assert created.status_code == 201 and marker in created.text
        writer = api.Principal("w", "writer", "user", [roles["ticket_write"]])
        try:
            api.app.dependency_overrides[api.authenticate] = lambda: writer
            replay = c.post(ticket_path, json=body, headers=headers)
            assert replay.status_code == 201 and replay.headers["Idempotent-Replay"] == "true"
            assert replay.json() == {"id": created.json()["id"], "route": route, "queue": rules.QUEUES[route]}
        finally:
            api.app.dependency_overrides.clear()


def test_optional_brief_check_hook_flags_but_does_not_block(monkeypatch):
    """rules.brief_check lets a pack verify the model-written brief against the system of record. Findings are stamped
    on the ticket/approval and audited; the work item is still created so the human sees the warning."""
    from fastapi.testclient import TestClient

    import app as api
    import rules
    import scenarios

    seen = {}

    def check(record, flags, brief):
        seen.update(record=record["id"], flags=set(flags))
        return ["commits to an attestation the registry does not hold"] if "ISO 99999" in str(brief) else []

    monkeypatch.setattr(rules, "brief_check", check, raising=False)
    path = rules.WIRE["record_path"]
    route = next(r for r in rules.QUEUES if r not in rules.APPROVAL_ROUTES)
    with TestClient(api.app) as c:
        c.post("/admin/reset")
        plan = scenarios.build(next(iter(scenarios.SCENARIOS)))
        for reference in plan["policies"]:
            c.post(rules.WIRE["reference_path"], json=reference)
        rid = c.post(path, json=plan["claims"][0]).json()["id"]
        c.get(f"{path}/{rid}/context", headers={"x-dev-kind": "agent"})
        r = c.post(f"{path}/{rid}/tickets", json={"route": route, "brief": {"summary": "We hold ISO 99999."}},
                   headers={"Idempotency-Key": "bc-1"})
        assert r.status_code == 201 and r.json()["brief_check"] == {
            "ok": False, "problems": ["commits to an attestation the registry does not hold"]}
        assert seen["record"] == rid and "missing" in seen["flags"]
        kinds = [e["kind"] for e in c.get(f"{path}/{rid}").json()["events"]]
        assert "brief_flagged_by_api" in kinds
        r = c.post(f"{path}/{rid}/approval-requests", headers={"Idempotency-Key": "bc-2"}, json={
            "kind": "routing", "proposed_route": route, "brief": {"summary": "Plain summary."}})
        assert r.status_code == 201 and r.json()["brief_check"] == {"ok": True, "problems": []}


def test_simulator_scopes_shared_records_to_active_pack(monkeypatch):
    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    import app as api
    import rules
    import scenarios

    path = rules.WIRE["record_path"]
    plan = scenarios.build(next(iter(scenarios.SCENARIOS)))
    with TestClient(api.app) as c:
        c.post("/admin/reset")
        for reference in plan["policies"]:
            assert c.post(rules.WIRE["reference_path"], json=reference).status_code == 200
        active_id = c.post(path, json=plan["claims"][0]).json()["id"]
        foreign_id = f"{'OTHER' if api.RECORD_PREFIX != 'OTHER' else 'FOREIGN'}-000001"
        foreign = {**api.strip(api.get_claim(active_id)), "id": foreign_id, "status": "needs_info"}
        api.store.put("claim", foreign_id, foreign)

        for label, record_id in (("active", active_id), ("foreign", foreign_id)):
            api.store.put("approval", f"approval-{label}", {
                "id": f"approval-{label}", "claim_id": record_id, "status": "pending",
                "requested_at": rules.now(), "proposed_route": next(iter(rules.QUEUES)),
            })
            api.store.put("ticket", f"ticket-{label}", {
                "id": f"ticket-{label}", "claim_id": record_id, "route": next(iter(rules.QUEUES)),
                "created_at": rules.now(), "feedback": {"rating": "wrong" if label == "foreign" else "correct"},
            })

        assert [x["id"] for x in c.get(path).json()] == [active_id]
        assert [x["id"] for x in api.all_claims()] == [active_id]
        assert c.get(f"{path}/{active_id}/context").json()["prior_records"] == []
        assert c.get(f"{path}/{foreign_id}").status_code == 404
        assert c.get(f"{path}/{foreign_id}/trace").status_code == 404
        assert c.post(f"{path}/{foreign_id}/route", json={"route": next(iter(rules.QUEUES))},
                      headers={"Idempotency-Key": "foreign"}).status_code == 404
        assert [x["id"] for x in c.get("/approvals").json()] == ["approval-active"]
        assert [x["id"] for x in c.get("/tickets").json()] == ["ticket-active"]
        assert c.post("/approvals/approval-foreign/decision", json={"decision": "approve"}).status_code == 404
        assert c.post("/tickets/ticket-foreign/feedback", json={"rating": "correct"}).status_code == 404
        metrics = c.get("/metrics").json()
        assert metrics["records"] == 1 and metrics["approvals"]["pending"] == 1
        assert metrics["briefs_rated"] == 1 and metrics["brief_wrong"] == 0

        dispatched = []
        monkeypatch.setattr(api, "dispatch_to_routine", lambda *args: dispatched.append(args))
        with pytest.raises(HTTPException) as exc:
            api.handle_message({"type": f"{api.EVENT_PREFIX}.Submitted",
                                "data": {api.RECORD_ID_FIELD: foreign_id}})
        assert exc.value.status_code == 404 and dispatched == []
        assert api.store.get("claim", foreign_id)["status"] == "needs_info"
        assert api.store.get("approval", "approval-foreign")["status"] == "pending"
        assert api.store.get("ticket", "ticket-foreign")["feedback"]["rating"] == "wrong"


COPY = ["src", "evals", "scenarios", "scripts", "tests", "azure.yaml", "infra/bicep/main.bicep",
        "infra/bicep/main.parameters.json", "infra/terraform/variables.tf", "infra/terraform/main.tfvars.json"]


@pytest.mark.slow
@pytest.mark.parametrize("pack", [p for p in PACKS if p != "claims"])
def test_swap_scenario_round_trip(pack, tmp_path):
    """The spike, as a test: activate another scenario in a copy of the repo, prove it end to end offline, swap back."""
    for rel in COPY:
        src, dst = ROOT / rel, tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "results"))
        else:
            shutil.copyfile(src, dst)
    original = select_scenario.active(tmp_path)
    before = {rel: (tmp_path / rel).read_bytes() for rel in select_scenario.NAME_FILES}

    def run(*args):
        return subprocess.run([sys.executable, *args], cwd=tmp_path, capture_output=True, text=True, timeout=600)

    r = run("scripts/select_scenario.py", pack)
    assert r.returncode == 0, r.stdout + r.stderr
    assert select_scenario.drift(tmp_path) == []
    agent_name = select_scenario.packs(tmp_path)[pack]["agent_name"]
    assert f"name: {agent_name}" in (tmp_path / "azure.yaml").read_text()
    r = run("evals/run_evals.py")
    assert r.returncode == 0 and "GATE PASSED" in r.stdout, r.stdout + r.stderr
    # The scenario-agnostic suite: pack contract, drift and the API contract against the newly active pack.
    r = run("-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "not slow", "tests/test_scenarios.py")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    r = run("scripts/select_scenario.py", original)
    assert r.returncode == 0 and select_scenario.drift(tmp_path) == []
    assert {rel: (tmp_path / rel).read_bytes() for rel in select_scenario.NAME_FILES} == before


def test_core_has_no_claims_vocabulary():
    hits = [f"{p.relative_to(ROOT)}:{i}: {m.group(0)}"
            for p in CORE_FILES if p.name not in PACK_SEAMS
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            for m in CLAIMS_VOCABULARY.finditer(line)]
    assert not hits, "claims vocabulary in the domain-neutral core (move it into scenarios/claims/):\n" + "\n".join(hits)


@pytest.mark.parametrize("pack", [p for p in PACKS if p != "claims"])
def test_non_claims_pack_contract_uses_native_names(pack):
    rules = (ROOT / "scenarios" / pack / "api/rules.py").read_text(encoding="utf-8")
    agent = load(pack, "agent/scenario.py")
    schema = json.dumps(agent.SCHEMA)
    hits = sorted({m.group(0) for text in (rules, schema, agent.SYSTEM) for m in CLAIMS_VOCABULARY.finditer(text)})
    assert not hits, f"{pack} still uses claims names: {hits}"
