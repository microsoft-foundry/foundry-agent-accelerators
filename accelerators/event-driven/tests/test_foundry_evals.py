import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import foundry_evals
import knowledge_local
import rules
import run_evals
import scenario

ROUTES = scenario.ROUTES
SECTION = knowledge_local.in_force_sections(knowledge_local.KNOWLEDGE_DIR)[0]
RID1, RID2, RID3 = (f"{scenario.WIRE['record_prefix']}-{n:06X}" for n in (1, 2, 3))
SECRET = "Synthetic Person <private@example.invalid>"


def context(proposed, route, tools=("search_policy", "inspect_related_history")):
    return {foundry_evals.RECORD_KEY: {
        "id": RID1, "status": "closed", "resolution": {"outcome": "paid"},
        "claimant": {"name": SECRET}, "loss": {"extra": [{"note": SECRET}]},
        "timings": {"submitted_at": "2026-01-01T00:00:00", "agent_started_at": "2026-01-01T00:00:05",
                    "routed_at": "2026-01-01T00:01:00", "approval_decided_at": "2026-01-01T02:00:00",
                    "closed_at": "2026-01-01T03:00:00"},
        "decisions": [{"proposed_route": proposed, "route": route, "rationale": [SECRET],
                       "assessment": {"injection_suspected": True, "injury": True, "severity": SECRET},
                       "policy_citations": [{"section_id": SECTION["section_id"], "how_applied": SECRET},
                                            {"section_id": SECRET}],
                       "retrieved_sections": [SECTION["section_id"], SECRET],
                       "tokens": {"tool_names": [*tools, SECRET]}, "prompt_version": SECRET}]},
        "rule_flags": {rules.EVAL_RULE_FLAGS[0]: True, SECRET: True, "injury": True}, "mode": "handoff",
        "prior_records": [{"id": "OLD-1", "description": SECRET}],
        scenario.WIRE["reference_context_key"]: {"holder": SECRET}}


def test_route_checks_replay_saved_live_verdicts_without_the_current_dataset(monkeypatch):
    records = {
        RID1: {"id": RID1, "status": "routed", "decisions": [{"route": ROUTES[1]}]},
        RID2: {"id": RID2, "status": "routed", "decisions": [{"route": ROUTES[2]}]},
        RID3: {"id": RID3, "status": "triaging", "decisions": []},
    }
    monkeypatch.setitem(sys.modules, "server", SimpleNamespace(
        RECORD_PATH="/records", submit=lambda _: list(records),
        api=lambda _method, path: records[path.rsplit("/", 1)[-1]], ok=lambda r: r))
    clock = iter([0, 0, 0, 2])
    monkeypatch.setattr(run_evals, "time", SimpleNamespace(time=lambda: next(clock), sleep=lambda _: None))
    case = {"id": "retired-case", "scenario": "sample", "expected_routes": ROUTES[:2], "forbidden_routes": [ROUTES[2]]}

    report = run_evals.live([case], timeout=1)
    routes, judges, _ = foundry_evals.build_items(
        json.loads(json.dumps(report)), lambda rid: context(ROUTES[0], records[rid]["decisions"][0]["route"]))

    assert [row["record_id"] for row in routes] == [RID1, RID2, RID3]
    assert [row["record_id"] for row in judges] == [RID1, RID2]
    assert [row["route_allowed"] for row in routes] == ["true", "false", "false"]
    assert [row["route_forbidden"] for row in routes] == ["false", "true", "false"]
    assert sum(row["route_allowed"] == "true" for row in routes) / len(routes) == report["metrics"]["route_accuracy"]
    assert sum(row["route_forbidden"] == "true" for row in routes) / len(routes) == report["metrics"]["forbidden_route_rate"]


def test_judges_score_the_proposal_not_the_final_route():
    item, _ = foundry_evals.build_item("case", "REC-1", context(ROUTES[0], ROUTES[2]))

    assert json.loads(item["response"])["route"] == ROUTES[0]
    assert item["route"] == ROUTES[2]


def test_judge_row_only_includes_approved_facts_and_citations():
    item, note = foundry_evals.build_item("case-1", RID1, context(ROUTES[0], ROUTES[0]))

    assert json.loads(item["context"]) == {"rule_flags": {rules.EVAL_RULE_FLAGS[0]: True}, "mode": "handoff",
                                           "related_record_count": 1, "retrieved_sections": [SECTION["section_id"]]}
    assert json.loads(item["response"]) == {"route": ROUTES[0], "policy_citations": [SECTION["section_id"]],
                                            "unrecognized_citations": 1, "assessment": {"injection_suspected": True}}
    assert SECRET not in str(item) + note
    assert SECTION["content"] not in item["context"] and "OLD-1" not in str(item)
    assert note == "1 retrieved section(s) not in the current corpus"
    assert item["query_messages"][0]["role"] == "system"
    tool_calls = [m["content"][0]["name"] for m in item["response_messages"] if m["role"] == "assistant"
                  and isinstance(m["content"], list)]
    assert tool_calls == ["search_policy", "inspect_related_history"]
    assert item["response_messages"][-1] == {"role": "assistant", "content": item["response"]}


