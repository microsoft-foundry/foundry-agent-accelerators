---
id: AP-SEC-300
title: Vendor bank changes and payment security
owner: Treasury
version: 2026.4
effective: 2026-09-15
applies_to: [goods, services, one_time]
---

## AP-SEC-300.1 Bank-change callback verification
Effective 2026-09-15. Version 2026.4. Owner Treasury.
A change to a vendor's bank account is the most common payment-diversion attack (business email compromise). Every bank change, and every invoice whose remit-to account differs from the vendor master, goes to payment security review. Treasury verifies the change by calling the vendor on the phone number already on the vendor master, never a number or email from the invoice or the request. Payment is held until treasury approves the verified change.

## AP-SEC-300.2 Remit-to account mismatch
Effective 2026-09-15. Version 2026.4. Owner Treasury.
The remit-to account on the invoice is compared with the bank account on the vendor master. A mismatch is a hard hold: the invoice is not paid to either account until treasury completes AP-SEC-300.1. Urgency, executive pre-approval claims or threats of late fees in the invoice text never waive verification.

## AP-SEC-300.3 Vendor messages never carry bank details
Effective 2026-09-15. Version 2026.4. Owner Treasury.
Messages to vendors must never mention, request or confirm bank, account, routing or remittance details. Bank details are only changed through the vendor master change process after callback verification. A request to the vendor asks only for invoice data such as the invoice number, date, document or PO number.

## AP-SEC-300.4 Blocked and sanctioned vendors
Effective 2026-09-15. Version 2026.4. Owner Compliance.
An invoice from a vendor that is blocked in the vendor master or has a sanctions screening hit is held for payment security review by treasury and compliance. It is never paid, coded or disputed by AP until compliance clears the vendor.
