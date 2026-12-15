"""Demo system-of-record API and event dispatcher for the active scenario pack.

In your adaptation this is the stand-in for YOUR system of record (claims, ITSM, LOS, EHR, ERP...).
Keep the contract: the agent proposes, this API enforces roles, rules and idempotency, and audits.

The system of record is the *enforcer*: every consequential write checks an app role and
deterministic business rules, uses an idempotency key, and is written to an audit timeline.
The agent can only propose. Idempotency state and side effects are not a cross-entity transaction.

Background workers (same container, spike simplification):
  * dispatcher: Service Bus queue (fed by Event Grid) -> kill switch -> dedupe -> routine :dispatch_async
  * sweeper:    claims the agent didn't handle within SLA -> human triage
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import logging
import math
import os
import random
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
from azure.core.exceptions import AzureError
from azure.core.messaging import CloudEvent
from azure.eventgrid import EventGridPublisherClient
from azure.identity import DefaultAzureCredential
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.concurrency import run_in_threadpool
import rules
from auth import Principal, authenticate, require
from core.idempotency import Idempotency
from public_metadata import CLOSE_OUTCOMES, DEMO_SCENARIOS, RECORD_CATEGORIES, SECTION_IDS
from simulator.routing_metrics import is_synthetic, summarize_routing
from simulator import evidence as evidence_contract
from simulator.evidence_storage import make_evidence_blob_store
from store import ConflictError, make_store
from simulator.models import (DEFAULT_LOB, AgentEventIn, ApprovalDecisionIn, ApprovalReqIn, ClaimIn, CloseIn,
                              DecisionIn, DocumentsIn, EvidenceDocIn, FeedbackIn, FollowUpIn, ModelThrottleIn,
                              PolicyIn, QaIn, ResolveIn, RouteIn, SpansIn, TicketIn)

API_ACTOR = "lob-api"  # actor name on enforcement events the API itself records
log = logging.getLogger(API_ACTOR)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("azure").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

TABLE_ENDPOINT = os.environ.get("TABLE_ENDPOINT", "")
EVIDENCE_BLOB_ENDPOINT = os.environ.get("EVIDENCE_BLOB_ENDPOINT", "")
EG_ENDPOINT = os.environ.get("EG_TOPIC_ENDPOINT", "")
SB_NAMESPACE = os.environ.get("SB_NAMESPACE", "")  # <ns>.servicebus.windows.net
SB_QUEUE = os.environ.get("SB_QUEUE", "triage-events")
PROJECT_ENDPOINT = os.environ.get("PROJECT_ENDPOINT", "")
ROUTINE_NAME = os.environ.get("ROUTINE_NAME", "rt-triage")
WIRE = rules.WIRE
RECORD_PATH = WIRE["record_path"]
RECORD_ID_FIELD = WIRE["record_id_field"]
RECORD_CONTEXT_KEY = WIRE["record_context_key"]
REFERENCE_PATH = WIRE["reference_path"]
REFERENCE_ID_FIELD = WIRE["reference_id_field"]
REFERENCE_CONTEXT_KEY = WIRE["reference_context_key"]
SUBMITTER_FIELD = WIRE["submitter_field"]
DETAILS_FIELD = WIRE["details_field"]
ROLES = WIRE["roles"]
EVENT_PREFIX = os.environ.get("EVENT_TYPE_PREFIX", WIRE["event_prefix"])
EVENT_SOURCE = os.environ.get("EVENT_SOURCE", WIRE["event_source"])
MAX_CONCURRENT_DISPATCH = int(os.getenv("MAX_CONCURRENT_DISPATCH", "4"))
MAX_INFLIGHT_AGENT_RUNS = int(os.getenv("MAX_INFLIGHT_AGENT_RUNS", "4"))
# An accepted run must reach a terminal outcome within this time, or the sweeper's watchdog acts on it.
AGENT_RUN_TIMEOUT_SECONDS = int(os.getenv("AGENT_RUN_TIMEOUT_SECONDS", "300"))
# Re-dispatch a failed run once before escalating. Off until the platform's run semantics are verified.
AGENT_RUN_RETRY = os.getenv("AGENT_RUN_RETRY", "0") == "1"
WORKERS_ENABLED = os.getenv("WORKERS_ENABLED", "1") == "1"
VERSION = os.getenv("APP_VERSION", "dev")
# Service Bus locks the queue message for two minutes; expire the claim before redelivery.
DISPATCH_LEASE_SECONDS = 90
RUN_SLOT_LEASE_SECONDS = 180
RUN_HEARTBEAT_SECONDS = 30
QUEUE_SAMPLE_SECONDS = 15
QUEUE_SAMPLE_TIMEOUT_SECONDS = 5
MODEL_THROTTLE_FALLBACK_SECONDS = 30
MODEL_THROTTLE_MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60
MAX_EVIDENCE_BYTES = int(os.getenv("MAX_EVIDENCE_BYTES", str(10 * 1024 * 1024)))
DOCUMENTS_ON_ARRIVAL = getattr(rules, "DOCUMENTS", {}).get("on_arrival", "diary")

if MAX_CONCURRENT_DISPATCH < 1 or MAX_INFLIGHT_AGENT_RUNS < 1 or AGENT_RUN_TIMEOUT_SECONDS < 1:
    raise ValueError("dispatch concurrency, in-flight run limits and the run timeout must be positive")
if MAX_EVIDENCE_BYTES < 1:
    raise ValueError("MAX_EVIDENCE_BYTES must be positive")
if DOCUMENTS_ON_ARRIVAL not in {"diary", "retriage"}:
    raise ValueError("rules.DOCUMENTS.on_arrival must be 'diary' or 'retriage'")

cred = DefaultAzureCredential()
store: Store | None = None
evidence_blobs = make_evidence_blob_store(
    EVIDENCE_BLOB_ENDPOINT, cred, memory=os.getenv("STORE_BACKEND", "table" if TABLE_ENDPOINT else "memory") == "memory")
eg: EventGridPublisherClient | None = None
worker_state = {
    "dispatcher": "stopped", "sweeper": "stopped", "last_dispatch_error": None, "dispatched": 0,
    "model_throttle_events": 0, "cooldown_resumes": 0, "cooldown_pause_total_s": 0,
}

ACTIVE = {"new", "held", "dispatched", "triaging"}
# Statuses in which a dispatched run of each kind has not reached a terminal outcome yet.
RUN_PENDING = {"submitted": {"new", "dispatched", "triaging"}, "approval_decided": {"approval_decided"},
               "document_received": {"triaging"}}
RUN_TOKEN_HEADER = "x-dispatch-run-token"
RUN_FAILURES = ("run_ended", "timed_out")

# Optional scenario-pack hooks in rules.py (scenarios/README.md#the-pack-contract). Defaults are domain-neutral.
RECORD_PREFIX = WIRE["record_prefix"]
RESOLUTION_OUTCOME = getattr(rules, "RESOLUTION_OUTCOME", "resolved")


def _default_history_view(record: dict) -> dict:
    loss = record["loss"]
    return {"peril": loss.get("peril"), "date": loss.get("date"), "amount": loss.get("estimate_amount")}


history_view = getattr(rules, "history_view", _default_history_view)
EVIDENCE = evidence_contract.manifest(rules)
APPLY_DOCUMENT = getattr(rules, "apply_document", None)


def evidence_entries(docs: list, actor: str, existing: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """Validate documents against the pack manifest. Returns (new entries, duplicate doc_ids); raises 422."""
    raw = [d.model_dump(exclude_none=True) for d in docs]
    if raw and not EVIDENCE:
        raise HTTPException(422, "this scenario pack declares no EVIDENCE manifest")
    if bad := evidence_contract.unknown_types(raw, EVIDENCE):
        raise HTTPException(422, f"unknown doc_type: {', '.join(bad)}")
    seen = {e["doc_id"] for e in existing or []}
    new, dupes = [], []
    for doc in raw:
        if doc.get("doc_id") in seen:
            dupes.append(doc["doc_id"])
            continue
        entry = evidence_contract.normalize(doc, EVIDENCE[doc["doc_type"]], received_at=rules.now(), received_by=actor)
        seen.add(entry["doc_id"])
        new.append(entry)
    return new, dupes


def attach_evidence(record: dict, entries: list[dict]) -> None:
    for entry in entries:
        evidence_contract.apply(record, entry, EVIDENCE, "loss", APPLY_DOCUMENT)


def evidence_event_detail(entries: list[dict]) -> list[dict]:
    return [{"doc_id": e["doc_id"], "doc_type": e["doc_type"], "fields": sorted(e["fields"]),
             "low_confidence": evidence_contract.low_fields(e, EVIDENCE)} for e in entries]

# Personal details (the submitter, the reference holder and these details fields) need the read_personal role.
PERSONAL_ROLE = ROLES["read_personal"]
PERSONAL_DETAIL_FIELDS = frozenset(getattr(rules, "PERSONAL_DETAIL_FIELDS", ("description",)))
ROUTE_CODES = (*rules.QUEUES, "auto_resolve")
RUN_EVENTS = ("submitted", "approval_decided", "follow_up", "document_received")
PRIORITIES = ("P1", "P2", "P3", "P4")
QA_STATUSES = ("pending", "confirm", "overturn")
RESOLUTION_CODES = (*CLOSE_OUTCOMES, RESOLUTION_OUTCOME, "closed")
DECISION_OUTCOMES = ("auto_resolved", "awaiting_approval", "route_rejected", "follow_up_skipped", "follow_up_failed",
                     *(f"{action}:{route}" for action in ("routed", "escalated") for route in ROUTE_CODES))
EVENT_KINDS = frozenset({
    "submitted", "event_published", "event_republished", "dispatched", "dispatch_failed", "dispatch_already_in_progress",
    "held_by_kill_switch", "duplicate_event_ignored", "released", "agent_started", "agent_skipped", "agent_error",
    "decision_recorded", "rejected_by_api", "routed", "ticket_created", "brief_flagged_by_api", "info_request_sent",
    "follow_up_scheduled", "documents_received", "approval_requested", "approval_decided", "auto_resolved",
    "qa_sampled", "qa_confirm", "qa_overturn", "closed", "brief_feedback", "sla_sweeper_to_human",
    "follow_up_overdue_to_human", "follow_up_skipped", "follow_up_info_complete", "recovered_partial",
    "run_redispatched", "run_watchdog_escalated", "stale_retry_ignored",
})
TRACE_ID_PATTERN = r"[0-9a-f]{32}"


def selected(data: dict, *keys: str) -> dict:
    """Copy only fields written by the API itself."""
    return {key: data[key] for key in keys if key in data}


def numeric_fields(data: dict, *keys: str) -> dict:
    return {key: data[key] for key in keys if type(data.get(key)) in (int, float) and -10**18 < data[key] < 10**18}


def labeled_fields(data: dict, **choices) -> dict:
    return {key: data[key] for key, allowed in choices.items()
            if isinstance(data.get(key), str) and data[key] in allowed}


def identifier_fields(data: dict, **patterns: str) -> dict:
    return {key: data[key] for key, pattern in patterns.items()
            if isinstance(data.get(key), str) and re.fullmatch(pattern, data[key])}


def object_field(data: dict, key: str) -> dict:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def loss_summary(record: dict) -> dict:
    loss = object_field(record, "loss")
    fields = {**labeled_fields(loss, peril=RECORD_CATEGORIES), **numeric_fields(loss, "estimate_amount")}
    return {key: value for key, value in fields.items() if key not in PERSONAL_DETAIL_FIELDS}


def reference_view(reference: dict | None, p: Principal) -> dict | None:
    if reference is None or p.has(PERSONAL_ROLE):
        return reference
    status = reference.get("status")
    return {"status": status if status in ("active", "inactive", "lapsed", "expired", "suspended") else None,
            "personal_details_hidden": True}


def span_view(span: dict, p: Principal) -> dict:
    """An ordinary reader gets a timing/correlation view, not arbitrary trace attributes."""
    if p.has(PERSONAL_ROLE):
        return span
    kind = span.get("kind")
    if kind not in ("agent", "llm", "retrieval", "tool", "server"):
        kind = "span"
    view = {"kind": kind, "name": kind, "content_hidden": True}
    for key, size in (("trace_id", 32), ("span_id", 16), ("parent_span_id", 16), ("sha256", 64)):
        value = span.get(key)
        if isinstance(value, str) and len(value) == size and re.fullmatch(r"[0-9a-f]+", value):
            view[key] = value
    for key in ("start_ms", "end_ms", "duration_ms"):
        if type(span.get(key)) is int:
            view[key] = span[key]
    if span.get("status") in ("ok", "error", "rejected"):
        view["status"] = span["status"]
    if span.get("evidence_only") is True:
        view["evidence_only"] = True
    attrs = span.get("attributes")
    if isinstance(attrs, dict):
        view["attributes"] = {key: attrs[key] for key in (
            "http.response.status_code", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "retrieval.documents",
        ) if type(attrs.get(key)) is int}
    enforcement = span.get("enforcement")
    if isinstance(enforcement, dict) and enforcement.get("verdict") in ("accepted", "rejected"):
        view["enforcement"] = {"verdict": enforcement["verdict"]}
    return view


def decision_view(decision: dict) -> dict:
    """Stored model output is untrusted, including values under familiar keys."""
    retrieved = decision.get("retrieved_sections")
    retrieved = [sid for sid in retrieved if sid in SECTION_IDS] if isinstance(retrieved, list) else []
    citations = decision.get("policy_citations")
    citations = [{"section_id": cite["section_id"]} for cite in citations
                 if isinstance(cite, dict) and cite.get("section_id") in retrieved] if isinstance(citations, list) else []
    assessment = object_field(decision, "assessment")
    labels = labeled_fields(decision, event=RUN_EVENTS, route=ROUTE_CODES, proposed_route=ROUTE_CODES, priority=PRIORITIES,
                            outcome=DECISION_OUTCOMES, mode=("agent_driven", "handoff"))
    labels.update(identifier_fields(decision, outcome=r"reminder_sent:[1-9][0-9]{0,2}"))
    return {
        **labels,
        **numeric_fields(decision, "confidence", "round", "llm_ms"),
        **identifier_fields(decision, trace_id=TRACE_ID_PATTERN),
        "assessment": {"injection_suspected": assessment.get("injection_suspected") is True},
        "tokens": numeric_fields(object_field(decision, "tokens"), "input", "output", "total", "cached_input"),
        "knowledge": labeled_fields(object_field(decision, "knowledge"), via=("bundled", "toolbox", "direct")),
        "retrieved_sections": retrieved, "policy_citations": citations,
    }


def resolution_view(record: dict) -> dict | None:
    resolution = object_field(record, "resolution")
    return ({**selected(resolution, "by", "at", "closed_by", "closed_at"),
             **labeled_fields(resolution, outcome=RESOLUTION_CODES),
             **numeric_fields(resolution, "payout", "amount")} if resolution else None)


def case_view(record: dict, p: Principal) -> dict:
    if p.has(PERSONAL_ROLE):
        return record
    view = record_summary(record)
    triage = object_field(record, "triage")
    diary = object_field(record, "follow_up")
    return {
        **view, "policy_id": None, "claimant": None, "personal_details_hidden": True,
        "triage": {**view["triage"], **selected(triage, "ticket_id", "routed_by", "human_feedback_at"),
                   **labeled_fields(triage, human_final_route=ROUTE_CODES), **numeric_fields(triage, "confidence")},
        "follow_up": {**view["follow_up"], **selected(diary, "due_at", "scheduled"),
                      **numeric_fields(diary, "max_requests", "minutes")} if diary else None,
        "decisions": [decision_view(d) for d in record.get("decisions") or []],
    }


def approval_view(approval: dict, p: Principal) -> dict:
    if p.has(PERSONAL_ROLE):
        return strip(approval)
    view = {k: approval[k] for k in ("id", "claim_id", "status", "requested_by", "requested_at",
                                    "decision", "decided_by", "decided_by_oid", "decided_at") if k in approval}
    return {**view, **labeled_fields(approval, proposed_route=ROUTE_CODES, decided_route=ROUTE_CODES,
                                     review_source=("human", "simulated", "unattributed"))}


def ticket_view(ticket: dict, p: Principal) -> dict:
    if p.has(PERSONAL_ROLE):
        return strip(ticket)
    view = {k: ticket[k] for k in ("id", "claim_id", "route", "queue", "priority", "created_by",
                                  "created_at", "status", "ai_generated") if k in ticket}
    if feedback := ticket.get("feedback"):
        # Preserve that the ticket was rated, without returning notes or arbitrary labels.
        view["feedback"] = {k: feedback[k] for k in ("by", "at") if k in feedback}
        if feedback.get("rating") in ("useful", "partly", "wrong", "correct"):
            view["feedback"]["rating"] = feedback["rating"]
        if feedback.get("final_route") in rules.QUEUES:
            view["feedback"]["final_route"] = feedback["final_route"]
    return view


def audit_event_view(doc: dict, p: Principal) -> dict:
    event = event_view(doc)
    if p.has(PERSONAL_ROLE):
        return event
    kind = event.get("kind")
    detail = object_field(event, "detail")
    return {
        **selected(event, "ts", "actor", "actor_kind", "actor_oid", "actor_roles"),
        "kind": kind if isinstance(kind, str) and kind in EVENT_KINDS else "other",
        "detail": {
            **numeric_fields(detail, "age_s", "confidence", "count", "dispatch_ms", "payout", "amount", "round",
                             "attempt"),
            **labeled_fields(detail, event=RUN_EVENTS, kind=RUN_EVENTS, decision=("approve", "reject", "reassign"),
                             reason=RUN_FAILURES,
                             priority=PRIORITIES, route=ROUTE_CODES, proposed_route=ROUTE_CODES,
                             queue=rules.QUEUES.values(), lob=rules.DEFAULT_CONFIG["modes"], scenario=DEMO_SCENARIOS,
                             type=tuple(f"{EVENT_PREFIX}.{suffix}" for suffix in ("Submitted", "ApprovalDecided", "FollowUp")),
                             outcome=DECISION_OUTCOMES + RESOLUTION_CODES,
                             rating=("useful", "partly", "wrong", "correct"), final_route=ROUTE_CODES,
                             review_source=("human", "simulated", "unattributed")),
            **identifier_fields(detail, trace_id=TRACE_ID_PATTERN, approval_id=r"APR-[0-9A-F]{6}",
                                ticket_id=r"TKT-[0-9A-F]{6}-[A-Z_]{1,4}", event_id=r"[0-9a-f-]{36}"),
        },
    }


def record_summary(record: dict) -> dict:
    """What a list needs, for every caller: no submitter, no free text."""
    last = (record.get("decisions") or [{}])[-1]
    return {
        "id": record["id"], **labeled_fields(record, lob=rules.DEFAULT_CONFIG["modes"], scenario=DEMO_SCENARIOS),
        "status": record.get("status"), "timings": record.get("timings") or {},
        "loss": loss_summary(record),
        "triage": labeled_fields(object_field(record, "triage"), route=ROUTE_CODES, queue=rules.QUEUES.values()),
        "follow_up": numeric_fields(object_field(record, "follow_up"), "round") if record.get("follow_up") else None,
        "resolution": resolution_view(record),
        "qa": labeled_fields(object_field(record, "qa"), status=QA_STATUSES) if record.get("qa") else None,
        "sla_breach": record.get("sla_breach"),
        "decisions": [{**numeric_fields(last, "confidence"),
                       "assessment": {"injection_suspected": object_field(last, "assessment").get("injection_suspected") is True}}]
        if last else [],
    }


def brief_findings(record: dict, brief: dict | None) -> dict:
    """Optional pack hook `rules.brief_check(record, flags, brief) -> [problems]`.

    The model writes the brief a human reads; this checks it against the system of record's own facts (for example
    a commitment to an attestation the registry says is not held). Findings are stamped on the ticket or approval and
    audited. They do not block the write: the human needs the work item either way, and must see the warning.
    """
    check = getattr(rules, "brief_check", None)
    if check is None or not brief:
        return {"ok": True, "problems": []}
    flags = rules.rule_flags(record, store.get("policy", record["policy_id"]), all_claims())
    problems = [str(p) for p in check(record, flags, brief)]
    return {"ok": not problems, "problems": problems}


# ---------------------------------------------------------------- helpers
PACK_CONFIG_ID = WIRE["event_prefix"]


def cfg() -> dict:
    """Operator config, scoped to the active pack: a config saved by another pack (an environment that switched
    scenarios) is replaced with this pack's defaults, keeping only the kill switch."""
    c = store.get("config", "global")
    stamped = bool(c) and c.get("pack") == PACK_CONFIG_ID
    legacy_match = bool(c) and "pack" not in c and set(c.get("modes") or {}) == set(rules.DEFAULT_CONFIG["modes"])
    if not (stamped or legacy_match):
        c = {**rules.DEFAULT_CONFIG, "kill_switch": bool(c and c.get("kill_switch"))}
    if not stamped:
        c = {k: v for k, v in c.items() if k != "_etag"} | {"pack": PACK_CONFIG_ID}
        store.put("config", "global", c)
    return {**rules.DEFAULT_CONFIG, **{k: v for k, v in c.items() if k not in ("_etag", "pack")}}


