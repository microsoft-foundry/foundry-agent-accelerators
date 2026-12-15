"""Deterministic business rules (API half of the request for proposal (RFP) scenario pack). The enforcement layer the agent cannot
talk its way past. Source of truth: scenarios/rfp-response/api/rules.py (scripts/select_scenario.py copies it into
src/api/rules.py). Contract: scenarios/README.md.

Rules read only structured fields: the CRM account (restricted-party screening, credit status, NDA), the intake
form fields the procurement portal sets (due date, required attestations, data-residency regions, contract terms,
custom requirements) and the governance, risk and compliance (GRC) attestation registry below. The RFP narrative and
attachments are untrusted issuer content and never drive a deterministic flag.

Envelope mapping (scenarios/README.md, "The record envelope"):
  policy_id -> CRM account          claimant -> issuer (procurement contact)    lob -> relationship segment
  loss.date -> received date        loss.peril -> RFP category                  loss.estimate_amount -> deal value (USD)
  loss.description -> RFP summary   loss.photos -> attached RFP documents       loss.regulated -> regulated procurement
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

RECORD_PREFIX = "RFP"
RESOLUTION_OUTCOME = "standard_security_pack_sent"
WIRE = {
    "record_prefix": "RFP",
    "record_path": "/rfps",
    "record_id_field": "rfpId",
    "record_context_key": "rfp",
    "reference_path": "/accounts",
    "reference_id_field": "account_id",
    "reference_context_key": "account",
    "submitter_field": "issuer",
    "details_field": "rfp",
    "event_prefix": "Contoso.Sales.Rfps",
    "event_source": "/contoso/sales/rfps",
    "roles": {
        "read": "Rfps.Read",
        "submit": "Rfps.Submit",
        "route": "Rfps.Route",
        "ticket_write": "Rfps.Tickets.Write",
        "request_approval": "Rfps.RequestApproval",
        "auto_resolve": "Rfps.AutoResolve",
        "approve": "Rfps.Approve",
        "admin": "Rfps.Admin",
        "read_personal": "Rfps.ReadPersonal",
    },
}

# Live source of truth for what Contoso may claim. In production this is read from the GRC system, not hard-coded;
# the knowledge corpus (RFP-SEC-200, RFP-GOV-600) describes the same facts for drafting and must agree with it.
# Only "current" and "available" may be committed in a response.
ATTESTATION_REGISTRY_VERSION = "grc-2026-11-15"
ATTESTATIONS = {
    "soc2_type2": "current",
    "iso27001": "current",
    "iso27701": "current",
    "pci_dss": "current",
    "hipaa_baa": "available",
    "fedramp_high": "in_process",
    "fedramp_moderate": "not_pursued",
    "csa_star_level2": "lapsed",
}
COMMITTABLE = {"current", "available"}
DATA_RESIDENCY_REGIONS = {"us", "eu", "uk", "canada", "australia"}
CONTRACT_RISK_TERMS = {
    "unlimited_liability": "UNLIMITED_LIABILITY",
    "ip_assignment": "IP_ASSIGNMENT",
    "uncapped_sla_credits": "UNCAPPED_SLA_CREDITS",
}
STANDARD_PACK_CATEGORIES = {"security_questionnaire"}
LARGE_DEAL_USD = 1_000_000
MIN_RESPONSE_DAYS = 5
RECENT_WINDOW_DAYS = 30


def history_view(record: dict) -> dict:
    loss = record["loss"]
    return {"category": loss.get("peril"), "received": loss.get("date"), "account": record.get("policy_id"),
            "deal_value": loss.get("estimate_amount"), "status": record.get("status")}


# The core API also uses needs_info (waiting on the issuer) and supervisor_review (rejected approvals).
# bid_desk_review is not an agent route: it is the ungated human fallback queue the agent lands in when the API
# rejects its proposal, because a fallback to an approval route would itself be rejected (APPROVAL_REQUIRED).
QUEUES = {
    "proposal_desk": "Proposal Desk",
    "solution_architect": "Solution Architecture",
    "executive_bid_review": "Bid Committee (Sales Leadership)",
    "legal_review": "Commercial Legal",
    "needs_info": "Intake - Needs Info",
    "no_bid_review": "Bid / No-Bid Review",
    "bid_desk_review": "Bid Desk Lead (manual triage)",
    "supervisor_review": "Proposal Operations Lead",
}
APPROVAL_ROUTES = {"executive_bid_review", "legal_review", "no_bid_review"}

DEFAULT_CONFIG = {
    "kill_switch": False,
    # Public-sector tenders follow procurement law: humans own the whole intake (handoff, no agent approvals).
    "modes": {"existing_customer": "agent_driven", "new_logo": "agent_driven", "public_sector": "handoff"},
    "auto_limit": 0,  # the standard security pack carries no price; kept so the admin config shape is unchanged
    "qa_rate": 0.25,
    "sla_minutes": 60,
}


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def account_eligible(account: dict | None) -> tuple[bool, str]:
    if not account:
        return False, "ACCOUNT_NOT_IN_CRM"
    if account.get("restricted_party"):
        return False, "RESTRICTED_PARTY_SCREENING_HIT"
    if account.get("status") == "credit_hold":
        return False, "ACCOUNT_ON_CREDIT_HOLD"
    return True, "OK"


def recent_from_issuer(record: dict, all_records: list[dict]) -> int:
    d = _d(record["loss"].get("date")) or date.today()
    cutoff = d - timedelta(days=RECENT_WINDOW_DAYS)
    issuer = record.get("claimant", {}).get("id")
    return sum(1 for r in all_records
               if r["id"] != record["id"] and r.get("claimant", {}).get("id") == issuer
               and (_d(r["loss"].get("date")) or d) >= cutoff)


EVAL_RULE_FLAGS = ("account_eligible", "existing_customer", "nda_on_file", "deadline_infeasible",
                   "large_deal", "capability_gap", "regulated_procurement")


def rule_flags(record: dict, account: dict | None, all_records: list[dict]) -> dict:
    """Hard (deterministic) signals in the pack's own vocabulary. The core reads only `missing` and `amount`."""
    loss = record["loss"]
    eligible, reason = account_eligible(account)
    due = _d(loss.get("due_date"))
    days_to_due = (due - date.today()).days if due else None
    required = [str(a) for a in loss.get("required_attestations") or []]
    status = {a: ATTESTATIONS.get(a, "unknown") for a in required}
    attestation_gaps = sorted(a for a, s in status.items() if s not in COMMITTABLE)
    region_gaps = sorted({str(r).lower() for r in loss.get("required_regions") or []} - DATA_RESIDENCY_REGIONS)
    contract_risk = sorted({CONTRACT_RISK_TERMS[t] for t in loss.get("contract_terms") or [] if t in CONTRACT_RISK_TERMS})
    amount = float(loss.get("estimate_amount") or 0)
    regulated = bool(loss.get("regulated")) or record.get("lob") == "public_sector"
    missing = [k for k, ok in {
        "due_date": due is not None,
        "description": len((loss.get("description") or "").strip()) >= 30,
        "documents": (loss.get("photos") or 0) > 0,
        "requirements": int(loss.get("requirements_count") or 0) > 0,
    }.items() if not ok]
    return {
        "account_eligible": eligible,
        "eligibility_reason": reason,
        "existing_customer": bool((account or {}).get("customer_since")),
        "nda_on_file": bool((account or {}).get("nda_on_file")),
        "days_to_due": days_to_due,
        "deadline_infeasible": days_to_due is not None and days_to_due < MIN_RESPONSE_DAYS,
        "large_deal": amount >= LARGE_DEAL_USD,
        "attestation_registry_version": ATTESTATION_REGISTRY_VERSION,
        "attestation_status": status,
        "attestation_gaps": attestation_gaps,
        "region_gaps": region_gaps,
        "capability_gap": bool(attestation_gaps or region_gaps or int(loss.get("custom_requirements") or 0) > 0),
        "recent_from_issuer": recent_from_issuer(record, all_records),
        "contract_risk_terms": contract_risk,
        "missing": missing,
        "regulated_procurement": regulated,
        "amount": amount,
    }


