---
id: CM-HIL-700
title: Delegated Authority and Human Approval Matrix
owner: Chief Claims Officer
version: 2026.3
effective: 2026-08-01
applies_to: [auto, property]
---

# CM-HIL-700 Delegated Authority and Human Approval

## CM-HIL-700.1 Automated (AI-assisted) authority
The automated triage agent may:
- route claims to work queues and create work items;
- request human approval;
- auto-resolve only glass and towing claims that meet CM-AUTO-210 or CM-AUTO-220, in lines of business
  set to agent-driven mode, below the configured straight-through limit.
The agent may **not** deny coverage, reduce a payment, close a claim without payment, or contact the claimant.

## CM-HIL-700.2 Human approval required
| Decision | Approver role |
|---|---|
| Route to complex_large_loss (agent-driven lines) | Claims Supervisor |
| Route to coverage_question (agent-driven lines) | Coverage Reviewer (licensed) |
| Any coverage denial | Coverage Reviewer (licensed) |
| Payment over $25,000 | Claims Manager |
| SIU closure without payment | SIU Lead |

## CM-HIL-700.3 Approval record
Every approval must record the approver identity, timestamp, decision (approve, reject, reassign), any
reassigned route, and a note. The approver must see the agent's brief, the rule flags, and the policy
citations the agent relied on.

## CM-HIL-700.4 Handoff mode
In lines set to handoff mode, the agent routes and creates tickets but never auto-resolves and does not
request approvals; the receiving queue owns the decision.
