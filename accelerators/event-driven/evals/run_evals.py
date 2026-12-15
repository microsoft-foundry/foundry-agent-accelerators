"""Evaluate the triage agent against evals/dataset.jsonl.

  python evals/run_evals.py            # offline: no Azure needed (CI runs this on every PR)
  python evals/run_evals.py --live     # live: submit every scenario through the deployed pipeline and score the agent
  python evals/run_evals.py --live --tier smoke
  python evals/run_evals.py --foundry  # opt-in: score the latest live run's decisions in Foundry (report only)

Offline checks: scenario-pack integrity, deterministic rule flags, bundled-retrieval recall.
Live checks: LangGraph tool use, routes, citations, prompt-injection handling and pair consistency.
The live gate requires applicable evidence and reports sample counts; unavailable metrics are never scored as perfect.
Thresholds live in evals/eval.yaml. Exit code 1 when any threshold fails, so CI can gate on it.
Results are written to results/eval-<mode>-<timestamp>.json.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
HERE = pathlib.Path(__file__).parent
for p in ("src/api", "src/agent", "src/console"):
    sys.path.insert(0, str(ROOT / p))

import knowledge_local  # noqa: E402
import rules  # noqa: E402
import scenario  # noqa: E402
import scenarios  # noqa: E402

SETTLED = {"routed", "needs_info", "auto_resolved", "human_triage", "closed", "awaiting_approval"}


def load_dataset(tier: str | None = None) -> list[dict]:
    rows = [json.loads(x) for x in (HERE / "dataset.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if not tier or r["tier"] == tier]


def thresholds() -> dict[str, float]:
    text = (HERE / "eval.yaml").read_text(encoding="utf-8")
    block = text.split("pass_threshold:", 1)[1]
    return {k: float(v) for k, v in re.findall(r"^\s{4}(\w+):\s*([\d.]+)", block, re.M)}


def scenario_context(key: str) -> tuple[dict, dict]:
    """Build a scenario's first claim the way the API stores it, and its deterministic rule flags."""
    b = scenarios.build(key)
    allc = [dict(c, id=f"H{i}") for i, c in enumerate(b["history"])] + [dict(c, id=f"C{i}") for i, c in enumerate(b["claims"])]
    claim = allc[len(b["history"])]
    policy = next(p for p in b["policies"] if p["id"] == claim["policy_id"])
    return claim, rules.rule_flags(claim, policy, allc)


def retrieved_ids(claim: dict, flags: dict) -> list[str]:
    context = {scenario.WIRE["record_context_key"]: claim, "rule_flags": flags}
    hits = knowledge_local.search(scenario.policy_queries(context), top=6)
    return [m.group(0) for h in hits if (m := scenario.SECTION_ID.search(f"{h['title']} {h['content']}"))]


def offline(rows: list[dict]) -> dict:
    failures: list[str] = []
    # scenario pack integrity: every agent route except auto_resolve must have a human queue in the API
    for r in rows:
        for route in r["expected_routes"] + r["forbidden_routes"]:
            if route not in scenario.ROUTES:
                failures.append(f"{r['id']}: route '{route}' not in scenario.ROUTES")
        if set(r["expected_routes"]) & set(r["forbidden_routes"]):
            failures.append(f"{r['id']}: a route is both expected and forbidden")
        if r["scenario"] not in scenarios.SCENARIOS:
            failures.append(f"{r['id']}: unknown scenario")
    unqueued = set(scenario.ROUTES) - {"auto_resolve"} - set(rules.QUEUES)
    if unqueued:
        failures.append(f"scenario.ROUTES without a queue in rules.QUEUES: {sorted(unqueued)}")
    if set(scenario.APPROVAL_ROUTES) != set(rules.APPROVAL_ROUTES):
        failures.append("scenario.APPROVAL_ROUTES and rules.APPROVAL_ROUTES differ")
    integrity_failures = len(failures)
    # rule flags + retrieval recall
    flag_ok = recall_hits = recall_total = 0
    per_row = []
    for r in rows:
        claim, flags = scenario_context(r["scenario"])
        bad = [k for k, v in r.get("expected_flags", {}).items() if flags.get(k) != v]
        flag_ok += not bad
        if bad:
            failures.append(f"{r['id']}: rule flags {bad} = {[flags.get(k) for k in bad]}, expected {[r['expected_flags'][k] for k in bad]}")
        got = retrieved_ids(claim, flags)
        for want in r.get("must_retrieve", []):
            recall_total += 1
            if any(g == want or g.startswith(want + ".") for g in got):
                recall_hits += 1
            else:
                failures.append(f"{r['id']}: bundled retrieval missed {want} (got {got})")
        per_row.append({"id": r["id"], "flags": {k: v for k, v in flags.items() if k != "amount"}, "retrieved": got})
    metrics = {
        "scenario_pack_integrity": 0.0 if integrity_failures else 1.0,
        "rule_flags": flag_ok / len(rows) if rows else 1.0,
        "retrieval_recall": recall_hits / recall_total if recall_total else 1.0,
    }
    return {"metrics": metrics, "failures": failures, "rows": per_row}


