---
id: RTL-REF-100
title: Contoso refund routing and refund authority
owner: Customer Operations
version: 2026.2
effective: 2026-09-01
applies_to: [online, store, marketplace]
---

## RTL-REF-100.1 Route precedence
Effective 2026-09-01. Version 2026.2. Owner Customer Operations.
Route each return or refund request by the first rule that matches. First, loss prevention review for any loss prevention signal (refund to a payment method not used on the order, suspected account takeover, serial returns, a not-received claim the carrier confirmed as delivered, a refund above the amount paid, an order line already refunded) or an ineligible account. Second, store manager approval when the refund authority matrix requires it. Third, needs_info when required data is missing. Fourth, a carrier claim for parcels lost or damaged in transit. Fifth, returns inspection when the item must be back and checked before the refund. Sixth, customer care for policy exceptions such as a request outside the return window or a final-sale item. Last, an automatic refund for a clean return.

## RTL-REF-100.2 Automatic refunds
Effective 2026-09-01. Version 2026.2. Owner Customer Operations.
The assistant may refund without a person only when all of these hold: the request is within the return window for the item category (RTL-RET-200.1); the item is not final sale; the refund goes to the original payment method; the account is active with no loss prevention signal; nothing is missing; it is not a carrier case; the item has been received at a store or returns center, or the refund is at or below the instant-refund limit of 150 USD; and the refund is at or below the automatic refund limit of 250 USD. Customer Operations quality assurance reviews a sample of automatic refunds.

## RTL-REF-100.3 Refund authority matrix
Effective 2026-09-01. Version 2026.2. Owner Store Operations.
Any refund at or above 1,000 USD requires store manager approval, even when the return is otherwise clean. The store manager approves or declines; the assistant prepares the brief and never issues these refunds itself.

## RTL-REF-100.4 Incomplete requests
Effective 2026-09-01. Version 2026.2. Owner Customer Operations.
A request missing the order number or purchase date, or a defective, wrong-item or damaged-in-transit request with no photo, cannot be decided. Route it to needs_info and ask the shopper for exactly the missing items (RTL-CUS-600.1). The follow-up diary applies (RTL-CUS-600.2).

## RTL-REF-100.5 Priority
Effective 2026-09-01. Version 2026.2. Owner Customer Operations.
Requests whose return window closes within 3 days, and gifts or holiday orders the shopper needs replaced before a stated date, are priority P1. Priority never relaxes a control: a P1 request with a loss prevention signal still waits for review.
