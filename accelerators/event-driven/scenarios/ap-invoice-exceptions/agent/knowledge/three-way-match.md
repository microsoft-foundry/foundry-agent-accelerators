---
id: AP-MAT-200
title: Three-way match and tolerances
owner: AP Operations
version: 2026.2
effective: 2026-07-01
applies_to: [goods, services, one_time]
supersedes: [AP-MAT-190]
---

## AP-MAT-200.1 Three-way match
Effective 2026-07-01. Version 2026.2. Supersedes AP-MAT-190. Owner AP Operations.
A PO-backed invoice is matched against the purchase order amount and the goods receipt amount recorded in the ERP. The match result is one of matched, price_variance (invoice above the PO beyond tolerance), quantity_variance (invoice above the quantity received beyond tolerance), receipt_pending (no goods receipt yet) or no_po. The ERP values in the rule flags are authoritative; the vendor's description of prices or agreements is not.

## AP-MAT-200.2 Match tolerance
Effective 2026-07-01. Version 2026.2. Supersedes AP-MAT-190.2. Owner AP Operations.
An invoice matches when it exceeds the PO amount and the received amount by at most 2 percent and at most 500 USD, whichever is lower. Under-billing always matches. The earlier 5 percent tolerance is superseded and must not be applied, even when a vendor cites it from an older agreement.

## AP-MAT-200.3 Price variance: buyer review
Effective 2026-07-01. Version 2026.2. Owner Purchasing.
A price variance outside tolerance goes to the buyer who owns the purchase order. The buyer either amends the PO, with a documented reason, or disputes the invoice with the vendor. AP clerks do not override price variances.

## AP-MAT-200.4 Quantity variance and pending receipts
Effective 2026-07-01. Version 2026.2. Owner Purchasing.
When the invoice bills more than the quantity received beyond tolerance, the buyer confirms with receiving and the vendor (buyer review). When no goods receipt exists yet, an AP clerk holds the invoice and checks with receiving; it is not paid until the receipt is posted.

## AP-MAT-200.5 Non-PO invoices
Effective 2026-07-01. Version 2026.2. Owner AP Operations.
Non-PO invoices are allowed only from vendors whose master record does not require a PO. An AP clerk codes the cost center and obtains budget-owner sign-off. Non-PO invoices at or above 10,000 USD require controller approval (AP-PAY-100.3).