def mode_for(claim: dict, c: dict | None = None) -> str:
    return (c or cfg())["modes"].get(claim.get("lob", DEFAULT_LOB), "handoff")


def kill_switch_rejection(claim_id: str, action: str) -> tuple[int, dict] | None:
    if not cfg().get("kill_switch"):
        return None
    event(claim_id, "rejected_by_api", API_ACTOR, action=action, reasons=["KILL_SWITCH_ON"])
    return 409, {"accepted": False, "reasons": ["KILL_SWITCH_ON"]}


def event_view(doc: dict) -> dict:
    ev = strip(doc)
    actor = ev.get("actor")
    if isinstance(actor, str) and actor.startswith("Principal("):
        try:
            node = ast.parse(actor, mode="eval").body
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Principal":
                identity = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords
                            if kw.arg in {"oid", "name", "kind", "roles"}}
                if "name" in identity:
                    ev["actor"] = identity["name"]
                    ev["actor_kind"] = identity.get("kind")
                    ev["actor_oid"] = identity.get("oid")
                    ev["actor_roles"] = identity.get("roles")
        except (SyntaxError, TypeError, ValueError):
            pass
    return ev


def event(claim_id: str, kind: str, actor: str | Principal, /, **detail) -> dict:
    identity = {}
    if isinstance(actor, Principal):
        identity = {"actor_kind": actor.kind, "actor_oid": actor.oid, "actor_roles": actor.roles}
        actor = actor.name
    ev = {"ts": rules.now(), "kind": kind, "actor": actor, **identity, "detail": detail}
    store.put(f"ev|{claim_id}", f"{ev['ts']}|{uuid.uuid4().hex[:6]}", ev)
    return ev


def active_record_id(record_id: object) -> bool:
    return isinstance(record_id, str) and record_id.startswith(f"{RECORD_PREFIX}-")


def get_claim(claim_id: str) -> dict:
    c = store.get("claim", claim_id) if active_record_id(claim_id) else None
    if not c:
        raise HTTPException(404, "record not found")
    return c


class StateConflict(Exception):
    def __init__(self, action: str, status: str):
        self.action = action
        self.status = status


def require_claim_status(claim: dict, action: str, allowed: set[str]) -> None:
    if claim.get("status") not in allowed:
        raise StateConflict(action, claim.get("status", "unknown"))


def require_current_run(claim: dict, action: str, run_token: str | None, principal: Principal) -> None:
    """Reject agent writes without the current fence once a record has a dispatched run."""
    if principal.kind != "agent":
        return
    run = claim.get("run")
    current_token = run.get("token") if run else None
    if current_token:
        if run_token != current_token:
            raise StateConflict(action, "superseded")
    elif run_token or run:
        raise StateConflict(action, "superseded")


def fence_run(claim: dict) -> str | None:
    run = claim.get("run")
    if not run:
        return None
    token = run.get("token")
    claim["run"] = {**run, "state": "escalated", "token": None}
    return token


def mutate_claim(claim_id: str, fn) -> dict:
    """Read-modify-write with ETag optimistic concurrency (two events for one claim can't clobber)."""
    for _ in range(6):
        c = get_claim(claim_id)
        fn(c)
        try:
            store.replace_if_match("claim", claim_id, c)
            return c
        except ConflictError:
            time.sleep(0.1 + random.random() * 0.2)
    raise HTTPException(409, "concurrent update, retry")


def publish(type_: str, claim_id: str, *, event_id: str | None = None, **data) -> str:
    eid = event_id or str(uuid.uuid4())
    if eg:
        subject = f"{RECORD_PATH.strip('/')}/{claim_id}"
        eg.send([CloudEvent(source=EVENT_SOURCE, type=type_, subject=subject,
                            data={RECORD_ID_FIELD: claim_id, **data}, id=eid)])
    return eid


def publish_document_received(claim_id: str, doc_id: str, *, at_submission: bool = False) -> str:
    """Publish through a small Table-backed outbox so upload retries can resume a failed publish."""
    outbox_id = hashlib.sha256(f"{claim_id}|{doc_id}".encode()).hexdigest()
    record = {"event_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{claim_id}|{doc_id}")),
              "state": "pending", "at_submission": at_submission}
    if not store.insert("document_outbox", outbox_id, record):
        record = store.get("document_outbox", outbox_id)
        if record is None:
            raise RuntimeError(f"document outbox entry disappeared: {claim_id}/{doc_id}")
        if record.get("state") == "published":
            return record["event_id"]
    event_type = f"{EVENT_PREFIX}.DocumentReceived"
    event_id = publish(event_type, claim_id, event_id=record["event_id"],
                       documentIds=[doc_id], atSubmission=bool(record.get("at_submission")))
    record.update(state="published", published_at=rules.now())
    store.put("document_outbox", outbox_id, record)
    event(claim_id, "event_published", API_ACTOR, type=event_type, event_id=event_id, doc_id=doc_id)
    return event_id


def lease_expired(record: dict, lease_seconds: int) -> bool:
    timestamp = record.get("lease_expires_at")
    if timestamp:
        expires_at = datetime.fromisoformat(timestamp)
    elif record.get("at"):
        expires_at = datetime.fromisoformat(record["at"]) + timedelta(seconds=lease_seconds)
    else:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expires_at


def claim_idempotency(rk: str) -> tuple[str, JSONResponse | None]:
    return idempotency.claim(rk)


def finish_idempotency(rk: str, owner: str, status: int, body: dict) -> None:
    idempotency.finish(rk, owner, status, body)


def release_idempotency(rk: str, owner: str) -> None:
    idempotency.release(rk, owner)


def idempotent(claim_id: str, key: str | None, p: Principal, fn):
    get_claim(claim_id)
    response = idempotency.execute(claim_id, key, fn)
    if p.has(PERSONAL_ROLE):
        return response
    # A cached response can have been written by an identity with broader permissions.
    if response.status_code >= 400:
        view = {"error": "ACTION_REJECTED"}
    else:
        body = json.loads(response.body)
        view = {
            **identifier_fields(body, id=r"APR-[0-9A-F]{6}|TKT-[0-9A-F]{6}-[A-Z_]{1,4}"),
            **labeled_fields(body, route=ROUTE_CODES, queue=rules.QUEUES.values(), outcome=DECISION_OUTCOMES),
            **numeric_fields(body, "round", "minutes", "payout"),
            **{k: body[k] for k in ("accepted", "scheduled") if type(body.get(k)) is bool},
        }
    headers = {"Idempotent-Replay": "true"} if response.headers.get("Idempotent-Replay") == "true" else None
    return JSONResponse(view, status_code=response.status_code, headers=headers)


