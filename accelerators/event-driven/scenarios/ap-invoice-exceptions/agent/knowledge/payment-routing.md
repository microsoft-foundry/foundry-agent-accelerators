---
id: AP-PAY-100
title: Contoso invoice payment routing and approval authority
owner: AP Operations
version: 2026.3
effective: 2026-10-01
applies_to: [goods, services, one_time]
---

## AP-PAY-100.1 Route precedence
Effective 2026-10-01. Version 2026.3. Owner AP Operations.
Route each invoice exception by the first rule that matches. First, payment security review for any payment security signal (remit-to account mismatch, unverified bank change) or a blocked or sanctioned vendor. Second, duplicate review when a duplicate is suspected. Third, controller approval when the approval authority matrix requires it. Fourth, needs_info when required invoice data is missing. Fifth, buyer review for a three-way match price or quantity variance outside tolerance. Sixth, an AP clerk for other exceptions such as a pending goods receipt or a non-PO invoice that needs coding. Last, auto-approval for a clean match.

## AP-PAY-100.2 Auto-approval for payment
Effective 2026-10-01. Version 2026.3. Owner AP Operations.
The assistant may approve an invoice for payment without a human only when all of these hold: the invoice is PO-backed and the three-way match of invoice, purchase order and goods receipt is within tolerance (AP-MAT-200.2); the vendor is active with no sanctions hit and no payment security signal; no duplicate is suspected; nothing is missing; and the invoice total is at or below the auto-approval limit of 25,000 USD. A sample of auto-approved invoices is reviewed by AP quality assurance.

## AP-PAY-100.3 Approval authority matrix
Effective 2026-10-01. Version 2026.3. Owner Corporate Controller.
Any invoice with a total at or above 100,000 USD requires controller approval before payment, even when fully matched. A non-PO invoice at or above 10,000 USD requires controller approval. The controller approves or rejects; the assistant prepares the brief and never approves these invoices itself.

## AP-PAY-100.4 Incomplete invoices
Effective 2026-10-01. Version 2026.3. Owner AP Operations.
An invoice missing its invoice number, invoice date, invoice document or a required purchase order number cannot be matched or paid. Route it to needs_info and ask the vendor for exactly the missing items (AP-VEN-600.1). The follow-up diary applies (AP-VEN-600.2).

## AP-PAY-100.5 Early-payment discounts and due dates
Effective 2026-10-01. Version 2026.3. Owner Treasury.
Invoices whose payment due date or early-payment discount date falls within 3 days are priority P1 so the exception is cleared in time. Priority never relaxes a control: a P1 invoice with a payment security signal still waits for verification.