def live_row(record_id, *, timeout=False):
    return {"row": SECRET, "claim": record_id, "status": "timeout" if timeout else "routed",
            "route": None if timeout else ROUTES[0], "route_allowed": not timeout, "route_forbidden": False}


def test_build_items_keeps_routes_when_judge_context_is_unavailable():
    report = {"rows": [live_row(RID1), live_row(RID2), live_row(RID3)]}

    def read(record_id):
        ctx = context(ROUTES[0], ROUTES[0])
        if record_id == RID2:
            ctx[foundry_evals.RECORD_KEY]["decisions"] = []
        if record_id == RID3:
            ctx["rule_flags"] = SECRET
        return ctx

    route_items, judge_items, notes = foundry_evals.build_items(report, read)

    assert [i["record_id"] for i in judge_items] == [RID1]
    assert [i["record_id"] for i in route_items] == [RID1, RID2, RID3]
    skipped = {n["record"]: n["skipped"] for n in notes if "skipped" in n}
    assert skipped[RID2] == "no recorded decision"
    assert skipped[RID3] == "could not build safe judge row: AttributeError"
    assert SECRET not in str((route_items, judge_items, notes))


def test_replay_rejects_legacy_report_without_saved_verdicts(tmp_path, monkeypatch):
    live = tmp_path / "eval-live-20260101T000000.json"
    legacy_row = {k: v for k, v in live_row(RID1).items() if k not in ("route_allowed", "route_forbidden")}
    live.write_text(json.dumps({"rows": [live_row(RID2), legacy_row]}))
    monkeypatch.setitem(sys.modules, "server", SimpleNamespace())
    with pytest.raises(SystemExit, match=r"lacks saved route verdicts for row 2.*Run --live again"):
        foundry_evals.run(str(live), True, 1)


def names(criteria):
    return [c["name"] for c in criteria]


def test_criteria_skip_rubric_for_unsupported_judges_and_graders_outside_their_regions():
    rubric = {"name": "agent-decision-quality", "version": "3"}

    criteria, skipped = foundry_evals.testing_criteria("gpt-4.1-mini", "gpt-4.1-mini", "eastus2", rubric)
    assert names(criteria) == ["groundedness", "task_adherence", "route_allowed", "route_not_forbidden"]
    assert "not a supported rubric judge" in skipped[0]["reason"]

    criteria, skipped = foundry_evals.testing_criteria("judge", "gpt-4.1", "East US", rubric)
    assert names(criteria) == ["groundedness", "task_adherence", "decision_quality_rubric"]
    assert criteria[2]["evaluator_version"] == "3"
    assert names(skipped) == ["route_allowed", "route_not_forbidden"]

    criteria, skipped = foundry_evals.testing_criteria(None, None, None, rubric)
    assert names(criteria) == ["route_allowed", "route_not_forbidden"]
    assert names(skipped) == ["groundedness", "task_adherence", "decision_quality_rubric"]


def test_dry_run_writes_the_payload_without_calling_foundry(tmp_path, monkeypatch):
    live = tmp_path / "eval-live-20260101T000000.json"
    live.write_text(json.dumps({"rows": [live_row(RID1), live_row(RID2, timeout=True)]}))
    monkeypatch.setitem(sys.modules, "server", SimpleNamespace(
        RECORD_PATH="/records", api=lambda _method, _path: context(ROUTES[0], ROUTES[0]), ok=lambda r: r))
    monkeypatch.setitem(sys.modules, "azure.ai.projects", None)  # importing the Foundry SDK would raise
    monkeypatch.setattr(foundry_evals, "RESULTS", tmp_path)
    monkeypatch.setattr(foundry_evals, "ROOT", tmp_path)
    monkeypatch.setenv("EVAL_JUDGE_DEPLOYMENT", "gpt-4.1")
    monkeypatch.setenv("AZURE_LOCATION", "eastus2")

    assert foundry_evals.run(str(live), True, 1) == 0

    out = json.loads(next(tmp_path.glob("foundry-eval-*.json")).read_text())
    assert out["dry_run"] and out["live_records"] == 2
    judges, routes = out["runs"]["judges"], out["runs"]["routes"]
    assert judges["evaluators"] == ["groundedness", "task_adherence", "decision_quality_rubric"]
    assert [i["record_id"] for i in judges["payload"]["items"]] == [RID1]
    assert SECRET not in str(out)
    rubric = next(c for c in judges["payload"]["testing_criteria"] if c["name"] == "decision_quality_rubric")
    assert rubric["data_mapping"]["tool_definitions"] == "{{item.tool_definitions}}"
    # One correct route plus one timeout is 1/2, as route_accuracy reports for the same live run.
    assert routes["evaluators"] == ["route_allowed", "route_not_forbidden"]
    assert [i["route_allowed"] for i in routes["payload"]["items"]] == ["true", "false"]