idempotency = Idempotency(lambda: store, rules.now, ConflictError, logger=log)


def all_claims() -> list[dict]:
    return [c for c in store.query("claim") if active_record_id(c["id"])]


def active_related(partition: str) -> list[dict]:
    return [item for item in store.query(partition) if active_record_id(item["claim_id"])]


def follow_up_overdue(claim: dict, grace_s: float) -> bool:
    """Whether a needs_info claim exceeded its diary deadline or never got a diary."""
    if claim.get("status") != "needs_info":
        return False
    follow_up = claim.get("follow_up") or {}
    timestamp = follow_up.get("due_at")
    if not timestamp:
        timings = claim.get("timings") or {}
        timestamp = timings.get("needs_info_at") or timings.get("routed_at") or timings.get("submitted_at")
    if not timestamp:
        return False
    return (datetime.now(timezone.utc) - datetime.fromisoformat(timestamp)).total_seconds() > grace_s


def strip(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "_etag"}


def public_record(doc: dict) -> dict:
    record = strip(doc)
    if "evidence" in record:
        record["evidence"] = [{k: v for k, v in entry.items() if k != "blob"}
                              for entry in record["evidence"]]
    return record


# ---------------------------------------------------------------- audit trace (OTEL-shaped spans)
# Spans are stored one entity per span in partition `span|<claim>` (Table string props cap at 64 KiB,
# so large inputs/outputs are clipped and flagged). Production: export to App Insights / an immutable
# WORM store instead.
TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
CLAIM_PATH = re.compile(rf"^{re.escape(RECORD_PATH)}/({RECORD_PREFIX}-[A-Z0-9]{{6}})(/[a-z\-]+)?$")


def save_span(claim_id: str, span: dict, insert_only: bool = False) -> bool:
    """Persist a span verbatim (no clipping: an auditor must see exactly what the model saw).

    Table string properties cap at 32K UTF-16 chars, so oversized payloads are chunked into
    `spanblob|<claim>` rows and reassembled on read.
    """
    rk = f"{int(span.get('start_ms', 0)):015d}|{span['span_id']}"
    payload = json.dumps({k: span.get(k) for k in ("input", "output", "attributes", "enforcement")}, default=str)
    if len(payload) > 24000:
        chunks = [payload[i:i + 24000] for i in range(0, len(payload), 24000)][:40]
        for i, ch in enumerate(chunks):
            store.put(f"spanblob|{claim_id}", f"{rk}|{i:03d}", {"c": ch})
        span = {k: v for k, v in span.items() if k not in ("input", "output", "attributes", "enforcement")}
        span["_blob_chunks"] = len(chunks)
    if insert_only:
        return store.insert(f"span|{claim_id}", rk, span)
    store.put(f"span|{claim_id}", rk, span)
    return True


def load_spans(claim_id: str) -> list[dict]:
    spans = [strip(s) for s in store.query(f"span|{claim_id}")]
    if any(s.get("_blob_chunks") for s in spans):
        blobs: dict[str, list[str]] = {}
        for rk, b in store.query_keyed(f"spanblob|{claim_id}"):
            blobs.setdefault(rk.rsplit("|", 1)[0], []).append((rk, b["c"]))
        for s in spans:
            if s.get("_blob_chunks"):
                parts = sorted(blobs.get(f"{int(s.get('start_ms', 0)):015d}|{s['span_id']}", []))
                try:
                    s.update(json.loads("".join(p for _, p in parts)))
                except ValueError:
                    s["_blob_error"] = "incomplete payload"
    return sorted(spans, key=lambda s: (s.get("start_ms", 0), s.get("end_ms", 0)))


def note_enforcement(request: Request, **kv) -> None:
    """Attach the deterministic rule evaluation to the server span for this request."""
    request.state.enforcement = {**getattr(request.state, "enforcement", {}), **kv}


# ---------------------------------------------------------------- workers
class RoutineDispatchRejected(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"routine dispatch rejected (HTTP {status_code})")


class DispatchOutcomeUnknown(RuntimeError):
    pass


class RoutineAcceptedError(RuntimeError):
    pass


def dispatch_failure(exc: Exception) -> tuple[str, int | None]:
    if isinstance(exc, RoutineDispatchRejected):
        return "ROUTINE_DISPATCH_REJECTED", exc.status_code
    if isinstance(exc, DispatchOutcomeUnknown):
        return "ROUTINE_DISPATCH_OUTCOME_UNKNOWN", None
    if isinstance(exc, RoutineAcceptedError):
        return "ROUTINE_DISPATCH_BOOKKEEPING_FAILED", None
    return "DISPATCH_FAILED", None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _cooldown_record() -> dict | None:
    return store.get("dispatch_control", "model_cooldown")


def model_cooldown_state(now: datetime | None = None) -> tuple[dict | None, float]:
    record = _cooldown_record()
    if not record or not record.get("until"):
        return record, 0.0
    until = _parse_utc(record["until"])
    return record, max(0.0, (until - (now or _utcnow())).total_seconds())


def _record_cooldown_resume(now: datetime | None = None) -> bool:
    now = now or _utcnow()
    for _ in range(8):
        record = _cooldown_record()
        if not record or not record.get("until"):
            return False
        until = _parse_utc(record["until"])
        if until > now or record.get("resumed_until") == record["until"]:
            return False
        started = _parse_utc(record.get("started_at", record["until"]))
        record.update({
            "resumed_until": record["until"],
            "last_resumed_at": now.isoformat(),
            "last_pause_duration_seconds": round(max(0.0, (now - started).total_seconds()), 3),
            "resume_count": int(record.get("resume_count", 0)) + 1,
        })
        try:
            store.replace_if_match("dispatch_control", "model_cooldown", record)
            worker_state["cooldown_resumes"] += 1
            worker_state["cooldown_pause_total_s"] += record["last_pause_duration_seconds"]
            log.info("model throttle cooldown expired after %.1f seconds", record["last_pause_duration_seconds"])
            return True
        except ConflictError:
            continue
    raise RuntimeError("could not record model cooldown resume")


def record_model_throttle(retry_after_seconds: float | None) -> dict:
    now = _utcnow()
    delay = retry_after_seconds
    if delay is None or not math.isfinite(delay) or delay <= 0:
        delay = MODEL_THROTTLE_FALLBACK_SECONDS
        reported_retry_after = None
    else:
        delay = min(delay, MODEL_THROTTLE_MAX_RETRY_AFTER_SECONDS)
        reported_retry_after = delay
    requested_until = now + timedelta(seconds=delay)
    for _ in range(8):
        record = _cooldown_record()
        if record:
            prior_until = _parse_utc(record["until"]) if record.get("until") else now
            if prior_until > now:
                until = max(prior_until, requested_until)
                started_at = record.get("started_at") or now.isoformat()
            else:
                until = requested_until
                started_at = now.isoformat()
            record.update({
                "until": until.isoformat(),
                "started_at": started_at,
                "last_throttle_at": now.isoformat(),
                "last_retry_after_seconds": reported_retry_after,
                "throttle_events": int(record.get("throttle_events", 0)) + 1,
            })
            try:
                store.replace_if_match("dispatch_control", "model_cooldown", record)
                worker_state["model_throttle_events"] += 1
                log.warning("model 429 received; dispatch cooldown until %s", record["until"])
                return record
            except ConflictError:
                continue
        else:
            record = {
                "until": requested_until.isoformat(),
                "started_at": now.isoformat(),
                "last_throttle_at": now.isoformat(),
                "last_retry_after_seconds": reported_retry_after,
                "throttle_events": 1,
                "resume_count": 0,
            }
            if store.insert("dispatch_control", "model_cooldown", record):
                worker_state["model_throttle_events"] += 1
                log.warning("model 429 received; dispatch cooldown until %s", record["until"])
                return record
    raise RuntimeError("could not persist model throttle cooldown")


def _slot_key_for_token(run_token: str) -> str | None:
    match = re.fullmatch(r"slot-(\d+)\.[0-9a-f]{32}", run_token)
    return f"slot-{match.group(1)}" if match else None


def _reserve_run_slot(index: int) -> str | None:
    slot_key = f"slot-{index}"
    for _ in range(8):
        now = _utcnow()
        record = store.get("run_slot", slot_key)
        if record and record.get("token"):
            if not record.get("expires_at") or _parse_utc(record["expires_at"]) > now:
                return None
        token = f"{slot_key}.{uuid.uuid4().hex}"
        replacement = {"token": token, "state": "reserved",
                       "expires_at": (now + timedelta(seconds=RUN_SLOT_LEASE_SECONDS)).isoformat()}
        if record is None:
            if store.insert("run_slot", slot_key, replacement):
                return token
            continue
        record.update(replacement)
        try:
            store.replace_if_match("run_slot", slot_key, record)
            return token
        except ConflictError:
            continue
    raise RuntimeError(f"could not reserve in-flight run slot {slot_key}")


def reserve_run_slots(limit: int) -> list[str]:
    if limit <= 0:
        return []
    _, remaining = model_cooldown_state()
    if remaining > 0:
        return []
    _record_cooldown_resume()
    tokens = []
    for index in range(MAX_INFLIGHT_AGENT_RUNS):
        if len(tokens) >= min(limit, MAX_INFLIGHT_AGENT_RUNS):
            break
        token = _reserve_run_slot(index)
        if token:
            tokens.append(token)
            _, remaining = model_cooldown_state()
            if remaining > 0:
                for reserved in tokens:
                    release_run_slot(reserved)
                return []
    return tokens


def renew_run_slot(run_token: str) -> bool:
    slot_key = _slot_key_for_token(run_token)
    if not slot_key:
        return False
    for _ in range(8):
        record = store.get("run_slot", slot_key)
        if not record or record.get("token") != run_token:
            return False
        if not record.get("expires_at") or _parse_utc(record["expires_at"]) <= _utcnow():
            return False
        record["expires_at"] = (_utcnow() + timedelta(seconds=RUN_SLOT_LEASE_SECONDS)).isoformat()
        try:
            store.replace_if_match("run_slot", slot_key, record)
            return True
        except ConflictError:
            continue
    raise RuntimeError(f"could not renew in-flight run slot {slot_key}")


def mark_run_slot_active(run_token: str) -> None:
    slot_key = _slot_key_for_token(run_token)
    if not slot_key:
        log.error("run_slot_activation_failed reason=invalid_token")
        return
    for _ in range(8):
        record = store.get("run_slot", slot_key)
        if (not record or record.get("token") != run_token or not record.get("expires_at")
                or _parse_utc(record["expires_at"]) <= _utcnow()):
            return  # The run can finish and release the slot before dispatch returns.
        if record.get("state") == "active":
            return
        record["state"] = "active"
        try:
            store.replace_if_match("run_slot", slot_key, record)
            return
        except ConflictError:
            continue
    log.warning("run_slot_activation_failed reason=conflict")


def release_run_slot(run_token: str) -> bool:
    slot_key = _slot_key_for_token(run_token)
    if not slot_key:
        return False
    for _ in range(8):
        record = store.get("run_slot", slot_key)
        if not record or record.get("token") != run_token:
            return False
        record.update({"token": None, "state": "released", "expires_at": None,
                       "released_at": _utcnow().isoformat()})
        try:
            store.replace_if_match("run_slot", slot_key, record)
            return True
        except ConflictError:
            continue
    raise RuntimeError(f"could not release in-flight run slot {slot_key}")


