"""Opt-in Foundry Evaluations for recorded triage decisions (report only, never a gate).

  python evals/run_evals.py --live                       # record decisions through the deployed pipeline
  python evals/run_evals.py --foundry --dry-run          # build the Foundry rows and evaluators; no Foundry calls
  python evals/run_evals.py --foundry                    # score the latest live run in Foundry
  python evals/run_evals.py --foundry --from results/eval-live-<time>.json

Reads each record of a live run back from the system-of-record API (read-only), projects safe facts and proposal fields,
and submits Foundry evaluation runs of precomputed responses: AI judges over the records with a decision,
and route checks over every record of the live run (timeouts included, as in the live metrics). The agent is not
invoked again. Results are written to results/foundry-eval-<time>.json and shown in the Foundry portal. See
docs/evaluation.md.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import time
from datetime import datetime, timezone
from typing import Callable

import knowledge_local
import rules
import scenario

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent
RESULTS = ROOT / "results"
RUBRIC_FILE = HERE / "foundry_rubric.json"
RECORD_KEY = scenario.WIRE["record_context_key"]
JUDGE_TASK = ("Assess the recorded routing proposal using only the approved structured facts, related record count, "
              "and retrieved policy section IDs. Narrative, tool payloads, and policy prose are not available. "
              "Do not infer or score their contents.")
# Judge models documented for quality rubric scoring (learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/
# quality-rubric-evaluators#choose-a-judge-model).
RUBRIC_JUDGE_MODELS = frozenset({"gpt-5.5", "gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano", "gpt-5.2", "gpt-5.1", "gpt-5",
                                 "gpt-5-mini", "gpt-5-nano", "gpt-4.1", "gpt-4o"})
# Regions that run Azure OpenAI graders such as string_check (learn.microsoft.com/azure/foundry-classic/openai/how-to/
# evaluations#regional-availability). Batch evaluations themselves run in more regions.
GRADER_REGIONS = frozenset({
    "australiaeast", "brazilsouth", "canadacentral", "centralus", "eastus2", "francecentral", "germanywestcentral",
    "italynorth", "japaneast", "japanwest", "koreacentral", "northcentralus", "norwayeast", "polandcentral",
    "southafricanorth", "southeastasia", "spaincentral", "swedencentral", "switzerlandnorth", "switzerlandwest",
    "uaenorth", "uksouth", "ukwest", "westeurope", "westus", "westus2", "westus3"})
TOOL_DEFINITIONS = [
    {"name": "search_policy", "description": f"Search trusted {scenario.KNOWLEDGE_LABEL} for a concise query.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "inspect_related_history",
     "description": "Read current reference data and related record history from the system-of-record API.",
     "parameters": {"type": "object", "properties": {}}},
]
JUDGE_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        **{k: {"type": "string"} for k in (
            "case_id", "record_id", "query", "context", "response", "transcript", "proposed_route", "route",
            "prompt_version")},
        "query_messages": {"type": "array"},
        "response_messages": {"type": "array"},
        "tool_definitions": {"type": "array"},
    },
    "required": ["query", "context", "response", "transcript", "query_messages", "response_messages"],
}
ROUTE_ITEM_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in (
        "case_id", "record_id", "status", "route", "route_allowed", "route_forbidden")},
    "required": ["route_allowed", "route_forbidden"],
}


def latest_live_report(results: pathlib.Path = RESULTS) -> pathlib.Path:
    reports = sorted(results.glob("eval-live-*.json"))
    if not reports:
        raise SystemExit("No live eval results. Run `python evals/run_evals.py --live` first, or pass --from.")
    return reports[-1]


def _route(value: object) -> str:
    return value if isinstance(value, str) and value in scenario.ROUTES else "unknown"


def _section_ids(values: object, known: set[str]) -> list[str]:
    return sorted({v for v in values if isinstance(v, str) and v in known}) if isinstance(values, list) else []


def build_item(case_id: str, record_id: str, ctx: dict) -> tuple[dict | None, str | None]:
    """One evaluation row for a record's first decision, or (None, reason)."""
    record = ctx.get(RECORD_KEY) or {}
    decisions = record.get("decisions") or []
    if not decisions:
        return None, "no recorded decision"
    d = decisions[0]
    proposed = _route(d.get("proposed_route") or d.get("route"))
    route = _route(d.get("route") or d.get("proposed_route"))
    flags = ctx.get("rule_flags") or {}
    # Never copy case/reference objects, raw model text, or arbitrary structured keys into the projection.
    facts = {"rule_flags": {key: flags[key] for key in getattr(rules, "EVAL_RULE_FLAGS", ())
                            if type(flags.get(key)) is bool},
             "mode": ctx.get("mode") if ctx.get("mode") in ("agent_driven", "handoff") else "unknown"}
    history = {"related_record_count": len(ctx["prior_records"])} if isinstance(ctx.get("prior_records"), list) else {}
    known = {s["section_id"] for s in knowledge_local.in_force_sections(knowledge_local.KNOWLEDGE_DIR)
             if scenario.SECTION_ID.fullmatch(s["section_id"])}
    retrieved_raw = d.get("retrieved_sections") or []
    retrieved = _section_ids(retrieved_raw, known)
    citations_raw = d.get("policy_citations") or []
    cited = _section_ids([c.get("section_id") for c in citations_raw if isinstance(c, dict)], known)
    unknown_citations = sum(not isinstance(c, dict) or not isinstance(c.get("section_id"), str)
                            or c["section_id"] not in known for c in citations_raw)
    proposal = {"route": proposed, "policy_citations": cited, "unrecognized_citations": unknown_citations}
    confidence = d.get("confidence")
    if type(confidence) in (int, float) and 0 <= confidence <= 1 and math.isfinite(confidence):
        proposal["confidence"] = confidence
    flags = d.get("assessment") or {}
    assessment_fields = scenario.SCHEMA["properties"]["assessment"]["properties"]
    assessment = {k: flags[k] for k, spec in assessment_fields.items()
                  if spec.get("enum") and flags.get(k) in spec["enum"]}
    if type(flags.get("injection_suspected")) is bool:
        assessment["injection_suspected"] = flags["injection_suspected"]
    if assessment:
        proposal["assessment"] = assessment

    user_input = f"Approved rule facts: {json.dumps(facts)}"
    response = json.dumps(proposal)
    context = json.dumps({**facts, **history, "retrieved_sections": retrieved})
    tool_results = {"inspect_related_history": json.dumps(history),
                    "search_policy": json.dumps({"section_ids": retrieved})}
    response_messages = []
    for n, name in enumerate(t for t in (d.get("tokens") or {}).get("tool_names") or [] if t in tool_results):
        call_id = f"call_{n}"
        arguments = {"query": "(not recorded)"} if name == "search_policy" else {}
        response_messages += [
            {"role": "assistant", "content": [{"type": "tool_call", "tool_call_id": call_id, "name": name,
                                               "arguments": arguments}]},
            {"role": "tool", "tool_call_id": call_id,
             "content": [{"type": "tool_result", "tool_result": tool_results[name]}]},
        ]
    response_messages.append({"role": "assistant", "content": response})
    item = {
        "case_id": case_id, "record_id": record_id, "query": user_input, "context": context, "response": response,
        "transcript": f"{JUDGE_TASK}\n\nApproved evidence:\n{context}\n\nRecorded proposal:\n{response}",
        "query_messages": [{"role": "system", "content": JUDGE_TASK}, {"role": "user", "content": user_input}],
        "response_messages": response_messages, "tool_definitions": TOOL_DEFINITIONS,
        "proposed_route": str(proposed), "route": str(route),
        "prompt_version": scenario.PROMPT_VERSION if d.get("prompt_version") == scenario.PROMPT_VERSION else "",
    }
    unknown_sections = sum(not isinstance(s, str) or s not in known for s in retrieved_raw)
    return item, (f"{unknown_sections} retrieved section(s) not in the current corpus" if unknown_sections else None)


