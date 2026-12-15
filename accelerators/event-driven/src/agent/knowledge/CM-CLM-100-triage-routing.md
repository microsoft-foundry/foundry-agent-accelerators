---
id: CM-CLM-100
title: FNOL Triage and Routing Standard
owner: Claims Operations
version: 2026.3
effective: 2026-07-01
applies_to: [auto, property]
---

# CM-CLM-100 FNOL Triage and Routing Standard

## CM-CLM-100.1 Purpose
Every first notice of loss (FNOL) must be triaged and routed to exactly one work queue. Triage is advisory
for human queues and binding only where this standard and the delegated-authority matrix (CM-HIL-700)
allow straight-through processing.

## CM-CLM-100.2 Queues
| Route | Use when |
|---|---|
| auto_resolve | Straight-through payment allowed by CM-AUTO-210 (auto glass), CM-AUTO-220 (towing) or CM-PROP-530 (home glass). |
| fast_track | Covered, low complexity, documentation complete, estimate under $10,000, no injury, no fraud indicators. |
| standard_adjuster | Covered or probably covered, needs an adjuster: estimate $10,000-$24,999, disputed liability, or partial documentation that an adjuster can collect. |
| complex_large_loss | Estimate $25,000 or more, suspected total loss, any bodily injury, multiple vehicles or parties, or a property loss affecting habitability. |
| siu_referral | One strong or two moderate fraud indicators from CM-SIU-400. |
| needs_info | Material facts missing per CM-DOC-600 (loss date, description, location, or photos/estimate where required). |
| coverage_question | Policy not in force at the loss date, peril excluded or not purchased, or a coverage condition is in doubt (CM-UW-150, CM-PROP-510). |

## CM-CLM-100.3 Precedence
When more than one route applies, use the first match in this order:
1. coverage_question (a loss outside coverage must not be worked as if covered)
2. siu_referral
3. complex_large_loss
4. needs_info
5. standard_adjuster
6. fast_track
7. auto_resolve

## CM-CLM-100.4 Third-party liability and subrogation
A collision where a police report names another driver as at fault, and the other carrier is identified,
is eligible for fast_track when the estimate is under $10,000 and there is no injury. Mark the claim
`subrogation_candidate` in the brief so Recovery can pursue the other carrier.

## CM-CLM-100.5 Priority
- P1: injury, habitability, or SIU with estimate >= $25,000
- P2: complex_large_loss or coverage_question
- P3: standard_adjuster, needs_info
- P4: fast_track, auto_resolve

## CM-CLM-100.6 Service levels
Triage must complete within 10 minutes of FNOL. Claims not triaged in 10 minutes are escalated to
Supervisor Review.