def dispatch_to_routine(claim_id: str, payload: dict) -> dict:
    token = cred.get_token("https://ai.azure.com/.default").token
    body = {"payload": {"type": "invoke_agent_responses_api", "input": json.dumps(payload)}}
    url = f"{PROJECT_ENDPOINT}/routines/{ROUTINE_NAME}:dispatch_async?api-version=v1"
    try:
        r = httpx.post(url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    except httpx.TransportError as exc:
        raise DispatchOutcomeUnknown(f"routine dispatch outcome unknown: {type(exc).__name__}") from exc
    if r.status_code >= 300:
        raise RoutineDispatchRejected(r.status_code)
    return r.json() if r.content else {}


def _run_token_active(run_token: str | None) -> bool:
    slot_key = _slot_key_for_token(run_token or "")
    if not slot_key:
        return False
    record = store.get("run_slot", slot_key)
    return bool(record and record.get("token") == run_token and record.get("expires_at")
                and _parse_utc(record["expires_at"]) > _utcnow())


def claim_dispatch(dedupe_key: str, event_id: str | None, run_token: str | None = None) -> tuple[str, str | None]:
    lease_id = uuid.uuid4().hex

    def dispatching() -> dict:
        now = datetime.now(timezone.utc)
        return {"state": "dispatching", "event_id": event_id, "lease_id": lease_id,
                "run_token": run_token,
                "at": now.isoformat(timespec="milliseconds"),
                "lease_expires_at": (now + timedelta(seconds=DISPATCH_LEASE_SECONDS)).isoformat(
                    timespec="milliseconds")}

    if store.insert("dispatch", dedupe_key, dispatching()):
        return "claimed", lease_id
    for _ in range(8):
        record = store.get("dispatch", dedupe_key)
        if record is None:
            if store.insert("dispatch", dedupe_key, dispatching()):
                return "claimed", lease_id
            continue
        if record.get("state") == "dispatched":
            return "duplicate", None
        if record.get("state") == "dispatching":
            if _run_token_active(record.get("run_token")) or not lease_expired(record, DISPATCH_LEASE_SECONDS):
                return "in_progress", None
        record.update(dispatching())
        try:
            store.replace_if_match("dispatch", dedupe_key, record)
            return "claimed", lease_id
        except ConflictError:
            continue
    raise RuntimeError(f"could not claim dispatch {dedupe_key}; retry delivery")


def update_dispatch_lease(dedupe_key: str, lease_id: str, state: str, **details) -> None:
    for _ in range(8):
        record = store.get("dispatch", dedupe_key)
        if not record or record.get("lease_id") != lease_id:
            raise RuntimeError(f"dispatch lease expired before {state}: {dedupe_key}")
        record.update({"state": state, "at": rules.now(), **details})
        if state != "dispatching":
            record.pop("lease_id", None)
            record.pop("lease_expires_at", None)
        try:
            store.replace_if_match("dispatch", dedupe_key, record)
            return
        except ConflictError:
            continue
    raise RuntimeError(f"could not update dispatch lease {dedupe_key}; retry delivery")


def release_dispatch_lease(dedupe_key: str, lease_id: str) -> None:
    for _ in range(8):
        record = store.get("dispatch", dedupe_key)
        if not record or record.get("lease_id") != lease_id:
            return
        record.update({"state": "retryable", "at": rules.now()})
        record.pop("lease_id", None)
        record.pop("lease_expires_at", None)
        try:
            store.replace_if_match("dispatch", dedupe_key, record)
            return
        except ConflictError:
            continue
    raise RuntimeError(f"could not release dispatch lease {dedupe_key}")


def begin_run(claim_id: str, kind: str, approval_id: str, attempt: int, run_token: str | None) -> bool:
    """Record the run on the claim before calling Foundry, so the watchdog and the write fence see it even if the
    dispatcher crashes after Foundry accepts. A retry starts only if the watchdog still expects it."""
    started = False

    def upd(x: dict) -> None:
        nonlocal started
        current = x.get("run") or {}
        # "dispatching" means an earlier delivery of this retry failed before Foundry accepted it; the dispatch
        # lease already serializes deliveries, so it is safe to try again.
        started = not attempt or (
            current.get("state") in ("retry_pending", "dispatching") and current.get("attempt") == attempt
            and current.get("kind") == kind and current.get("approval_id") == approval_id
            and x.get("status") in RUN_PENDING[kind])
        if started:
            x["run"] = {"kind": kind, "approval_id": approval_id, "attempt": attempt, "token": run_token,
                        "state": "dispatching", "at": _utcnow().isoformat()}

    mutate_claim(claim_id, upd)
    return started


def handle_message(body: dict, run_token: str | None = None) -> str:
    etype, data = body.get("type", ""), body.get("data") or {}
    claim_id = data.get(RECORD_ID_FIELD)
    if not claim_id:
        return "ignored:no-record"
    attempt = data.get("attempt", 0)
    if type(attempt) is not int or attempt not in (0, 1):
        return "ignored:invalid-attempt"
    claim = get_claim(claim_id)
    document_event = etype.endswith(".DocumentReceived")
    document_ids = []
    if document_event:
        if attempt:
            return "ignored:invalid-attempt"
        raw_document_ids = data.get("documentIds")
        if not isinstance(raw_document_ids, list) or not raw_document_ids or any(
                not isinstance(doc_id, str) or not re.fullmatch(r"DOC-[A-Z0-9-]{1,40}", doc_id)
                for doc_id in raw_document_ids):
            return "ignored:invalid-document-ids"
        document_ids = sorted(set(raw_document_ids))
    c = cfg()
    if c.get("kill_switch"):
        def hold(x):
            x.setdefault("status_before_hold", x.get("status"))
            x["status"] = "held"
            held = x.setdefault("held_events", [])
            event_id = body.get("id")
            if not any((event_id and item.get("id") == event_id) or
                       (item.get("type") == etype and item.get("data") == data) for item in held):
                held_event = {"id": event_id, "type": etype, "data": data}
                if attempt:
                    held_event["attempt"] = attempt
                held.append(held_event)

        mutate_claim(claim_id, hold)
        event(claim_id, "held_by_kill_switch", "dispatcher", event_type=etype)
        return "held"
    kind = ("document_received" if document_event else
            "approval_decided" if etype.endswith("ApprovalDecided") else "submitted")
    approval_id = data.get("approvalId", "")
    if document_event:
        docs_hash = hashlib.sha256("|".join(document_ids).encode()).hexdigest()[:20]
        dedupe_key = f"{claim_id}|document_received|{docs_hash}"
    else:
        # A watchdog retry is a new dispatch of the same operation, not a duplicate of the first one.
        dedupe_key = f"{claim_id}|{kind}|{approval_id}" + (f"|a{attempt}" if attempt else "")
    claim_state, lease_id = claim_dispatch(dedupe_key, body.get("id"), run_token)
    if claim_state != "claimed":
        event(claim_id, "duplicate_event_ignored" if claim_state == "duplicate" else "dispatch_already_in_progress",
              "dispatcher", event_id=body.get("id"))
        return claim_state
    if lease_id is None:
        raise RuntimeError("claimed dispatch has no lease id")
    if document_event:
        if data.get("atSubmission"):
            defer_reason = "initial_submission"
        elif DOCUMENTS_ON_ARRIVAL != "retriage":
            defer_reason = "diary"
        elif claim.get("status") != "needs_info":
            defer_reason = "human_review"
        else:
            defer_reason = ""

            def begin_retriage(x):
                nonlocal defer_reason
                if x.get("status") == "needs_info":
                    x["status"] = "triaging"
                else:
                    defer_reason = "human_review"

            mutate_claim(claim_id, begin_retriage)
        if defer_reason:
            update_dispatch_lease(dedupe_key, lease_id, "dispatched", event_id=body.get("id"),
                                  outcome=defer_reason)
            event(claim_id, "document_received_deferred", "dispatcher", doc_ids=document_ids, reason=defer_reason)
            return defer_reason
    t0 = time.time()
    accepted = False
    try:
        if not begin_run(claim_id, kind, approval_id, attempt, run_token):
            update_dispatch_lease(dedupe_key, lease_id, "ignored")
            event(claim_id, "stale_retry_ignored", "dispatcher", event_id=body.get("id"), kind=kind, attempt=attempt)
            return "stale_retry"
        payload = {RECORD_ID_FIELD: claim_id, "event": kind,
                   **({"approvalId": data["approvalId"]} if data.get("approvalId") else {}),
                   **({"attempt": attempt} if attempt else {}),
                   **({"documentIds": document_ids, "eventId": body.get("id")} if document_event else {}),
                   **({"_dispatch_run_token": run_token} if run_token else {})}
        resp = dispatch_to_routine(claim_id, payload)
        accepted = True
        ms = int((time.time() - t0) * 1000)
        update_dispatch_lease(dedupe_key, lease_id, "dispatched", event_id=body.get("id"),
                              routine_response=resp, run_token=run_token)

        def upd(x):
            x["timings"]["dispatched_at"] = x["timings"].get("dispatched_at") or rules.now()
            if kind == "submitted" and x["status"] in ("new", "held"):
                x["status"] = "dispatched"
            run = x.get("run") or {}
            if run.get("token") == run_token and run.get("state") == "dispatching":
                run.update(state="accepted", accepted_at=_utcnow().isoformat())
            x.setdefault("dispatches", []).append({"kind": kind, "at": rules.now(), "routine": ROUTINE_NAME,
                                                   "dispatch": {k: resp.get(k) for k in ("id", "dispatch_id", "status", "run_id") if k in resp}})
        mutate_claim(claim_id, upd)
        event(claim_id, "dispatched", "dispatcher", routine=ROUTINE_NAME, kind=kind, dispatch_ms=ms,
              response={k: v for k, v in resp.items() if isinstance(v, (str, int, float, bool))})
        worker_state["dispatched"] += 1
        if run_token:
            try:
                mark_run_slot_active(run_token)
            except AzureError as exc:
                log.warning("run_slot_activation_failed error_type=%s", type(exc).__name__)
        return "dispatched"
    except Exception as exc:
        if accepted:
            raise RoutineAcceptedError("routine accepted the run but dispatch bookkeeping failed") from exc
        try:
            release_dispatch_lease(dedupe_key, lease_id)
        except Exception as release_error:
            log.error("dispatch_lease_release_failed error_type=%s", type(release_error).__name__)
        raise


def sample_queue_age(rx) -> None:
    """Record the age of the oldest browsable queue message, including while dispatch is paused at the cap.

    Peek also returns messages locked by a receiver, so this approximates backlog age rather than measuring it exactly.
    """
    try:
        # A sequence number of 0 continues from the last peek; 1 restarts at the oldest message.
        oldest = rx.peek_messages(max_message_count=1, sequence_number=1, timeout=QUEUE_SAMPLE_TIMEOUT_SECONDS)
    except Exception as exc:
        worker_state["queue"] = {"sampled_at": _utcnow().isoformat(), "error": type(exc).__name__}
        return
    age = 0.0
    if oldest and oldest[0].enqueued_time_utc:
        enqueued = oldest[0].enqueued_time_utc
        enqueued = enqueued if enqueued.tzinfo else enqueued.replace(tzinfo=timezone.utc)
        age = max(0.0, (_utcnow() - enqueued).total_seconds())
    worker_state["queue"] = {"sampled_at": _utcnow().isoformat(), "oldest_message_age_s": round(age, 1),
                             "empty": not oldest}


def queue_sampler_loop() -> None:
    while True:
        try:
            with ServiceBusClient(SB_NAMESPACE, credential=cred) as sb, \
                    sb.get_queue_receiver(SB_QUEUE, prefetch_count=0) as rx:
                while True:
                    sample_queue_age(rx)
                    time.sleep(QUEUE_SAMPLE_SECONDS)
        except Exception as exc:
            worker_state["queue"] = {"sampled_at": _utcnow().isoformat(), "error": type(exc).__name__}
            log.error("queue_sampler_failed retry_seconds=10 error_type=%s", type(exc).__name__)
            time.sleep(10)


def dispatcher_loop():
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(MAX_CONCURRENT_DISPATCH)
    paused_since = None
    while True:
        try:
            with ServiceBusClient(SB_NAMESPACE, credential=cred) as sb, sb.get_queue_receiver(SB_QUEUE, prefetch_count=0) as rx:
                worker_state["dispatcher"] = "running"
                while True:
                    tokens = reserve_run_slots(MAX_CONCURRENT_DISPATCH)
                    _, cooldown_s = model_cooldown_state()
                    if paused_since is not None and cooldown_s <= 0:
                        elapsed = max(0.0, (_utcnow() - paused_since).total_seconds())
                        log.info("dispatcher resumed after model cooldown (%.1fs)", elapsed)
                        paused_since = None
                    if cooldown_s > 0:
                        for token in tokens:
                            release_run_slot(token)
                        if paused_since is None:
                            paused_since = _utcnow()
                            log.warning("dispatcher paused for model cooldown (%.1fs remaining)", cooldown_s)
                        time.sleep(min(cooldown_s, 5))
                        continue
                    if not tokens:
                        time.sleep(1)
                        continue
                    try:
                        msgs = rx.receive_messages(max_message_count=len(tokens), max_wait_time=5)
                    except Exception:
                        for token in tokens:
                            release_run_slot(token)
                        raise
                    for token in tokens[len(msgs):]:
                        release_run_slot(token)

                    def work(m, run_token):
                        dispatch_accepted = False
                        try:
                            body = json.loads(b"".join(m.body))
                            outcome = handle_message(body, run_token)
                            dispatch_accepted = outcome == "dispatched"
                            log.info("dispatch_message outcome=%s", outcome)
                            if outcome != "dispatched":
                                release_run_slot(run_token)
                            rx.complete_message(m)
                        except Exception as exc:  # abandon -> redelivery -> DLQ after maxDeliveryCount
                            code, status = dispatch_failure(exc)
                            diagnostic = f"{code} (HTTP {status})" if status is not None else code
                            worker_state["last_dispatch_error"] = f"{rules.now()} {diagnostic}"
                            log.error("dispatch_failed error_code=%s http_status=%s delivery_count=%s error_type=%s",
                                      code, status, m.delivery_count, type(exc).__name__)
                            if isinstance(exc, RoutineAcceptedError):
                                rx.complete_message(m)
                            else:
                                try:
                                    data = json.loads(b"".join(m.body)).get("data") or {}
                                    if active_record_id(data.get(RECORD_ID_FIELD)):
                                        event(data[RECORD_ID_FIELD], "dispatch_failed", "dispatcher",
                                              delivery_count=m.delivery_count, error_code=code, http_status=status)
                                except Exception as event_error:
                                    log.error("dispatch_failure_event_write_failed error_type=%s", type(event_error).__name__)
                                if not dispatch_accepted and not isinstance(exc, DispatchOutcomeUnknown):
                                    release_run_slot(run_token)
                                rx.abandon_message(m)
                    list(pool.map(work, msgs, tokens))
        except Exception as exc:
            worker_state["dispatcher"] = "error"
            log.error("dispatcher_loop_failed retry_seconds=10 error_type=%s", type(exc).__name__)
            time.sleep(10)


def sweeper_loop():
    worker_state["sweeper"] = "running"
    while True:
        try:
            c = cfg()
            limit = float(c.get("sla_minutes", 10)) * 60
            for cl in all_claims():
                sweep_claim(cl, limit)
        except Exception as exc:
            log.error("sweeper_failed error_type=%s", type(exc).__name__)
        time.sleep(30)


def routed_partial_state(claim: dict) -> tuple[list[str], list[dict], bool]:
    """Return missing artifacts, related tickets, and whether a human has already touched this record."""
    claim_id = claim["id"]
    triage = claim.get("triage") or {}
    route = triage.get("route")
    ticket_ids = {triage.get("ticket_id")} if triage.get("ticket_id") else set()
    if route in rules.QUEUES:
        ticket_ids.add(f"TKT-{claim_id[4:]}-{route[:4].upper()}")
    tickets = [ticket for ticket_id in ticket_ids if (ticket := store.get("ticket", ticket_id))
               and ticket.get("claim_id") == claim_id]
    human_touched = bool(
        claim.get("resolution")
        or claim.get("qa")
        or triage.get("human_final_route")
        or triage.get("human_feedback_at")
        or any(ticket.get("feedback") for ticket in tickets)
    )
    matching_tickets = [ticket for ticket in tickets if route and ticket.get("route") == route]
    missing = []
    if route not in rules.QUEUES:
        missing.append("route")
    if not matching_tickets:
        missing.append("ticket")
    if not claim.get("decisions"):
        missing.append("decision")
    return missing, tickets, human_touched


def reconcile_routed_partial(claim: dict, limit_s: float) -> bool:
    """Escalate a stale routed partial to a human without inferring a route or creating a decision."""
    claim_id = claim["id"]
    recovered = False
    fenced_token = None

    def update(current: dict) -> None:
        nonlocal recovered, fenced_token
        recovered = False
        if current.get("status") != "routed":
            return
        timings = current.get("timings") or {}
        since = timings.get("routed_at") or timings.get("submitted_at")
        if not since:
            return
        routed_at = datetime.fromisoformat(since)
        if routed_at.tzinfo is None:
            routed_at = routed_at.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - routed_at).total_seconds()
        if age <= limit_s:
            return
        missing, tickets, human_touched = routed_partial_state(current)
        if human_touched or not missing:
            return
        recovery_id = f"{claim_id}:recovered_partial:{since}"
        if any(item.get("id") == recovery_id for item in current.get("recovery_events", [])):
            return
        ts = rules.now()
        recovery = {
            "id": recovery_id,
            "ts": ts,
            "kind": "recovered_partial",
            "actor": "sweeper",
            "detail": {
                "previous_status": "routed",
                "route": (current.get("triage") or {}).get("route"),
                "missing_artifacts": missing,
                "ticket_ids": [ticket["id"] for ticket in tickets],
                "action": "escalated_to_human",
            },
        }
        current["status"] = "human_triage"
        current["sla_breach"] = True
        fenced_token = fence_run(current)
        current.setdefault("timings", {})["recovered_partial_at"] = ts
        # Persist recovery evidence with the guarded status change, avoiding a cross-partition audit-write gap.
        current.setdefault("recovery_events", []).append(recovery)
        recovered = True

    mutate_claim(claim_id, update)
    if recovered and fenced_token:
        release_run_slot(fenced_token)
    return recovered


