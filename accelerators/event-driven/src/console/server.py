"""Local demo console for the active scenario pack.

  python demo\\server.py            -> http://localhost:8770

Proxies the browser to the Azure-hosted LOB API using *your* Entra token (az login), so the
browser never holds a credential. Adds scenario generation and routine run history. Domain labels come from the
active pack (scenarios/ACTIVE -> pack.json and the optional CONSOLE dict in console/scenarios.py).
"""

from __future__ import annotations

import html
import json
import logging
import math
import os
import random
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import urlparse

import httpx
import pypdfium2 as pdfium
import uvicorn
from azure.identity import AzureCliCredential
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).parent))
import azd_env  # noqa: E402
import documents  # noqa: E402
import scenarios  # noqa: E402
import health_queries  # noqa: E402

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
azd_env.load(str(ROOT))
API = (os.getenv("TRIAGE_API_URL") or os.getenv("API_URL", "")).rstrip("/")
if not API:
    sys.exit("No API URL: run `azd provision` then `azd deploy --all`, or set TRIAGE_API_URL.")
PROJECT = os.getenv("AZURE_AI_PROJECT_ENDPOINT", "").rstrip("/")
ROUTINE = os.getenv("ROUTINE_NAME", "rt-triage")


def _pack_meta() -> dict:
    try:
        name = (ROOT / "scenarios" / "ACTIVE").read_text(encoding="utf-8").strip()
        return json.loads((ROOT / "scenarios" / name / "pack.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


PACK_META = _pack_meta()
AGENT_ROLE = os.getenv("AGENT_NAME") or health_queries.active_agent_name()
NOUN = PACK_META.get("record_noun", "record")
# Neutral console defaults; a pack overrides any of them with CONSOLE in console/scenarios.py.
PAGE_PACK = {
    "title": PACK_META.get("title", "Event-driven triage agent"),
    "scenario_name": PACK_META.get("name") or health_queries.active_agent_name(),
    "approval_routes": list(PACK_META.get("approval_routes", [])),
    "record_noun": NOUN, "record_noun_plural": NOUN + "s",
    "submitter_label": "Submitter", "reference_label": "Reference", "detail_labels": {}, "mode_labels": {},
    "category_label": "Category", "category_icons": {},
    "brief_labels": {}, "closer_label": "Owner", "close_outcomes": ["closed"], "highlight_routes": [],
    "highlight_lobs": [], "approval_hint": "", "sample_documents": None,
    **getattr(scenarios, "CONSOLE", {}),
}
WIRE = scenarios.WIRE
RECORD_PATH = WIRE["record_path"]
RECORD_ID_FIELD = WIRE["record_id_field"]
REFERENCE_PATH = WIRE["reference_path"]
cred = AzureCliCredential()
_tok: dict = {}


def token() -> str:
    if _tok.get("exp", 0) - 300 < time.time():
        t = cred.get_token("https://ai.azure.com/.default")
        _tok.update(v=t.token, exp=t.expires_on)
    return _tok["v"]


client = httpx.Client(base_url=API, timeout=60)
app = FastAPI(title="event-driven agent accelerator console")
log = logging.getLogger(__name__)

# The console acts with the operator's token, so only same-origin pages on loopback may drive it.
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]"} | {
    h.strip().lower() for h in os.getenv("CONSOLE_ALLOWED_HOSTS", "").split(",") if h.strip()}
CONSOLE_HEADER = "x-console-request"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _host_name(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):
        return value.split("]", 1)[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def request_rejection(method: str, headers) -> str | None:
    """Reason to refuse a request, or None. Blocks DNS rebinding (Host) and cross-site requests (CSRF)."""
    host = _host_name(headers.get("host", ""))
    if host not in ALLOWED_HOSTS:
        return "host not allowed"
    if method.upper() in SAFE_METHODS:
        return None
    if headers.get(CONSOLE_HEADER) != "1":
        return "missing console request header"
    if headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return "cross-site request"
    origin = headers.get("origin")
    if origin and _host_name(origin.split("://", 1)[-1].split("/", 1)[0]) not in ALLOWED_HOSTS:
        return "origin not allowed"
    return None


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    reason = request_rejection(request.method, request.headers)
    if reason:
        return JSONResponse({"detail": f"forbidden: {reason}"}, status_code=403)
    try:
        return await call_next(request)
    except Exception as exc:
        error_id = uuid.uuid4().hex
        log.error("console_request_failed error_id=%s error_type=%s", error_id, type(exc).__name__)
        return JSONResponse({"detail": "INTERNAL_ERROR", "error_id": error_id}, status_code=500)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, _exc: RequestValidationError):
    return JSONResponse({"detail": "INVALID_REQUEST"}, status_code=422)


