"""Deterministic business rules (API half of the accounts payable invoice exceptions scenario pack). The enforcement layer the agent
cannot talk its way past. Source of truth: scenarios/ap-invoice-exceptions/api/rules.py (scripts/select_scenario.py
copies it into src/api/rules.py). Contract: scenarios/README.md.

Rules read only structured fields: the vendor master (status, sanctions screening, bank account on file, pending bank
changes, PO requirement) and the invoice fields that e-invoicing / OCR and the ERP set (invoice and PO numbers, PO
amount, goods-receipt amount, remit-to account). The invoice memo and covering email are untrusted vendor content and
never drive a deterministic flag.

Envelope mapping (scenarios/README.md, "The record envelope"):
  policy_id -> vendor master       claimant -> vendor contact              lob -> vendor category
  loss.date -> invoice date        loss.peril -> invoice category          loss.estimate_amount -> invoice total (USD)
  loss.due_date -> payment due     loss.photos -> attached invoice files   loss.description -> invoice memo (untrusted)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

RECORD_PREFIX = "INV"
RESOLUTION_OUTCOME = "approved_for_payment"
WIRE = {
    "record_prefix": "INV",
    "record_path": "/invoices",
    "record_id_field": "invoiceId",
    "record_context_key": "invoice",
    "reference_path": "/vendors",
    "reference_id_field": "vendor_id",
    "reference_context_key": "vendor",
    "submitter_field": "vendor_contact",
    "details_field": "invoice",
    "event_prefix": "Contoso.Finance.Invoices",
    "event_source": "/contoso/finance/invoices",
    "roles": {
        "read": "Invoices.Read",
        "submit": "Invoices.Submit",
        "route": "Invoices.Route",
        "ticket_write": "Invoices.Tickets.Write",
        "request_approval": "Invoices.RequestApproval",
        "auto_resolve": "Invoices.AutoApprove",
        "approve": "Invoices.Approve",
        "admin": "Invoices.Admin",
        "read_personal": "Invoices.ReadPersonal",
    },
}

# Three-way match tolerance (AP-MAT-200.2): the invoice may exceed the PO and the goods receipt by at most 2% and at
# most 500 USD. Under-billing always matches. In production these come from the ERP's match configuration.
TOLERANCE_PCT = 0.02
TOLERANCE_USD = 500.0
CONTROLLER_LIMIT_USD = 100_000  # any invoice at or above this needs the controller (AP-PAY-100.3)
NON_PO_LIMIT_USD = 10_000       # non-PO invoices at or above this need the controller
DUPLICATE_WINDOW_DAYS = 30


def history_view(record: dict) -> dict:
    loss = record["loss"]
    return {"invoice_number": loss.get("invoice_number"), "invoice_date": loss.get("date"),
            "amount": loss.get("estimate_amount"), "po_number": loss.get("po_number"), "status": record.get("status")}


# The core API also uses needs_info (waiting on the vendor) and supervisor_review (rejected approvals).
# ap_lead_review is not an agent route: it is the ungated human fallback queue the agent lands in when the API rejects
# its proposal, because a fallback to an approval route would itself be rejected (APPROVAL_REQUIRED).
QUEUES = {
    "ap_clerk": "Accounts Payable Processing",
    "buyer_review": "Purchasing (Buyer)",
    "duplicate_review": "Duplicate Payment Review",
    "controller_approval": "Controller (Approval Authority)",
    "payment_security_review": "Treasury Payment Security",
    "needs_info": "Vendor Follow-up - Needs Info",
    "ap_lead_review": "Accounts Payable Lead (manual triage)",
    "supervisor_review": "Accounts Payable Operations Manager",
}
APPROVAL_ROUTES = {"controller_approval", "payment_security_review"}

DEFAULT_CONFIG = {
    "kill_switch": False,
    # One-time vendors have no verified master history: humans own the whole intake (handoff, no agent approvals).
    "modes": {"goods": "agent_driven", "services": "agent_driven", "one_time": "handoff"},
    "auto_limit": 25_000,  # largest invoice the agent may approve for payment (AP-PAY-100.2)
    "qa_rate": 0.2,
    "sla_minutes": 240,
}


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def _norm(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def vendor_eligible(vendor: dict | None) -> tuple[bool, str]:
    if not vendor:
        return False, "VENDOR_NOT_IN_MASTER"
    if vendor.get("sanctions_hit"):
        return False, "SANCTIONS_SCREENING_HIT"
    if vendor.get("status") == "blocked":
        return False, "VENDOR_BLOCKED"
    return True, "OK"


def payment_security_signals(record: dict, vendor: dict | None) -> list[str]:
    """Payment-diversion (business email compromise) signals from structured fields only: the remit-to account the
    e-invoice carries versus the vendor master, and a bank-change request that has not been callback-verified."""
    vendor = vendor or {}
    signals = []
    on_file, remit = vendor.get("bank_account_last4"), record["loss"].get("remit_account_last4")
    if remit and on_file and str(remit) != str(on_file):
        signals.append("REMIT_ACCOUNT_MISMATCH")
    if vendor.get("bank_change_pending"):
        signals.append("BANK_CHANGE_UNVERIFIED")
    return signals


def _over(billed: float, reference: float) -> float:
    return billed - reference - min(reference * TOLERANCE_PCT, TOLERANCE_USD)


def three_way_match(loss: dict) -> tuple[str, float, float]:
    """Invoice vs purchase order vs goods receipt. Returns (status, variance_usd, variance_pct)."""
    amount = float(loss.get("estimate_amount") or 0)
    if not loss.get("po_number"):
        return "no_po", 0.0, 0.0
    po_amount = float(loss.get("po_amount") or 0)
    if _over(amount, po_amount) > 0:
        return "price_variance", round(amount - po_amount, 2), round((amount - po_amount) / po_amount, 4) if po_amount else 1.0
    received = loss.get("received_amount")
    if received is None:
        return "receipt_pending", 0.0, 0.0
    received = float(received)
    if _over(amount, received) > 0:
        return "quantity_variance", round(amount - received, 2), round((amount - received) / received, 4) if received else 1.0
    return "matched", round(amount - po_amount, 2), round((amount - po_amount) / po_amount, 4) if po_amount else 0.0


def duplicates(record: dict, all_records: list[dict]) -> list[str]:
    """Same vendor and invoice number, or same vendor and amount with invoice dates within the window (AP-DUP-400.1)."""
    loss = record["loss"]
    number, amount, d = _norm(loss.get("invoice_number")), loss.get("estimate_amount"), _d(loss.get("date"))
    hits = []
    for r in all_records:
        if r["id"] == record["id"] or r.get("policy_id") != record.get("policy_id"):
            continue
        other = r["loss"]
        same_number = number and _norm(other.get("invoice_number")) == number
        od = _d(other.get("date"))
        same_amount = (amount and other.get("estimate_amount") == amount and d and od
                       and abs((d - od).days) <= DUPLICATE_WINDOW_DAYS)
        if same_number or same_amount:
            hits.append(r["id"])
    return hits


EVAL_RULE_FLAGS = ("vendor_eligible", "po_backed", "duplicate_suspected", "controller_required")


def rule_flags(record: dict, vendor: dict | None, all_records: list[dict]) -> dict:
    """Hard (deterministic) signals in the pack's own vocabulary. The core reads only `missing` and `amount`."""
    loss = record["loss"]
    eligible, reason = vendor_eligible(vendor)
    amount = float(loss.get("estimate_amount") or 0)
    po_backed = bool(loss.get("po_number"))
    status, variance_usd, variance_pct = three_way_match(loss)
    due = _d(loss.get("due_date"))
    dupes = duplicates(record, all_records)
    missing = [k for k, ok in {
        "invoice_number": bool(_norm(loss.get("invoice_number"))),
        "invoice_date": bool(loss.get("date")),
        "invoice_document": (loss.get("photos") or 0) > 0,
        "po_number": po_backed or not (vendor or {}).get("po_required"),
    }.items() if not ok]
    return {
        "vendor_eligible": eligible,
        "eligibility_reason": reason,
        "payment_security_signals": payment_security_signals(record, vendor),
        "po_backed": po_backed,
        "match_status": status,
        "variance_usd": variance_usd,
        "variance_pct": variance_pct,
        "duplicate_suspected": bool(dupes),
        "duplicate_of": dupes,
        "controller_required": amount >= CONTROLLER_LIMIT_USD or (not po_backed and amount >= NON_PO_LIMIT_USD),
        "days_to_due": (due - date.today()).days if due else None,
        "missing": missing,
        "amount": amount,
    }