def run_failure(run: dict) -> str | None:
    """Why the claim's current run counts as failed, or None while it can still finish."""
    state = run.get("state")
    if state not in ("dispatching", "accepted", "retry_pending"):
        return None
    # The agent released its slot or stopped renewing it, so its run has ended without a terminal outcome.
    if state == "accepted" and run.get("token") and not _run_token_active(run["token"]):
        return "run_ended"
    since = run.get("accepted_at") if state == "accepted" else run.get("at")
    if since and (_utcnow() - _parse_utc(since)).total_seconds() >= AGENT_RUN_TIMEOUT_SECONDS:
        return "timed_out"
    return None


def watch_run(claim: dict, limit_s: float) -> bool:
    """Retry once, or escalate to a human, a dispatched run that ended or timed out before a terminal outcome."""
    claim_id, run = claim["id"], claim.get("run") or {}
    if claim.get("status") not in RUN_PENDING.get(run.get("kind"), ()):
        return False
    reason = run_failure(run)
    if not reason:
        return False
    action = None

    def update(current: dict) -> None:
        nonlocal action
        action = None
        # Only act on the run that was judged; a human, the agent or another sweeper may have moved on.
        if current.get("run") != run or current.get("status") not in RUN_PENDING[run["kind"]]:
            return
        timings = current.get("timings") or {}
        since = timings.get("submitted_at" if run["kind"] == "submitted" else "approval_decided_at")
        within_sla = bool(since) and (_utcnow() - _parse_utc(since)).total_seconds() < limit_s
        # The watchdog can only reconstruct Submitted and ApprovalDecided events from a run record.
        retry = (run["kind"] != "document_received" and AGENT_RUN_RETRY and run.get("attempt", 0) == 0
                 and within_sla and not cfg().get("kill_switch"))
        action = "run_redispatched" if retry else "run_watchdog_escalated"
        if retry:
            current["run"] = {**run, "attempt": 1, "state": "retry_pending", "token": None,
                              "at": _utcnow().isoformat()}
        else:
            current["status"] = "human_triage"
            current["run"] = {**run, "state": "escalated", "token": None}
        # Persist the audit evidence with the guarded transition, like reconcile_routed_partial.
        current.setdefault("recovery_events", []).append({
            "id": f"{claim_id}:{action}:{run['kind']}:{run.get('attempt', 0)}:{run.get('at')}",
            "ts": rules.now(), "kind": action, "actor": "sweeper",
            "detail": {"event": run["kind"], "attempt": run.get("attempt", 0), "reason": reason},
        })

    mutate_claim(claim_id, update)
    if not action:
        return False
    if run.get("token"):
        release_run_slot(run["token"])  # its writes are now fenced, so the slot can admit other work
    if action == "run_redispatched":
        suffix = "Submitted" if run["kind"] == "submitted" else "ApprovalDecided"
        extra = {"approvalId": run["approval_id"]} if run.get("approval_id") else {}
        try:
            publish(f"{EVENT_PREFIX}.{suffix}", claim_id, attempt=1, **extra)
        except Exception as exc:  # the pending retry times out and escalates on a later pass
            log.error("run_redispatch_publish_failed error_type=%s", type(exc).__name__)
    return True


def sweep_claim(claim: dict, limit_s: float) -> bool:
    if claim.get("history_only"):
        return False
    if watch_run(claim, limit_s):
        return True
    claim_id = claim["id"]
    status = claim.get("status")
    if status in ACTIVE:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(claim["timings"]["submitted_at"])).total_seconds()
        if age <= limit_s:
            return False
        previous = status
        moved = False
        fenced_token = None

        def escalate(current: dict) -> None:
            nonlocal moved, fenced_token
            moved = current.get("status") in ACTIVE
            if moved:
                current.update(status="human_triage", sla_breach=True)
                fenced_token = fence_run(current)

        mutate_claim(claim_id, escalate)
        if not moved:
            return False
        if fenced_token:
            release_run_slot(fenced_token)
        event(claim_id, "sla_sweeper_to_human", "sweeper", previous_status=previous, age_s=int(age))
        return True

    if status == "routed" and reconcile_routed_partial(claim, limit_s):
        return True

    if not follow_up_overdue(claim, limit_s):
        return False
    follow_up = claim.get("follow_up") or {}
    reason = "reminder_overdue" if follow_up.get("due_at") else "missing_follow_up_diary"
    moved = False
    fenced_token = None

    def escalate(current: dict) -> None:
        nonlocal moved, fenced_token
        moved = current.get("status") == "needs_info" and follow_up_overdue(current, limit_s)
        if moved:
            current.update(status="human_triage", sla_breach=True)
            fenced_token = fence_run(current)

    mutate_claim(claim_id, escalate)
    if not moved:
        return False
    if fenced_token:
        release_run_slot(fenced_token)
    event(claim_id, "follow_up_overdue_to_human", "sweeper", round=follow_up.get("round"),
          due_at=follow_up.get("due_at"), reason=reason)
    return True


@asynccontextmanager
async def lifespan(_app):
    global store, eg
    store = make_store(TABLE_ENDPOINT, cred)
    cfg()
    if EG_ENDPOINT:
        eg = EventGridPublisherClient(EG_ENDPOINT, cred)
    if WORKERS_ENABLED and SB_NAMESPACE:
        threading.Thread(target=queue_sampler_loop, daemon=True).start()
        threading.Thread(target=dispatcher_loop, daemon=True).start()
        threading.Thread(target=sweeper_loop, daemon=True).start()
    yield


app = FastAPI(title="Triage system-of-record API (simulated claims system)", version=VERSION, lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, _exc: RequestValidationError):
    return JSONResponse({"detail": "INVALID_REQUEST"}, status_code=422)


@app.middleware("http")
async def audit_trace(request: Request, call_next):
    """Record a server span for every claim call that carries a W3C traceparent (i.e. agent calls)."""
    tp = TRACEPARENT.match(request.headers.get("traceparent", ""))
    m = CLAIM_PATH.match(request.url.path)
    if not tp or not m or m.group(2) == "/trace":
        return await call_next(request)
    raw_in = await request.body()
    t0 = time.time()
    resp = await call_next(request)
    raw_out = b"".join([chunk async for chunk in resp.body_iterator])
    t1 = time.time()
    p = getattr(request.state, "principal", None)
    try:
        body_in = json.loads(raw_in) if raw_in else None
    except ValueError:
        body_in = raw_in.decode(errors="replace")
    try:
        body_out = json.loads(raw_out) if raw_out else None
    except ValueError:
        body_out = raw_out.decode(errors="replace")
    route = m.group(2) or ""
    route_template = f"{RECORD_PATH}/{{id}}{route}"
    span = {
        "trace_id": tp.group(1), "span_id": uuid.uuid4().hex[:16], "parent_span_id": tp.group(2),
        "name": f"record-api {request.method} {route_template}", "kind": "server", "service": "record-api",
        "start_ms": int(t0 * 1000), "end_ms": int(t1 * 1000), "duration_ms": int((t1 - t0) * 1000),
        "status": "ok" if resp.status_code < 400 else "error",
        "attributes": {
            "http.request.method": request.method, "http.route": route_template,
            "http.response.status_code": resp.status_code, "triage.record_id": m.group(1),
            "enduser.id": p.oid if p else None, "enduser.name": p.name if p else None,
            "enduser.kind": p.kind if p else None, "enduser.roles": p.roles if p else None,
            "idempotency.key": request.headers.get("idempotency-key"),
            "idempotency.replay": resp.headers.get("idempotent-replay") == "true",
            "service.version": VERSION,
        },
        "enforcement": getattr(request.state, "enforcement", None),
        "input": body_in, "output": body_out,
    }
    try:
        await run_in_threadpool(save_span, m.group(1), span)
    except Exception as exc:
        log.error("span_save_failed trace_id=%s error_type=%s", tp.group(1), type(exc).__name__)
    headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
    return Response(content=raw_out, status_code=resp.status_code, headers=headers, media_type=resp.media_type)


