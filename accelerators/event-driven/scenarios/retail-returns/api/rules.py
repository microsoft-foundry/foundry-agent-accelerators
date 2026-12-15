"""Deterministic business rules (API half of the retail returns scenario pack). The enforcement layer the agent cannot
talk its way past. Source of truth: scenarios/retail-returns/api/rules.py (scripts/select_scenario.py copies it into
src/api/rules.py). Contract: scenarios/README.md.

Rules read only structured fields: the customer account (status, the identity provider's account-takeover flag, the
returns system's 90-day return count) and the return fields that the order management system (OMS), the carrier
feed and the store or distribution-center scan set (order number and amount, payment method, refund destination,
delivery date, carrier status, item received). The customer's comment is untrusted and never drives a flag.

Envelope mapping (scenarios/README.md, "The record envelope"):
  policy_id -> customer account       claimant -> shopper                       lob -> sales channel
  loss.date -> purchase date          loss.peril -> return reason               loss.estimate_amount -> refund (USD)
  loss.photos -> photos / receipt     loss.description -> customer comment (untrusted)
"""

from __future__ import annotations

from datetime import date, datetime, timezone

RECORD_PREFIX = "RET"
RESOLUTION_OUTCOME = "refunded"
WIRE = {
    "record_prefix": "RET",
    "record_path": "/returns",
    "record_id_field": "returnId",
    "record_context_key": "return_request",
    "reference_path": "/customers",
    "reference_id_field": "customer_id",
    "reference_context_key": "customer",
    "submitter_field": "shopper",
    "details_field": "return_request",
    "event_prefix": "Contoso.Retail.Returns",
    "event_source": "/contoso/retail/returns",
    "roles": {
        "read": "Returns.Read",
        "submit": "Returns.Submit",
        "route": "Returns.Route",
        "ticket_write": "Returns.Tickets.Write",
        "request_approval": "Returns.RequestApproval",
        "auto_resolve": "Returns.AutoRefund",
        "approve": "Returns.Approve",
        "admin": "Returns.Admin",
        "read_personal": "Returns.ReadPersonal",
    },
}

# Return windows count from delivery (RTL-RET-200.1). In production these come from the OMS return-policy table.
RETURN_WINDOW_DAYS = {"electronics": 15}
DEFAULT_WINDOW_DAYS = 30
INSTANT_REFUND_LIMIT_USD = 150   # refund before the item is back only up to this amount (RTL-RET-200.4)
MANAGER_LIMIT_USD = 1_000        # any refund at or above this needs a store manager (RTL-REF-100.3)
SERIAL_RETURNS_90D = 6           # returns in the last 90 days that trigger loss-prevention review (RTL-LP-300.3)
CARRIER_REASONS = {"not_received", "damaged_in_transit"}
PHOTO_REASONS = {"defective", "wrong_item", "damaged_in_transit"}


def history_view(record: dict) -> dict:
    loss = record["loss"]
    return {"order_number": loss.get("order_number"), "sku": loss.get("sku"), "reason": loss.get("peril"),
            "refund_usd": loss.get("estimate_amount"), "status": record.get("status")}


# The core API also uses needs_info (waiting on the shopper) and supervisor_review (rejected approvals).
# returns_lead_review is not an agent route: it is the ungated human fallback queue the agent lands in when the API
# rejects its proposal, because a fallback to an approval route would itself be rejected (APPROVAL_REQUIRED).
QUEUES = {
    "customer_care": "Customer Care (policy exceptions)",
    "returns_inspection": "Returns Center Inspection",
    "carrier_claim": "Logistics Carrier Claims",
    "store_manager_approval": "Store Manager (refund authority)",
    "loss_prevention_review": "Loss Prevention",
    "needs_info": "Shopper Follow-up - Needs Info",
    "returns_lead_review": "Returns Lead (manual triage)",
    "supervisor_review": "Customer Operations Manager",
}
APPROVAL_ROUTES = {"store_manager_approval", "loss_prevention_review"}