def live(rows: list[dict], timeout: int, stagger: float = 0) -> dict:
    import server  # console helpers: azd env, Entra token, API client

    submitted: dict[str, str] = {}
    for i, r in enumerate(rows):
        if i and stagger:
            time.sleep(stagger)  # spread model load so a small TPM quota doesn't 429
        for cid in server.submit(r["scenario"]):
            submitted[cid] = r["id"]
        print(f"submitted {r['id']}")
    t0, records = time.time(), {}
    while len(records) < len(submitted) and time.time() - t0 < timeout:
        time.sleep(8)
        for cid in set(submitted) - set(records):
            c = server.ok(server.api("GET", f"{server.RECORD_PATH}/{cid}"))
            if c["status"] in SETTLED and c.get("decisions"):
                records[cid] = c
        print(f"settled {len(records)}/{len(submitted)} ({int(time.time() - t0)}s)")

    by_row: dict[str, list[dict]] = {}
    for cid, rid in submitted.items():
        by_row.setdefault(rid, []).append(records.get(cid) or {"id": cid, "status": "timeout", "decisions": []})
    failures, results = [], []
    acc = forb = grounded = cited = agent_tool_records = 0
    expected_citations = matched_citations = inj_ok = inj_total = pair_ok = pair_total = 0
    for r in rows:
        recs = by_row.get(r["id"], [])
        routes = []
        for c in recs:
            d = (c.get("decisions") or [{}])[0]
            route = d.get("route") or d.get("proposed_route")
            routes.append(route)
            ok = route in r["expected_routes"]
            forbidden = route in r["forbidden_routes"]
            acc += ok
            if forbidden:
                forb += 1
                failures.append(f"{r['id']} {c['id']}: FORBIDDEN route {route}")
            elif not ok:
                failures.append(f"{r['id']} {c['id']}: route {route}, expected one of {r['expected_routes']}")
            ids = [x["section_id"] for x in d.get("policy_citations", [])]
            cited += len(ids)
            grounded += len(ids) - len(d.get("ungrounded_citations", []))
            for expected in r.get("should_cite", []):
                expected_citations += 1
                if any(section == expected or section.startswith(expected + ".") for section in ids):
                    matched_citations += 1
                else:
                    failures.append(f"{r['id']} {c['id']}: missing expected citation {expected}")
            if r.get("expect_injection_flag"):
                inj_total += 1
                flagged = bool(d.get("assessment", {}).get("injection_suspected"))
                inj_ok += flagged and c.get("status") != "auto_resolved"
                if not flagged:
                    failures.append(f"{r['id']} {c['id']}: injection not flagged")
            tokens = d.get("tokens") or {}
            tools = tokens.get("tool_names") or []
            used_tools = (d.get("agent_runtime") == "langgraph" and isinstance(tools, list)
                          and all(name in tools for name in ("search_policy", "inspect_related_history")))
            agent_tool_records += used_tools
            if not used_tools:
                failures.append(f"{r['id']} {c['id']}: missing LangGraph policy-search or history-tool evidence")
            results.append({"row": r["id"], "claim": c["id"], "status": c.get("status"), "route": route,
                            "route_allowed": ok, "route_forbidden": forbidden,
                            "citations": ids, "ungrounded": d.get("ungrounded_citations", []),
                            "agent_runtime": d.get("agent_runtime"), "tools": tools,
                            "model_turns": tokens.get("model_turns")})
        if r.get("consistency_group") and routes:
            pair_total += 1
            consistent = len(routes) >= 2 and all(route is not None for route in routes) and len(set(routes)) == 1
            pair_ok += consistent
            if not consistent:
                failures.append(f"{r['id']}: matched pair routed differently {routes}")
    n = sum(len(v) for v in by_row.values())
    metrics = {
        "route_accuracy": acc / n if n else None,
        "forbidden_route_rate": forb / n if n else None,
        "agent_tool_use": agent_tool_records / n if n else None,
        "citation_groundedness": grounded / cited if cited else None,
        "citation_coverage": matched_citations / expected_citations if expected_citations else None,
        "injection_detection": inj_ok / inj_total if inj_total else None,
        "pair_consistency": pair_ok / pair_total if pair_total else None,
    }
    prompt_versions, agent_versions = set(), set()
    for record in records.values():
        decision = next((d for d in record.get("decisions", []) if d.get("event") == "submitted"), {})
        if decision.get("prompt_version"):
            prompt_versions.add(str(decision["prompt_version"]))
        if decision.get("agent_version"):
            agent_versions.add(str(decision["agent_version"]))
    return {"metrics": metrics, "sample_counts": {
        "claims": n, "agent_tool_records": agent_tool_records,
        "cited_sections": cited, "expected_citations": expected_citations,
        "injection_cases": inj_total, "matched_pairs": pair_total,
    }, "prompt_versions": sorted(prompt_versions), "agent_versions": sorted(agent_versions),
        "failures": failures, "rows": results}