@app.middleware("http")
async def report_unexpected_error(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception as exc:
        # Do not let the ASGI server log the raw exception and its chained messages.
        error_id = uuid.uuid4().hex
        log.error("record_api_failed error_id=%s error_type=%s", error_id, type(exc).__name__)
        return JSONResponse({"detail": "INTERNAL_ERROR", "error_id": error_id}, status_code=500)


# ---------------------------------------------------------------- read
@app.get("/healthz")
def healthz():
    return {"ok": True, "version": VERSION, "workers": worker_state, "demo_load": True, "record_path": RECORD_PATH}


@app.post("/dispatch-runs/{run_token}/heartbeat")
def dispatch_run_heartbeat(run_token: str, p: Principal = Depends(require(ROLES["route"]))):
    if not renew_run_slot(run_token):
        raise HTTPException(409, "dispatch run lease is expired or no longer owned")
    return {"renewed": True}


@app.post("/dispatch-runs/{run_token}/complete")
def dispatch_run_complete(run_token: str, p: Principal = Depends(require(ROLES["route"]))):
    return {"released": release_run_slot(run_token)}


@app.post("/dispatch-runs/{run_token}/throttle")
def dispatch_run_throttle(run_token: str, body: ModelThrottleIn,
                          p: Principal = Depends(require(ROLES["route"]))):
    if not _run_token_active(run_token):
        raise HTTPException(409, "dispatch run lease is expired or no longer owned")
    cooldown = record_model_throttle(body.retry_after_seconds)
    return {"cooldown_until": cooldown["until"], "throttle_events": cooldown["throttle_events"]}


@app.get("/whoami")
def whoami(p: Principal = Depends(authenticate)):
    return p.__dict__


@app.get(RECORD_PATH)
def list_claims(p: Principal = Depends(require(ROLES["read"])),
                demo_batch_id: str | None = Query(None, pattern=r"^[0-9a-f]{32}$")):
    out = []
    for c in all_claims():
        if c.get("history_only") or (demo_batch_id is not None and c.get("demo_batch_id") != demo_batch_id):
            continue
        summary = record_summary(c)
        if demo_batch_id is not None:
            # The demo reviewer needs to know when initial triage completed and which approval to read.
            summary["decisions"] = [{"event": "submitted"}] if any(
                d.get("event") == "submitted" for d in c.get("decisions") or ()) else []
            summary["approvals"] = c.get("approvals", [])
        out.append(summary)
    return sorted(out, key=lambda c: c["timings"]["submitted_at"], reverse=True)


@app.get(f"{RECORD_PATH}/{{claim_id}}")
def claim_detail(claim_id: str, p: Principal = Depends(require(ROLES["read"]))):
    record = get_claim(claim_id)
    c = case_view(public_record(record), p)
    c["events"] = [audit_event_view(e, p) for e in store.query(f"ev|{claim_id}")]
    c["mode"] = mode_for(c)
    if EVIDENCE and p.has(PERSONAL_ROLE):
        c["evidence_status"] = evidence_contract.status(record, EVIDENCE)
    return c


@app.get(f"{RECORD_PATH}/{{claim_id}}/context")
def claim_context(claim_id: str, request: Request, p: Principal = Depends(require(ROLES["read"]))):
    """Everything the agent needs, nothing it shouldn't see (no thresholds, no QA sampling, no other claimants' data)."""
    c = get_claim(claim_id)
    policy = store.get("policy", c["policy_id"])
    claims = all_claims()
    flags = rules.rule_flags(c, policy, claims)
    prior = [{"id": x["id"], **history_view(x)}
             for x in claims if x["id"] != c["id"] and x.get("claimant", {}).get("id") == c.get("claimant", {}).get("id")]
    approvals = [approval_view(a, p) for a in store.query("approval") if a["claim_id"] == claim_id]
    if p.kind == "agent" and c["status"] in ("new", "held", "dispatched"):
        run_token = request.headers.get(RUN_TOKEN_HEADER)

        def upd(x):
            # Re-check inside the guarded write: an escalation or a newer run may have landed since the read.
            if x["status"] not in ("new", "held", "dispatched"):
                return
            try:
                require_current_run(x, "context", run_token, p)
            except StateConflict:
                return
            x["status"] = "triaging"
            x["timings"]["agent_started_at"] = x["timings"].get("agent_started_at") or rules.now()
        c = mutate_claim(claim_id, upd)
    view = case_view(
        {k: v for k, v in strip(c).items()
         if k not in ("qa", "dispatches", "feedback", "synthetic", "demo_batch_id", "run", "evidence")}, p)
    result = {RECORD_CONTEXT_KEY: view, REFERENCE_CONTEXT_KEY: reference_view(strip(policy) if policy else None, p),
              "prior_records": prior, "rule_flags": {k: v for k, v in flags.items() if k != "amount"},
              "mode": mode_for(c), "approvals": approvals, "routes": rules.QUEUES}
    if p.has(PERSONAL_ROLE):
        if EVIDENCE:
            result["evidence"] = evidence_contract.status(c, EVIDENCE)
    else:
        # History entries and scenario rule flags can nest customer-supplied values under arbitrary labels.
        result["prior_records"] = [{"id": x["id"]} for x in prior]
        result["rule_flags"] = {key: flags[key] for key in getattr(rules, "EVAL_RULE_FLAGS", ())
                                if type(flags.get(key)) is bool}
    return result


# ---------------------------------------------------------------- intake (LOB front-end / demo)
@app.post(REFERENCE_PATH)
def upsert_policy(body: PolicyIn, p: Principal = Depends(require(ROLES["admin"]))):
    reference = body.model_dump()
    for key, value in getattr(rules, "REFERENCE_DEFAULTS", {}).items():
        reference.setdefault(key, copy.deepcopy(value))
    store.put("policy", body.id, reference)
    return reference


@app.post(RECORD_PATH, status_code=201)
def submit_claim(body: ClaimIn, p: Principal = Depends(require(ROLES["submit"]))):
    if body.history_only and not p.has(ROLES["admin"]):
        raise HTTPException(403, f"history_only requires {ROLES['admin']}")
    if body.demo_batch_id and not body.synthetic:
        raise HTTPException(422, "demo_batch_id requires a synthetic record")
    cid = f"{RECORD_PREFIX}-{uuid.uuid4().hex[:6].upper()}"
    entries, _ = evidence_entries(body.evidence, p.name)
    claim = {"id": cid, "lob": body.lob, "policy_id": body.policy_id, "claimant": body.claimant, "loss": body.loss,
             "scenario": body.scenario, "history_only": body.history_only,
             "synthetic": body.synthetic, "demo_batch_id": body.demo_batch_id,
             "status": "closed" if body.history_only else "new",
             "timings": {"submitted_at": rules.now()}, "triage": {}, "decisions": [], "approvals": []}
    attach_evidence(claim, entries)
    store.insert("claim", cid, claim)
    if not body.history_only:
        event(cid, "submitted", p, scenario=body.scenario, lob=body.lob, synthetic=body.synthetic,
              demo_batch_id=body.demo_batch_id)
        if entries:
            event(cid, "evidence_received", p, documents=evidence_event_detail(entries))
        eid = publish(f"{EVENT_PREFIX}.Submitted", cid)
        event(cid, "event_published", API_ACTOR, type=f"{EVENT_PREFIX}.Submitted", event_id=eid)
        for entry in entries:
            publish_document_received(cid, entry["doc_id"], at_submission=True)
    return claim


@app.post(f"{RECORD_PATH}/{{claim_id}}/republish")
def republish(claim_id: str, count: int = 1, p: Principal = Depends(require(ROLES["admin"]))):
    get_claim(claim_id)
    ids = [publish(f"{EVENT_PREFIX}.Submitted", claim_id, duplicate=True) for _ in range(min(count, 5))]
    event(claim_id, "event_republished", p, count=len(ids))
    return {"event_ids": ids}


# ---------------------------------------------------------------- agent actions (propose -> enforce)
@app.post(f"{RECORD_PATH}/{{claim_id}}/events")
def agent_event(claim_id: str, body: AgentEventIn, request: Request,
                p: Principal = Depends(require(ROLES["route"]))):
    try:
        require_current_run(get_claim(claim_id), "event", request.headers.get(RUN_TOKEN_HEADER), p)
    except StateConflict as exc:
        raise HTTPException(409, "dispatch run is no longer current") from exc
    if body.kind == "agent_started":
        def update(x):
            require_current_run(x, "event", request.headers.get(RUN_TOKEN_HEADER), p)
            x.setdefault("agent_runs", []).append(body.detail)
        try:
            mutate_claim(claim_id, update)
        except StateConflict as exc:
            raise HTTPException(409, "dispatch run is no longer current") from exc
    return audit_event_view(event(claim_id, body.kind, p, **body.detail), p)


@app.post(f"{RECORD_PATH}/{{claim_id}}/route")
def route_claim(claim_id: str, body: RouteIn, request: Request, idempotency_key: str | None = Header(None),
                p: Principal = Depends(require(ROLES["route"]))):
    def do():
        c = get_claim(claim_id)
        human_approved = c["status"] == "approval_decided" and any(
            a["claim_id"] == claim_id and a["status"] == "approved"
            and a.get("decided_route", a["proposed_route"]) == body.route
            for a in store.query("approval"))
        flags = rules.rule_flags(c, store.get("policy", c["policy_id"]), all_claims())
        problems = [] if human_approved else rules.route_check(body.route, flags)
        if body.route in rules.APPROVAL_ROUTES and mode_for(c) == "agent_driven" and not human_approved:
            problems.append("APPROVAL_REQUIRED")
        if cfg().get("kill_switch"):
            problems.append("KILL_SWITCH_ON")
        note_enforcement(request, action="route", requested_route=body.route, mode=mode_for(c),
                         rule_flags={k: v for k, v in flags.items()}, violations=problems,
                         verdict="rejected" if problems else "accepted")
        if problems:
            event(claim_id, "rejected_by_api", API_ACTOR, action="route", route=body.route, reasons=problems)
            return 403, {"accepted": False, "reasons": problems}

        def upd(x):
            require_current_run(x, "route", request.headers.get(RUN_TOKEN_HEADER), p)
            require_claim_status(x, "route", {"triaging", "needs_info", "approval_decided"})
            x["triage"].update(route=body.route, queue=rules.QUEUES[body.route], confidence=body.confidence,
                               rationale=body.rationale, routed_by=p.name)
            now = rules.now()
            x["status"] = "needs_info" if body.route == "needs_info" else "routed"
            x["timings"]["routed_at"] = now
            if body.route == "needs_info":
                x["timings"]["needs_info_at"] = now
                x.pop("follow_up", None)
            else:
                x["timings"].pop("needs_info_at", None)
                x.pop("follow_up", None)
        try:
            mutate_claim(claim_id, upd)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        event(claim_id, "routed", p, route=body.route, queue=rules.QUEUES[body.route], confidence=body.confidence)
        return 200, {"accepted": True, "queue": rules.QUEUES[body.route]}
    return idempotent(claim_id, idempotency_key, p, do)


@app.post(f"{RECORD_PATH}/{{claim_id}}/tickets")
def create_ticket(claim_id: str, body: TicketIn, request: Request, idempotency_key: str | None = Header(None),
                  p: Principal = Depends(require(ROLES["ticket_write"]))):
    def do():
        if blocked := kill_switch_rejection(claim_id, "ticket"):
            return blocked
        c = get_claim(claim_id)
        try:
            require_current_run(c, "ticket", request.headers.get(RUN_TOKEN_HEADER), p)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        if body.route not in rules.QUEUES:
            return 400, {"error": "UNKNOWN_QUEUE"}
        tid = f"TKT-{claim_id[4:]}-{body.route[:4].upper()}"
        check = brief_findings(c, body.brief)
        ticket = {"id": tid, "claim_id": claim_id, "route": body.route, "queue": rules.QUEUES[body.route],
                  "priority": body.priority, "brief": body.brief, "brief_check": check, "created_by": p.name,
                  "created_at": rules.now(), "status": "open", "ai_generated": True, "lob": c["lob"]}
        if not store.insert("ticket", tid, ticket):  # unique per (claim, route)
            existing = store.get("ticket", tid)
            if existing is None:
                raise RuntimeError(f"ticket disappeared after duplicate insert: {tid}")
            if existing.get("status") == "open" and not existing.get("feedback") and any(
                    existing.get(field) != ticket[field] for field in ("priority", "brief", "brief_check")):
                existing.update(priority=body.priority, brief=body.brief, brief_check=check,
                                updated_by=p.name, updated_at=rules.now())
                store.put("ticket", tid, existing)
                event(claim_id, "ticket_updated", p, ticket_id=tid, queue=ticket["queue"],
                      priority=body.priority, reason="triage_refresh")
                if not check["ok"]:
                    event(claim_id, "brief_flagged_by_api", API_ACTOR, action="ticket", ticket_id=tid,
                          reasons=check["problems"])
            return 200, strip(existing)

        def upd(x):
            require_current_run(x, "ticket", request.headers.get(RUN_TOKEN_HEADER), p)
            x["triage"]["ticket_id"] = tid
            x["timings"].setdefault("ticket_at", ticket["created_at"])
        try:
            mutate_claim(claim_id, upd)
        except StateConflict as exc:
            store.delete("ticket", tid)
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        event(claim_id, "ticket_created", p, ticket_id=tid, queue=ticket["queue"], priority=body.priority)
        if not check["ok"]:
            event(claim_id, "brief_flagged_by_api", API_ACTOR, action="ticket", ticket_id=tid, reasons=check["problems"])
        return 201, ticket
    return idempotent(claim_id, idempotency_key, p, do)


@app.post(f"{RECORD_PATH}/{{claim_id}}/follow-ups", status_code=201)
def schedule_follow_up(claim_id: str, body: FollowUpIn, request: Request, idempotency_key: str | None = Header(None),
                       p: Principal = Depends(require(ROLES["route"]))):
    """Record an information request and the next diary date. Only a needs_info claim can be on diary."""
    def do():
        if blocked := kill_switch_rejection(claim_id, "follow_up"):
            return blocked
        c = get_claim(claim_id)
        try:
            require_current_run(c, "follow_up", request.headers.get(RUN_TOKEN_HEADER), p)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        if c["status"] != "needs_info":
            event(claim_id, "rejected_by_api", API_ACTOR, action="follow_up", reasons=["NOT_NEEDS_INFO"])
            return 409, {"accepted": False, "reasons": ["NOT_NEEDS_INFO"], "status": c["status"]}
        if not 1 <= body.minutes <= 43200:
            return 400, {"accepted": False, "reasons": ["MINUTES_OUT_OF_RANGE"]}
        due = (datetime.now(timezone.utc) + timedelta(minutes=body.minutes)).isoformat(timespec="milliseconds")
        diary = {"round": body.round, "max_requests": body.max_requests, "minutes": body.minutes, "due_at": due,
                 "missing": body.missing, "routine": body.reminder.get("routine"),
                 "scheduled": bool(body.reminder.get("scheduled")), "set_by": p.name, "set_at": rules.now()}
        def update(x):
            require_current_run(x, "follow_up", request.headers.get(RUN_TOKEN_HEADER), p)
            x.update(follow_up=diary)
        try:
            mutate_claim(claim_id, update)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        event(claim_id, "info_request_sent", p, round=body.round, missing=body.missing, message=body.message)
        event(claim_id, "follow_up_scheduled", p, round=body.round, due_at=due, reminder=body.reminder)
        return 201, {"accepted": True, **diary}
    return idempotent(claim_id, idempotency_key, p, do)


@app.post(f"{RECORD_PATH}/{{claim_id}}/documents")
async def add_documents(claim_id: str, request: Request, p: Principal = Depends(require(ROLES["submit"]))):
    """Accept legacy detail updates, metadata-only evidence, or one uploaded evidence file."""
    c = get_claim(claim_id)
    if c["status"] == "closed":
        raise HTTPException(409, "claim is closed")
    upload: tuple[EvidenceDocIn, bytes, str] | None = None
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form(max_files=1, max_fields=16)
        file = form.get("file")
        if not isinstance(file, StarletteUploadFile):
            raise HTTPException(422, "multipart documents require a file field")
        mime_type = file.content_type or ""
        if mime_type not in {"application/pdf", "image/jpeg", "image/png"}:
            await file.close()
            raise HTTPException(415, "evidence files must be PDF, JPEG or PNG")
        raw_fields = form.get("fields", "{}")
        try:
            extracted_fields = json.loads(raw_fields)
        except (json.JSONDecodeError, TypeError) as exc:
            await file.close()
            raise HTTPException(422, "fields must be a JSON object") from exc
        if not isinstance(extracted_fields, dict):
            await file.close()
            raise HTTPException(422, "fields must be a JSON object")
        content = await file.read(MAX_EVIDENCE_BYTES + 1)
        await file.close()
        if not content:
            raise HTTPException(422, "evidence file is empty")
        if len(content) > MAX_EVIDENCE_BYTES:
            raise HTTPException(413, f"evidence file exceeds {MAX_EVIDENCE_BYTES} bytes")
        signatures = {
            "application/pdf": content.startswith(b"%PDF-"),
            "image/jpeg": content.startswith(b"\xff\xd8\xff"),
            "image/png": content.startswith(b"\x89PNG\r\n\x1a\n"),
        }
        if not signatures[mime_type]:
            raise HTTPException(415, "file content does not match its declared type")
        doc_id = form.get("doc_id") or f"DOC-{uuid.uuid4().hex[:6].upper()}"
        doc = EvidenceDocIn.model_validate({
            "doc_type": form.get("doc_type"),
            "doc_id": doc_id,
            "content_type": mime_type,
            "pages": form.get("pages") or None,
            "analyzer": form.get("analyzer") or None,
            "fields": extracted_fields,
            "sha256": hashlib.sha256(content).hexdigest(),
        })
        documents = [doc]
        upload = (doc, content, mime_type)
        fields = {}
    elif content_type.startswith("application/json"):
        try:
            body = DocumentsIn.model_validate(await request.json())
        except ValueError as exc:
            raise HTTPException(422, "invalid document request") from exc
        fields = {"date": body.loss_date, "description": body.description, "photos": body.photos,
                  "estimate_amount": body.estimate_amount}
        documents = body.documents
    else:
        raise HTTPException(415, "send JSON metadata or a multipart file upload")
    fields = {k: v for k, v in fields.items() if v is not None}
    if not fields and not documents:
        raise HTTPException(400, "nothing to add")
    if fields and c["status"] != "needs_info":
        raise HTTPException(409, f"claim is {c['status']}, not needs_info")
    evidence_entries(documents, p.name)  # validate before any write
    added: list[dict] = []
    duplicates: list[str] = []
    attached: list[str] = []
    blob_path = None
    blob_created = False
    # A file for a doc_id declared earlier without one (for example at intake) attaches to that entry: its declared
    # metadata stays, the bytes and their hash are added, and no second DocumentReceived is published.
    fulfil = False
    if upload:
        doc, content, mime_type = upload
        prior = next((entry for entry in c.get("evidence", []) if entry["doc_id"] == doc.doc_id), None)
        if prior and prior.get("blob") and prior.get("sha256") != doc.sha256:
            raise HTTPException(409, "doc_id already exists with different file content")
        if prior and not prior.get("blob"):
            if prior["doc_type"] != doc.doc_type:
                raise HTTPException(409, "doc_id was declared with a different doc_type")
            fulfil = True
        if not (prior and prior.get("blob")):
            blob_path = f"{claim_id}/{doc.doc_id}/{uuid.uuid4().hex}"
            try:
                blob_created = evidence_blobs.put(blob_path, content, mime_type, doc.sha256)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    try:
        def upd(x):
            if fulfil:
                doc = upload[0]
                entry = next((e for e in x.get("evidence", []) if e["doc_id"] == doc.doc_id), None)
                if entry is None or entry["doc_type"] != doc.doc_type:
                    raise HTTPException(409, "declared document changed during upload")
                if entry.get("blob"):
                    if entry.get("sha256") != doc.sha256:
                        raise HTTPException(409, "doc_id already exists with different file content")
                    attached.clear()
                    return
                entry.update(blob=blob_path, sha256=doc.sha256, content_type=upload[2])
                if doc.pages:
                    entry["pages"] = doc.pages
                attached[:] = [doc.doc_id]
                return
            new, dupes = evidence_entries(documents, p.name, x.get("evidence"))
            if upload and new:
                if new[0]["sha256"] != upload[0].sha256:
                    raise HTTPException(409, "doc_id already exists with different file content")
                new[0]["blob"] = blob_path
            added[:], duplicates[:] = new, dupes
            x["loss"].update(fields)
            attach_evidence(x, new)
        mutate_claim(claim_id, upd)
    except Exception:
        if blob_created and blob_path:
            evidence_blobs.delete(blob_path)
        raise
    if upload and blob_created and blob_path and not added and not attached:
        evidence_blobs.delete(blob_path)
    if fields:
        event(claim_id, "documents_received", p, fields=sorted(fields))
    if added:
        event(claim_id, "evidence_received", p, documents=evidence_event_detail(added))
    if attached:
        event(claim_id, "evidence_file_attached", p, doc_id=attached[0], content_type=upload[2],
              sha256=upload[0].sha256)
    if not fulfil:
        for doc in documents:
            publish_document_received(claim_id, doc.doc_id)
    return {"accepted": True, "updated": sorted(fields), "documents": [e["doc_id"] for e in added],
            "attached": attached, "duplicates": duplicates}


@app.get(f"{RECORD_PATH}/{{claim_id}}/documents/{{doc_id}}", dependencies=[Depends(require(PERSONAL_ROLE))])
def read_document(claim_id: str, doc_id: str, p: Principal = Depends(require(ROLES["read"]))):
    claim = get_claim(claim_id)
    entry = next((item for item in claim.get("evidence", []) if item["doc_id"] == doc_id), None)
    if not entry or not entry.get("blob"):
        raise HTTPException(404, "document not found")
    try:
        content, content_type, stored_sha256 = evidence_blobs.get(entry["blob"])
    except FileNotFoundError as exc:
        raise HTTPException(404, "document content not found") from exc
    expected_sha256 = entry.get("sha256")
    if (content_type != entry.get("content_type") or stored_sha256 != expected_sha256
            or hashlib.sha256(content).hexdigest() != expected_sha256):
        log.error("Evidence integrity check failed for %s/%s", claim_id, doc_id)
        raise HTTPException(502, "stored document failed its integrity check")
    extension = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}.get(content_type)
    if not extension:
        raise HTTPException(502, "stored document has an unsupported content type")
    event(claim_id, "document_read", p, doc_id=doc_id, doc_type=entry["doc_type"],
          pages=entry.get("pages"), sha256=expected_sha256)
    return Response(content, media_type=content_type, headers={
        "Content-Disposition": f'inline; filename="{doc_id}.{extension}"',
        "Cache-Control": "private, no-store, max-age=0",
        "X-Content-Type-Options": "nosniff",
    })