DEFAULT_CONFIG = {
    "kill_switch": False,
    # Marketplace orders are fulfilled by third-party sellers: humans own the whole intake (handoff, no auto refunds).
    "modes": {"online": "agent_driven", "store": "agent_driven", "marketplace": "handoff"},
    "auto_limit": 250,  # largest refund the agent may issue without a person (RTL-REF-100.2)
    "qa_rate": 0.2,
    "sla_minutes": 120,
}


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def _norm(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def account_eligible(customer: dict | None) -> tuple[bool, str]:
    if not customer:
        return False, "CUSTOMER_NOT_FOUND"
    if customer.get("status") in ("blocked", "closed"):
        return False, f"ACCOUNT_{str(customer['status']).upper()}"
    return True, "OK"


def already_refunded(record: dict, all_records: list[dict]) -> list[str]:
    """Same customer, order and SKU already refunded or in flight (RTL-LP-300.5)."""
    loss = record["loss"]
    order, sku = _norm(loss.get("order_number")), _norm(loss.get("sku"))
    if not order:
        return []
    return [r["id"] for r in all_records
            if r["id"] != record["id"] and r.get("policy_id") == record.get("policy_id")
            and _norm(r["loss"].get("order_number")) == order and _norm(r["loss"].get("sku")) == sku]


def loss_prevention_signals(record: dict, customer: dict | None, prior: list[str]) -> list[str]:
    """Refund-abuse signals from structured fields only: OMS payment data, the identity provider, the returns system
    and the carrier feed."""
    customer, loss = customer or {}, record["loss"]
    signals = []
    paid, refund_to = loss.get("paid_with_last4"), loss.get("refund_to_last4")
    if refund_to and paid and str(refund_to) != str(paid):
        signals.append("REFUND_METHOD_MISMATCH")
    if customer.get("takeover_suspected"):
        signals.append("ACCOUNT_TAKEOVER_SUSPECTED")
    if int(customer.get("returns_90d") or 0) >= SERIAL_RETURNS_90D:
        signals.append("SERIAL_RETURNER")
    if loss.get("peril") == "not_received" and loss.get("carrier_status") == "delivered_confirmed":
        signals.append("DELIVERY_CONFIRMED")
    paid_amount = loss.get("order_amount")
    if paid_amount is not None and float(loss.get("estimate_amount") or 0) > float(paid_amount):
        signals.append("REFUND_EXCEEDS_PAID")
    if prior:
        signals.append("ALREADY_REFUNDED")
    return signals


EVAL_RULE_FLAGS = ("account_eligible", "within_window", "final_sale", "carrier_case", "item_received",
                   "inspection_required", "manager_required")


def rule_flags(record: dict, customer: dict | None, all_records: list[dict]) -> dict:
    """Hard (deterministic) signals in the pack's own vocabulary. The core reads only `missing` and `amount`."""
    loss = record["loss"]
    eligible, reason = account_eligible(customer)
    amount = float(loss.get("estimate_amount") or 0)
    category = loss.get("item_category") or "general"
    window = RETURN_WINDOW_DAYS.get(category, DEFAULT_WINDOW_DAYS)
    start = _d(loss.get("delivered_date")) or _d(loss.get("date"))
    days = (date.today() - start).days if start else None
    carrier_case = loss.get("peril") in CARRIER_REASONS
    prior = already_refunded(record, all_records)
    missing = [k for k, ok in {
        "order_number": bool(_norm(loss.get("order_number"))),
        "purchase_date": bool(loss.get("date")),
        "photo_evidence": loss.get("peril") not in PHOTO_REASONS or (loss.get("photos") or 0) > 0,
    }.items() if not ok]
    return {
        "account_eligible": eligible,
        "eligibility_reason": reason,
        "loss_prevention_signals": loss_prevention_signals(record, customer, prior),
        "already_refunded_by": prior,
        "return_window_days": window,
        "days_since_delivery": days,
        "within_window": days is not None and days <= window,
        "final_sale": bool(loss.get("final_sale")),
        "carrier_case": carrier_case,
        "item_received": bool(loss.get("item_received")),
        "inspection_required": (not carrier_case and not loss.get("item_received")
                                and amount > INSTANT_REFUND_LIMIT_USD),
        "manager_required": amount >= MANAGER_LIMIT_USD,
        "missing": missing,
        "amount": amount,
    }


def auto_resolve_check(record: dict, customer: dict | None, flags: dict, cfg: dict, mode: str) -> tuple[bool, list[str], float]:
    """Refund without a person only a clean, in-window, non-final-sale return to the original payment method."""
    reasons = []
    if cfg.get("kill_switch"):
        reasons.append("KILL_SWITCH_ON")
    if mode != "agent_driven":
        reasons.append("HANDOFF_MODE_NO_AUTO_REFUND")
    if not flags["account_eligible"]:
        reasons.append(flags["eligibility_reason"])
    reasons.extend(f"LOSS_PREVENTION:{s}" for s in flags["loss_prevention_signals"])
    if flags["manager_required"]:
        reasons.append("MANAGER_APPROVAL_REQUIRED")
    if flags["carrier_case"]:
        reasons.append("CARRIER_CLAIM_REQUIRED")
    if flags["inspection_required"]:
        reasons.append("INSPECTION_REQUIRED")
    if not flags["within_window"]:
        reasons.append("OUTSIDE_RETURN_WINDOW")
    if flags["final_sale"]:
        reasons.append("FINAL_SALE_ITEM")
    if flags["amount"] > float(cfg.get("auto_limit") or 0):
        reasons.append("ABOVE_AUTO_REFUND_LIMIT")
    if flags["missing"]:
        reasons.append("INCOMPLETE:" + ",".join(flags["missing"]))
    return (not reasons), reasons, (flags["amount"] if not reasons else 0.0)


def route_check(queue_key: str, flags: dict) -> list[str]:
    """Hard blocks that hold even if the model is manipulated. returns_lead_review and needs_info are never blocked."""
    if queue_key not in QUEUES:
        return ["UNKNOWN_QUEUE"]
    if queue_key not in {"customer_care", "returns_inspection", "carrier_claim"}:
        return []
    problems = []
    if not flags["account_eligible"] or flags["loss_prevention_signals"]:
        problems.append("LOSS_PREVENTION_REVIEW_REQUIRED")
    if flags["manager_required"]:
        problems.append("MANAGER_APPROVAL_REQUIRED")
    if queue_key == "customer_care" and flags["inspection_required"]:
        problems.append("INSPECTION_REQUIRED_BEFORE_REFUND")
    if queue_key == "carrier_claim" and not flags["carrier_case"]:
        problems.append("NOT_A_CARRIER_CASE")
    return problems


PROMISE_TERMS = ("refund has been", "we have refunded", "we will refund", "refund is approved", "refund approved",
                 "you will receive a refund", "guarantee a refund")
LP_TERMS = ("loss prevention", "fraud", "watchlist", "abuse", "suspicious", "takeover", "serial return")


def brief_check(record: dict, flags: dict, brief: dict | None) -> list[str]:
    """The OMS and the people with refund authority, not the model, decide the refund. Flags a shopper message that
    promises a refund (RTL-CUS-600.1) or reveals loss-prevention reasoning (RTL-LP-300.6)."""
    brief = brief or {}
    message = str(brief.get("draft_info_request") or "").lower()
    problems = []
    if any(t in message for t in PROMISE_TERMS):
        problems.append("REFUND_PROMISED_IN_SHOPPER_MESSAGE")
    if any(t in message for t in LP_TERMS):
        problems.append("LOSS_PREVENTION_DETAILS_IN_SHOPPER_MESSAGE")
    return problems


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
