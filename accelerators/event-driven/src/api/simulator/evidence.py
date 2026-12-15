"""Pack-declared evidence contract: which documents a record needs before the API allows an action.

A pack opts in with an optional `EVIDENCE` dict in `api/rules.py` (scenarios/README.md#evidence-optional). Packs
without it behave exactly as before: no evidence checks, no evidence in the record view. The API enforces the
manifest; the agent only sees what arrived, what is missing and which extractions are below the pack's bar, never
the bar itself.

Manifest entry, keyed by document type:
    label           Human label for the console (default: the doc type with spaces).
    fills           Detail fields this document supplies; their extracted values are copied onto the record.
    required_for    Actions that need this document. The API currently enforces "resolve" (automatic resolution).
    min_confidence  Extracted `fills` fields below this confidence block those actions.
    when            Optional callable(record) -> bool; the document is required only when it returns True.

The optional `DOCUMENTS` pack setting controls later arrivals. `{"on_arrival": "retriage"}` wakes the agent for a
needs-info record; missing config or `{"on_arrival": "diary"}` leaves it for its scheduled follow-up.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Callable

ENFORCED_ACTIONS = {"resolve"}


def manifest(rules) -> dict:
    return getattr(rules, "EVIDENCE", None) or {}


def label(spec: dict, doc_type: str) -> str:
    return spec.get("label") or doc_type.replace("_", " ")


def normalize(doc: dict, spec: dict, *, received_at: str, received_by: str) -> dict:
    """Return a stored evidence entry. Field values may be given bare or as {value, confidence, page}."""
    fields = {}
    for name, raw in (doc.get("fields") or {}).items():
        entry = dict(raw) if isinstance(raw, dict) and "value" in raw else {"value": raw}
        if entry.get("confidence") is not None:
            entry["confidence"] = float(entry["confidence"])
        fields[str(name)] = entry
    body = {k: doc.get(k) for k in ("doc_type", "content_type", "pages", "analyzer", "ref")}
    sha = doc.get("sha256") or hashlib.sha256(json.dumps({**body, "fields": fields}, sort_keys=True,
                                                         default=str).encode()).hexdigest()
    return {"doc_id": doc.get("doc_id") or f"DOC-{uuid.uuid4().hex[:6].upper()}", "doc_type": doc["doc_type"],
            "label": label(spec, doc["doc_type"]), "content_type": doc.get("content_type"),
            "pages": doc.get("pages"), "analyzer": doc.get("analyzer") or "none", "ref": doc.get("ref"),
            "sha256": sha, "fields": fields, "received_at": received_at, "received_by": received_by}


def unknown_types(docs: list[dict], spec: dict) -> list[str]:
    return sorted({str(d.get("doc_type")) for d in docs if d.get("doc_type") not in spec})


def apply(record: dict, entry: dict, spec: dict, details_field: str, hook: Callable | None = None) -> None:
    """Append the entry and copy its `fills` values onto the record's details (or delegate to the pack hook)."""
    record.setdefault("evidence", []).append(entry)
    if hook is not None:
        hook(record, entry)
        return
    details = record.setdefault(details_field, {})
    for name in spec.get(entry["doc_type"], {}).get("fills", []):
        if name in entry["fields"]:
            details[name] = entry["fields"][name]["value"]


def _applies(spec: dict, record: dict) -> bool:
    when = spec.get("when")
    return True if when is None else bool(when(record))


def _latest(record: dict) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for entry in record.get("evidence") or []:
        latest[entry["doc_type"]] = entry
    return latest


def low_fields(entry: dict, spec: dict) -> list[str]:
    """`fills` fields of this entry extracted below the manifest's `min_confidence`."""
    s = spec.get(entry["doc_type"], {})
    if s.get("min_confidence") is None:
        return []
    return [name for name in s.get("fills", [])
            if (field := entry["fields"].get(name)) is None
            or field.get("value") is None
            or field.get("confidence") is None
            or field["confidence"] < float(s["min_confidence"])]


def status(record: dict, spec: dict) -> dict:
    """What arrived, what each enforced action still needs, and which fills are low-confidence. No thresholds."""
    if not spec:
        return {}
    latest = _latest(record)
    missing: dict[str, list[str]] = {}
    low: list[dict] = []
    for doc_type, s in spec.items():
        if not _applies(s, record):
            continue
        entry = latest.get(doc_type)
        for action in s.get("required_for", []):
            if action in ENFORCED_ACTIONS and entry is None:
                missing.setdefault(action, []).append(doc_type)
        if entry is not None:
            low += [{"doc_type": doc_type, "doc_id": entry["doc_id"], "field": name}
                    for name in low_fields(entry, spec)]
    received = [{k: e.get(k) for k in ("doc_id", "doc_type", "label", "content_type", "pages", "analyzer",
                                       "received_at", "fields")}
                | {"has_file": bool(e.get("blob"))}
                for e in record.get("evidence") or []]
    required = [t for t, s in spec.items()
                if _applies(s, record) and ENFORCED_ACTIONS & set(s.get("required_for", []))]
    return {"received": received,
            "document_types": [{"doc_type": t, "label": label(s, t)} for t, s in spec.items()],
            "required": [{"doc_type": t, "label": label(spec[t], t)} for t in required],
            "missing": missing, "low_confidence": low}


def violations(record: dict, spec: dict, action: str) -> list[str]:
    """API rejection reasons for `action`: MISSING_EVIDENCE:<type> and LOW_CONFIDENCE:<type>.<field>."""
    st = status(record, spec)
    if not st:
        return []
    reasons = [f"MISSING_EVIDENCE:{t}" for t in st["missing"].get(action, [])]
    reasons += [f"LOW_CONFIDENCE:{x['doc_type']}.{x['field']}" for x in st["low_confidence"]
                if action in spec[x["doc_type"]].get("required_for", [])]
    return reasons
