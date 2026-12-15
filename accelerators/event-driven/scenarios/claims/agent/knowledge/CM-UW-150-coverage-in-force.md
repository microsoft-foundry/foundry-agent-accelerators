---
id: CM-UW-150
title: Coverage In Force and Policy Period Verification
owner: Underwriting
version: 2026.1
effective: 2026-01-01
applies_to: [auto, property]
---

# CM-UW-150 Coverage In Force

## CM-UW-150.1 Rule
Coverage applies only to losses occurring on or after the policy effective date and before the
expiration date, while the policy status is active. A policy with a `lapsed_on` date provides no
coverage for losses on or after that date.

## CM-UW-150.2 Grace period
Contoso Mutual does not offer a payment grace period for losses. A lapse caused by non-payment is
reviewed by a coverage reviewer, who may reinstate if payment was received before the loss was reported.
This is a human decision: route to coverage_question and include the lapse date and loss date in the brief.

## CM-UW-150.3 Peril purchased
For property policies, the peril must appear in the policy's `coverages` list. A peril not purchased is a
coverage_question, not a denial.

## CM-UW-150.4 Early-tenure losses
Losses within 30 days of inception are covered if the policy is in force, but a loss of $5,000 or more in
that window is an SIU indicator (CM-SIU-400.2).
