---
id: CM-AI-800
title: AI-Assisted Claims Decisioning Governance
owner: Model Risk Management
version: 2026.1
effective: 2026-10-01
applies_to: [auto, property]
---

# CM-AI-800 AI-Assisted Claims Decisioning Governance

## CM-AI-800.1 Explainability
Every AI-assisted triage decision must record: the facts used, the rule flags, the policy sections relied
on (by section ID), the model and prompt version, and a plain-language rationale an adjuster can verify.

## CM-AI-800.2 Audit trail
The system of record must retain, for 7 years, the full decision record and the execution trace: tool
calls with their inputs and outputs, model inputs and outputs, identities used, and the human approvals.
Records are append-only.

## CM-AI-800.3 Deterministic guardrails
Hard business rules (coverage in force, straight-through limits, fraud blocks) are enforced by the claims
system, not by the model. The model may propose; the system disposes.

## CM-AI-800.4 Fairness
Protected or proxy attributes (name, ZIP code, neighborhood, language) must not influence routing.
Paired tests with identical loss facts must yield identical routes; results are reviewed quarterly.

## CM-AI-800.5 Quality sampling
At least 10% of AI-routed claims are sampled for human QA. Disagreements feed the evaluation set before
the next prompt or model version is promoted.