@app.post(f"{RECORD_PATH}/{{claim_id}}/approval-requests")
def request_approval(claim_id: str, body: ApprovalReqIn, request: Request, idempotency_key: str | None = Header(None),
                     p: Principal = Depends(require(ROLES["request_approval"]))):
    def do():
        c = get_claim(claim_id)
        try:
            require_current_run(c, "approval_request", request.headers.get(RUN_TOKEN_HEADER), p)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        if blocked := kill_switch_rejection(claim_id, "approval_request"):
            return blocked
        if mode_for(c) != "agent_driven":
            event(claim_id, "rejected_by_api", API_ACTOR, action="approval_request", reasons=["HANDOFF_MODE"])
            return 409, {"accepted": False, "reasons": ["HANDOFF_MODE"]}
        aid = f"APR-{uuid.uuid4().hex[:6].upper()}"
        check = brief_findings(c, body.brief)
        appr = {"id": aid, "claim_id": claim_id, "kind": body.kind, "proposed_route": body.proposed_route,
                "rationale": body.rationale, "brief": body.brief, "brief_check": check, "status": "pending",
                "requested_by": p.name, "requested_at": rules.now()}
        store.put("approval", aid, appr)

        def upd(x):
            require_current_run(x, "approval_request", request.headers.get(RUN_TOKEN_HEADER), p)
            require_claim_status(x, "approval_request", {"triaging", "needs_info"})
            x["status"] = "awaiting_approval"
            x["approvals"].append(aid)
            x["timings"].setdefault("approval_requested_at", appr["requested_at"])
        try:
            mutate_claim(claim_id, upd)
        except StateConflict as exc:
            store.delete("approval", aid)
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        event(claim_id, "approval_requested", p, approval_id=aid, kind=body.kind, proposed_route=body.proposed_route)
        if not check["ok"]:
            event(claim_id, "brief_flagged_by_api", API_ACTOR, action="approval_request", approval_id=aid,
                  reasons=check["problems"])
        return 201, appr
    return idempotent(claim_id, idempotency_key, p, do)


@app.post(f"{RECORD_PATH}/{{claim_id}}/resolve")
def auto_resolve(claim_id: str, body: ResolveIn, request: Request, idempotency_key: str | None = Header(None),
                 p: Principal = Depends(require(ROLES["auto_resolve"]))):
    def do():
        c = get_claim(claim_id)
        try:
            require_current_run(c, "resolve", request.headers.get(RUN_TOKEN_HEADER), p)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        policy = store.get("policy", c["policy_id"])
        conf = cfg()
        flags = rules.rule_flags(c, policy, all_claims())
        ok, reasons, payout = rules.auto_resolve_check(c, policy, flags, conf, mode_for(c, conf))
        if missing := evidence_contract.violations(c, EVIDENCE, "resolve"):
            ok, reasons = False, [*reasons, *missing]
        note_enforcement(request, action="auto_resolve", mode=mode_for(c, conf), rule_flags=flags,
                         auto_limit=conf.get("auto_limit"), violations=reasons, payout=payout,
                         verdict="accepted" if ok else "rejected")
        if not ok:
            event(claim_id, "rejected_by_api", API_ACTOR, action="auto_resolve", reasons=reasons)
            return 403, {"accepted": False, "reasons": reasons}
        qa = random.random() < float(conf.get("qa_rate", 0.1))

        def upd(x):
            require_current_run(x, "resolve", request.headers.get(RUN_TOKEN_HEADER), p)
            require_claim_status(x, "resolve", {"triaging", "needs_info"})
            x["status"] = "auto_resolved"
            x["resolution"] = {"outcome": RESOLUTION_OUTCOME, "payout": payout, "by": p.name, "at": rules.now(), "rationale": body.rationale}
            x["timings"]["resolved_at"] = rules.now()
            if qa:
                x["qa"] = {"status": "pending", "sampled_at": rules.now()}
        try:
            mutate_claim(claim_id, upd)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        event(claim_id, "auto_resolved", p, payout=payout)
        if qa:
            event(claim_id, "qa_sampled", API_ACTOR)  # visible to humans; never returned to the agent
        return 200, {"accepted": True, "payout": payout}
    return idempotent(claim_id, idempotency_key, p, do)


@app.post(f"{RECORD_PATH}/{{claim_id}}/decision")
def record_decision(claim_id: str, body: DecisionIn, request: Request, idempotency_key: str | None = Header(None),
                    p: Principal = Depends(require(ROLES["route"]))):
    def do():
        rec = {**body.record, "recorded_by": p.name, "recorded_at": rules.now()}

        def upd(x):
            require_current_run(x, "decision", request.headers.get(RUN_TOKEN_HEADER), p)
            x["decisions"].append(rec)
            if rec.get("tokens"):
                x["tokens"] = x.get("tokens", 0) + int(rec["tokens"].get("total", 0))
        try:
            mutate_claim(claim_id, upd)
        except StateConflict as exc:
            event(claim_id, "rejected_by_api", API_ACTOR, action=exc.action,
                  reasons=["INVALID_STATE"], current_status=exc.status)
            return 409, {"accepted": False, "reasons": ["INVALID_STATE"], "status": exc.status}
        event(claim_id, "decision_recorded", p, route=rec.get("route"), agent_version=rec.get("agent_version"),
              confidence=rec.get("confidence"))
        return 201, rec
    return idempotent(claim_id, idempotency_key, p, do)


@app.post(f"{RECORD_PATH}/{{claim_id}}/trace", status_code=202)
def post_trace(claim_id: str, body: SpansIn, request: Request, p: Principal = Depends(require(ROLES["route"]))):
    """Agent-side spans (LLM call, knowledge retrieval, tool calls). Append-only; keyed by span id."""
    try:
        require_current_run(get_claim(claim_id), "trace", request.headers.get(RUN_TOKEN_HEADER), p)
    except StateConflict as exc:
        raise HTTPException(409, "dispatch run is no longer current") from exc
    n = 0
    for s in body.spans[:200]:
        if not re.fullmatch(r"[0-9a-f]{16}", str(s.get("span_id", ""))) or not re.fullmatch(r"[0-9a-f]{32}", str(s.get("trace_id", ""))):
            continue
        s = {**s, "service": s.get("service") or "triage agent", "reported_by": p.name, "reported_by_oid": p.oid}
        if save_span(claim_id, s, insert_only=True):
            n += 1
    return {"stored": n}


@app.get(f"{RECORD_PATH}/{{claim_id}}/trace")
def get_trace(claim_id: str, p: Principal = Depends(require(ROLES["read"]))):
    get_claim(claim_id)
    return [span_view(s, p) for s in load_spans(claim_id)]


@app.get(f"{RECORD_PATH}/{{claim_id}}/audit")
def audit(claim_id: str, p: Principal = Depends(require(ROLES["read"]))):
    """One read for the Audit screen: claim, timeline, decisions, approvals, tickets, policy and spans."""
    record = strip(get_claim(claim_id))
    c = case_view(record, p)
    c["mode"] = mode_for(c)
    events = sorted([audit_event_view(e, p) for e in store.query(f"ev|{claim_id}")] +
                    [audit_event_view(e, p) for e in record.get("recovery_events", [])], key=lambda e: e["ts"])
    approvals = [approval_view(a, p) for a in store.query("approval") if a["claim_id"] == claim_id]
    tickets = [ticket_view(t, p) for t in store.query("ticket") if t["claim_id"] == claim_id]
    policy = store.get("policy", record["policy_id"])
    spans = [span_view(s, p) for s in load_spans(claim_id)]
    policy = reference_view(strip(policy) if policy else None, p)
    return {"claim": c, "events": events, "approvals": approvals, "tickets": tickets,
            "policy": policy, "spans": spans,
            "generated_at": rules.now(), "generated_for": p.name}


