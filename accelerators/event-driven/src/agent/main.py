"""Event-driven agent runtime (scenario-agnostic); the active pack supplies its wire names and policy.

Everything scenario-specific (prompt, output schema, routes, id formats, retrieval queries) lives in
`scenario.py`; the policy corpus lives in `knowledge/`. Invoked by a Foundry routine that the API's
dispatcher calls with `:dispatch_async`. The input is an untrusted pointer, with its record-id field defined by the active scenario pack.
The agent re-reads everything from the system of record with its own Entra agent identity and can
only *propose* actions; the LOB API enforces roles + business rules + idempotency.

Env:
  TRIAGE_API_URL          https://<containerapp>.azurecontainerapps.io (CLAIMS_API_URL still accepted)
  MODEL_DEPLOYMENT_NAME   model deployment in the Foundry project, e.g. gpt-4.1-mini
  GROUNDING_MODE          bundled (default: keyword search over knowledge/) | foundry-iq | none
  TOOLBOX_ENDPOINT        Foundry Toolbox MCP URL (Foundry IQ policy knowledge base)
  KB_MCP_URL              fallback: the knowledge base's own MCP endpoint
  REMINDER_TOOLBOX_ENDPOINT  Foundry Toolbox MCP URL with the reminder_preview tool (follow-up diary; empty = off)
  EGRESS_CANARY_URL       optional test-only destination for an unauthenticated GET
  OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT  true = record prompts, replies and tool payloads on the
                          native spans (default off; synthetic data only)
  FOUNDRY_PROJECT_ENDPOINT (injected by the platform)
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import random
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from azure.ai.agentserver.responses import (
    CreateResponse,
    ResponseContext,
    ResponseEventStream,
    ResponsesAgentServerHost,
)
from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential, get_bearer_token_provider

from langgraph_runtime import ModelThrottleError
import knowledge_local
import scenario as _pack
from scenario import (AGENT_NAME, APPROVAL_ROUTES, KNOWLEDGE_LABEL, PROMPT_VERSION, RECORD_ID, SCHEMA,
                     SECTION_ID, SYSTEM, WIRE, policy_queries)

try:
    from azure.ai.agentserver.core import get_request_context
except ImportError:  # older agentserver-core: no platform call id, so no reminders
    get_request_context = None

# The platform's tracing distro tries the OpenAI Agents SDK instrumentor at every startup and logs a
# ModuleNotFoundError warning (with traceback) when that SDK isn't installed. This agent doesn't use it.
logging.getLogger("microsoft.opentelemetry._distro").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.WARNING)

API = (os.getenv("TRIAGE_API_URL") or os.getenv("CLAIMS_API_URL", "")).rstrip("/")
RECORD_PATH = WIRE["record_path"]
RECORD_ID_FIELD = WIRE["record_id_field"]
RECORD_CONTEXT_KEY = WIRE["record_context_key"]
REFERENCE_CONTEXT_KEY = WIRE["reference_context_key"]
MODEL = os.getenv("MODEL_DEPLOYMENT_NAME", "gpt-4.1-mini")
MODEL_MAX_RETRIES = int(os.getenv("MODEL_MAX_RETRIES", "6"))
AGENT_VERSION = os.getenv("FOUNDRY_AGENT_VERSION", "local")
# Foundry Toolbox (MCP) that fronts the Foundry IQ knowledge base (GROUNDING_MODE=foundry-iq).
TOOLBOX_ENDPOINT = os.getenv("TOOLBOX_ENDPOINT", "")
# Fallback: the knowledge base's own MCP endpoint, called with the agent identity (audience search.azure.com).
KB_MCP_URL = os.getenv("KB_MCP_URL", "")
# Foundry IQ passages handed to the model per search (bundled retrieval returns 6).
KB_TOP = int(os.getenv("KB_TOP", "6"))
EGRESS_CANARY_URL = os.getenv("EGRESS_CANARY_URL", "")
GROUNDING_MODE = os.getenv("GROUNDING_MODE") or ("foundry-iq" if (TOOLBOX_ENDPOINT or KB_MCP_URL) else "bundled")
# Follow-up diary: a Foundry Toolbox exposing the built-in reminder_preview tool (scripts/hooks/postprovision.py).
REMINDER_TOOLBOX_ENDPOINT = os.getenv("REMINDER_TOOLBOX_ENDPOINT", "")
FOLLOW_UP = getattr(_pack, "FOLLOW_UP", None)  # optional in a scenario pack; None = needs_info just waits
# Optional pack hooks (scenarios/README.md#the-pack-contract). Defaults are domain-neutral: without a pack FALLBACK,
# every fallback goes to supervisor_review, a queue every pack must define.
RECORD_NOUN = getattr(_pack, "RECORD_NOUN", "record")
FALLBACK = {"auto_resolve_rejected": "supervisor_review", "risk_route": "supervisor_review", "risk_markers": (),
            "default": "supervisor_review", **getattr(_pack, "FALLBACK", {})}
APPROVAL_KINDS = getattr(_pack, "APPROVAL_KINDS", {})
# Fallback queues (e.g. ap_lead_review) may sit outside the agent's ROUTES but are still safe to log.
LOGGABLE_ROUTES = {*_pack.ROUTES, *(v for v in FALLBACK.values() if isinstance(v, str))}
PRIOR_VERDICT_FIELDS = {"decisions", "triage", "agent_runs", "follow_up", "approvals"}

app = ResponsesAgentServerHost()
_cred = DefaultAzureCredential()

# --- Native tracing: OTEL -> the project's Application Insights connection -> Foundry portal Traces.
# The platform owns the trace store; the agent only emits spans with gen_ai semantic conventions.
from opentelemetry import trace as _ot  # noqa: E402
from opentelemetry.instrumentation.utils import suppress_http_instrumentation  # noqa: E402
from opentelemetry.trace import SpanKind, Status, StatusCode  # noqa: E402

OTEL_SOURCE = "none"


def _project_appinsights_connection_string(p) -> str:
    """The project's App Insights connection. Entra-authenticated connections (authType ProjectManagedIdentity)
    carry the connection string in metadata; azure-ai-projects' telemetry helper only reads API-key ones."""
    for c in p.connections.list():
        kind = getattr(c, "type", "")
        if str(getattr(kind, "value", kind)).lower() == "appinsights":
            meta = getattr(c, "metadata", None) or {}
            if meta.get("ApplicationInsightsConnectionString"):
                return meta["ApplicationInsightsConnectionString"]
    return p.telemetry.get_application_insights_connection_string()


def _init_otel() -> None:
    """Export to App Insights unless the hosting platform already configured a tracer provider."""
    global OTEL_SOURCE
    if type(_ot.get_tracer_provider()).__name__ not in ("ProxyTracerProvider", "NoOpTracerProvider"):
        OTEL_SOURCE = "platform"
        return
    conn = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
    OTEL_SOURCE = "env" if conn else "none"
    if not conn and os.getenv("FOUNDRY_PROJECT_ENDPOINT"):
        try:  # the project's AppInsights connection (Foundry > Tracing)
            with AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], credential=_cred) as p:
                conn = _project_appinsights_connection_string(p)
            OTEL_SOURCE = "project_connection"
        except Exception as exc:
            _log("otel_unavailable", error_type=type(exc).__name__)
    if conn:
        from azure.monitor.opentelemetry import configure_azure_monitor
        os.environ.setdefault("OTEL_SERVICE_NAME", AGENT_NAME)
        # App Insights has local auth disabled: ingestion is Entra-only, as the agent identity
        # (Monitoring Metrics Publisher, granted by the IaC / postdeploy hook).
        configure_azure_monitor(connection_string=conn, credential=_cred, enable_live_metrics=False)