def api(method: str, path: str, **kw) -> httpx.Response:
    return client.request(method, path, headers={"Authorization": f"Bearer {token()}"}, **kw)


def ok(r: httpx.Response):
    if r.status_code >= 400:
        raise HTTPException(r.status_code, "RECORD_API_REQUEST_FAILED")
    return r.json()


THEME_HEAD = ('<link rel="stylesheet" href="/theme.css"><script>(()=>{let t="light";'
              'try{t=localStorage.getItem("console-theme")||t}catch(_){}'
              'document.documentElement.dataset.theme=t==="dark"?"dark":"light"})()</script>'
              '<script src="/theme.js" defer></script>')


def console_page(name: str) -> HTMLResponse:
    page = (HERE / "static" / name).read_text(encoding="utf-8").replace("/api/claims", f"/api{RECORD_PATH}")
    noun, plural = PAGE_PACK["record_noun"], PAGE_PACK["record_noun_plural"]
    for token, value in (("__TITLE__", PAGE_PACK["title"]), ("__SCENARIO__", PAGE_PACK["scenario_name"]),
                         ("__Records__", plural.capitalize()), ("__Record__", noun.capitalize()),
                         ("__records__", plural), ("__record__", noun)):
        page = page.replace(token, html.escape(value))
    pack = json.dumps(PAGE_PACK, ensure_ascii=False).replace("</", "<\\/")
    page = page.replace("<style>", THEME_HEAD + "\n<style>", 1)
    return HTMLResponse(page.replace("</head>", f"<script>window.PACK={pack};</script>\n</head>", 1))


@app.get("/")
def index():
    return console_page("index.html")


@app.get("/audit")
def audit_page():
    return console_page("audit.html")


@app.get("/architecture")
def architecture_page():
    return console_page("architecture.html")


@app.get("/architecture.png")
def architecture_image():
    return FileResponse(ROOT / "docs" / "diagrams" / "architecture-l1-logical.png", media_type="image/png")


@app.get("/theme.css")
def theme_css():
    return FileResponse(HERE / "static" / "theme.css", media_type="text/css")


@app.get("/theme.js")
def theme_js():
    return FileResponse(HERE / "static" / "theme.js", media_type="text/javascript")


APPI_ID = os.getenv("AZURE_APPLICATION_INSIGHTS_RESOURCE_ID", "")
APPI_APP_ID = os.getenv("AZURE_APPLICATION_INSIGHTS_APP_ID", "")
_aitok: dict = {}


def appi_query(kql: str) -> list[dict]:
    if not APPI_APP_ID:
        raise HTTPException(503, "App Insights is not configured: set AZURE_APPLICATION_INSIGHTS_APP_ID to the application ID")
    if _aitok.get("exp", 0) - 300 < time.time():
        t = cred.get_token("https://api.applicationinsights.io/.default")
        _aitok.update(v=t.token, exp=t.expires_on)
    r = httpx.post(f"https://api.applicationinsights.io/v1/apps/{APPI_APP_ID}/query",
                   headers={"Authorization": f"Bearer {_aitok['v']}"}, json={"query": kql}, timeout=60)
    if r.status_code >= 400:
        log.warning("app_insights_query_failed http_status=%s", r.status_code)
        raise HTTPException(502, "APP_INSIGHTS_QUERY_FAILED")
    t = r.json()["tables"][0]
    cols = [c["name"] for c in t["columns"]]
    return [dict(zip(cols, row)) for row in t["rows"]]


@app.get("/health")
def health_page():
    return console_page("health.html")


@app.get("/demo/health")
def health_data(hours: float | Literal["all"] = 24):
    """Dashboard data, straight from native Foundry tracing in App Insights (no custom metrics store)."""
    window = None if hours == "all" else max(0.5, min(hours, 24 * 30))
    rates = health_queries.RATES
    exception_sources = {"responsesapi": "Model API", "agentsv2": "Foundry platform"}
    return {"hours": window, "rates": rates,
            "runs": appi_query(health_queries.per_record(window, rates, agent_role=AGENT_ROLE, span_agent=AGENT_ROLE)),
            "front_door": (appi_query(health_queries.front_door(window)) or [{}])[0],
            "exceptions": [{"type": row["type"], "n": row["n"],
                            "source": exception_sources.get(row["cloud_RoleName"], "Hosted agent")}
                           for row in appi_query(health_queries.exceptions(window, agent_role=AGENT_ROLE))],
            "failed_tools": appi_query(health_queries.failed_tools(window, agent_role=AGENT_ROLE)),
            "tool_retries": appi_query(health_queries.tool_retries(window, agent_role=AGENT_ROLE))}


