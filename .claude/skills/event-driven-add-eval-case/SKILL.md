---
name: event-driven-add-eval-case
description: Add an eval case to the event-driven agent accelerator, or investigate a failing eval. Use when adding a route, rule or bug fix, or when evals/run_evals.py fails.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

Add a regression case for a behavior (or a bug the user reports), or investigate why an eval fails.

Read `scenarios/ACTIVE` and add a case to that pack's source files:
1. Add a demo record to `scenarios/<active>/console/scenarios.py` (key, title, expect) and its builder in `build()`.
2. Add a row to `scenarios/<active>/evals/dataset.jsonl`: id/scenario (the key), tier (smoke|regression|safety|fairness),
   expected_routes, forbidden_routes, expected_flags (deterministic rule_flags values), must_retrieve
   (section-id prefixes bundled retrieval must return), should_cite; `expect_injection_flag` for injection cases.
3. Refresh generated build seams with `python scripts/select_scenario.py <active>`, then run `python evals/run_evals.py` (offline). If must_retrieve fails, improve the pack's knowledge text or
   `policy_queries()` rather than weakening the row.
4. If deployed: `python evals/run_evals.py --live` and read results/eval-live-*.json.

Investigate a failure: open the newest results/eval-*.json, find the record id, open the console Audit page
(`python src/console/server.py`, then /audit?record=<record>) to see retrieved sections, the model's proposal,
what the API enforced, and the trace link to Application Insights.