_otel = _ot.get_tracer("contoso.claims_triage")
_OTEL_KIND = {"agent": SpanKind.INTERNAL, "llm": SpanKind.CLIENT, "tool": SpanKind.CLIENT, "retrieval": SpanKind.CLIENT}
_GEN_AI = {"gen_ai.agent.name": AGENT_NAME, "gen_ai.agent.id": AGENT_NAME,
           "gen_ai.provider.name": "azure.ai.openai"}
# Foundry guidance: record message content only while developing. Off by default, so native spans carry ids,
# routes, timings and token counts but no prompts, replies, tool payloads or exception text. The evidence copy kept
# in the system of record is unaffected (readable only with the pack's read_personal role).
_CONTENT_ON = {"true", "1", "yes", "span_only", "event_only", "span_and_event"}
CAPTURE_CONTENT = any(os.getenv(var, "").strip().lower() in _CONTENT_ON for var in (
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED"))


def _otel_value(v):
    if isinstance(v, (bool, int, float, str)):
        return v
    return json.dumps(v, default=str)[:8000]


# Memory snapshots (enableMemorySnapshot in azure.yaml): the process is captured after startup and
# restored into each new session sandbox. Rebuild the credential so no pre-capture token or HTTP
# pool is reused; every other client is created per request. The agent keeps no local state.
# Reseed `random` too: OpenTelemetry's span-id generator uses it, and every restored sandbox would
# otherwise emit the same span-id sequence, colliding across runs in App Insights / Foundry tracing.
if hasattr(app, "after_restore_handler"):
    @app.after_restore_handler
    async def _after_restore(_context):
        global _cred
        random.seed()
        _cred = DefaultAzureCredential()
        _log("restored", agent_version=os.getenv("FOUNDRY_AGENT_VERSION", AGENT_VERSION))



def _log(kind: str, **fields) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, **fields},
                     default=str), flush=True)


def parse_pointer(text: str) -> dict:
    """Find the first JSON object containing the active pack's pointer field."""
    for m in re.finditer(r"\{[^{}]*\}", text or ""):
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and RECORD_ID.fullmatch(str(obj.get(RECORD_ID_FIELD, ""))):
            event = obj.get("event", "submitted")
            if not isinstance(event, str) or event not in {"submitted", "approval_decided", "follow_up", "document_received"}:
                raise ValueError("unsupported agent event")
            run_token = obj.get("_dispatch_run_token")
            if run_token is not None and not re.fullmatch(r"slot-\d+\.[0-9a-f]{32}", str(run_token)):
                raise ValueError("invalid dispatch run token")
            attempt = obj.get("attempt", 0)
            if type(attempt) is not int or attempt not in (0, 1):
                raise ValueError("invalid dispatch attempt")
            document_ids = obj.get("documentIds") or []
            if event == "document_received" and (
                    not isinstance(document_ids, list) or not document_ids or len(document_ids) > 100 or
                    any(not isinstance(doc_id, str) or not re.fullmatch(r"DOC-[A-Z0-9-]{1,40}", doc_id)
                        for doc_id in document_ids)):
                raise ValueError("invalid document IDs in document_received event")
            return {RECORD_ID_FIELD: obj[RECORD_ID_FIELD], "event": event,
                    "approvalId": obj.get("approvalId"), "round": obj.get("round"),
                    **({"attempt": attempt} if attempt else {}),
                    **({"documentIds": document_ids, "eventId": obj.get("eventId")} if event == "document_received" else {}),
                    **({"_dispatch_run_token": run_token} if run_token else {})}
    raise ValueError(f"no {RECORD_ID_FIELD} pointer in input")


def record_url(record_id: str, suffix: str) -> str:
    return f"{RECORD_PATH}/{record_id}/{suffix}"


class Tracer:
    """Emits real OTEL spans (gen_ai semantic conventions) to the project's Application Insights,
    so every run shows up in Foundry > Tracing with no custom trace store.

    A copy of each span's *untruncated evidence* (what the agent saw, retrieved, asked and got back),
    with the same trace_id/span_id and a sha256 that is also stamped on the native span, is attached to
    the claim in the system of record. App Insights is the trace backbone; the copy exists only because
    App Insights truncates attributes at 8 KB and auditors need the full payload.
    """

    def __init__(self):
        self.trace_id = os.urandom(16).hex()
        self.spans: list[dict] = []
        self._stack: list[str] = []

    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self._stack[-1] if self._stack else '0' * 16}-01"

    @contextlib.contextmanager
    def span(self, name: str, kind: str, attributes: dict | None = None, input=None, native: bool = True):
        """native=False records evidence only; use it where an instrumentor already emits the native span."""
        attrs = {**_GEN_AI, **{k: v for k, v in (attributes or {}).items() if v is not None}}
        otel_cm = _otel.start_as_current_span(name, kind=_OTEL_KIND.get(kind, SpanKind.INTERNAL),
                                              attributes={k: _otel_value(v) for k, v in attrs.items()},
                                              record_exception=CAPTURE_CONTENT,
                                              set_status_on_exception=CAPTURE_CONTENT) \
            if native else contextlib.nullcontext(_ot.INVALID_SPAN)
        with otel_cm as os_:
            ctx = os_.get_span_context()
            if ctx.is_valid:
                if not self._stack:
                    self.trace_id = format(ctx.trace_id, "032x")
                span_id = format(ctx.span_id, "016x")
            else:
                span_id = os.urandom(8).hex()
            s = {"trace_id": self.trace_id, "span_id": span_id,
                 "parent_span_id": self._stack[-1] if self._stack else None, "name": name, "kind": kind,
                 "service": f"{AGENT_NAME} agent", "start_ms": int(time.time() * 1000),
                 "attributes": dict(attributes or {}), "input": input, "output": None, "status": "ok"}
            if not native:
                s["evidence_only"] = True
            self._stack.append(s["span_id"])
            try:
                yield s
            except Exception as exc:
                s["status"], s["error"] = "error", f"{type(exc).__name__}: {exc}"[:600]
                if not CAPTURE_CONTENT and ctx.is_valid:  # keep the exceptions table useful without the message
                    os_.add_event("exception", {"exception.type": type(exc).__name__,
                                                "exception.message": type(exc).__name__})
                raise
            finally:
                self._stack.pop()
                s["end_ms"] = int(time.time() * 1000)
                s["duration_ms"] = s["end_ms"] - s["start_ms"]
                self.spans.append(s)
                # Hash-link the untruncated evidence (kept in the system of record) to the native span,
                # whose attributes App Insights truncates at 8 KB.
                s["sha256"] = hashlib.sha256(json.dumps({"input": input, "output": s["output"]},
                                                        sort_keys=True, default=str).encode()).hexdigest()
                os_.set_attribute("triage.evidence.sha256", s["sha256"])
                if CAPTURE_CONTENT:
                    io_keys = ("gen_ai.input.messages", "gen_ai.output.messages") if kind in ("llm", "agent") \
                        else ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result")
                    if input is not None:
                        os_.set_attribute(io_keys[0], _otel_value(input))
                    if s["output"] is not None:
                        os_.set_attribute(io_keys[1], _otel_value(s["output"]))
                for k, v in s["attributes"].items():
                    if v is not None:
                        os_.set_attribute(k, _otel_value(v))
                if s["status"] == "error":
                    error = s.get("error", "")
                    os_.set_status(Status(StatusCode.ERROR, error if CAPTURE_CONTENT else error.split(":", 1)[0]))
                elif s["status"] == "rejected":
                    os_.set_attribute("triage.rule_rejected", True)