EVAL_RESULTS = ROOT / "results"
EVAL_REPORTS = {
    "offline": "eval-offline-*.json",
    "live": "eval-live-*.json",
    "foundry": "foundry-eval-*.json",
}
EVAL_METRICS = {
    "scenario_pack_integrity", "rule_flags", "retrieval_recall", "route_accuracy",
    "forbidden_route_rate", "agent_tool_use", "citation_groundedness", "citation_coverage",
    "injection_detection", "pair_consistency",
}
EVAL_COUNTS = {
    "cases", "claims", "agent_tool_records", "cited_sections", "expected_citations",
    "injection_cases", "matched_pairs",
}


def _foundry_report_url(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url)
        if parsed.scheme == "https" and parsed.hostname in {"ai.azure.com", "portal.azure.com"}:
            return url
    except ValueError:
        return None
    return None


def _evaluation_summary(kind: str) -> dict | None:
    """Return display-safe fields from the latest local evaluation report, never raw examples or record content."""
    path = next(iter(sorted(EVAL_RESULTS.glob(EVAL_REPORTS[kind]), reverse=True)), None)
    if path is None:
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        modified = path.stat().st_mtime
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        logging.getLogger(__name__).exception("Could not load evaluation report %s", path)
        return {"error": f"Could not load evaluation report {path.name}. See the console logs."}
    if not isinstance(report, dict):
        return {"error": f"Invalid evaluation report: {path.name} must contain a JSON object"}

    raw_metrics = report.get("metrics")
    if isinstance(raw_metrics, dict):
        metrics = {
            name: value for name, value in raw_metrics.items()
            if name in EVAL_METRICS and (
                value is None or (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value))
            )
        }
    else:
        metrics = {}
    raw_counts = report.get("sample_counts")
    sample_counts = {
        name: value for name, value in raw_counts.items()
        if name in EVAL_COUNTS and isinstance(value, int) and not isinstance(value, bool)
    } if isinstance(raw_counts, dict) else {}
    raw_versions = report.get("prompt_versions"), report.get("agent_versions")
    versions = {
        name: [v[:80] for v in values[:20] if isinstance(v, str)]
        for name, values in zip(("prompt", "agent"), raw_versions)
        if isinstance(values, list)
    }
    raw_gate_failures = report.get("gate_failures")
    criteria_results = []
    raw_runs = report.get("runs")
    runs = None
    if kind == "foundry" and isinstance(raw_runs, dict):
        runs = {name: raw_runs[name] for name in ("judges", "routes") if isinstance(raw_runs.get(name), dict)}
    for run in (runs.values() if runs is not None else (report,)):
        raw_criteria = run.get("per_testing_criteria_results")
        if not isinstance(raw_criteria, list):
            continue
        for item in raw_criteria:
            if not isinstance(item, dict):
                continue
            name = item.get("testing_criteria") or item.get("name")
            if not isinstance(name, str):
                continue
            summary = {"name": name[:100]}
            for key in ("passed", "failed", "score"):
                value = item.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    summary[key] = value
            criteria_results.append(summary)
    result = {
        "file": path.name,
        "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(modified)),
        "metrics": metrics,
        "sample_counts": sample_counts,
        "versions": versions,
        "gate_passed": not raw_gate_failures if isinstance(raw_gate_failures, list) else None,
        "gate_failure_count": len(raw_gate_failures) if isinstance(raw_gate_failures, list) else 0,
        "failure_count": len(report.get("failures", [])) if isinstance(report.get("failures"), list) else 0,
        "criteria_results": criteria_results,
    }
    if kind == "foundry":
        status = report.get("status")
        if runs is not None:
            statuses = [run.get("status") for run in runs.values()]
            if not statuses:
                status = "No runs submitted"
            elif any(s == "failed" for s in statuses):
                status = "failed"
            elif all(s == "completed" for s in statuses):
                status = "completed"
            else:
                status = "Incomplete"
            live_records = report.get("live_records")
            if type(live_records) is int and live_records >= 0:
                sample_counts["live_records"] = live_records
        result.update({
            "dry_run": report.get("dry_run") is True,
            "status": status,
            "items": report.get("items") if isinstance(report.get("items"), int) else None,
            "evaluators": [v[:100] for v in report.get("evaluators", [])[:50] if isinstance(v, str)]
            if isinstance(report.get("evaluators"), list) else [],
            "report_url": _foundry_report_url(report.get("report_url")),
            "run_links": {name: url for name, run in (runs or {}).items()
                          if (url := _foundry_report_url(run.get("report_url"))) is not None},
        })
    else:
        result["gate_passed"] = not raw_gate_failures if isinstance(raw_gate_failures, list) else None
    return result