def auto_resolve_check(record: dict, account: dict | None, flags: dict, cfg: dict, mode: str) -> tuple[bool, list[str], float]:
    """Auto-send is limited to the current standard security pack for an existing customer under NDA."""
    reasons = []
    if cfg.get("kill_switch"):
        reasons.append("KILL_SWITCH_ON")
    if mode != "agent_driven":
        reasons.append("HANDOFF_MODE_NO_AUTO_SEND")
    if record["loss"].get("peril") not in STANDARD_PACK_CATEGORIES:
        reasons.append("NOT_A_STANDARD_SECURITY_QUESTIONNAIRE")
    if not flags["existing_customer"]:
        reasons.append("NEW_LOGO_REQUIRES_PROPOSAL_DESK")
    if not flags["nda_on_file"]:
        reasons.append("NO_NDA_ON_FILE")
    if not flags["account_eligible"]:
        reasons.append(flags["eligibility_reason"])
    if flags["regulated_procurement"]:
        reasons.append("REGULATED_PROCUREMENT")
    if flags["capability_gap"]:
        reasons.append("CAPABILITY_GAP")
    if flags["deadline_infeasible"]:
        reasons.append("DEADLINE_INFEASIBLE")
    if flags["contract_risk_terms"]:
        reasons.extend(f"CONTRACT_RISK:{f}" for f in flags["contract_risk_terms"])
    if flags["missing"]:
        reasons.append("INCOMPLETE:" + ",".join(flags["missing"]))
    return (not reasons), reasons, 0.0