class Api:
    def __init__(self, tracer: Tracer | None = None):
        self.c = httpx.Client(base_url=API, timeout=30)
        self.tr = tracer or Tracer()
        self.platform: dict = {}  # call_id / conversation_id captured from the inbound Foundry request
        self.run_token: str | None = None  # lets the API reject writes from a run it has superseded

    def _h(self, key: str | None = None) -> dict:
        h = {"Authorization": "Bearer " + _cred.get_token("https://ai.azure.com/.default").token,
             "traceparent": self.tr.traceparent()}
        if key:
            h["Idempotency-Key"] = key
        if self.run_token:
            h["x-dispatch-run-token"] = self.run_token
        return h

    def call(self, method: str, path: str, body: dict | None = None, key: str | None = None,
             probe: bool = False) -> tuple[int, dict]:
        """probe=True returns failures instead of raising (readiness checks expect them while roles propagate)."""
        tool = ("/dispatch-runs/{token}/" + path.rsplit("/", 1)[-1] if path.startswith("/dispatch-runs/")
                else RECORD_ID.sub("{id}", path))
        with self.tr.span(f"execute_tool lob-api {method} {tool}", "tool", {
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": f"{method} {tool}",
                "gen_ai.tool.type": "function", "http.request.method": method, "url.template": tool}, input=body) as s:
            if key:
                s["idempotency.key"] = key  # Permission-gated evidence only; not an exported span attribute.
            for attempt in range(3):
                headers = self._h(key)
                # The custom tool span already traces the request without recording its concrete URL.
                with suppress_http_instrumentation():
                    r = self.c.request(method, path, json=body, headers=headers)
                if r.status_code in (429, 502, 503, 504) or (r.status_code == 409 and "in progress" in r.text):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            try:
                data = r.json()
            except ValueError:
                data = {"text": r.text[:300]}
            s["attributes"].update({"http.response.status_code": r.status_code, "retries": attempt,
                                    "idempotency.replay": r.headers.get("Idempotent-Replay") == "true"})
            s["output"] = data
            if r.status_code >= 400:
                s["status"] = "error" if r.status_code != 403 else "rejected"
            _log("api", method=method, status=r.status_code, trace_id=self.tr.trace_id)
            if not probe and (r.status_code in (401, 404) or r.status_code >= 500
                              or (r.status_code == 403 and "UNKNOWN_PRINCIPAL" in r.text)):
                raise RuntimeError(f"record API request failed (HTTP {r.status_code})")
            return r.status_code, data

    def download_document(self, record_id: str, doc_id: str) -> tuple[str, bytes]:
        path = record_url(record_id, f"documents/{doc_id}")
        with self.tr.span("execute_tool lob-api GET /{record}/documents/{doc_id}", "tool", {
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "GET record document",
                "http.request.method": "GET", "url.path": path}, input={"doc_id": doc_id}) as span:
            response = self.c.get(path, headers=self._h())
            span["attributes"]["http.response.status_code"] = response.status_code
            if response.status_code >= 400:
                span["output"] = {"status": response.status_code}
                raise RuntimeError(f"GET {path} -> {response.status_code}: {response.text[:300]}")
            content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
            span["output"] = {"status": response.status_code, "content_type": content_type,
                              "bytes": len(response.content)}
            return content_type, response.content

    def flush_trace(self, cid: str) -> None:
        """Best effort: tracing must never change the business outcome."""
        try:
            headers = {"Authorization": "Bearer " + _cred.get_token("https://ai.azure.com/.default").token}
            with suppress_http_instrumentation():
                r = self.c.post(record_url(cid, "trace"), json={"spans": self.tr.spans}, headers=headers)
            _log("trace", claim=cid, spans=len(self.tr.spans), status=r.status_code)
        except Exception as exc:
            _log("trace_failed", claim=cid, error_type=type(exc).__name__)


