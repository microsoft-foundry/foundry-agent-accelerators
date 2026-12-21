"""Light-load performance probe for the event-driven claims pipeline.

Open-loop Poisson arrivals in steps (rate per minute x minutes). HIL approvals for the generator's own
claims are auto-approved so the resume path is measured. All latencies use the claims-api's server-side
timestamps (one clock), so there is no client/server clock skew.

  python scripts\\perf\\loadgen.py --cold-probe --steps 2x4,6x4,12x4 --tag light
  python scripts\\perf\\loadgen.py --steps 4x2 --tag quick
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src" / "console"))
import server  # noqa: E402

# Roughly realistic auto+property FNOL mix; s9/s10 (duplicates, pairs) are functional tests, not load.
MIX = {"s1_glass_clean": 30, "s4_rear_end": 20, "s7_missing_info": 10, "s3_glass_frequent": 10,
       "s5_injury": 10, "s6_early_theft": 5, "s8_injection": 5, "p1_water": 10}
TERMINAL = {"routed", "needs_info", "auto_resolved", "closed", "human_triage"}
PHASES = ("client_submit_ms", "s_to_dispatched", "dispatch_call_ms", "s_dispatch_to_agent", "s_agent_work",
          "s_first_action", "s_resume", "llm_s", "tokens", "model_requests")
lock = threading.Lock()


def secs(a, b):
    if not (a and b):
        return None
    return round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds(), 2)


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 2) if xs else None


def stats(xs):
    v = [x for x in xs if x is not None]
    return {"n": len(v), "p50": pct(v, .5), "p95": pct(v, .95), "max": round(max(v), 2) if v else None,
            "mean": round(sum(v) / len(v), 2) if v else None}


class Run:
    def __init__(self):
        self.claims: dict[str, dict] = {}
        self.errors: list[dict] = []
        self.inflight: list[tuple[float, int]] = []
        self.done: set[str] = set()

    def submit(self, step: str, key: str):
        t0 = time.time()
        try:
            ids = server.submit(key)
        except Exception as exc:  # noqa: BLE001
            with lock:
                self.errors.append({"at": time.time(), "step": step, "scenario": key, "error": str(exc)[:300]})
            return
        ms = int((time.time() - t0) * 1000)
        with lock:
            for cid in ids:
                self.claims[cid] = {"step": step, "scenario": key, "client_submit_ms": ms, "decided": False}

    def poll_once(self):
        with lock:
            pending = [c for c in self.claims if c not in self.done]
        for cid in pending:
            try:
                c = server.ok(server.api("GET", f"/claims/{cid}"))
                meta = self.claims[cid]
                if c["status"] == "awaiting_approval" and not meta["decided"]:
                    server.ok(server.api("POST", f"/approvals/{c['approvals'][-1]}/decision",
                                         json={"decision": "approve", "note": "perf loadgen", "simulated": True}))
                    meta["decided"] = True
                elif c["status"] in TERMINAL and c["decisions"]:
                    if not meta["decided"] or any(d.get("event") == "approval_decided" for d in c["decisions"]):
                        with lock:
                            self.done.add(cid)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    self.errors.append({"at": time.time(), "claim": cid, "error": "poll " + str(exc)[:200]})
        with lock:
            self.inflight.append((time.time(), len(self.claims) - len(self.done)))


def schedule(steps, seed):
    rng = random.Random(seed)
    keys, weights = list(MIX), list(MIX.values())
    plan, t = [], 0.0
    for rate, minutes in steps:
        label, end = f"{rate:g}/min", t + minutes * 60
        while True:
            t += rng.expovariate(rate / 60)
            if t >= end:
                t = end
                break
            plan.append((t, label, rng.choices(keys, weights)[0]))
    return plan


def first_action(t):
    return min([t[k] for k in ("ticket_at", "resolved_at", "approval_requested_at") if t.get(k)], default=None)


def row_for(cid, meta, done):
    c = server.ok(server.api("GET", f"/claims/{cid}"))
    t, evs = c["timings"], c.get("events", [])
    sub = [d for d in c["decisions"] if d.get("event") == "submitted"]
    d = sub[-1] if sub else {}
    usage_records = [decision.get("tokens") or {} for decision in c.get("decisions", [])]
    token_values = [u["total"] for u in usage_records if isinstance(u.get("total"), (int, float))]
    request_values = [u["model_turns"] for u in usage_records if isinstance(u.get("model_turns"), (int, float))]
    usage_by_response = {}
    for decision in c.get("decisions", []):
        response_id = decision.get("response_id")
        usage = decision.get("tokens") or {}
        if isinstance(response_id, str):
            usage_by_response[response_id] = {
                "tokens": usage.get("total") if isinstance(usage.get("total"), (int, float)) else None,
                "model_requests": usage.get("model_turns")
                if isinstance(usage.get("model_turns"), (int, float)) else None,
            }
    disp = [e for e in evs if e["kind"] == "dispatched"]
    first = first_action(t)
    return {
        "claim": cid, **{k: meta[k] for k in ("step", "scenario", "client_submit_ms")},
        "status": c["status"], "route": c["triage"].get("route"), "submitted_at": t["submitted_at"],
        "s_to_dispatched": secs(t["submitted_at"], t.get("dispatched_at")),
        "dispatch_call_ms": (disp[0].get("detail") or {}).get("dispatch_ms") if disp else None,
        "s_dispatch_to_agent": secs(t.get("dispatched_at"), t.get("agent_started_at")),
        "s_agent_work": secs(t.get("agent_started_at"), first),
        "s_first_action": secs(t["submitted_at"], first),
        "s_resume": secs(t.get("approval_decided_at"), t.get("routed_at")) if t.get("approval_decided_at") else None,
        "llm_s": round(d["llm_ms"] / 1000, 2) if d.get("llm_ms") else None,
        "tokens": sum(token_values) if token_values else None,
        "model_requests": sum(request_values) if request_values else None,
        "_model_usage_by_response": usage_by_response,
        "dispatch_failed": sum(1 for e in evs if e["kind"] == "dispatch_failed"),
        "sla_breach": bool(c.get("sla_breach")),
        "api_rejections": sum(1 for e in evs if e["kind"] == "rejected_by_api"),
        "done": done,
    }


def parse_any(v):
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, timezone.utc)
    return datetime.fromisoformat(str(v).replace("Z", "+00:00"))


def routine_run_usage(runs: list[dict], rows: list[dict]) -> list[dict]:
    usage_by_response = {response_id: usage for row in rows
                         for response_id, usage in row["_model_usage_by_response"].items()}
    return [usage_by_response[x["response_id"]] for x in runs
            if isinstance(x.get("response_id"), str) and x["response_id"] in usage_by_response]


def summarize(run: Run, t_start: float, wall_s: float) -> dict:
    rows = sorted((row_for(cid, m, cid in run.done) for cid, m in run.claims.items()), key=lambda r: r["submitted_at"])
    steps = {}
    for label in dict.fromkeys(r["step"] for r in rows):
        rs = [r for r in rows if r["step"] == label]
        steps[label] = {"claims": len(rs), "completed": sum(r["done"] for r in rs),
                        "dispatch_failed": sum(r["dispatch_failed"] for r in rs),
                        "sla_breach": sum(r["sla_breach"] for r in rs),
                        **{p: stats([r[p] for r in rs]) for p in PHASES}}
    run_lookup_error = None
    try:
        runs = server.routine_runs(limit=100)
        if not isinstance(runs, list):
            raise RuntimeError(f"routine-runs endpoint returned an unexpected response: {str(runs)[:300]}")
        # Run records carry started_at as epoch seconds (no created_at).
        runs = [x for x in runs if isinstance(x.get("started_at"), (int, float)) and x["started_at"] >= t_start]
    except Exception as exc:  # noqa: BLE001
        run_lookup_error = f"{type(exc).__name__}: {exc}"[:300]
        print("routine runs lookup failed:", run_lookup_error)
        runs = []
    by: dict = {}
    for x in runs:
        by[x.get("status")] = by.get(x.get("status"), 0) + 1
    run_durations = [
        (parse_any(x["completed_at"]) - parse_any(x["started_at"])).total_seconds()
        for x in runs if x.get("completed_at") is not None
    ]
    run_usage = routine_run_usage(runs, rows)
    for row in rows:
        row.pop("_model_usage_by_response")
    return {"wall_s": round(wall_s), "claims": len(rows), "completed": len(run.done), "client_errors": run.errors,
            "steps": steps, "overall": {p: stats([r[p] for r in rows if r["step"] != "cold"]) for p in PHASES},
            "routine_runs": {
                "n": len(runs), "by_status": by, "duration_s": stats(run_durations),
                "tokens": stats([u["tokens"] for u in run_usage]),
                "model_requests": stats([u["model_requests"] for u in run_usage]),
                "usage_n": sum(u["tokens"] is not None and u["model_requests"] is not None for u in run_usage),
                "lookup_error": run_lookup_error,
            },
            "max_inflight": max((n for _, n in run.inflight), default=0),
            "inflight": [(round(a - t_start), n) for a, n in run.inflight],
            "workers": server.ok(server.api("GET", "/metrics")).get("workers"), "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", default="2x4,6x4,12x4", help="rate_per_min x minutes, comma separated")
    ap.add_argument("--cold-probe", action="store_true", help="first send one s1 claim alone and wait for it")
    ap.add_argument("--drain", type=int, default=300, help="max seconds to wait after the last arrival")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    steps = [(float(s.split("x")[0]), float(s.split("x")[1])) for s in a.steps.split(",")]
    if server.ok(server.api("GET", "/admin/config")).get("kill_switch"):
        sys.exit("kill switch is ON; turn it off first")
    run = Run()
    t_start = time.time()

    if a.cold_probe:
        print("cold probe: 1 x s1_glass_clean (agent idle beforehand)")
        run.submit("cold", "s1_glass_clean")
        t0 = time.time()
        while time.time() - t0 < 180 and len(run.done) < len(run.claims):
            run.poll_once()
            time.sleep(2)
        cid = next(iter(run.claims))
        r = row_for(cid, run.claims[cid], cid in run.done)
        print(f"  cold: dispatched {r['s_to_dispatched']}s, dispatch->agent {r['s_dispatch_to_agent']}s, "
              f"first action {r['s_first_action']}s")
        time.sleep(20)

    plan = schedule(steps, a.seed)
    print(f"plan: {len(plan)} arrivals over {plan[-1][0] if plan else 0:.0f}s  steps={a.steps}")
    pool = ThreadPoolExecutor(8)
    stop = threading.Event()

    def poller():
        while not stop.is_set():
            run.poll_once()
            stop.wait(3)
    threading.Thread(target=poller, daemon=True).start()

    t_load, last_print = time.time(), 0.0
    for at, label, key in plan:
        delay = t_load + at - time.time()
        if delay > 0:
            time.sleep(delay)
        pool.submit(run.submit, label, key)
        if time.time() - last_print > 30:
            last_print = time.time()
            print(f"  t+{int(time.time() - t_load)}s step={label} submitted={len(run.claims)} done={len(run.done)}")
    pool.shutdown(wait=True)
    t_end = time.time()
    while time.time() - t_end < a.drain and len(run.done) < len(run.claims):
        time.sleep(5)
        print(f"  drain t+{int(time.time() - t_end)}s pending={len(run.claims) - len(run.done)}")
    stop.set()
    time.sleep(3)
    run.poll_once()
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / ".last-run-claims.json").write_text(json.dumps(run.claims))

    res = summarize(run, t_start, time.time() - t_start)
    res["config"] = {"steps": a.steps, "seed": a.seed, "mix": MIX, "cold_probe": a.cold_probe,
                     "started_utc": datetime.fromtimestamp(t_start, timezone.utc).isoformat()}
    out = HERE / "results" / f"perf-{a.tag or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(res, indent=2, default=str))

    def f(s, k):
        return f"{s[k]['p50']}/{s[k]['p95']}"
    print(f"\n{'step':8} {'n':>3} {'done':>4}  to-dispatched  dispatch->agent  agent-work  first-action(max)  llm  tok")
    for label, s in res["steps"].items():
        print(f"{label:8} {s['claims']:>3} {s['completed']:>4}  {f(s, 's_to_dispatched'):13}  "
              f"{f(s, 's_dispatch_to_agent'):15}  {f(s, 's_agent_work'):10}  "
              f"{f(s, 's_first_action')}({s['s_first_action']['max']})  {s['llm_s']['p50']}  {s['tokens']['mean']}")
    print("routine runs:", res["routine_runs"], " max in-flight:", res["max_inflight"], " errors:", len(run.errors))
    print("wrote", out)


if __name__ == "__main__":
    main()