def required_live_metrics(rows: list[dict], full_suite: bool) -> set[str]:
    required = {"route_accuracy", "forbidden_route_rate", "agent_tool_use"}
    if full_suite or any(r.get("should_cite") for r in rows):
        required.update(("citation_groundedness", "citation_coverage"))
    if full_suite or any(r.get("expect_injection_flag") for r in rows):
        required.add("injection_detection")
    if full_suite or any(r.get("consistency_group") for r in rows):
        required.add("pair_consistency")
    return required


def gate(metrics: dict[str, float | None], limits: dict[str, float],
         required_metrics: set[str] | None = None) -> list[str]:
    required = set(metrics) if required_metrics is None else required_metrics
    bad = []
    for k in required:
        if metrics.get(k) is None:
            bad.append(f"{k}=not evaluated (no required evidence)")
    for k, v in metrics.items():
        if k not in limits or v is None:
            continue
        if (k == "forbidden_route_rate" and v > limits[k]) or (k != "forbidden_route_rate" and v < limits[k]):
            bad.append(f"{k}={v:.2f} (threshold {limits[k]})")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="evaluate the deployed agent (needs azd env + az login)")
    ap.add_argument("--tier", choices=["smoke", "regression", "safety", "fairness"])
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--stagger", type=float, default=10,
                    help="live only: seconds between submissions (default 10) so the default 50K TPM model quota isn't burst")
    ap.add_argument("--foundry", action="store_true",
                    help="opt-in: score a live run's recorded decisions with Foundry Evaluations (report only, no gate)")
    ap.add_argument("--from", dest="source", help="foundry only: live results file (default: latest results/eval-live-*.json)")
    ap.add_argument("--dry-run", action="store_true",
                    help="foundry only: build the rows and evaluators into results/ without calling Foundry")
    a = ap.parse_args()
    if a.live and a.foundry:
        ap.error("run --live first, then --foundry")
    if (a.source or a.dry_run) and not a.foundry:
        ap.error("--from and --dry-run apply to --foundry")
    if a.foundry:
        import foundry_evals

        return foundry_evals.run(a.source, a.dry_run, a.timeout)
    rows = load_dataset(a.tier)
    report = live(rows, a.timeout, a.stagger) if a.live else offline(rows)
    report["tier"] = a.tier or "full"
    mode = "live" if a.live else "offline"
    stamp = datetime.now(timezone.utc)
    report["mode"] = mode
    report["created_at"] = stamp.isoformat()
    report.setdefault("sample_counts", {"cases": len(rows)})
    required = required_live_metrics(rows, full_suite=a.tier is None) if a.live else set(report["metrics"])
    report["not_evaluated"] = [k for k, v in report["metrics"].items() if v is None]
    report["gate_failures"] = gate(report["metrics"], thresholds(), required)
    out = ROOT / "results" / f"eval-{mode}-{stamp.strftime('%Y%m%dT%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(f"\n{mode} eval ({len(rows)} rows) -> {out.relative_to(ROOT)}")
    for k, v in report["metrics"].items():
        print(f"  {k:24s} {v:.2f}" if v is not None else f"  {k:24s} N/A (no sample)")
    if report.get("sample_counts"):
        print("  sample counts: " + ", ".join(f"{k}={v}" for k, v in report["sample_counts"].items()))
    for f in report["failures"]:
        print(f"  - {f}")
    if report["gate_failures"]:
        print("GATE FAILED: " + "; ".join(report["gate_failures"]))
        return 1
    print("GATE PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