def _mcp_rpc(client: httpx.Client, url: str, token: str, method: str, params: dict, session: dict,
             extra_headers: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", **(extra_headers or {})}
    if session.get("id"):
        headers["Mcp-Session-Id"] = session["id"]
    r = client.post(url, headers=headers, json={"jsonrpc": "2.0", "id": int(time.time() * 1000), "method": method, "params": params})
    if r.headers.get("mcp-session-id"):
        session["id"] = r.headers["mcp-session-id"]
    r.raise_for_status()
    text = r.text
    if "data:" in text and not text.lstrip().startswith("{"):  # SSE framing
        text = next(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
    msg = json.loads(text)
    if "error" in msg:
        raise RuntimeError(f"MCP {method} failed")
    return msg["result"]


_tool_name_cache: dict[str, str] = {}


def _mcp_rpc_with_retry(client: httpx.Client, url: str, token: str, method: str, params: dict,
                        session: dict, extra_headers: dict | None = None) -> dict:
    """Retry once only when connection setup failed before the tool call could be sent."""
    for attempt in range(2):
        try:
            return _mcp_rpc(client, url, token, method, params, session, extra_headers)
        except (httpx.ConnectError, httpx.PoolTimeout) as exc:
            if attempt:
                raise
            _log("mcp_retry", method=method, error_type=type(exc).__name__)
    raise AssertionError("unreachable")


def retrieve_policies(tr: Tracer, queries: list[str]) -> tuple[list[dict], dict]:
    """Ground the assessment in the knowledge corpus, per GROUNDING_MODE (see docs/options.md)."""
    if GROUNDING_MODE == "none":
        return [], {"via": None}
    if GROUNDING_MODE == "bundled":
        return retrieve_bundled(tr, queries)
    sections, kb = retrieve_foundry_iq(tr, queries)
    if not sections and os.getenv("GROUNDING_FALLBACK_BUNDLED", "1") == "1":
        sections, local = retrieve_bundled(tr, queries)
        kb = {**local, "attempts": kb.get("attempts", [])}
    return sections, kb


def retrieve_bundled(tr: Tracer, queries: list[str]) -> tuple[list[dict], dict]:
    with tr.span("execute_tool knowledge_search (bundled)", "retrieval", {
            "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "knowledge_search",
            "gen_ai.tool.type": "function"}, input={"query_variants": queries}) as s:
        docs = knowledge_local.search(queries)
        sections = []
        for d in docs:
            sid = SECTION_ID.search(d["content"])
            sections.append({"section_id": sid.group(0) if sid else None, "title": d["title"],
                             "policy": d["terms"], "version": d.get("version"), "effective": d.get("effective"),
                             "content": d["content"]})
        s["output"] = {"sections": sections}
        s["attributes"]["retrieval.documents"] = len(sections)
    return sections, {"via": "bundled"}


def retrieve_foundry_iq(tr: Tracer, queries: list[str]) -> tuple[list[dict], dict]:
    """Foundry IQ knowledge base via the Foundry Toolbox MCP endpoint (direct KB MCP as fallback)."""
    attempts = []
    # knowledge_base_retrieve accepts 1-3 query variants: keep the model's own query (first) and the pack's two most
    # specific variants (packs list claim-specific queries last; scenarios/README.md#the-pack-contract).
    queries = list(dict.fromkeys(q.strip() for q in queries if q and q.strip()))
    queries = (queries[:1] + queries[1:][-2:]) or ["claims handling policy"]
    targets = [("toolbox", TOOLBOX_ENDPOINT, "https://ai.azure.com/.default"),
               ("kb_mcp_direct", KB_MCP_URL, "https://search.azure.com/.default")]
    with httpx.Client(timeout=10) as client:
        for via, url, scope in targets:
            if not url:
                continue
            with tr.span(f"execute_tool knowledge_base_retrieve ({via})", "retrieval", {
                    "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "knowledge_base_retrieve",
                    "gen_ai.tool.type": "mcp", "mcp.endpoint": url.split("?")[0], "mcp.via": via,
                    "auth.audience": scope.removesuffix("/.default")}, input={"query_variants": queries}) as s:
                try:
                    token = _cred.get_token(scope).token
                    session: dict = {}
                    _mcp_rpc(client, url, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": AGENT_NAME, "version": AGENT_VERSION}}, session)
                    name = _tool_name_cache.get(url)
                    if not name:
                        tools = _mcp_rpc(client, url, token, "tools/list", {}, session).get("tools", [])
                        name = next(t["name"] for t in tools if t["name"].endswith("knowledge_base_retrieve"))
                        _tool_name_cache[url] = name
                    s["attributes"]["mcp.tool_name"] = name
                    res = _mcp_rpc(client, url, token, "tools/call", {"name": name, "arguments": {"query_variants": queries}}, session)
                    if res.get("isError"):
                        raise RuntimeError("knowledge tool returned an error")
                    # content[0] is a JSON array of grounding passages; the rest are per-ref "reference" objects
                    docs, refs = [], 0
                    for part in res.get("content", []):
                        if part.get("type") != "text":
                            continue
                        try:
                            parsed = json.loads(part["text"])
                        except ValueError:
                            continue
                        if isinstance(parsed, list):
                            docs.extend(d for d in parsed if isinstance(d, dict))
                        elif isinstance(parsed, dict) and parsed.get("kind") == "reference":
                            refs += 1
                    s["attributes"]["retrieval.references"] = refs
                    sections, seen = [], set()
                    for d in docs:
                        sid = SECTION_ID.search(d.get("content", ""))
                        key = sid.group(0) if sid else d.get("content", "")[:80]
                        if key in seen:
                            continue
                        seen.add(key)
                        sections.append({"section_id": sid.group(0) if sid else None, "title": d.get("title"),
                                         "policy": d.get("terms"), "content": d.get("content", "")})
                    # Same passage budget as bundled retrieval, so switching grounding modes doesn't double model tokens
                    s["attributes"]["retrieval.returned"] = len(sections)
                    sections = sections[:KB_TOP]
                    s["output"] = {"sections": sections, "raw_chars": sum(len(x["content"]) for x in sections)}
                    s["attributes"]["retrieval.documents"] = len(sections)
                    return sections, {"via": via, "endpoint": url.split("?")[0], "attempts": attempts}
                except Exception as exc:
                    s["status"], s["error"] = "error", "KNOWLEDGE_RETRIEVAL_FAILED"
                    attempts.append({"via": via, "error": s["error"]})
                    _log("kb_retrieve_failed", via=via, error_type=type(exc).__name__)
    return [], {"via": None, "attempts": attempts}


def schedule_reminder(api: Api, minutes: int, pointer: dict) -> dict:
    """Ask Foundry to re-invoke this agent on this conversation in `minutes` (built-in reminder_preview tool).

    Called from code, not left to the model: the follow-up diary is a business rule, so the runtime decides
    when to schedule and the system of record keeps the diary. The Toolbox works out which agent and
    conversation to re-invoke from the platform call id (x-agent-foundry-call-id, container protocol 2.0.0),
    which must be forwarded verbatim; client-supplied agent headers are ignored.
    """
    if not REMINDER_TOOLBOX_ENDPOINT:
        return {"scheduled": False, "reason": "reminders off (REMINDER_TOOLBOX_ENDPOINT not set)"}
    url, call_id = REMINDER_TOOLBOX_ENDPOINT, api.platform.get("call_id")
    reminder_pointer = {**pointer, **({"_dispatch_run_token": api.run_token} if api.run_token else {})}
    args = {"minutes": minutes, "identity": "agent",
            "input": "Check this record's follow-up diary now: " + json.dumps(reminder_pointer)}
    with api.tr.span("execute_tool schedule_reminder", "tool", {
            "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "schedule_reminder",
            "gen_ai.tool.type": "mcp", "mcp.endpoint": url.split("?")[0], "reminder.minutes": minutes,
            "gen_ai.conversation.id": api.platform.get("conversation_id"),
            "platform.call_id_present": bool(call_id)}, input=args) as s:
        try:
            if not call_id:
                raise RuntimeError("no x-agent-foundry-call-id on this request; reminders need a Foundry-hosted run "
                                   "with container protocol 2.0.0")
            token = _cred.get_token("https://ai.azure.com/.default").token
            extra = {"x-agent-foundry-call-id": call_id}
            with httpx.Client(timeout=30) as client:
                session: dict = {}
                _mcp_rpc(client, url, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": AGENT_NAME, "version": AGENT_VERSION}}, session, extra)
                name = _tool_name_cache.get(url)
                if not name:
                    tools = _mcp_rpc(client, url, token, "tools/list", {}, session, extra).get("tools", [])
                    name = next(t["name"] for t in tools
                                if (t.get("_meta") or {}).get("tool_configuration", {}).get("type") == "reminder_preview"
                                or t["name"].endswith("reminder"))
                    _tool_name_cache[url] = name
                # Do not retry read/write timeouts: the server may have accepted the reminder before timing out.
                res = _mcp_rpc_with_retry(client, url, token, "tools/call",
                                          {"name": name, "arguments": args}, session, extra)
            text = " ".join(p.get("text", "") for p in res.get("content", []) if p.get("type") == "text").strip()
            if res.get("isError"):
                raise RuntimeError("reminder tool returned an error")
            try:
                result = json.loads(text)
            except ValueError:
                result = text[:1000]
            m = re.search(r"[Rr]outine '([^']+)'", text)
            out = {"scheduled": True, "minutes": minutes, "routine": m.group(1) if m else None, "result": result}
        except Exception as exc:
            s["status"], s["error"] = "error", "REMINDER_SCHEDULING_FAILED"
            out = {"scheduled": False, "minutes": minutes, "error": s["error"]}
            _log("reminder_failed", error_type=type(exc).__name__)
        s["output"] = out
    return out


def retire_reminder(api: Api, routine: str | None) -> None:
    """Best effort: delete a reminder routine once it has fired. Fired reminders otherwise stay in the project's
    routines list (enabled, past trigger time). A leftover is harmless: it never fires again."""
    project = os.getenv("FOUNDRY_PROJECT_ENDPOINT", "").rstrip("/")
    if not routine or not project:
        return
    with api.tr.span("execute_tool delete_reminder_routine", "tool", {
            "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "delete_reminder_routine",
            "routine.name": routine}) as s:
        try:
            token = _cred.get_token("https://ai.azure.com/.default").token
            r = httpx.delete(f"{project}/routines/{routine}", params={"api-version": "v1"},
                             headers={"Authorization": f"Bearer {token}"}, timeout=20)
            s["output"] = {"status": r.status_code}
            if r.status_code not in (200, 204, 404):
                s["status"], s["error"] = "error", f"REMINDER_CLEANUP_FAILED (HTTP {r.status_code})"
        except Exception as exc:  # noqa: BLE001 - cleanup must never fail the run
            s["status"], s["error"] = "error", f"REMINDER_CLEANUP_FAILED ({type(exc).__name__})"


_langgraph_tracing_enabled = False
_langgraph_tracing_lock = threading.Lock()


def assess_with_langgraph(api: Api, ctx: dict) -> tuple[dict, dict, list[dict], dict, int]:
    """Run the LangGraph tool loop; writes still use the existing API enforcement path."""
    global _langgraph_tracing_enabled
    from langchain_azure_ai.callbacks.tracers import enable_auto_tracing
    from langchain_openai import ChatOpenAI
    from langgraph_runtime import run_assessment

    tr = api.tr
    facts = {k: ctx[k] for k in (RECORD_CONTEXT_KEY, "rule_flags", "mode")}
    if "evidence" in ctx:  # packs with an EVIDENCE manifest: received documents, missing ones, low-confidence fields
        facts["evidence"] = ctx["evidence"]
    # A re-triage must not anchor on its own earlier verdicts.
    facts[RECORD_CONTEXT_KEY] = {k: v for k, v in facts[RECORD_CONTEXT_KEY].items()
                                 if k not in PRIOR_VERDICT_FIELDS}
    query_variants = policy_queries(ctx)

    def read_history() -> dict:
        status, current = api.call("GET", record_url(facts[RECORD_CONTEXT_KEY]["id"], "context"))
        if status != 200 or REFERENCE_CONTEXT_KEY not in current:
            raise RuntimeError(f"Could not read current {RECORD_NOUN} reference data (HTTP {status})")
        keys = (REFERENCE_CONTEXT_KEY, "prior_records", "prior_claims", "references", "rule_flags", "evidence")  # prior_claims: older API builds
        return {key: current[key] for key in keys if key in current}

    def read_document(doc_id: str) -> tuple[str, bytes]:
        return api.download_document(facts[RECORD_CONTEXT_KEY]["id"], doc_id)

    with AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], credential=_cred) as project:
        with project.get_openai_client() as client:
            base_url = str(client.base_url)
    with _langgraph_tracing_lock:
        if not _langgraph_tracing_enabled:
            enable_auto_tracing(enable_content_recording=False)
            _langgraph_tracing_enabled = True
    model = ChatOpenAI(
        model=MODEL,
        base_url=base_url,
        api_key=get_bearer_token_provider(_cred, "https://ai.azure.com/.default"),
        temperature=0,
        timeout=120,
        max_retries=MODEL_MAX_RETRIES,
        use_responses_api=True,
        output_version="responses/v1",
    )

    def trace_messages(messages) -> str:
        rows = []
        for message in messages:
            content = message.content
            if getattr(message, "name", None) == "read_document":
                content = "[document evidence redacted]"
            elif isinstance(content, list) and any(
                    isinstance(block, dict) and block.get("type") in {"image_url", "input_image"}
                    for block in content):
                content = "[image evidence redacted]"
            elif not isinstance(content, str):
                content = json.dumps(content, default=str)
            row = f"[{message.type}] {content}"
            if getattr(message, "tool_calls", None):
                row += f"\ntool_calls: {json.dumps(message.tool_calls, default=str)}"
            rows.append(row)
        return "\n\n".join(rows)

    with tr.span("langgraph reason-and-act", "agent", {
            "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.request.model": MODEL, "prompt.version": PROMPT_VERSION,
            "agent.runtime": "langgraph"}, input={"record_id": facts[RECORD_CONTEXT_KEY].get("id")}) as span:
        result = run_assessment(
            model=model,
            facts=facts,
            system=SYSTEM,
            schema=SCHEMA,
            record_noun=RECORD_NOUN,
            knowledge_label=KNOWLEDGE_LABEL,
            retrieve=lambda query: retrieve_policies(tr, [query, *query_variants]),
            read_history=read_history,
            read_document=read_document if "evidence" in facts else None,
            trace_model=lambda node, instructions, messages: tr.span(f"chat {MODEL}", "llm", {
                "gen_ai.operation.name": "chat", "gen_ai.request.model": MODEL, "gen_ai.request.temperature": 0,
                "gen_ai.response.format": "json_schema" if node == "finalize" else "tool_calls",
                "prompt.version": PROMPT_VERSION, "langgraph.node": node},
                input={"instructions": instructions,
                       "input": trace_messages(messages)}, native=False),
        )
        span["output"] = {"assessment": result[0], "usage": result[1]}
        return result


READINESS_PROBE = "readiness-probe"


def readiness(api: Api) -> dict:
    """Used by the postdeploy hook: proves the model role and the API authorization have propagated. No side effects."""
    checks = {}
    try:
        with AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], credential=_cred) as project:
            project.get_openai_client().with_options(max_retries=0, timeout=60).responses.create(
                model=MODEL, input="Reply with OK.", max_output_tokens=16)
        checks["model"] = "ok"
    except Exception as exc:  # noqa: BLE001 - reported to the caller
        checks["model"] = f"MODEL_PROBE_FAILED ({type(exc).__name__})"
    try:
        status, body = api.call("GET", "/whoami", probe=True)
        checks["api"] = "ok" if status == 200 and body.get("kind") == "agent" else f"API_PROBE_FAILED (HTTP {status})"
    except Exception as exc:  # noqa: BLE001 - reported to the caller
        checks["api"] = f"API_PROBE_FAILED ({type(exc).__name__})"
    return {"outcome": "ready" if all(v == "ok" for v in checks.values()) else "not_ready", "checks": checks}


