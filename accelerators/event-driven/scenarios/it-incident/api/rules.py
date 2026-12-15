"""Deterministic business rules (API half of the IT incident scenario pack). The enforcement layer the agent cannot
talk its way past. Source of truth: scenarios/it-incident/api/rules.py (scripts/select_scenario.py copies it into
src/api/rules.py). Contract: scenarios/README.md.

Rules read only structured fields (category, indicators, users affected, service tier). Free text is untrusted
and never drives a deterministic flag.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

RECORD_PREFIX = "INC"
RESOLUTION_OUTCOME = "self_service_fix_sent"
WIRE = {
    "record_prefix": "INC",
    "record_path": "/incidents",
    "record_id_field": "incidentId",
    "record_context_key": "incident",
    "reference_path": "/services",
    "reference_id_field": "service_id",
    "reference_context_key": "service",
    "submitter_field": "reporter",
    "details_field": "incident",
    "event_prefix": "Contoso.IT.Incidents",
    "event_source": "/contoso/it/incidents",
    "roles": {
        "read": "Incidents.Read",
        "submit": "Incidents.Submit",
        "route": "Incidents.Route",
        "ticket_write": "Incidents.Tickets.Write",
        "request_approval": "Incidents.RequestApproval",
        "auto_resolve": "Incidents.AutoResolve",
        "approve": "Incidents.Approve",
        "admin": "Incidents.Admin",
        "read_personal": "Incidents.ReadPersonal",
    },
}


def history_view(record: dict) -> dict:
    loss = record["loss"]
    return {"category": loss.get("peril"), "date": loss.get("date"), "service": record.get("policy_id"),
            "users_affected": loss.get("users_affected")}


SELF_SERVICE = {"password_reset", "mfa_reregistration", "browser_cache"}
SECURITY_INDICATORS = {
    "credentials_entered": "CREDENTIAL_EXPOSURE",
    "credentials_shared": "CREDENTIAL_EXPOSURE",
    "edr_alert": "MALWARE_ALERT",
    "ransom_note": "MALWARE_ALERT",
    "impossible_travel": "SUSPICIOUS_SIGN_IN",
    "unexpected_mfa_prompt": "SUSPICIOUS_SIGN_IN",
}
NEEDS_EVIDENCE = {"outage", "degraded", "error"}  # categories that need a log, screenshot or error message
MAJOR_USERS = 50
PLATFORM_USERS_THRESHOLD = 5
RECURRING_WINDOW_HOURS = 24

# The core API also uses needs_info (diary/waiting) and supervisor_review (rejected approvals).
QUEUES = {
    "service_desk": "Service Desk",
    "platform_oncall": "Platform On-Call",
    "major_incident": "Major Incident Bridge",
    "security_incident": "Security Operations (SOC)",
    "needs_info": "Intake - Needs Info",
    "change_review": "Change Advisory Board",
    "supervisor_review": "Service Desk Lead",
}
APPROVAL_ROUTES = {"major_incident", "change_review"}

DEFAULT_CONFIG = {
    "kill_switch": False,
    # End-user IT is agent-driven (self-service fixes allowed); infrastructure incidents are handoff only.
    "modes": {"workplace": "agent_driven", "platform": "handoff"},
    "auto_limit": 0,  # self-service fixes carry no payment; kept so the admin config shape is unchanged
    "qa_rate": 0.10,
    "sla_minutes": 10,
}


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def service_supported(service: dict | None, detected: str | None) -> tuple[bool, str]:
    if not service:
        return False, "SERVICE_NOT_IN_CATALOG"
    if service.get("status") == "retired":
        return False, "SERVICE_RETIRED"
    d = _d(detected) or date.today()
    if d < _d(service["effective"]) or d > _d(service["expires"]):
        return False, "OUTSIDE_SUPPORT_TERM"
    return True, "OK"


def recent_from_reporter(record: dict, all_records: list[dict]) -> int:
    d = _d(record["loss"].get("date")) or date.today()
    cutoff = d - timedelta(hours=RECURRING_WINDOW_HOURS)
    return sum(1 for r in all_records
               if r["id"] != record["id"] and r.get("claimant", {}).get("id") == record.get("claimant", {}).get("id")
               and (_d(r["loss"].get("date")) or d) >= cutoff)


EVAL_RULE_FLAGS = ("service_supported", "major_impact", "platform_impact", "change_related")


def rule_flags(record: dict, service: dict | None, all_records: list[dict]) -> dict:
    """Hard (deterministic) signals. "missing" and "amount" are core keys (scenarios/README.md); the rest are IT terms."""
    loss = record["loss"]
    category = loss.get("peril")
    users = int(loss.get("users_affected") or 0)
    supported, reason = service_supported(service, loss.get("date"))
    tier = int((service or {}).get("tier") or 3)
    security = sorted({SECURITY_INDICATORS[i] for i in loss.get("indicators") or [] if i in SECURITY_INDICATORS})
    missing = [k for k, ok in {
        "detected_at": bool(loss.get("date")),
        "description": len((loss.get("description") or "").strip()) >= 20,
        "impact": users > 0,
        "evidence": category not in NEEDS_EVIDENCE or (loss.get("photos") or 0) > 0 or bool(loss.get("error_code")),
    }.items() if not ok]
    return {
        "service_supported": supported,
        "support_reason": reason,
        "service_tier": tier,
        "users_affected": users,
        "recent_from_reporter": recent_from_reporter(record, all_records),
        "security_indicators": security,
        "major_impact": tier == 1 and users >= MAJOR_USERS,
        "platform_impact": (users > PLATFORM_USERS_THRESHOLD
                            or (category in {"degraded", "outage"} and tier in {2, 3})
                            or bool(loss.get("health_probe_failed"))),
        "change_related": bool(loss.get("change_id")),
        "missing": missing,
        "data_loss": bool(loss.get("data_loss")),
        "amount": float(loss.get("estimate_amount") or 0),
    }


def auto_resolve_check(record: dict, service: dict | None, flags: dict, cfg: dict, mode: str) -> tuple[bool, list[str], float]:
    """Returns (eligible, reasons-if-not, payout). Self-service fixes never carry a payout."""
    reasons = []
    if cfg.get("kill_switch"):
        reasons.append("KILL_SWITCH_ON")
    if mode != "agent_driven":
        reasons.append("HANDOFF_MODE_NO_AUTO_RESOLVE")
    if record["loss"].get("peril") not in SELF_SERVICE:
        reasons.append("NO_APPROVED_SELF_SERVICE_FIX")
    if flags["users_affected"] > 1:
        reasons.append("MORE_THAN_ONE_USER")
    if not flags["service_supported"]:
        reasons.append(flags["support_reason"])
    if flags["data_loss"]:
        reasons.append("DATA_LOSS_SUSPECTED")
    if flags["security_indicators"]:
        reasons.extend(flags["security_indicators"])
    if flags["missing"]:
        reasons.append("INCOMPLETE:" + ",".join(flags["missing"]))
    return (not reasons), reasons, 0.0


def route_check(queue_key: str, flags: dict) -> list[str]:
    if queue_key not in QUEUES:
        return ["UNKNOWN_QUEUE"]
    if flags["security_indicators"] and queue_key == "service_desk":
        return ["SECURITY_FLAG_BLOCKS_SERVICE_DESK"]
    if flags["major_impact"] and queue_key == "service_desk":
        return ["MAJOR_IMPACT_BLOCKS_SERVICE_DESK"]
    if flags["platform_impact"] and queue_key == "service_desk":
        return ["PLATFORM_IMPACT_BLOCKS_SERVICE_DESK"]
    return []


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