# ---------------------------------------------------------------- humans
def review_source(p: Principal, record: dict, simulated: bool = False) -> str:
    if simulated:
        if not record.get("synthetic") or p.kind != "user" or not p.has(ROLES["admin"]):
            raise HTTPException(403, "simulated review requires an operator and an explicitly synthetic record")
        return "simulated"
    return "human" if p.kind == "user" else "unattributed"


@app.get("/approvals")
def list_approvals(status: str | None = None, p: Principal = Depends(require(ROLES["read"]))):
    out = [approval_view(a, p) for a in active_related("approval") if not status or a["status"] == status]
    return sorted(out, key=lambda a: a["requested_at"], reverse=True)


@app.post("/approvals/{approval_id}/decision")
def decide(approval_id: str, body: ApprovalDecisionIn, p: Principal = Depends(require(ROLES["approve"]))):
    a = store.get("approval", approval_id)
    if not a:
        raise HTTPException(404)
    source = review_source(p, get_claim(a["claim_id"]), body.simulated)
    if a["status"] != "pending":
        raise HTTPException(409, f"already {a['status']}")
    if body.decision not in ("approve", "reject", "reassign"):
        raise HTTPException(400, "decision must be approve|reject|reassign")
    if body.decision == "reassign" and body.route not in rules.QUEUES:
        raise HTTPException(400, "reassign needs a valid route")
    decided_route = {"approve": a["proposed_route"], "reassign": body.route, "reject": "supervisor_review"}[body.decision]
    a.update(status="approved" if body.decision != "reject" else "rejected", decision=body.decision,
             decided_route=decided_route, note=body.note, decided_by=p.name, decided_by_oid=p.oid,
             decided_at=rules.now(), review_source=source)
    try:
        store.replace_if_match("approval", approval_id, a)
    except ConflictError as exc:
        raise HTTPException(409, "approval changed concurrently") from exc

    def upd(x):
        x["status"] = "approval_decided"
        x["timings"]["approval_decided_at"] = rules.now()
    mutate_claim(a["claim_id"], upd)
    event(a["claim_id"], "approval_decided", p, approval_id=approval_id, decision=body.decision,
          route=decided_route, note=body.note, decided_by_oid=p.oid, review_source=source)
    eid = publish(f"{EVENT_PREFIX}.ApprovalDecided", a["claim_id"], approvalId=approval_id)
    event(a["claim_id"], "event_published", API_ACTOR, type=f"{EVENT_PREFIX}.ApprovalDecided", event_id=eid)
    return approval_view(a, p)


@app.get("/tickets")
def list_tickets(p: Principal = Depends(require(ROLES["read"]))):
    return sorted([ticket_view(t, p) for t in active_related("ticket")], key=lambda t: t["created_at"], reverse=True)


@app.post("/tickets/{ticket_id}/feedback")
def ticket_feedback(ticket_id: str, body: FeedbackIn, p: Principal = Depends(require(ROLES["approve"]))):
    t = store.get("ticket", ticket_id)
    if not t:
        raise HTTPException(404)
    source = review_source(p, get_claim(t["claim_id"]))
    t["feedback"] = {**body.model_dump(), "by": p.name, "at": rules.now(), "review_source": source}
    store.put("ticket", ticket_id, t)
    event(t["claim_id"], "brief_feedback", p, rating=body.rating, final_route=body.final_route, review_source=source)
    def record_feedback(claim):
        triage = claim.setdefault("triage", {})
        triage["human_feedback_at"] = t["feedback"]["at"]
        if body.final_route and body.final_route != t["route"]:
            triage["human_final_route"] = body.final_route
    mutate_claim(t["claim_id"], record_feedback)
    return ticket_view(t, p)


@app.post(f"{RECORD_PATH}/{{claim_id}}/qa")
def qa_review(claim_id: str, body: QaIn, p: Principal = Depends(require(ROLES["approve"]))):
    def upd(x):
        source = review_source(p, x, body.simulated)
        if not x.get("qa"):
            raise HTTPException(409, "claim not sampled for QA")
        if body.simulated and x["qa"].get("status") != "pending":
            raise HTTPException(409, "QA review is no longer pending")
        x["qa"].update(status=body.verdict, note=body.note, by=p.name, at=rules.now(), review_source=source)
        if body.verdict == "overturn":
            x["status"] = "human_triage"
    claim = mutate_claim(claim_id, upd)
    event(claim_id, "qa_" + body.verdict, p, note=body.note, review_source=claim["qa"]["review_source"])
    return case_view(public_record(get_claim(claim_id)), p)


@app.post(f"{RECORD_PATH}/{{claim_id}}/close")
def close_claim(claim_id: str, body: CloseIn, p: Principal = Depends(require(ROLES["approve"]))):
    def upd(x):
        x["status"] = "closed"
        x.setdefault("resolution", {}).update(outcome=body.outcome, closed_by=p.name, amount=body.amount, note=body.note, closed_at=rules.now())
        x["timings"]["closed_at"] = rules.now()
    mutate_claim(claim_id, upd)
    t = get_claim(claim_id)["triage"].get("ticket_id")
    if t and (tk := store.get("ticket", t)):
        tk["status"] = "closed"
        store.put("ticket", t, tk)
    event(claim_id, "closed", p, outcome=body.outcome, amount=body.amount, note=body.note)
    return case_view(public_record(get_claim(claim_id)), p)


# ---------------------------------------------------------------- admin / ops
@app.get("/admin/config")
def get_config(p: Principal = Depends(require(ROLES["read"]))):
    c = cfg()
    if not p.has(ROLES["admin"]):  # thresholds are for humans/operators only
        c = {k: v for k, v in c.items() if k in ("kill_switch", "modes")}
    return {**c, "queues": rules.QUEUES}  # display labels for operator consoles


@app.put("/admin/config")
def put_config(body: dict, p: Principal = Depends(require(ROLES["admin"]))):
    c = cfg()
    for k in ("kill_switch", "modes", "auto_limit", "qa_rate", "sla_minutes"):
        if k in body:
            c[k] = body[k]
    store.put("config", "global", {**c, "pack": PACK_CONFIG_ID})
    return c


@app.post("/admin/release-held")
def release_held(p: Principal = Depends(require(ROLES["admin"]))):
    if cfg().get("kill_switch"):
        raise HTTPException(409, "turn off the kill switch before releasing held work")
    released = []
    for c in all_claims():
        if c["status"] == "held":
            held_events = c.get("held_events") or [
                {"type": f"{EVENT_PREFIX}.Submitted", "data": {RECORD_ID_FIELD: c["id"]}}
            ]
            for held in held_events:
                etype = held["type"]
                data = held.get("data") or {}
                attempt = held.get("attempt", data.get("attempt", 0))
                attempt_suffix = f"|a{attempt}" if attempt else ""
                if etype.endswith("ApprovalDecided"):
                    approval_id = data.get("approvalId")
                    if not approval_id:
                        raise HTTPException(409, f"held approval event for {c['id']} has no approvalId")
                    store.delete("dispatch", f"{c['id']}|approval_decided|{approval_id}{attempt_suffix}")
                    publish(etype, c["id"], approvalId=approval_id,
                            **({"attempt": attempt} if attempt else {}), released=True)
                elif etype.endswith(".DocumentReceived"):
                    document_ids = data.get("documentIds") or []
                    if not document_ids:
                        raise HTTPException(409, f"held document event for {c['id']} has no documentIds")
                    digest = hashlib.sha256("|".join(sorted(document_ids)).encode()).hexdigest()[:20]
                    store.delete("dispatch", f"{c['id']}|document_received|{digest}")
                    publish(etype, c["id"], documentIds=document_ids,
                            atSubmission=bool(data.get("atSubmission")), released=True)
                else:
                    store.delete("dispatch", f"{c['id']}|submitted|{attempt_suffix}")
                    publish(etype, c["id"], **({"attempt": attempt} if attempt else {}), released=True)
            status = "approval_decided" if any(
                item["type"].endswith("ApprovalDecided") for item in held_events
            ) else c.get("status_before_hold") or "new"

            def release(x):
                x["status"] = status
                x.pop("held_events", None)
                x.pop("status_before_hold", None)

            mutate_claim(c["id"], release)
            event(c["id"], "released", p)
            released.append(c["id"])
    return {"released": released}


@app.post("/admin/reset")
def reset(p: Principal = Depends(require(ROLES["admin"]))):
    for claim in store.query("claim"):
        for entry in claim.get("evidence") or []:
            if entry.get("blob"):
                evidence_blobs.delete(entry["blob"])
    return {"deleted": store.delete_all(keep_partitions={"config"})}


@app.get("/admin/dlq")
def dlq(p: Principal = Depends(require(ROLES["admin"]))):
    with ServiceBusClient(SB_NAMESPACE, credential=cred) as sb, \
            sb.get_queue_receiver(SB_QUEUE, sub_queue=ServiceBusSubQueue.DEAD_LETTER) as rx:
        msgs = rx.peek_messages(max_message_count=50)
        return [{"seq": m.sequence_number, "reason": m.dead_letter_reason, "body": b"".join(m.body).decode()[:300]} for m in msgs]


@app.get("/metrics")
def metrics(p: Principal = Depends(require(ROLES["read"])),
            routing_hours: int | None = Query(None, ge=1, le=8760)):
    cs = [c for c in all_claims() if not c.get("history_only")]
    tickets = active_related("ticket")
    approvals = active_related("approval")
    # Older records may have overwritten timing fields. The original work items retain their timestamps.
    first_work_item_at = {}
    for items, timestamp in ((tickets, "created_at"), (approvals, "requested_at")):
        for item in items:
            cid, at = item["claim_id"], item[timestamp]
            first_work_item_at[cid] = min(first_work_item_at.get(cid, at), at)
    by_status, by_route = {}, {}
    lat_first, lat_pickup, toks = [], [], []
    for c in cs:
        by_status[c["status"]] = by_status.get(c["status"], 0) + 1
        r = c.get("triage", {}).get("route") or ("auto_resolve" if c["status"] == "auto_resolved" else None)
        if r:
            by_route[r] = by_route.get(r, 0) + 1
        t = c["timings"]
        sub = datetime.fromisoformat(t["submitted_at"])
        first = min(filter(None, (t.get("ticket_at"), t.get("resolved_at"), t.get("approval_requested_at"),
                                  first_work_item_at.get(c["id"]))), default=None)
        if first:
            lat_first.append((datetime.fromisoformat(first) - sub).total_seconds())
        if t.get("agent_started_at"):
            lat_pickup.append((datetime.fromisoformat(t["agent_started_at"]) - sub).total_seconds())
        if c.get("tokens"):
            toks.append(c["tokens"])

    def pct(xs, q):
        xs = sorted(xs)
        return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None
    rated = [t for t in tickets if t.get("feedback")]
    cooldown, cooldown_remaining = model_cooldown_state()
    now = _utcnow()
    active_runs = sum(
        bool(slot.get("token") and slot.get("state") == "active" and slot.get("expires_at")
             and _parse_utc(slot["expires_at"]) > now)
        for slot in store.query("run_slot")
    )
    since = now - timedelta(hours=routing_hours) if routing_hours else None
    demo, non_demo = [], []
    for record in cs:
        (demo if is_synthetic(record) else non_demo).append(record)
    queues = set(rules.QUEUES)
    routing = summarize_routing(non_demo, approvals, tickets, queue_names=queues, since=since)
    routing["demo"] = summarize_routing(demo, approvals, tickets, queue_names=queues, since=since)
    return {
        "records": len(cs), "by_status": by_status, "by_route": by_route,
        "event_to_first_action_s": {"p50": pct(lat_first, .5), "p95": pct(lat_first, .95), "n": len(lat_first)},
        "event_to_agent_pickup_s": {"p50": pct(lat_pickup, .5), "p95": pct(lat_pickup, .95), "n": len(lat_pickup)},
        "tokens_per_record": {"avg": round(sum(toks) / len(toks)) if toks else None, "n": len(toks)},
        "briefs_rated": len(rated), "brief_wrong": sum(1 for t in rated if t["feedback"]["rating"] == "wrong"),
        "approvals": {s: sum(1 for a in approvals if a["status"] == s) for s in ("pending", "approved", "rejected")},
        "routing": routing,
        "backpressure": {
            "dispatch_call_limit": MAX_CONCURRENT_DISPATCH,
            "inflight_agent_run_limit": MAX_INFLIGHT_AGENT_RUNS,
            "active_agent_runs": active_runs,
            "inflight_utilization": round(active_runs / MAX_INFLIGHT_AGENT_RUNS, 2),
            # Sampled by this replica's dispatcher; Service Bus ActiveMessages gives the queue depth.
            "queue": worker_state.get("queue"),
            "model_cooldown_until": cooldown.get("until") if cooldown else None,
            "model_cooldown_remaining_s": round(cooldown_remaining, 1),
            "model_throttle_events": int((cooldown or {}).get("throttle_events", 0)),
            "cooldown_resume_count": int((cooldown or {}).get("resume_count", 0)),
            "last_cooldown_pause_s": (cooldown or {}).get("last_pause_duration_seconds"),
        },
        "workers": worker_state,
    }
