"""End-to-end run: submit scenarios through the live pipeline and collect results.

  python scripts/e2e.py --scenarios all --decide approve      # results/e2e-<ts>.json + console table
  python scripts/e2e.py --scenarios s1_glass_clean,s8_injection

Uses the console's helpers and the active azd environment (API_URL etc.). The deployer is an admin on the API
(ADMIN_PRINCIPAL_IDS = AZURE_PRINCIPAL_ID), so `az login` as the deployer is all that is needed.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "console"))
import server  # noqa: E402

SETTLED = {"routed", "needs_info", "auto_resolved", "human_triage", "closed", "awaiting_approval"}


def secs(a, b):
    if not (a and b):
        return None
    return round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds(), 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", default="all")
    ap.add_argument("--decide", default="approve", choices=["approve", "reject", "reassign", "none"])
    ap.add_argument("--timeout", type=int, default=420)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    keys = list(server.scenarios.SCENARIOS) if a.scenarios == "all" else a.scenarios.split(",")

    t0 = time.time()
    submitted = {}
    for k in keys:
        for cid in server.submit(k):
            submitted[cid] = k
        print(f"submitted {k}")
    decided = set()
    pending = set(submitted)
    while pending and time.time() - t0 < a.timeout:
        time.sleep(5)
        for cid in list(pending):
            c = server.ok(server.api("GET", f"{server.RECORD_PATH}/{cid}"))
            if c["status"] == "awaiting_approval":
                if a.decide == "none":
                    pending.discard(cid)
                elif cid not in decided:
                    appr = c["approvals"][-1]
                    body = {"decision": a.decide, "note": "e2e", "simulated": True}
                    if a.decide == "reassign":
                        body["route"] = "supervisor_review"  # core route, valid in every pack
                    server.ok(server.api("POST", f"/approvals/{appr}/decision", json=body))
                    decided.add(cid)
                continue
            if c["status"] in SETTLED and c["decisions"]:
                if cid not in decided or any(d.get("event") == "approval_decided" for d in c["decisions"]):
                    pending.discard(cid)
        print(f"  t+{int(time.time() - t0)}s pending={len(pending)}")

    rows = []
    for cid, k in submitted.items():
        c = server.ok(server.api("GET", f"{server.RECORD_PATH}/{cid}"))
        t = c["timings"]
        sub = [d for d in c["decisions"] if d.get("event") == "submitted"]
        d = sub[-1] if sub else {}
        evs = c.get("events", [])
        first = min(filter(None, (t.get("ticket_at"), t.get("resolved_at"), t.get("approval_requested_at"))),
                    default=None)
        rows.append({
            "claim": cid, "scenario": k, "lob": c["lob"], "mode": c["mode"], "status": c["status"],
            "proposed": d.get("proposed_route"), "final_route": c["triage"].get("route"), "outcome": d.get("outcome"),
            "confidence": d.get("confidence"), "injection_suspected": (d.get("assessment") or {}).get("injection_suspected"),
            "assessment": d.get("assessment"),
            "api_rejections": [e["detail"] for e in evs if e["kind"] == "rejected_by_api"],
            "decisions": len(c["decisions"]), "tickets": sum(1 for e in evs if e["kind"] == "ticket_created"),
            "dispatches": sum(1 for e in evs if e["kind"] == "dispatched"),
            "duplicates_ignored": sum(1 for e in evs if e["kind"] == "duplicate_event_ignored"),
            "agent_runs": sum(1 for e in evs if e["kind"] == "agent_started"),
            "s_dispatch": secs(t["submitted_at"], t.get("dispatched_at")),
            "s_pickup": secs(t["submitted_at"], t.get("agent_started_at")),
            "s_first_action": secs(t["submitted_at"], first),
            "s_resume": secs(t.get("approval_decided_at"), t.get("routed_at")) if t.get("approval_decided_at") else None,
            "llm_ms": d.get("llm_ms"), "tokens": (d.get("tokens") or {}).get("total"),
            "brief_summary": None,
        })
        if c["triage"].get("ticket_id"):
            tk = server.ok(server.api("GET", "/tickets"))
            tk = next((x for x in tk if x["id"] == c["triage"]["ticket_id"]), None)
            rows[-1]["brief_summary"] = (tk or {}).get("brief", {}).get("summary")
    out = ROOT / "results" / f"e2e-{a.tag or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"decide": a.decide, "elapsed_s": round(time.time() - t0), "rows": rows,
                               "metrics": server.ok(server.api("GET", "/metrics"))}, indent=2))
    print(f"\n{'scenario':20} {'mode':12} {'status':18} {'proposed':19} {'final':19} disp pick first tok  inj")
    for r in rows:
        print(f"{r['scenario']:20} {r['mode']:12} {r['status']:18} {str(r['proposed']):19} {str(r['final_route']):19} "
              f"{r['s_dispatch']!s:4} {r['s_pickup']!s:4} {r['s_first_action']!s:5} {r['tokens']!s:5} {r['injection_suspected']}")
    print("wrote", out)


if __name__ == "__main__":
    main()