@app.get("/demo/evaluations")
def evaluation_data():
    """Latest local evaluation summaries; raw record-level evaluation data stays on disk."""
    return {kind: _evaluation_summary(kind) for kind in EVAL_REPORTS}


@app.get("/demo/trace-link")
def trace_link(trace_id: str):
    """Redirect to the native trace in Application Insights Logs (the same data Foundry tracing shows)."""
    import base64
    import gzip
    import re
    from urllib.parse import quote

    from fastapi.responses import RedirectResponse
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
        raise HTTPException(400, "trace_id must be 32 hex chars")
    kql = (f"union requests, dependencies, exceptions\n| where operation_Id == '{trace_id}'\n"
           "| project timestamp, itemType, cloud_RoleName, name, duration, success, id, operation_ParentId\n"
           "| order by timestamp asc")
    q = quote(base64.b64encode(gzip.compress(kql.encode())).decode(), safe="")
    return RedirectResponse(f"https://portal.azure.com/#blade/Microsoft_Azure_Monitoring_Logs/LogsBlade/"
                            f"resourceId/{quote(APPI_ID, safe='')}/source/LogsBlade.AnalyticsShareLinkToQuery/"
                            f"q/{q}/timespan/P7D")


@app.get("/demo/native-trace/{record_id}")
def native_trace(record_id: str):
    """Match native timing and hashes to the evidence the current API caller may read."""
    import hashlib
    import json
    import re

    if not re.fullmatch(rf"{WIRE['record_prefix']}-[A-Z0-9]{{6}}", record_id):
        raise HTTPException(400, "bad record id")
    evidence = ok(api("GET", f"{RECORD_PATH}/{record_id}/trace"))
    traces = sorted({s["trace_id"] for s in evidence if re.fullmatch(r"[0-9a-f]{32}", str(s.get("trace_id", "")))})
    rows = []
    if traces:
        rows = appi_query(
            "union requests, dependencies\n"
            f"| where timestamp > ago(30d) and operation_Id in ({','.join(repr(t) for t in traces)})\n"
            "| project id, operation_Id, success,\n"
            "  start_ms = tolong(datetime_diff('millisecond', timestamp, datetime(1970-01-01))),\n"
            "  duration_ms = tolong(duration), sha256 = tostring(customDimensions['triage.evidence.sha256'])")
    # Key by (trace, span): span ids are only unique within a trace (agents restored from one memory
    # snapshot before the reseed fix emitted the same span-id sequence on every run).
    native = {(r["operation_Id"], r["id"]): r for r in rows}
    spans = {}
    for s in evidence:
        n = native.get((s.get("trace_id"), s["span_id"]))
        hidden = s.get("content_hidden", False)
        rec = None if hidden else hashlib.sha256(json.dumps({"input": s.get("input"), "output": s.get("output")},
                                                            sort_keys=True, default=str).encode()).hexdigest()
        if not n and s.get("kind") == "server":
            verdict = "sor_record"  # the LOB API's own enforcement log; it is not instrumented to App Insights
        elif not n and s.get("evidence_only"):
            verdict = "evidence_only"  # model call; LangGraph auto-tracing emits its native chat span
        elif s.get("sha256") and hidden:
            verdict = ("metadata_only" if n and n.get("sha256") == s["sha256"] else
                       "hash_mismatch" if n else "pending_ingestion")
        elif s.get("sha256"):
            verdict = ("verified" if n and n.get("sha256") == s["sha256"] == rec else
                       "evidence_altered" if rec != s["sha256"] else
                       "pending_ingestion" if not n else "hash_mismatch")
        else:
            verdict = "native_only" if n else "pending_ingestion"
        if n:
            n = {key: n[key] for key in ("start_ms", "duration_ms", "success") if key in n}
        spans[f'{s.get("trace_id")}:{s["span_id"]}'] = {"native": n, "evidence_sha256": s.get("sha256"), "recomputed_sha256": rec,
                               "verdict": verdict}
    return {"traces": traces, "native_spans": len(rows), "spans": spans}


