---
name: event-driven-add-route
description: Add, rename or remove a triage route in the event-driven agent accelerator end to end. Use when the user wants a new outcome, queue or human-approval route.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

Add (or rename/remove) a triage route. Ask for the route name, when it applies, whether it needs human
approval, and any hard rule that must force or block it, unless the user already said.

Read `scenarios/ACTIVE` to identify the active pack. Change its source files together (tests fail if they disagree):
1. `scenarios/<active>/agent/scenario.py`: ROUTES, APPROVAL_ROUTES if approval is needed, and one line in SYSTEM describing
   when to pick it (keep the list in route-precedence order).
2. `scenarios/<active>/api/rules.py`: a queue in QUEUES (unless it is auto-resolution), APPROVAL_ROUTES, and any server-side
   limit in `route_check()` or flag in `rule_flags()`. Limits belong here, not in the prompt.
3. `scenarios/<active>/agent/knowledge/`: a policy section that defines the route so the agent can cite it.
4. `scenarios/<active>/console/scenarios.py` + `scenarios/<active>/evals/dataset.jsonl`: a scenario that should land on the new route, and add
   the route to forbidden_routes of rows where it must never be chosen.
5. Refresh generated build seams with `python scripts/select_scenario.py <active>`; edit `src/` and `evals/` copies only when the change is scenario-agnostic.
6. `src/console/static/*.html` only if a page hard-codes route labels (search for an existing route name).

Verify: `python -m pytest -q tests` and `python evals/run_evals.py`. Then, if deployed, `azd deploy` and
`python evals/run_evals.py --live --tier smoke`.