def triage(api: Api, ptr: dict, response_id: str) -> dict:
    cid, tr = ptr[RECORD_ID_FIELD], api.tr
    api.call("POST", record_url(cid, "events"), {"kind": "agent_started", "detail": {
        "response_id": response_id, "event": ptr["event"], "round": ptr.get("round"),
        "document_ids": ptr.get("documentIds"), "agent_version": AGENT_VERSION,
        "session_id": os.getenv("FOUNDRY_AGENT_SESSION_ID"), "conversation_id": api.platform.get("conversation_id"),
        "trace_id": tr.trace_id}})
    _, ctx = api.call("GET", record_url(cid, "context"))
    status = ctx[RECORD_CONTEXT_KEY]["status"]
    # A watchdog retry gets its own idempotency keys, so it never replays the first attempt's results.
    retry = f"-a{ptr['attempt']}" if ptr.get("attempt") else ""
    if ptr["event"] == "approval_decided":
        return resume(api, cid, ptr.get("approvalId"), ctx, retry)
    if ptr["event"] == "follow_up":
        return follow_up(api, ptr, ctx, response_id)
    if ptr["event"] == "document_received":
        if status != "triaging":
            api.call("POST", record_url(cid, "events"), {"kind": "agent_skipped", "detail": {"reason": f"status={status}"}})
            return {RECORD_ID_FIELD: cid, "outcome": "skipped", "status": status}
        tag = "docs-" + hashlib.sha256("|".join(sorted(ptr["documentIds"])).encode()).hexdigest()[:12]
        # A document arrival answers the current request; if the claim is still incomplete, advance its diary round.
        round_ = int((ctx[RECORD_CONTEXT_KEY].get("follow_up") or {}).get("round") or 0)
        return decide(api, ctx, response_id, tag=tag, event="document_received", round_=round_)
    if status not in ("new", "held", "dispatched", "triaging"):
        api.call("POST", record_url(cid, "events"), {"kind": "agent_skipped", "detail": {"reason": f"status={status}"}})
        return {RECORD_ID_FIELD: cid, "outcome": "skipped", "status": status}
    return decide(api, ctx, response_id, tag=f"v1{retry}")