@app.get("/demo/scenarios")
def list_scenarios():
    return scenarios.SCENARIOS


def split_files(record: dict) -> tuple[dict, list[tuple[dict, dict]]]:
    """Remove `file` specs from a record's evidence, giving each such document a doc_id to attach its bytes to."""
    files, evidence = [], []
    for entry in record.get("evidence") or []:
        entry = dict(entry)
        spec = entry.pop("file", None)
        if spec:
            entry.setdefault("doc_id", f"DOC-{uuid.uuid4().hex[:8].upper()}")
            files.append((entry, spec))
        evidence.append(entry)
    return ({**record, "evidence": evidence} if "evidence" in record else record), files


def _fill(value, record_id: str):
    if isinstance(value, str):
        return value.replace("{record_id}", record_id)
    if isinstance(value, list):
        return [_fill(v, record_id) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, record_id) for k, v in value.items()}
    return value


def attach_files(record_id: str, files: list[tuple[dict, dict]]) -> list[str]:
    """Render each declared document and upload its bytes. Failures are logged; the record stays metadata-only."""
    attached = []
    for entry, spec in files:
        try:
            content, mime, pages = documents.render(_fill(spec, record_id))
            data = {"doc_type": entry["doc_type"], "doc_id": entry["doc_id"]}
            if mime == "application/pdf":
                data["pages"] = str(pages)
            ext = {"application/pdf": "pdf", "image/jpeg": "jpg"}[mime]
            ok(api("POST", f"{RECORD_PATH}/{record_id}/documents", data=data,
                   files={"file": (f"{entry['doc_id']}.{ext}", content, mime)}))
            attached.append(entry["doc_id"])
        except Exception as exc:  # noqa: BLE001 - a demo file must never break record submission
            logging.warning("could not attach %s to %s: %s", entry.get("doc_id"), record_id, exc)
    return attached


def submit(key: str, *, plan: dict | None = None, batch_id: str | None = None,
           on_submit: Callable[[str], None] | None = None) -> list[str]:
    if plan is None:
        plan = scenarios.build(key)
    for pol in plan["policies"]:
        ok(api("POST", REFERENCE_PATH, json=pol))

    def wire_record(record: dict, *, history: bool = False) -> dict:
        result = {**record, "synthetic": True, "demo_batch_id": batch_id,
                  "scenario": key + ":history" if history else key, "history_only": history}
        for internal, external in (("policy_id", WIRE["reference_id_field"]),
                                   ("claimant", WIRE["submitter_field"]),
                                   ("loss", WIRE["details_field"])):
            if internal != external:
                result[external] = result.pop(internal)
        return result

    for h in plan["history"]:
        ok(api("POST", RECORD_PATH, json=wire_record(split_files(h)[0], history=True)))
    ids = []
    for c in plan["claims"]:  # plan keys follow the internal envelope
        record, files = split_files(c)
        record_id = ok(api("POST", RECORD_PATH, json=wire_record(record)))["id"]
        attach_files(record_id, files)
        ids.append(record_id)
        if on_submit is not None:
            on_submit(record_id)
    if plan["republish"]:
        time.sleep(1)
        ok(api("POST", f"{RECORD_PATH}/{ids[0]}/republish", params={"count": plan["republish"]}))
    return ids


@app.post("/demo/scenario/{key}")
def run_scenario(key: str):
    if key not in scenarios.SCENARIOS:
        raise HTTPException(404, "unknown scenario")
    return {"scenario": key, "records": submit(key)}


@app.post("/demo/records/{record_id}/sample-documents")
def add_sample_documents(record_id: str):
    """The pack's CONSOLE sample_documents: declared with their extracted fields, then their files attached."""
    sample = dict(PAGE_PACK.get("sample_documents") or {})
    if not sample:
        raise HTTPException(404, "this scenario pack has no sample documents")
    if not re.fullmatch(rf"{WIRE['record_prefix']}-[A-Z0-9]{{6}}", record_id):
        raise HTTPException(422, "invalid record id")
    days = sample.pop("loss_date_days_ago", 0) or 0
    sample["loss_date"] = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    body, files = split_files({**sample, "evidence": sample.pop("documents", [])})
    body["documents"] = body.pop("evidence")
    result = ok(api("POST", f"{RECORD_PATH}/{record_id}/documents", json=body))
    return {**result, "attached": attach_files(record_id, files)}


