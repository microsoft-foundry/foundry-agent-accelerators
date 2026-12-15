---
mode: agent
description: Re-target the accelerator to a new use case or industry (author or activate a scenario pack)
---

Re-target this accelerator to the use case the user describes (for example IT incidents, loan applications,
patient referrals, chargebacks, supplier invoices) by authoring a **scenario pack** under `scenarios/<pack>/`.
If the user hasn't described the use case, ask for: the record type, the reference entity it's checked against,
4-8 routes, which routes need human approval, the hard rules (facts that must force or block a route), and where
the policy/runbook text comes from.

Read first: AGENTS.md, scenarios/README.md (the pack contract and record envelope), the skill
.github/skills/new-scenario-pack/SKILL.md, and the closest worked pack (scenarios/it-incident/ or scenarios/claims/).

If a pack for the use case already exists, just activate it: `python scripts/select_scenario.py <pack>`.

Steps (edit only files under scenarios/<pack>/; never the copies in src/ or evals/):
1. `Copy-Item -Recurse scenarios/it-incident scenarios/<pack>`; update `pack.json`.
2. `api/rules.py`: QUEUES (every route except auto_resolve, plus needs_info and supervisor_review),
   APPROVAL_ROUTES, DEFAULT_CONFIG modes per lob, `rule_flags()` (`missing` list required, `amount` optional; name
   other flags in the domain's vocabulary; risk flags only from structured fields), `auto_resolve_check()`,
   `route_check()`, RECORD_PREFIX, RESOLUTION_OUTCOME, `history_view()`.
3. `agent/knowledge/`: the corpus. Front matter: id, title, owner, version, effective, applies_to. One
   `## <SECTION-ID> Title` heading per citable passage; ids must match SECTION_ID.
4. `agent/scenario.py`: AGENT_NAME, PROMPT_VERSION, RECORD_ID, KNOWLEDGE_LABEL, SECTION_ID, ROUTES (keep
   auto_resolve and needs_info), APPROVAL_ROUTES, SYSTEM (one line per route; keep the untrusted-input paragraph),
   SCHEMA (keep field names), `policy_queries()`, RECORD_NOUN, FALLBACK, APPROVAL_KINDS. Optionally keep the
   follow-up diary (FOLLOW_UP, MISSING_LABELS, follow_up_message); omit FOLLOW_UP to turn it off.
5. `console/scenarios.py`: 6-12 demo records mapped onto the envelope that exercise every route, an injection
   attempt and a matched pair.
6. `evals/dataset.jsonl`: one row per demo record with expected_routes, forbidden_routes, expected_flags,
   must_retrieve, should_cite.
7. Run `python -m pytest -q tests/test_scenarios.py` (contract + swap round trip) and fix until green. Then
   `python scripts/select_scenario.py <pack>`, `python evals/run_evals.py` and `python -m pytest -q tests`.
   `select_scenario.py` renames the agent in azure.yaml, both IaC flavors and evals/eval.yaml.
8. Add the pack to the table in scenarios/README.md and docs/adapt-to-your-scenario.md.

Report: the route table, the rules you encoded server-side, the envelope mapping, and anything left claims-flavored.