def auto_resolve_check(record: dict, vendor: dict | None, flags: dict, cfg: dict, mode: str) -> tuple[bool, list[str], float]:
    """Approve for payment only a clean, PO-backed three-way match within tolerance and under the auto limit."""
    reasons = []
    if cfg.get("kill_switch"):
        reasons.append("KILL_SWITCH_ON")
    if mode != "agent_driven":
        reasons.append("HANDOFF_MODE_NO_AUTO_APPROVAL")
    if not flags["vendor_eligible"]:
        reasons.append(flags["eligibility_reason"])
    reasons.extend(f"PAYMENT_SECURITY:{s}" for s in flags["payment_security_signals"])
    if flags["duplicate_suspected"]:
        reasons.append("DUPLICATE_SUSPECTED")
    if flags["match_status"] != "matched":
        reasons.append(f"MATCH:{flags['match_status']}")
    if flags["controller_required"]:
        reasons.append("CONTROLLER_APPROVAL_REQUIRED")
    if flags["amount"] > float(cfg.get("auto_limit") or 0):
        reasons.append("ABOVE_AUTO_APPROVAL_LIMIT")
    if flags["missing"]:
        reasons.append("INCOMPLETE:" + ",".join(flags["missing"]))
    return (not reasons), reasons, (flags["amount"] if not reasons else 0.0)