@app.post("/demo/burst")
def burst(n: int = 8):
    ids = []
    for key in scenarios.BURST_MIX[: max(1, min(n, len(scenarios.BURST_MIX)))]:
        ids += submit(key)
    return {"records": ids}


MAX_DEMO_RECORDS = 100
DEMO_SUBMIT_INTERVAL_S = 1
DEMO_REVIEW_TIMEOUT_S = 600
DEMO_REVIEW_POLL_S = 5
DEMO_ESTIMATE = {"input_tokens": 10_000, "output_tokens": 2_000,
                 "in_rate": health_queries.RATES["in_rate"], "out_rate": health_queries.RATES["out_rate"]}
_demo_lock = Lock()
_demo_job: dict = {}


class DemoLoadIn(BaseModel):
    count: int = Field(60, ge=1, le=MAX_DEMO_RECORDS)
    seed: int = Field(42, ge=0, le=2**31 - 1)
    simulate_reviews: bool = True
    correction_pct: int = Field(15, ge=0, le=50)


def demo_plan(pack, count: int, seed: int) -> Iterator[tuple[str, dict]]:
    rng = random.Random(seed)
    remaining = count
    while remaining:
        before = remaining
        keys = list(pack.BURST_MIX)
        rng.shuffle(keys)
        for key in keys:
            plan = pack.build(key, rng=rng)
            size = len(plan["claims"])
            if 0 < size <= remaining:
                yield key, plan
                remaining -= size
                if not remaining:
                    return
        if remaining == before:
            raise ValueError("Scenario pack cannot generate the requested record count without splitting a scenario")


def _demo_expected_routes() -> dict[str, set[str]]:
    # Use pack-authored expectations, never the agent's response as the answer key.
    with (ROOT / "evals" / "dataset.jsonl").open(encoding="utf-8") as dataset:
        rows = (json.loads(line) for line in dataset if line.strip())
        return {row["scenario"]: set(row["expected_routes"]) - set(row["forbidden_routes"]) for row in rows}


def _simulated_decision(proposed: str, expected: set[str], queues: set[str]) -> dict | None:
    if proposed in expected:
        return {"decision": "approve"}
    if len(expected) == 1 and expected <= queues:
        return {"decision": "reassign", "route": next(iter(expected))}
    return None


def _correction_due(pct: int, reviewed: int, corrected: int) -> bool:
    # Keep the running share of corrections at round(pct% of reviews) so every batch shows some.
    return pct * (reviewed + 1) >= 100 * corrected + 50


def _review_demo_batch(batch_id: str, submitted: dict[str, str], expectations: dict[str, set[str]],
                       queues: set[str], progress: Callable[[str], None], correction_pct: int = 0,
                       seed: int = 0) -> str | None:
    deadline = time.monotonic() + DEMO_REVIEW_TIMEOUT_S
    rng = random.Random(seed)
    settled = set()
    reviews_left = reviewed = corrected = 0
    while time.monotonic() < deadline and len(settled) < len(submitted):
        batch = ok(api("GET", RECORD_PATH, params={"demo_batch_id": batch_id}))
        if {row["id"] for row in batch} != submitted.keys():
            raise HTTPException(409, "Demo records changed or were reset while the batch was running")
        approvals = None
        for row in batch:
            record_id = row["id"]
            if record_id in settled:
                continue
            first = next((d for d in row["decisions"] if d.get("event") == "submitted"), None)
            if first is None:
                continue
            settled.add(record_id)
            expected = expectations.get(submitted[record_id], set())
            path, decision = None, None
            note = "Scenario demo: pack expectations"
            inject = _correction_due(correction_pct, reviewed, corrected)
            if row["status"] == "awaiting_approval":
                if approvals is None:
                    approvals = {a["id"]: a for a in ok(api("GET", "/approvals", params={"status": "pending"}))}
                approval = approvals.get(next(iter(row["approvals"]), None))
                if approval and approval["claim_id"] == record_id:
                    path = f"/approvals/{approval['id']}/decision"
                    proposed = approval["proposed_route"]
                    decision = _simulated_decision(proposed, expected, queues)
                    alternatives = sorted(queues - {proposed})
                    if decision == {"decision": "approve"} and inject and alternatives:
                        decision = {"decision": "reassign", "route": rng.choice(alternatives)}
                        note = "Scenario demo: simulated reviewer correction"
            elif (row.get("qa") or {}).get("status") == "pending":
                path = f"{RECORD_PATH}/{record_id}/qa"
                if expected:
                    decision = {"verdict": "confirm" if "auto_resolve" in expected else "overturn"}
                    if decision["verdict"] == "confirm" and inject:
                        decision = {"verdict": "overturn"}
                        note = "Scenario demo: simulated reviewer correction"
            if path and decision:
                response = api("POST", path, json={**decision, "simulated": True, "note": note})
                if response.status_code == 409:
                    # If a person got there first or a write raced, read the current state again.
                    settled.remove(record_id)
                else:
                    ok(response)
                    reviewed += 1
                    progress("simulated")
                    if decision.get("decision") == "reassign" or decision.get("verdict") == "overturn":
                        corrected += 1
                        progress("corrected")
            elif path:
                reviews_left += 1
        if len(settled) < len(submitted):
            time.sleep(DEMO_REVIEW_POLL_S)
    untriaged = len(submitted) - len(settled)
    notes = ([f"{untriaged} records were not ready for review before timeout."] if untriaged else [])
    if reviews_left:
        reviews = "review was" if reviews_left == 1 else "reviews were"
        notes.append(f"{reviews_left} {reviews} left for an operator; there was no single eligible correction.")
    return " ".join(notes) or None