def decide(api: Api, ctx: dict, response_id: str, tag: str = "v1", event: str = "submitted", round_: int = 0) -> dict:
    """Retrieve, assess, act through the API, record the decision. `tag` keeps each pass's idempotency keys distinct."""
    cid, tr = ctx[RECORD_CONTEXT_KEY]["id"], api.tr
    out, usage, sections, kb, llm_ms = assess_with_langgraph(api, ctx)
    kb_ms = kb.get("retrieval_ms", 0)
    retrieved = {s["section_id"] for s in sections if s["section_id"]}
    cited = [c["section_id"] for c in out.get("policy_citations", [])]
    ungrounded = [c for c in cited if c not in retrieved]  # cited something it was never shown
    document_reads = kb.pop("document_reads", [])
    brief = dict(out["brief"])
    document_citations = brief.get("document_citations", [])
    from document_reading import filter_document_citations

    grounded_document_citations, ungrounded_document_citations = filter_document_citations(
        document_citations, document_reads)
    if "document_citations" in brief:
        brief["document_citations"] = grounded_document_citations
    mode, route = ctx["mode"], out["route"]
    pri = out["priority"]
    actions = []
    if ungrounded_document_citations:
        actions.append({"citation_guard": "unread document citations removed",
                        "count": len(ungrounded_document_citations)})
    if route == "auto_resolve" and ungrounded:
        route = "supervisor_review"
        actions.append({"citation_guard": "ungrounded citation blocked auto-resolution"})
    outcome, diary = None, None

    def ticket(r):
        s, body = api.call("POST", record_url(cid, "tickets"), {"route": r, "priority": pri, "brief": {**brief,
                           "assessment": out["assessment"], "proposed_route": route, "confidence": out["confidence"]}},
                           key=f"{cid}:ticket:{r}:{tag}")
        actions.append({"ticket": r, "status": s, "brief_problems": (body.get("brief_check") or {}).get("problems")})

    def route_to(r, key_suffix=tag):
        s, body = api.call("POST", record_url(cid, "route"), {"route": r, "rationale": out["rationale"],
                           "confidence": out["confidence"]}, key=f"{cid}:route:{key_suffix}")
        actions.append({"route": r, "status": s, "reasons": body.get("reasons")})
        return s == 200, body

    if mode == "agent_driven" and route == "auto_resolve":
        s, body = api.call("POST", record_url(cid, "resolve"), {"rationale": out["rationale"]}, key=f"{cid}:resolve:{tag}")
        actions.append({"resolve": s, "reasons": body.get("reasons")})
        if s == 200:
            outcome = "auto_resolved"
        else:
            route = FALLBACK["auto_resolve_rejected"]  # API said no -> fall back to a human queue
    elif mode == "agent_driven" and route in APPROVAL_ROUTES:
        s, body = api.call("POST", record_url(cid, "approval-requests"), {
            "kind": APPROVAL_KINDS.get(route, "routing"), "proposed_route": route,
            "rationale": out["rationale"], "brief": brief}, key=f"{cid}:approval:{tag}")
        actions.append({"approval_request": s, "id": body.get("id"),
                        "brief_problems": (body.get("brief_check") or {}).get("problems")})
        if s == 201 or (s == 200 and body.get("id")):
            outcome = "awaiting_approval"

    if outcome is None:
        if route == "auto_resolve":
            route = FALLBACK["auto_resolve_rejected"]  # handoff mode: humans close it
        ok, body = route_to(route)
        if not ok:
            reasons = body.get("reasons") or []
            risky = any(m in r for r in reasons for m in FALLBACK["risk_markers"])
            fallback = FALLBACK["risk_route"] if risky else FALLBACK["default"]
            if "KILL_SWITCH_ON" in reasons or "INVALID_STATE" in reasons:
                fallback = None
            if fallback:
                ok, _ = route_to(fallback, f"fallback:{tag}")
                route = fallback
            if not ok and fallback is not None and fallback != "supervisor_review":
                ok, _ = route_to("supervisor_review", f"supervisor-fallback:{tag}")
                if ok:
                    route = "supervisor_review"
        if ok:
            ticket(route)
        outcome = f"routed:{route}" if ok else "route_rejected"
        if ok and FOLLOW_UP and route == FOLLOW_UP["route"]:
            missing = ctx["rule_flags"].get("missing") or []
            if round_ == 0:  # first request: the model's drafted message, then put the record on diary
                diary = put_on_diary(api, cid, 1, missing, brief.get("draft_info_request") or _nudge(missing, 1), tag)
            else:  # re-triaged after a diary date and still incomplete
                diary = chase(api, cid, round_, missing, brief.get("draft_info_request"), tag)
                if diary.get("escalated"):
                    route, outcome = diary["escalated"], f"escalated:{diary['escalated']}"

    api.call("POST", record_url(cid, "decision"), {"record": {
        "event": event, "round": round_ or None, "proposed_route": out["route"], "route": route, "outcome": outcome,
        "mode": mode, "confidence": out["confidence"], "priority": pri, "assessment": out["assessment"],
        "rationale": out["rationale"], "policy_citations": out.get("policy_citations", []),
        "document_reads": document_reads, "ungrounded_document_citations": ungrounded_document_citations,
        "ungrounded_citations": ungrounded, "retrieved_sections": sorted(retrieved),
        "knowledge": {**kb, "grounding_mode": GROUNDING_MODE, "ms": kb_ms}, "actions": actions, "follow_up": diary,
        "tokens": usage, "llm_ms": llm_ms, "model": MODEL, "agent_runtime": "langgraph", "agent_version": AGENT_VERSION,
        "prompt_version": PROMPT_VERSION, "response_id": response_id, "trace_id": tr.trace_id}},
        key=f"{cid}:decision:{event}:{tag}")
    return {RECORD_ID_FIELD: cid, "outcome": outcome, "route": route, "proposed": out["route"], "tokens": usage,
            "citations": cited, "kb_via": kb.get("via"), "follow_up": diary}