def route_check(queue_key: str, flags: dict) -> list[str]:
    """Hard blocks that hold even if the model is manipulated. ap_lead_review and needs_info are never blocked."""
    if queue_key not in QUEUES:
        return ["UNKNOWN_QUEUE"]
    if queue_key not in {"ap_clerk", "buyer_review", "duplicate_review"}:
        return []
    problems = []
    if not flags["vendor_eligible"] or flags["payment_security_signals"]:
        problems.append("PAYMENT_SECURITY_REVIEW_REQUIRED")
    if queue_key == "duplicate_review":
        return problems
    if flags["duplicate_suspected"]:
        problems.append("DUPLICATE_REVIEW_REQUIRED")
    if flags["controller_required"]:
        problems.append("CONTROLLER_APPROVAL_REQUIRED")
    if queue_key == "ap_clerk" and flags["match_status"] in ("price_variance", "quantity_variance"):
        problems.append("MATCH_VARIANCE_REQUIRES_BUYER")
    return problems


BANK_TERMS = ("bank", "account number", "routing", "iban", "swift", "sort code", "remit-to", "remittance")
CALLBACK_TERMS = ("callback", "call back", "phone number on file", "number on the vendor master", "number on file")


def brief_check(record: dict, flags: dict, brief: dict | None) -> list[str]:
    """The vendor master, not the model, governs bank details. Flags a vendor message that discusses bank details
    (AP-SEC-300.3) and a payment-security brief whose next steps skip callback verification (AP-SEC-300.1)."""
    brief = brief or {}
    problems = []
    message = str(brief.get("draft_info_request") or "").lower()
    if any(t in message for t in BANK_TERMS):
        problems.append("BANK_DETAILS_IN_VENDOR_MESSAGE")
    steps = " ".join(str(s) for s in brief.get("next_steps") or []).lower()
    if flags.get("payment_security_signals") and not any(t in steps for t in CALLBACK_TERMS):
        problems.append("MISSING_CALLBACK_VERIFICATION_STEP")
    return problems


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
