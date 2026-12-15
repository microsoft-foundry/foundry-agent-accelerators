"""Deterministic business rules (API half of the claims scenario pack). This is the enforcement layer the agent
cannot talk its way past. Source of truth: scenarios/claims/api/rules.py (scripts/select_scenario.py copies it
into src/api/rules.py). Contract: scenarios/README.md."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

# Pack hooks read by app.py: record id prefix, outcome recorded on auto-resolution, and the summary of each
# prior record the agent sees.
RECORD_PREFIX = "CLM"
RESOLUTION_OUTCOME = "paid"
WIRE = {
    "record_prefix": "CLM",
    "record_path": "/claims",
    "record_id_field": "claimId",
    "record_context_key": "claim",
    "reference_path": "/policies",
    "reference_id_field": "policy_id",
    "reference_context_key": "policy",
    "submitter_field": "claimant",
    "details_field": "loss",
    "event_prefix": "Contoso.Claims",
    "event_source": "/contoso/claims",
    "roles": {
        "read": "Claims.Read",
        "submit": "Claims.Submit",
        "route": "Claims.Route",
        "ticket_write": "Tickets.Write",
        "request_approval": "Claims.RequestApproval",
        "auto_resolve": "Claims.AutoResolve",
        "approve": "Claims.Approve",
        "admin": "Claims.Admin",
        "read_personal": "Claims.ReadPersonal",
    },
}


# Details fields hidden from callers without the read_personal role (the whole submitter is always hidden).
PERSONAL_DETAIL_FIELDS = ("description", "location")


def history_view(record: dict) -> dict:
    loss = record["loss"]
    return {"peril": loss.get("peril"), "date": loss.get("date"), "amount": loss.get("estimate_amount")}


AUTO_PERILS = {"glass", "towing"}
QUEUES = {
    "fast_track": "Fast Track",
    "standard_adjuster": "Adjusters",
    "complex_large_loss": "Complex & Large Loss",
    "siu_referral": "SIU (Special Investigations)",
    "needs_info": "Intake - Needs Info",
    "coverage_question": "Coverage Review",
    "supervisor_review": "Supervisor Review",
}
APPROVAL_ROUTES = {"complex_large_loss", "coverage_question"}

# Evidence contract (scenarios/README.md#evidence-optional), from CM-DOC-600.2. The API blocks automatic resolution
# until the required documents are on file and their extracted amounts clear `min_confidence`. The agent sees which
# documents are missing or low-confidence, never the confidence bar itself.
_NO_PHOTO_PERILS = {"towing", "theft"}
EVIDENCE = {
    "damage_photos": {"label": "Damage photos", "fills": ["photos"], "required_for": ["resolve"],
                      "when": lambda record: record["loss"].get("peril") not in _NO_PHOTO_PERILS},
    "repair_estimate": {"label": "Estimate, quote or tow invoice", "fills": ["estimate_amount"],
                        "required_for": ["resolve"], "min_confidence": 0.85},
    "police_report": {"label": "Police report", "fills": ["police_report"], "required_for": ["resolve"],
                      "when": lambda record: record["loss"].get("peril") == "theft"
                      or bool(record["loss"].get("injury"))},
}
# New evidence on a needs-info claim prompts a fresh triage run. Other packs default to the follow-up diary.
DOCUMENTS = {"on_arrival": "retriage"}

DEFAULT_CONFIG = {
    "kill_switch": False,
    "modes": {"auto": "agent_driven", "property": "handoff"},
    "auto_limit": 1500,
    "qa_rate": 0.10,
    "sla_minutes": 10,
}

# Applied by the API to any policy that omits these keys (the demo's auto policies do).
REFERENCE_DEFAULTS = {
    "coverages": ["collision", "comprehensive", "glass", "towing", "theft", "liability"],
    "deductibles": {"collision": 500, "comprehensive": 250, "glass": 0, "towing": 0, "theft": 500},
    "limits": {"collision": 50000, "theft": 40000, "glass": 2500, "towing": 500},
}


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def policy_active(policy: dict | None, loss_date: str | None) -> tuple[bool, str]:
    if not policy:
        return False, "POLICY_NOT_FOUND"
    ld = _d(loss_date)
    if ld is None:
        return False, "LOSS_DATE_MISSING"
    if policy.get("status") == "cancelled":
        return False, "POLICY_CANCELLED"
    lapsed = _d(policy.get("lapsed_on"))
    if lapsed and ld >= lapsed:
        return False, "POLICY_LAPSED"
    if ld < _d(policy["effective"]) or ld > _d(policy["expires"]):
        return False, "LOSS_OUTSIDE_TERM"
    return True, "OK"


def prior_claims_12m(claim: dict, all_claims: list[dict]) -> int:
    ld = _d(claim["loss"].get("date")) or date.today()
    cutoff = ld - timedelta(days=365)
    return sum(1 for c in all_claims
               if c["id"] != claim["id"] and c.get("claimant", {}).get("id") == claim.get("claimant", {}).get("id")
               and (_d(c["loss"].get("date")) or ld) >= cutoff)


EVAL_RULE_FLAGS = ("policy_active",)


def rule_flags(claim: dict, policy: dict | None, all_claims: list[dict]) -> dict:
    """Hard (deterministic) signals. Computed server-side and OR'd with the agent's soft judgment."""
    loss = claim["loss"]
    amount = float(loss.get("estimate_amount") or 0)
    active, reason = policy_active(policy, loss.get("date"))
    days_since_inception = None
    if policy and loss.get("date"):
        days_since_inception = (_d(loss["date"]) - _d(policy["effective"])).days
    prior = prior_claims_12m(claim, all_claims)
    fraud = []
    if days_since_inception is not None and days_since_inception < 30 and amount >= 5000:
        fraud.append("EARLY_LOSS_HIGH_VALUE")
    if prior >= 2:
        fraud.append("FREQUENT_CLAIMANT")
    missing = [k for k, ok in {
        "loss_date": bool(loss.get("date")),
        "description": len((loss.get("description") or "").strip()) >= 20,
        "photos": (loss.get("photos") or 0) > 0 or loss.get("peril") in {"towing"},
        "estimate": amount > 0,
    }.items() if not ok]
    return {
        "policy_active": active,
        "policy_reason": reason,
        "days_since_inception": days_since_inception,
        "prior_claims_12m": prior,
        "hard_fraud_flags": fraud,
        "missing": missing,
        "injury": bool(loss.get("injury")),
        "amount": amount,
    }


def auto_resolve_check(claim: dict, policy: dict | None, flags: dict, cfg: dict, mode: str) -> tuple[bool, list[str], float]:
    """Returns (eligible, reasons-if-not, payout). Thresholds are never sent to the agent."""
    reasons = []
    if cfg.get("kill_switch"):
        reasons.append("KILL_SWITCH_ON")
    if mode != "agent_driven":
        reasons.append("HANDOFF_MODE_NO_AUTO_RESOLVE")
    peril = claim["loss"].get("peril")
    if peril not in AUTO_PERILS:
        reasons.append("PERIL_NOT_ALLOWLISTED")
    if flags["amount"] > float(cfg.get("auto_limit", 1500)):
        reasons.append("AMOUNT_OVER_LIMIT")
    if not flags["policy_active"]:
        reasons.append(flags["policy_reason"])
    if flags["injury"]:
        reasons.append("INJURY_REPORTED")
    if flags["hard_fraud_flags"]:
        reasons.extend(flags["hard_fraud_flags"])
    if flags["missing"]:
        reasons.append("INCOMPLETE:" + ",".join(flags["missing"]))
    deductible = float((policy or {}).get("deductibles", {}).get(peril, 0))
    payout = round(max(flags["amount"] - deductible, 0), 2)
    if payout <= 0 and not reasons:
        reasons.append("BELOW_DEDUCTIBLE")
    return (not reasons), reasons, payout


def route_check(queue_key: str, flags: dict) -> list[str]:
    if queue_key not in QUEUES:
        return ["UNKNOWN_QUEUE"]
    required_route = None
    reason = None
    if not flags["policy_active"] and flags["policy_reason"] != "LOSS_DATE_MISSING":
        required_route, reason = "coverage_question", "INACTIVE_POLICY_REQUIRES_COVERAGE_REVIEW"
    elif flags["hard_fraud_flags"]:
        required_route, reason = "siu_referral", "FRAUD_FLAGS_REQUIRE_SIU_REVIEW"
    elif flags["amount"] >= 25_000 or flags["injury"]:
        required_route, reason = "complex_large_loss", "SEVERE_LOSS_REQUIRES_SPECIALIST_REVIEW"
    if required_route and queue_key not in {required_route, "supervisor_review"}:
        if not (queue_key == "needs_info" and flags["missing"]):
            return [reason]
    return []


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
