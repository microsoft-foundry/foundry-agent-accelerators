"""Eval trend and baseline regression check.

    python evals/trend.py                       # table of every run in results/ (oldest -> newest)
    python evals/trend.py --mode live --check   # latest live run vs evals/baseline-live.json (exit 1 on regression)
    python evals/trend.py --mode live --save    # promote the latest live run to the committed baseline
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
LOWER_IS_BETTER = {"forbidden_route_rate"}


def runs(mode: str | None) -> list[tuple[str, dict]]:
    files = sorted(RESULTS.glob(f"eval-{mode or '*'}-*.json"))
    return [(f.stem, json.loads(f.read_text())["metrics"]) for f in files]


def regressions(latest: dict, baseline: dict, tolerance: float) -> list[str]:
    out = []
    for k, base in baseline.items():
        if k not in latest:
            out.append(f"{k}: missing in latest run")
            continue
        if latest[k] is None:
            out.append(f"{k}: not evaluated in latest run")
            continue
        if base is None:
            continue
        delta = latest[k] - base
        worse = delta > tolerance if k in LOWER_IS_BETTER else -delta > tolerance
        if worse:
            out.append(f"{k}: {base:.2f} -> {latest[k]:.2f}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["offline", "live"])
    ap.add_argument("--check", action="store_true", help="compare the latest run to the committed baseline")
    ap.add_argument("--save", action="store_true", help="write the latest run as the committed baseline")
    ap.add_argument("--tolerance", type=float, default=0.05, help="allowed drop per metric before failing")
    a = ap.parse_args()

    history = runs(a.mode)
    if not history:
        print("no eval results yet: run python evals/run_evals.py [--live]")
        return 0 if not a.check else 1
    keys = sorted({k for _, m in history for k in m})
    print("run".ljust(34) + "".join(k[:14].rjust(16) for k in keys))
    for name, m in history:
        cells = (f"{m[k]:.2f}" if isinstance(m.get(k), (int, float)) else "N/A" if k in m else "-"
                 for k in keys)
        print(name.ljust(34) + "".join(cell.rjust(16) for cell in cells))

    mode = a.mode or history[-1][0].split("-")[1]
    baseline_file = ROOT / "evals" / f"baseline-{mode}.json"
    latest = history[-1][1]
    if a.save:
        missing = [k for k, value in latest.items() if value is None]
        if missing:
            print(f"\nbaseline not saved; metrics were not evaluated: {', '.join(missing)}")
            return 1
        baseline_file.write_text(json.dumps(latest, indent=2) + "\n")
        print(f"\nbaseline saved -> {baseline_file.relative_to(ROOT)}")
    if a.check:
        if not baseline_file.exists():
            print(f"\nno baseline at {baseline_file.relative_to(ROOT)}; run with --save first")
            return 1
        baseline = json.loads(baseline_file.read_text())
        report = json.loads((RESULTS / f"{history[-1][0]}.json").read_text())
        tier = report.get("tier")
        if mode == "live" and tier and tier != "full":
            from run_evals import load_dataset, required_live_metrics

            rows = load_dataset(tier)
            if not rows:
                print(f"\nno dataset rows for live tier {tier}")
                return 1
            required = required_live_metrics(rows, full_suite=False)
            missing = sorted(required - baseline.keys())
            if missing:
                print(f"\nbaseline missing required {tier} metrics: {', '.join(missing)}")
                return 1
            skipped = sorted(k for k in baseline if k not in required and k in latest and latest[k] is None)
            if skipped:
                print(f"\n{tier} tier did not evaluate: {', '.join(skipped)}; not compared")
            baseline = {k: v for k, v in baseline.items() if k not in skipped}
        bad = regressions(latest, baseline, a.tolerance)
        if bad:
            print("\nREGRESSION vs baseline: " + "; ".join(bad))
            return 1
        print("\nno regression vs baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
