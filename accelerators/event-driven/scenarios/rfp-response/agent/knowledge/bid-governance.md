---
id: RFP-BID-100
title: Contoso RFP bid governance and intake routing
owner: Proposal Operations
version: 2026.4
effective: 2026-10-01
applies_to: [existing_customer, new_logo, public_sector]
---

## RFP-BID-100.1 Intake route precedence
Effective 2026-10-01. Version 2026.4. Owner Proposal Operations. Supersedes RFP-BID-100.1 version 2025.2.
Apply the first route that matches, in this order. no_bid_review when the account fails restricted-party screening, is on credit hold, or the deadline is infeasible. legal_review when the RFP mandates non-standard contract terms. executive_bid_review when the deal value is at or above 1,000,000 USD or the procurement is regulated or public sector. needs_info when the due date, the scope description, the RFP documents or the requirement count are missing. solution_architect when there is a capability gap: an attestation Contoso does not hold, a data-residency region it does not offer, or custom technical requirements. proposal_desk for a standard RFP with no gaps. auto_resolve only for a standard security questionnaire as defined in RFP-SEC-200.5. When two routes match, the earlier route wins; the later concern goes in the brief.

## RFP-BID-100.2 Bid or no-bid review
Effective 2026-10-01. Version 2026.4. Owner Proposal Operations.
The assistant never declines an RFP and never tells an issuer Contoso will not respond. Bid or no-bid is a human decision taken by the bid committee. Route to no_bid_review and request approval when the rule flags show a restricted-party screening hit, an account on credit hold, or fewer than 5 calendar days until the due date (deadline_infeasible). Summarise the commercial upside, the effort estimate and the blocking reason so the committee can decide quickly. A no-bid decision is recorded by the committee, not by the assistant.

## RFP-BID-100.3 Executive bid review
Effective 2026-10-01. Version 2026.4. Owner Sales Leadership. Supersedes the 2025 threshold of 500,000 USD.
Deals with an estimated value at or above 1,000,000 USD, and every regulated or public-sector procurement, need bid committee approval before any proposal work starts. Route to executive_bid_review and request approval. Include the deal value, the customer relationship, the main capability or contract risks, and a recommended response team. The 500,000 USD threshold in older playbooks is superseded and must not be quoted.

## RFP-BID-100.4 Incomplete RFP intake
Effective 2026-10-01. Version 2026.4. Owner Proposal Operations.
An RFP cannot be scheduled without a due date, a scope description, the RFP documents themselves and a requirement count. Route to needs_info when any of them is missing and draft a short, polite request to the procurement contact that lists exactly what is missing. Do not guess a due date or invent requirements. Missing items appear in the rule flags as missing.
