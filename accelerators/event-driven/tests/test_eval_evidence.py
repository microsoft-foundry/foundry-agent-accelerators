import json
import sys
from types import SimpleNamespace

import pytest

import run_evals
import trend


def test_full_live_gate_fails_when_required_evidence_is_missing():
    rows = run_evals.load_dataset()
    metrics = {
        "route_accuracy": 1.0,
        "forbidden_route_rate": 0.0,
        "agent_tool_use": 1.0,
        "citation_groundedness": None,
        "citation_coverage": None,
        "injection_detection": None,
        "pair_consistency": None,
    }

    failures = run_evals.gate(
        metrics,
        run_evals.thresholds(),
        run_evals.required_live_metrics(rows, full_suite=True),
    )

    assert len(failures) == 4
    assert all("not evaluated" in failure for failure in failures)


def test_tier_gate_requires_only_metrics_covered_by_that_tier():
    smoke_rows = run_evals.load_dataset("smoke")

    required = run_evals.required_live_metrics(smoke_rows, full_suite=False)

    assert required == {"route_accuracy", "forbidden_route_rate", "agent_tool_use",
                        "citation_groundedness", "citation_coverage"}
    metrics = {name: 1.0 for name in required}
    metrics["forbidden_route_rate"] = 0.0
    metrics["injection_detection"] = None
    metrics["pair_consistency"] = None

    assert run_evals.gate(metrics, run_evals.thresholds(), required) == []


@pytest.mark.parametrize(
    ("runtime", "tools", "expected"),
    [
        ("langgraph", ["search_policy", "inspect_related_history"], 1.0),
        ("langgraph", ["search_policy"], 0.0),
        (None, ["search_policy", "inspect_related_history"], 0.0),
    ],
)
def test_live_gate_requires_real_agent_tool_evidence(monkeypatch, runtime, tools, expected):
    record = {"id": "CLM-000001", "status": "routed", "decisions": [{
        "route": "standard_adjuster", "agent_runtime": runtime, "tokens": {"tool_names": tools},
    }]}
    server = SimpleNamespace(
        RECORD_PATH="/claims",
        submit=lambda _scenario: [record["id"]],
        api=lambda _method, _path: record,
        ok=lambda result: result,
    )
    monkeypatch.setitem(sys.modules, "server", server)
    monkeypatch.setattr(run_evals.time, "sleep", lambda _seconds: None)
    rows = [{"id": "case", "scenario": "case", "expected_routes": ["standard_adjuster"],
             "forbidden_routes": []}]

    report = run_evals.live(rows, timeout=1)

    assert report["metrics"]["agent_tool_use"] == expected
    failures = run_evals.gate(report["metrics"], run_evals.thresholds(),
                              run_evals.required_live_metrics(rows, full_suite=False))
    assert bool(failures) == (expected == 0.0)


def test_trend_fails_when_a_baselined_metric_is_not_evaluated():
    failures = trend.regressions(
        {"route_accuracy": 1.0, "citation_groundedness": None},
        {"route_accuracy": 0.95, "citation_groundedness": 1.0},
        tolerance=0.05,
    )

    assert failures == ["citation_groundedness: not evaluated in latest run"]


def test_trend_fails_when_a_baselined_metric_is_missing():
    failures = trend.regressions(
        {"route_accuracy": 1.0},
        {"route_accuracy": 0.95, "citation_groundedness": 1.0},
        tolerance=0.05,
    )

    assert failures == ["citation_groundedness: missing in latest run"]


def test_smoke_trend_skips_only_metrics_not_represented_by_tier(tmp_path, monkeypatch, capsys):
    results = tmp_path / "results"
    results.mkdir()
    (tmp_path / "evals").mkdir()
    baseline = {
        "route_accuracy": 1.0, "forbidden_route_rate": 0.0, "agent_tool_use": 1.0,
        "citation_groundedness": 1.0, "citation_coverage": 1.0,
        "injection_detection": 1.0, "pair_consistency": 1.0,
    }
    (tmp_path / "evals" / "baseline-live.json").write_text(json.dumps(baseline))
    report = {"tier": "smoke", "metrics": {**baseline, "injection_detection": None, "pair_consistency": None}}
    result = results / "eval-live-20260101T000000.json"
    result.write_text(json.dumps(report))
    monkeypatch.setattr(trend, "ROOT", tmp_path)
    monkeypatch.setattr(trend, "RESULTS", results)
    monkeypatch.setattr(sys, "argv", ["trend.py", "--mode", "live", "--check"])

    assert trend.main() == 0
    assert "injection_detection, pair_consistency; not compared" in capsys.readouterr().out

    report["metrics"]["agent_tool_use"] = None
    result.write_text(json.dumps(report))
    assert trend.main() == 1
    assert "agent_tool_use: not evaluated" in capsys.readouterr().out

    report["tier"] = "full"
    result.write_text(json.dumps(report))
    assert trend.main() == 1
    assert "injection_detection: not evaluated" in capsys.readouterr().out