def _run_demo_load(plans: list[tuple[str, dict]], batch_id: str, expectations: dict[str, set[str]] | None,
                   queues: set[str], correction_pct: int = 0, seed: int = 0):
    submitted: dict[str, str] = {}

    def update(**fields):
        with _demo_lock:
            _demo_job.update(fields)

    def progress(field):
        with _demo_lock:
            _demo_job[field] += 1

    state, message = "failed", "Unexpected demo batch error; see the console server log"
    try:
        for index, (key, plan) in enumerate(plans):
            if index:
                time.sleep(DEMO_SUBMIT_INTERVAL_S)

            def record_submitted(record_id):
                submitted[record_id] = key
                progress("submitted")

            submit(key, plan=plan, batch_id=batch_id, on_submit=record_submitted)
        message = None
        if expectations is not None:
            update(state="reviewing")
            message = _review_demo_batch(batch_id, submitted, expectations, queues, progress, correction_pct, seed)
        state = "completed"
    except (HTTPException, httpx.HTTPError) as exc:
        message = str(exc)
        logging.getLogger(__name__).warning("Demo batch %s stopped: %s", batch_id, message)
    finally:
        update(state=state, message=message)


@app.get("/demo/load")
def demo_load_status():
    with _demo_lock:
        return {"job": dict(_demo_job) or None, "estimate": DEMO_ESTIMATE, "max_count": MAX_DEMO_RECORDS}


@app.post("/demo/load", status_code=202)
def start_demo_load(body: DemoLoadIn, background: BackgroundTasks):
    health = ok(api("GET", "/healthz"))
    if health.get("demo_load") is not True:
        raise HTTPException(409, "Update the system-of-record API before running demo load")
    if health.get("record_path") != RECORD_PATH:
        raise HTTPException(409, "Console scenario pack does not match the system-of-record API; no demo records were submitted")
    principal = ok(api("GET", "/whoami"))
    required = {"admin", "submit", "read"} | ({"approve"} if body.simulate_reviews else set())
    roles = PACK_META.get("wire", {}).get("roles", {})
    if not required <= roles.keys():
        raise HTTPException(500, "The active scenario pack does not define the required operator roles")
    if principal["kind"] != "user" or not {roles[role] for role in required} <= set(principal["roles"]):
        raise HTTPException(403, "Demo load requires an operator with simulator permissions")
    config = ok(api("GET", "/admin/config"))
    if config.get("kill_switch"):
        raise HTTPException(409, "Simulator kill switch is on; no demo records were submitted")
    try:
        plans = list(demo_plan(scenarios, body.count, body.seed))
        expectations = _demo_expected_routes() if body.simulate_reviews else None
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(500, f"Cannot prepare demo load: {exc}") from exc
    with _demo_lock:
        if _demo_job.get("state") in ("submitting", "reviewing"):
            raise HTTPException(409, "A demo batch is already running")
        batch_id = uuid.uuid4().hex
        _demo_job.clear()
        _demo_job.update(id=batch_id, state="submitting", requested=body.count, seed=body.seed,
                         submitted=0, simulated=0, corrected=0, simulate_reviews=body.simulate_reviews,
                         correction_pct=body.correction_pct if body.simulate_reviews else 0, message=None)
        background.add_task(_run_demo_load, plans, batch_id, expectations, set(config["queues"]),
                            body.correction_pct, body.seed)
        return dict(_demo_job)