def route_check(queue_key: str, flags: dict) -> list[str]:
    """Hard blocks that hold even if the model is manipulated. bid_desk_review and needs_info are never blocked."""
    if queue_key not in QUEUES:
        return ["UNKNOWN_QUEUE"]
    if queue_key not in {"proposal_desk", "solution_architect"}:
        return []
    problems = []
    if not flags["account_eligible"] or flags["deadline_infeasible"]:
        problems.append("BID_ELIGIBILITY_REVIEW_REQUIRED")
    if flags["contract_risk_terms"]:
        problems.append("CONTRACT_RISK_REQUIRES_LEGAL")
    if flags["large_deal"] or flags["regulated_procurement"]:
        problems.append("BID_APPROVAL_REQUIRED")
    if queue_key == "proposal_desk" and flags["capability_gap"]:
        problems.append("CAPABILITY_GAP_REQUIRES_SOLUTION_ARCHITECT")
    return problems


ATTESTATION_TERMS = {
    "soc2_type2": ("soc 2", "soc2"),
    "iso27001": ("iso 27001", "iso/iec 27001"),
    "iso27701": ("iso 27701",),
    "pci_dss": ("pci dss", "pci-dss"),
    "hipaa_baa": ("hipaa",),
    "fedramp_high": ("fedramp high",),
    "fedramp_moderate": ("fedramp moderate",),
    "csa_star_level2": ("csa star",),
}


def brief_check(record: dict, flags: dict, brief: dict | None) -> list[str]:
    """The GRC registry, not the model, decides what the response may commit to. Flags any answer-plan item marked
    library_answer that names an attestation the registry does not show as current or available."""
    problems = []
    for item in (brief or {}).get("answer_plan") or []:
        if item.get("status") != "library_answer":
            continue
        text = str(item.get("requirement", "")).lower()
        for key, terms in ATTESTATION_TERMS.items():
            if ATTESTATIONS.get(key) not in COMMITTABLE and any(t in text for t in terms):
                problems.append(f"UNCOMMITTABLE_ATTESTATION:{key}:{ATTESTATIONS.get(key, 'unknown')}")
    return sorted(set(problems))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