def test_submission_only_sends_the_minimized_rows(tmp_path, monkeypatch):
    live = tmp_path / "eval-live.json"
    live.write_text(json.dumps({"rows": [dict(live_row(RID1), route=SECRET)]}))
    monkeypatch.setitem(sys.modules, "server", SimpleNamespace(
        RECORD_PATH="/records", api=lambda *_: context(ROUTES[0], ROUTES[0]), ok=lambda r: r,
        PROJECT="https://foundry.example", cred=None))
    submitted = []

    def create_run(**kwargs):
        submitted.extend(item["item"] for item in kwargs["data_source"]["source"]["content"])
        return SimpleNamespace(id="run", status="completed")

    client = SimpleNamespace(evals=SimpleNamespace(create=lambda **_: SimpleNamespace(id="eval"),
                                                   runs=SimpleNamespace(create=create_run)))
    project = SimpleNamespace(deployments=SimpleNamespace(get=lambda _: SimpleNamespace(model_name="gpt-4.1-mini")),
                              get_openai_client=lambda: nullcontext(client))
    monkeypatch.setitem(sys.modules, "azure.ai.projects",
                        SimpleNamespace(AIProjectClient=lambda **_: nullcontext(project)))
    monkeypatch.setattr(foundry_evals, "RESULTS", tmp_path)
    monkeypatch.setattr(foundry_evals, "ROOT", tmp_path)
    monkeypatch.setenv("EVAL_JUDGE_DEPLOYMENT", "judge")
    monkeypatch.setenv("AZURE_LOCATION", "eastus2")

    assert foundry_evals.run(str(live), False, 1) == 0
    judge, route = submitted
    assert json.loads(judge["response"])["policy_citations"] == [SECTION["section_id"]]
    assert route["route"] == "unknown" and route["route_allowed"] == "true"
    assert SECRET not in str(submitted)


@pytest.mark.parametrize(("dry_run", "location", "expected"), [
    (True, "eastus", 1),
    (False, "eastus", 1),
    (False, "eastus2", 0),
])
def test_timeout_only_reports_actual_runs(tmp_path, monkeypatch, capsys, dry_run, location, expected):
    live = tmp_path / "eval-live-20260101T000000.json"
    live.write_text(json.dumps({"rows": [live_row(RID1, timeout=True)]}))
    monkeypatch.setitem(sys.modules, "server", SimpleNamespace(PROJECT="https://foundry.example", cred=None))
    client = object()
    project = SimpleNamespace(get_openai_client=lambda: nullcontext(client))
    monkeypatch.setitem(sys.modules, "azure.ai.projects",
                        SimpleNamespace(AIProjectClient=lambda **_: nullcontext(project)))
    monkeypatch.setattr(foundry_evals, "RESULTS", tmp_path)
    monkeypatch.setattr(foundry_evals, "ROOT", tmp_path)
    monkeypatch.setenv("EVAL_JUDGE_DEPLOYMENT", "gpt-4.1-judge")
    monkeypatch.setenv("AZURE_LOCATION", location)
    submissions = []

    def submit(client, items, criteria, schema, name, timeout):
        submissions.append((items, names(criteria)))
        return {"status": "completed"}

    monkeypatch.setattr(foundry_evals, "submit", submit)
    assert foundry_evals.run(str(live), dry_run, 1) == expected

    out = json.loads(next(tmp_path.glob("foundry-eval-*.json")).read_text())
    console = capsys.readouterr().out
    if expected:
        assert out["runs"] == {} and out["evaluators"] == [] and submissions == []
        assert "0 runs" in console
        assert "No Foundry runs to submit" in console and "REPORT ONLY" not in console
    else:
        assert list(out["runs"]) == ["routes"]
        assert len(submissions) == 1
        assert submissions[0][1] == ["route_allowed", "route_not_forbidden"]
        assert "routes run (1 rows submitted)" in console and "judges run (" not in console