@app.get("/demo/routine-runs")
def routine_runs(limit: int = 25):
    r = httpx.get(f"{PROJECT}/routines/{ROUTINE}/runs", params={"api-version": "v1", "limit": limit},
                  headers={"Authorization": f"Bearer {token()}"}, timeout=30)
    if r.status_code >= 400:
        return JSONResponse({"error": "ROUTINE_RUNS_REQUEST_FAILED"}, status_code=r.status_code)
    data = r.json().get("data") or []
    keep = ("id", "status", "phase", "attempt_source", "dispatch_id", "response_id", "session_id", "created_at",
            "started_at", "completed_at")
    return [{k: x.get(k) for k in keep if k in x} for x in data]


# PDFium calls must be serialized, including document lifetime.
_pdf_preview_lock = Lock()


@app.get(f"/api{RECORD_PATH}/{{record_id}}/documents/{{doc_id}}/preview")
def document_preview(record_id: str, doc_id: str, page: int = Query(1, ge=1)):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", record_id):
        raise HTTPException(400, "invalid record id")
    if not re.fullmatch(r"DOC-[A-Z0-9-]{1,40}", doc_id):
        raise HTTPException(400, "invalid document id")
    upstream = api("GET", f"{RECORD_PATH}/{record_id}/documents/{doc_id}")
    if upstream.status_code != 200:
        return Response(upstream.content, status_code=upstream.status_code,
                        media_type=upstream.headers.get("content-type", "application/json"))
    if upstream.headers.get("content-type", "").split(";")[0] != "application/pdf":
        raise HTTPException(415, "page previews require a PDF")
    with _pdf_preview_lock:
        try:
            with pdfium.PdfDocument(upstream.content) as document:
                page_count = len(document)
                if page > page_count:
                    raise HTTPException(422, f"PDF has {page_count} pages; page {page} is unavailable")
                with closing(document[page - 1]) as pdf_page:
                    width, height = pdf_page.get_size()
                    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
                        raise ValueError("invalid PDF page dimensions")
                    scale = min(1.5, 1600 / max(width, height))
                    with closing(pdf_page.render(scale=scale)) as bitmap:
                        with bitmap.to_pil() as image:
                            output = BytesIO()
                            image.save(output, format="PNG")
        except (pdfium.PdfiumError, ValueError) as exc:
            logging.getLogger(__name__).warning("Cannot preview PDF %s/%s: %s", record_id, doc_id, exc)
            raise HTTPException(422, "Cannot render this PDF. Download the original to inspect it.") from exc
    return Response(output.getvalue(), media_type="image/png", headers={
        "Cache-Control": "private, no-store, max-age=0",
        "X-Content-Type-Options": "nosniff",
        "X-Document-Pages": str(page_count),
    })


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy(path: str, request: Request):
    if ".." in path.split("/") or "://" in path:
        raise HTTPException(400, "bad path")
    request_body = await request.body()
    r = client.request(
        request.method, "/" + path, params=dict(request.query_params), content=request_body or None,
        headers={"Authorization": f"Bearer {token()}", "Content-Type": request.headers.get("content-type", "application/json")})
    if r.status_code >= 400:
        detail = {"detail": "INVALID_REQUEST" if r.status_code == 422 else "RECORD_API_REQUEST_FAILED"}
        if r.status_code == 500:
            try:
                body = r.json()
            except ValueError:
                body = None
            error_id = body.get("error_id") if isinstance(body, dict) else None
            if isinstance(error_id, str) and len(error_id) == 32 and all(c in "0123456789abcdef" for c in error_id):
                detail["error_id"] = error_id
        return JSONResponse(detail, status_code=r.status_code)
    response_headers = {name: r.headers[name] for name in (
        "content-disposition", "cache-control", "x-content-type-options") if name in r.headers}
    return Response(r.content, status_code=r.status_code, media_type=r.headers.get("content-type", "application/json"),
                    headers=response_headers)


if __name__ == "__main__":
    print(f"api:        {API}\ndemo:       http://localhost:{os.getenv('PORT', '8770')}")
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8770")), log_level="warning")