# ---------------------------------------------------------------- follow-up diary (reminder tool)
def _nudge(missing: list[str], round_: int) -> str:
    fn = getattr(_pack, "follow_up_message", None)
    return fn(missing, round_) if fn else "We still need: " + ", ".join(missing)


def put_on_diary(api: Api, cid: str, round_: int, missing: list[str], message: str, key_suffix: str = "v1") -> dict:
    """Send request `round_` for the missing items and schedule the next diary date with the reminder tool.

    The system of record keeps the diary (round, due date, reminder result). A reminder that fires for an
    older round is ignored, so duplicate or late reminders are harmless. If scheduling fails, the API's
    sweeper still hands the claim to a human once the diary date plus the SLA has passed.
    """
    minutes = FOLLOW_UP["minutes"]
    rem = schedule_reminder(api, minutes, {RECORD_ID_FIELD: cid, "event": "follow_up", "round": round_})
    s, body = api.call("POST", record_url(cid, "follow-ups"), {"round": round_, "minutes": minutes, "missing": missing,
                       "message": message, "max_requests": FOLLOW_UP["max_requests"], "reminder": rem},
                       key=f"{cid}:followup:{round_}:{key_suffix}")
    return {"round": round_, "minutes": minutes, "scheduled": rem.get("scheduled"), "recorded": s in (200, 201),
            "due_at": body.get("due_at"), "error": rem.get("error")}


def _diary_cite() -> str:
    return f" ({FOLLOW_UP['section']})" if FOLLOW_UP and FOLLOW_UP.get("section") else ""


def chase(api: Api, cid: str, round_: int, missing: list[str], draft: str | None = None,
          key_suffix: str = "v1") -> dict:
    """Still incomplete at diary date `round_`: remind again, or stop chasing and escalate to FOLLOW_UP["escalate_route"]."""
    if round_ < FOLLOW_UP["max_requests"]:
        # Rule-detected gaps get the standard wording; anything else only the model knows, so use its draft.
        message = _nudge(missing, round_ + 1) if missing or not draft else draft
        return put_on_diary(api, cid, round_ + 1, missing, message, key_suffix)
    r = FOLLOW_UP["escalate_route"]
    rationale = [f"no response after {round_} requests for missing information{_diary_cite()}",
                 "still missing: " + ", ".join(missing)]
    s, body = api.call("POST", record_url(cid, "route"), {"route": r, "rationale": rationale, "confidence": 1.0},
                       key=f"{cid}:route:follow_up_escalate")
    if s == 200:
        api.call("POST", record_url(cid, "tickets"), {"route": r, "priority": "P3", "brief": {
            "summary": f"Customer has not supplied the missing information after {round_} requests.",
            "missing": missing, "next_steps": ["Contact the customer directly", "Close as withdrawn if unreachable"]}},
            key=f"{cid}:ticket:{r}:follow_up")
    return {"round": round_, "escalated": r if s == 200 else None, "status": s, "reasons": body.get("reasons")}


def follow_up(api: Api, ptr: dict, ctx: dict, response_id: str) -> dict:
    """A diary date arrived (the reminder fired). Events handle what happens; reminders handle what doesn't."""
    cid, claim = ptr[RECORD_ID_FIELD], ctx[RECORD_CONTEXT_KEY]
    round_, current = int(ptr.get("round") or 0), (claim.get("follow_up") or {}).get("round")
    if round_ == current:
        retire_reminder(api, claim["follow_up"].get("routine"))  # it has fired; keep the routines list clean
    if not FOLLOW_UP or claim["status"] != FOLLOW_UP["route"] or round_ != current:
        reason = "follow-up disabled" if not FOLLOW_UP else (
            f"status={claim['status']}" if claim["status"] != FOLLOW_UP["route"] else f"stale round {round_} (current {current})")
        api.call("POST", record_url(cid, "events"), {"kind": "follow_up_skipped", "detail": {"round": round_, "reason": reason}})
        return {RECORD_ID_FIELD: cid, "outcome": "follow_up_skipped", "reason": reason}
    missing = ctx["rule_flags"].get("missing") or []
    if not missing:  # the items arrived: triage again from the start
        api.call("POST", record_url(cid, "events"), {"kind": "follow_up_info_complete", "detail": {"round": round_}})
        return decide(api, ctx, response_id, tag=f"r{round_}", event="follow_up", round_=round_)
    diary = chase(api, cid, round_, missing)
    outcome = f"escalated:{diary['escalated']}" if diary.get("escalated") else (
        f"reminder_sent:{diary['round']}" if "minutes" in diary else "follow_up_failed")
    api.call("POST", record_url(cid, "decision"), {"record": {
        "event": "follow_up", "round": round_, "route": diary.get("escalated") or claim.get("triage", {}).get("route"),
        "outcome": outcome, "missing": missing, "follow_up": diary, "agent_version": AGENT_VERSION,
        "response_id": response_id, "trace_id": api.tr.trace_id}}, key=f"{cid}:decision:follow_up:{round_}")
    return {RECORD_ID_FIELD: cid, "outcome": outcome, "follow_up": diary}


def resume(api: Api, cid: str, approval_id: str | None, ctx: dict, scope: str = "") -> dict:
    """Deterministic: no model call needed; the human already decided. `scope` separates a retry's idempotency keys."""
    appr = next((a for a in ctx["approvals"] if a["id"] == approval_id), None)
    if not appr or appr["status"] == "pending":
        raise RuntimeError(f"approval {approval_id} not decided yet")
    route = appr.get("decided_route") or appr["proposed_route"]
    s, body = api.call("POST", record_url(cid, "route"), {"route": route, "rationale": [
        f"human {appr['decision']} by {appr.get('decided_by')}", appr.get("note") or ""]},
        key=f"{cid}:route:approval:{approval_id}{scope}")
    if s == 200:
        brief = {**(appr.get("brief") or {}), "human_decision": appr["decision"], "human_note": appr.get("note")}
        api.call("POST", record_url(cid, "tickets"), {"route": route, "priority": "P2", "brief": brief},
                 key=f"{cid}:ticket:{route}:approval:{approval_id}{scope}")
    api.call("POST", record_url(cid, "decision"), {"record": {
        "event": "approval_decided", "approval_id": approval_id, "decision": appr["decision"], "route": route,
        "decided_by": appr.get("decided_by"), "decided_at": appr.get("decided_at"),
        "outcome": f"routed:{route}" if s == 200 else "route_rejected", "agent_version": AGENT_VERSION,
        "trace_id": api.tr.trace_id}},
        key=f"{cid}:decision:approval:{approval_id}{scope}")
    return {RECORD_ID_FIELD: cid, "outcome": f"resumed:{route}", "status": s}