def route_item(row: dict, row_number: int) -> dict:
    record_id, case_id = row.get("claim") or row.get("record"), row.get("row")
    if not isinstance(record_id, str) or not scenario.RECORD_ID.fullmatch(record_id) or not case_id:
        raise ValueError(f"Live report row {row_number} is missing a valid record or case ID.")
    allowed, forbidden = row.get("route_allowed"), row.get("route_forbidden")
    if not isinstance(allowed, bool) or not isinstance(forbidden, bool):
        raise ValueError(f"Live report lacks saved route verdicts for row {row_number}. "
                         "Run --live again to record them before using --foundry.")
    status = row.get("status")
    return {
        "case_id": f"case-{row_number}", "record_id": record_id,
        "status": status if status in ("routed", "needs_info", "auto_resolved", "human_triage", "closed",
                                        "awaiting_approval", "timeout") else "unknown",
        "route": _route(row.get("route")),
        "route_allowed": str(allowed).lower(), "route_forbidden": str(forbidden).lower(),
    }


def build_items(report: dict, read_context: Callable[[str], dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Route-check rows for every live record, judge rows for records with a decision, and notes on the rest."""
    route_items = [route_item(row, n) for n, row in enumerate(report.get("rows", []), start=1)]
    judge_items, notes = [], []
    for row in route_items:
        record_id, case_id = row["record_id"], row["case_id"]
        if row["status"] == "timeout":
            notes.append({"record": record_id, "case": case_id,
                          "skipped": "timed out in the live run (route checks count it as a miss)"})
            continue
        try:
            item, note = build_item(case_id, record_id, read_context(record_id))
        except Exception as exc:  # noqa: BLE001 - one unreadable record must not stop the run
            item, note = None, f"could not build safe judge row: {type(exc).__name__}"
        if item:
            judge_items.append(item)
        if note:
            notes.append({"record": record_id, "case": case_id, ("note" if item else "skipped"): note})
    return route_items, judge_items, notes


def load_rubric() -> dict:
    return json.loads(RUBRIC_FILE.read_text(encoding="utf-8"))


def _judge(name: str, evaluator: str, deployment: str, mapping: dict, version: str | None = None) -> dict:
    criterion = {"type": "azure_ai_evaluator", "name": name, "evaluator_name": evaluator,
                 "initialization_parameters": {"deployment_name": deployment}, "data_mapping": mapping}
    if version:
        criterion["evaluator_version"] = version
    return criterion


def testing_criteria(judge_deployment: str | None, judge_model: str | None, location: str | None,
                     rubric: dict | None) -> tuple[list[dict], list[dict]]:
    """Foundry evaluators for the run, and the ones skipped with the reason."""
    criteria, skipped = [], []
    if judge_deployment:
        criteria.append(_judge("groundedness", "builtin.groundedness", judge_deployment, {
            "query": "{{item.query}}", "context": "{{item.context}}", "response": "{{item.response}}",
            "tool_definitions": "{{item.tool_definitions}}"}))
        criteria.append(_judge("task_adherence", "builtin.task_adherence", judge_deployment, {
            "query": "{{item.query_messages}}", "response": "{{item.response_messages}}",
            "tool_definitions": "{{item.tool_definitions}}"}))
    else:
        skipped += [{"name": n, "reason": "no judge model deployment (EVAL_JUDGE_DEPLOYMENT or "
                                          "AZURE_AI_MODEL_DEPLOYMENT_NAME)"}
                    for n in ("groundedness", "task_adherence")]
    if not judge_deployment:
        skipped.append({"name": "decision_quality_rubric", "reason": "no judge model deployment"})
    elif judge_model not in RUBRIC_JUDGE_MODELS:
        skipped.append({"name": "decision_quality_rubric",
                        "reason": f"judge model {judge_model or 'unknown'} is not a supported rubric judge; set "
                                  f"EVAL_JUDGE_DEPLOYMENT to a deployment of {sorted(RUBRIC_JUDGE_MODELS)}"})
    elif rubric:
        criteria.append(_judge("decision_quality_rubric", rubric["name"], judge_deployment, {
            "query": "{{item.transcript}}", "response": "{{item.response}}",
            "tool_definitions": "{{item.tool_definitions}}"}, rubric.get("version")))
    region = (location or "").replace(" ", "").lower()
    if region and region not in GRADER_REGIONS:
        skipped += [{"name": n, "reason": f"string_check graders are not available in {location}"}
                    for n in ("route_allowed", "route_not_forbidden")]
    else:
        criteria += [
            {"type": "string_check", "name": "route_allowed", "input": "{{item.route_allowed}}",
             "reference": "true", "operation": "eq"},
            {"type": "string_check", "name": "route_not_forbidden", "input": "{{item.route_forbidden}}",
             "reference": "false", "operation": "eq"},
        ]
    return criteria, skipped


def _plain(value):
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "as_dict"):
        return value.as_dict()
    return value


def _rubric_shape(definition: dict) -> dict:
    keys = ("id", "description", "weight", "always_applicable")
    return {"scoring": (definition.get("scoring") or {}).get("mode"), "pass_threshold": definition.get("pass_threshold"),
            "dimensions": [{k: d.get(k) for k in keys if d.get(k) is not None} for d in definition.get("dimensions", [])]}


def ensure_rubric(project, name: str, spec: dict) -> dict:
    """Reuse the saved rubric evaluator version with the same definition, or create a new version."""
    from azure.ai.projects.models import EvaluatorCategory
    from azure.core.exceptions import ResourceNotFoundError

    wanted = _rubric_shape(spec["definition"])
    try:
        for version in project.evaluators.list_versions(name):
            if _rubric_shape(_plain(version.definition) or {}) == wanted:
                return {"name": name, "version": str(version.version)}
    except ResourceNotFoundError:
        pass
    created = project.evaluators.create_version(name=name, evaluator_version={
        "name": name, "categories": [EvaluatorCategory.QUALITY], "display_name": "Triage decision quality",
        "description": spec.get("description", ""), "definition": spec["definition"]})
    return {"name": name, "version": str(created.version)}


def submit(openai_client, items: list[dict], criteria: list[dict], schema: dict, name: str, timeout: int) -> dict:
    """Create an evaluation and one run over the rows, wait for it, and summarize the result."""
    evaluation = openai_client.evals.create(
        name=name, data_source_config={"type": "custom", "item_schema": schema}, testing_criteria=criteria)
    run = openai_client.evals.runs.create(eval_id=evaluation.id, name=name, data_source={
        "type": "jsonl", "source": {"type": "file_content", "content": [{"item": i} for i in items]}})
    started = time.time()
    while run.status not in ("completed", "failed", "canceled") and time.time() - started < timeout:
        time.sleep(10)
        run = openai_client.evals.runs.retrieve(run_id=run.id, eval_id=evaluation.id)
        print(f"foundry run {run.status} ({int(time.time() - started)}s)")
    return {"eval_id": evaluation.id, "run_id": run.id, "status": run.status,
            "report_url": getattr(run, "report_url", None), "error": "FOUNDRY_RUN_FAILED" if run.status == "failed" else None,
            "result_counts": _plain(getattr(run, "result_counts", None)),
            "per_testing_criteria_results": _plain(getattr(run, "per_testing_criteria_results", None))}


def run(source: str | None, dry_run: bool, timeout: int) -> int:
    import server  # console helpers: loads the azd env, Entra token, read-only API client

    path = pathlib.Path(source) if source else latest_live_report()
    report = json.loads(path.read_text(encoding="utf-8"))
    try:
        route_items, judge_items, notes = build_items(
            report, lambda rid: server.ok(server.api("GET", f"{server.RECORD_PATH}/{rid}/context")))
    except ValueError as exc:
        raise SystemExit(f"Cannot replay {path}: {exc}") from exc
    judge_deployment = os.getenv("EVAL_JUDGE_DEPLOYMENT") or os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME")
    active_judge = judge_deployment if judge_items else None
    location = os.getenv("AZURE_LOCATION")
    spec = load_rubric()
    rubric_name = f"{scenario.AGENT_NAME}-decision-quality"
    out = {"mode": "foundry", "source": str(path), "dry_run": dry_run,
           "judge_deployment": judge_deployment, "location": location,
           "prompt_versions": report.get("prompt_versions", []), "agent_versions": report.get("agent_versions", []),
           "live_records": len(report.get("rows", [])), "records": notes, "runs": {}}
    if not dry_run and not server.PROJECT:
        raise SystemExit("No Foundry project endpoint: set AZURE_AI_PROJECT_ENDPOINT (azd provision outputs it).")
    if not route_items:
        raise SystemExit(f"No live records to evaluate in {path}.")

    def plan(criteria: list[dict]) -> dict[str, tuple[list[dict], list[dict], dict]]:
        # A Foundry run applies every evaluator to every row, so judges and route checks get their own rows.
        judges = [c for c in criteria if c["type"] != "string_check"]
        routes = [c for c in criteria if c["type"] == "string_check"]
        runs = {"judges": (judge_items, judges, JUDGE_ITEM_SCHEMA), "routes": (route_items, routes, ROUTE_ITEM_SCHEMA)}
        return {k: v for k, v in runs.items() if v[0] and v[1]}

    if dry_run:
        # This repo's IaC names each deployment after its model; the real run asks Foundry for the model name.
        criteria, skipped = testing_criteria(active_judge, active_judge, location,
                                             {"name": rubric_name, "version": "<created on first run>"})
        for kind, (items, crit, schema) in plan(criteria).items():
            out["runs"][kind] = {"items": len(items), "evaluators": [c["name"] for c in crit],
                                 "payload": {"item_schema": schema, "testing_criteria": crit, "items": items}}
    else:
        from azure.ai.projects import AIProjectClient

        with AIProjectClient(endpoint=server.PROJECT, credential=server.cred) as project:
            judge_model = None
            if active_judge:
                judge_model = getattr(project.deployments.get(active_judge), "model_name", None)
            rubric = (ensure_rubric(project, rubric_name, spec)
                      if judge_model in RUBRIC_JUDGE_MODELS else None)
            criteria, skipped = testing_criteria(active_judge, judge_model, location, rubric)
            out["judge_model"] = judge_model
            planned = plan(criteria)
            if planned:
                with project.get_openai_client() as client:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                    for kind, (items, crit, schema) in planned.items():
                        out["runs"][kind] = {"items": len(items), "evaluators": [c["name"] for c in crit], **submit(
                            client, items, crit, schema, f"{scenario.AGENT_NAME}-recorded-{kind}-{stamp}", timeout)}
    if not judge_items:
        skipped = [s for s in skipped if s["name"] in ("route_allowed", "route_not_forbidden")]
        skipped.append({"name": "judges", "reason": "no eligible recorded decisions"})
    out["evaluators"] = [name for run in out["runs"].values() for name in run["evaluators"]]
    out["skipped_evaluators"] = skipped
    stamp = datetime.now(timezone.utc)
    out["created_at"] = stamp.isoformat()
    dest = RESULTS / f"foundry-eval-{stamp.strftime('%Y%m%dT%H%M%S')}.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, indent=2, default=str))
    action = "planned" if dry_run else "submitted"
    print(f"\nfoundry eval: {len(out['runs'])} runs {action} for {out['live_records']} live records "
          f"from {path.name} -> {dest.relative_to(ROOT)}")
    for s in skipped:
        print(f"  skipped {s['name']}: {s['reason']}")
    for n in notes:
        print(f"  {n['record']} ({n['case']}): {n.get('skipped') or n.get('note')}")
    for kind, r in out["runs"].items():
        print(f"  {kind} run ({r['items']} rows {action}): {', '.join(r['evaluators'])}")
        for c in r.get("per_testing_criteria_results") or []:
            print(f"    {c.get('testing_criteria') or c.get('name')}: passed {c.get('passed')}, failed {c.get('failed')}")
        if r.get("report_url"):
            print(f"    portal: {r['report_url']}")
    if not out["runs"]:
        print("No Foundry runs to submit: no available evaluators with eligible rows.")
        return 1
    if dry_run:
        print("DRY RUN: nothing was sent to Foundry")
        return 0
    failed = {k: r for k, r in out["runs"].items() if r["status"] != "completed"}
    for kind, r in failed.items():
        print(f"FOUNDRY {kind.upper()} RUN {r['status']}: {r.get('error')}")
    if failed:
        return 1
    print("REPORT ONLY: Foundry scores are not a gate (docs/evaluation.md)")
    return 0