_otel_ready = False


@app.response_handler
async def handler(request: CreateResponse, context: ResponseContext, cancellation_signal: asyncio.Event):
    global _otel_ready
    stream = ResponseEventStream(response_id=context.response_id, request=request)
    yield stream.emit_created()
    yield stream.emit_in_progress()
    if not _otel_ready:  # lazily, so it runs after a memory-snapshot restore, never before capture
        _otel_ready = True
        await asyncio.to_thread(_init_otel)
        _log("otel", source=OTEL_SOURCE)
    text = await context.get_input_text()
    _log("start", response_id=context.response_id, agent_version=AGENT_VERSION)
    api, cid = Api(), None
    run_pointer, run_token = None, None
    heartbeat_task = None
    run_task = None
    api.platform = {"conversation_id": getattr(context, "conversation_id", None),
                    "call_id": get_request_context().call_id if get_request_context else None}

    def run():
        nonlocal cid
        if EGRESS_CANARY_URL and (text or "").strip() == "egress-canary":
            host = urlsplit(EGRESS_CANARY_URL).hostname
            with api.tr.span("egress canary", "retrieval", {"egress.destination": host}) as span:
                with httpx.Client(timeout=20) as client:
                    response = client.get(EGRESS_CANARY_URL)
                result = {"outcome": "egress_canary", "destination": host, "status": response.status_code,
                          "deny_reason": response.headers.get("x-deny-reason")}
                span["output"] = result
                return result
        if (text or "").strip() == READINESS_PROBE:
            return readiness(api)
        ptr = run_pointer or parse_pointer(text)
        cid = ptr[RECORD_ID_FIELD]
        with api.tr.span(f"invoke_agent {AGENT_NAME}", "agent", {
                "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.agent.version": AGENT_VERSION, "gen_ai.response.id": context.response_id,
                "session.id": os.getenv("FOUNDRY_AGENT_SESSION_ID"), "triage.record_id": cid,
                "otel.export": OTEL_SOURCE,
                "triage.event": ptr["event"], "gen_ai.request.model": MODEL, "prompt.version": PROMPT_VERSION},
                input={"routine_input": text}) as root:
            res = triage(api, ptr, context.response_id)
            root["output"] = res
            # Safe outcome fields, so dashboards never need the message content.
            root["attributes"].update({"triage.route": res.get("route"), "triage.outcome": res.get("outcome")})
            return res

    async def heartbeat_run(token):
        while True:
            try:
                status, _ = await asyncio.to_thread(
                    api.call, "POST", f"/dispatch-runs/{token}/heartbeat")
                if status >= 400:
                    _log("run_heartbeat_rejected", status=status)
            except Exception as exc:
                _log("run_heartbeat_failed", response_id=context.response_id, error_type=type(exc).__name__)
            await asyncio.sleep(30)

    async def report_model_throttle(token, exc):
        try:
            status, _ = await asyncio.to_thread(
                api.call, "POST", f"/dispatch-runs/{token}/throttle",
                {"retry_after_seconds": exc.retry_after_seconds})
            if status >= 400:
                _log("throttle_signal_rejected", status=status)
        except Exception as signal_error:
            _log("throttle_signal_failed", response_id=context.response_id, error_type=type(signal_error).__name__)

    async def complete_run(token):
        try:
            status, _ = await asyncio.to_thread(
                api.call, "POST", f"/dispatch-runs/{token}/complete")
            if status >= 400:
                _log("run_completion_rejected", status=status)
        except Exception as completion_error:
            _log("run_completion_failed", response_id=context.response_id, error_type=type(completion_error).__name__)

    async def finish_cancelled_run(task, token, heartbeat):
        try:
            task.result()
        except ModelThrottleError as exc:
            await report_model_throttle(token, exc)
        except Exception as exc:
            _log("cancelled_run_finished_with_error", response_id=context.response_id, error_type=type(exc).__name__)
        finally:
            if heartbeat:
                heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat
            await complete_run(token)

    try:
        if (text or "").strip() not in {READINESS_PROBE, "egress-canary"}:
            run_pointer = parse_pointer(text)
            cid = run_pointer[RECORD_ID_FIELD]
            run_token = run_pointer.get("_dispatch_run_token")
            if run_token:
                api.run_token = run_token
                heartbeat_task = asyncio.create_task(heartbeat_run(run_token))
        run_task = asyncio.create_task(asyncio.to_thread(run))
        result = await asyncio.shield(run_task)
    except Exception as exc:
        code = "MODEL_THROTTLED" if isinstance(exc, ModelThrottleError) else "AGENT_RUN_FAILED"
        result = {"outcome": "error", "error": code}
        _log("agent_error", response_id=context.response_id, error_code=code, error_type=type(exc).__name__)
        if isinstance(exc, ModelThrottleError) and run_token:
            await report_model_throttle(run_token, exc)
        if cid:
            try:
                await asyncio.to_thread(api.call, "POST", record_url(cid, "events"),
                                        {"kind": "agent_error", "detail": {"error_code": code,
                                                                          "response_id": context.response_id}})
                # Fail safe, never stuck: hand the claim to a human queue. The API still enforces the route.
                s, _ = await asyncio.to_thread(api.call, "POST", record_url(cid, "route"), {
                    "route": FALLBACK["default"], "confidence": 0,
                    "rationale": ["agent could not complete triage; routed to a human", code]},
                    f"{cid}:route:agent_error" + (f":a{run_pointer['attempt']}" if (run_pointer or {}).get("attempt") else ""))
                result["fallback_route"] = {"route": FALLBACK["default"], "status": s}
            except Exception as fallback_error:
                _log("agent_fallback_failed", response_id=context.response_id, error_type=type(fallback_error).__name__)
    finally:
        if run_token:
            if run_task and not run_task.done():
                run_task.add_done_callback(
                    lambda task, token=run_token, heartbeat=heartbeat_task:
                    asyncio.create_task(finish_cancelled_run(task, token, heartbeat))
                )
            else:
                if heartbeat_task:
                    heartbeat_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await heartbeat_task
                await complete_run(run_token)
    if cid:
        await asyncio.to_thread(api.flush_trace, cid)
    with contextlib.suppress(Exception):  # export before the sandbox can idle out
        await asyncio.to_thread(_ot.get_tracer_provider().force_flush, 5000)
    outcome, _, outcome_route = result["outcome"].partition(":")
    route = result.get("route") or outcome_route
    _log("done", response_id=context.response_id, outcome=outcome, route=route if route in LOGGABLE_ROUTES else None)
    for ev in stream.output_item_message(json.dumps(result, default=str)):
        yield ev
    yield stream.emit_completed()


if __name__ == "__main__":
    _log("boot", model=MODEL)
    app.run()
