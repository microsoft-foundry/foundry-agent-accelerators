---
name: new-scenario-pack
description: Create or switch a scenario pack so this event-driven agent accelerator serves another business (IT incidents, loan applications, prior authorization, disputes, invoices...). Use when the user wants to re-target, swap scenarios, add an industry, or activate an existing pack.
---

# New scenario pack

A scenario pack lives in `scenarios/<pack>/`; the core (agent runtime, API plumbing, events, IaC) does not change.
Contract and examples: `scenarios/README.md`. Closest worked pack: `scenarios/it-incident/`.

## Switch to an existing pack

```powershell
python scripts/select_scenario.py --list
python scripts/select_scenario.py <pack>
python -m pytest -q tests; python evals/run_evals.py
```

On a live environment, inspect `azd provision main --preview` (Terraform: `azd provision --preview`) before applying infrastructure changes. Apply provisioning
only when the preview contains changes you intend to make; if it shows unrelated drift, do not apply it just to switch
packs. Deploy the required services individually and verify the routine target. With `GROUNDING_MODE=foundry-iq`, run
`python scripts/hooks/postprovision.py` after the change; it re-indexes the knowledge base and removes sections no
longer in the corpus.

## Author a new pack

1. **Interview** (ask only for what's missing): record type, the reference entity it's checked against, 4-8 routes in
   precedence order, which routes need human approval, the hard rules, the source policy text, and which lines of
   business may be `agent_driven` vs. `handoff`.
2. `Copy-Item -Recurse scenarios/it-incident scenarios/<pack>`. Edit only files under `scenarios/<pack>/`.
3. `pack.json`: name, title, industry, agent_name, record_noun, record_prefix, reference_entity, routes,
   approval_routes and the pack's `wire` contract (public record/reference paths and ID fields, context keys,
   intake aliases, CloudEvent source/type prefix, and API role names). Mirror the applicable `WIRE` values in
   `api/rules.py`, `agent/scenario.py` and `console/scenarios.py`; keep their shared internal record envelope aligned.
4. `api/rules.py` **first**, because rules are the guardrails. Set:
   - `QUEUES`: every route except auto_resolve, plus `needs_info` and `supervisor_review`
   - `APPROVAL_ROUTES` and `DEFAULT_CONFIG.modes` (per lob)
   - `rule_flags()`: `missing` (list) is required and `amount` (number) is optional; name every other flag in the
     domain's own vocabulary (no claims names such as `hard_fraud_flags`)
   - `WIRE` role names, `auto_resolve_check()`, `route_check()`, `RECORD_PREFIX`, `RESOLUTION_OUTCOME`,
     `history_view()`
   - optional `brief_check(record, flags, brief)` when the brief makes claims the system of record can verify
     (commitments, certifications, prices); the API flags, audits and shows violations without blocking the item

   Risk flags must come from **structured fields**, never free text. Facts the model must not get wrong (an
   attestation registry, an entitlement, a limit) belong in `rule_flags`, where the agent reads them and the API
   can enforce them.
5. `agent/knowledge/*.md`: front matter plus one `## <SECTION-ID> Title` per citable passage. Use the lifecycle
   fields (`status`, `effective`, `expires`, `supersedes`) so only the current source of truth is retrieved
   (`scenarios/README.md` → "agent/knowledge/*.md").
6. `agent/scenario.py`: AGENT_NAME (= agent_name), RECORD_ID, SECTION_ID, ROUTES (keep auto_resolve, needs_info),
   APPROVAL_ROUTES, SYSTEM (describe every route; keep the untrusted-input paragraph), SCHEMA, `policy_queries()`,
   RECORD_NOUN, FALLBACK (queues only, never an approval route), APPROVAL_KINDS. Omit FOLLOW_UP unless the user wants
   the reminder diary. Name SCHEMA assessment fields in the domain's vocabulary too.
7. `console/scenarios.py`: 6-12 records covering every route, one prompt-injection record, one matched pair; map the
   domain onto the envelope (`scenarios/README.md` → "The record envelope"). Add a `CONSOLE` dict for the console's
   domain labels. If the pack has an `EVIDENCE` manifest, give evidence entries optional `file` specs (short PDFs as
   data, photo sets from a few small images in `console/assets/`) so demos show real documents; no rendering code
   (`scenarios/README.md` → "Simulated files").
8. `evals/dataset.jsonl`: one row per scenario. Every route appears in some `expected_routes`; every
   `must_retrieve` id exists in the corpus.
9. Verify: `python -m pytest -q tests/test_scenarios.py` (wire-contract consistency + swap round trip), then
   `python scripts/select_scenario.py <pack>; python scripts/select_scenario.py --check; python evals/run_evals.py;
   python -m pytest -q tests`. With the new pack active, everything must pass; tests marked
   `reference_pack("claims")` are claims regression tests and are reported as skipped, not failed.
   Swap back with `python scripts/select_scenario.py claims` unless the user wants the new pack active.

## Contract checklist (what `tests/test_scenarios.py` enforces)

- `pack.json` `agent_name`, `record_prefix`, `routes`, `approval_routes`, `wire` equal the code; `wire` minus `roles`
  is identical in `agent/scenario.py` and `console/scenarios.py`.
- `RECORD_ID` fullmatches `<record_prefix>-1A2B3C`; `SECTION_ID` matches the start of every knowledge section.
- `SCHEMA` is strict (`additionalProperties: false`) and its `route` enum equals `ROUTES`; `SYSTEM` names every route.
- `QUEUES` covers every route except `auto_resolve`, plus `needs_info` and `supervisor_review`.
- `FALLBACK` route values are queues and not approval routes.
- `rule_flags()` returns `missing` as a list (and `amount`, if present, as a number) for every demo scenario.
- Outside the claims pack, `rule_flags`, `SCHEMA` and `SYSTEM` use no claims vocabulary, and the core never does.
- Dataset: one row per `SCENARIOS` key; `BURST_MIX` ⊆ `SCENARIOS`; at least one `expect_injection_flag` row and one
  `consistency_group` pair; every route in some `expected_routes`; every `must_retrieve`/`should_cite` id in the corpus.
- **Ordering:** for each row, the first `expected_routes` entry that is not `auto_resolve` or an approval route must be
  accepted by `route_check` for that record (the API contract test routes there). Rows whose
  `forbidden_routes` contain `auto_resolve` must be refused by `auto_resolve_check`.

## How the agent uses the pack at run time

The hosted agent is a bounded LangGraph loop (`src/agent/langgraph_runtime.py`) with two **read-only** tools, both
required before it answers, and at most 6 tool calls:

- `search_policy(query)`: in-force knowledge sections; every search also runs the pack's `policy_queries(ctx)`.
- `inspect_related_history()`: the API's `/context` (reference data, prior records via `history_view`, `rule_flags`).

The answer is `SCHEMA` via structured output; citations must be section ids the tools returned. Writes happen only
afterwards, through the API, in `main.decide()`. Prefer new `rule_flags` keys over new tools; see
`scenarios/README.md` → "How the agent runtime uses the pack" before adding a tool.

Report the route table, the server-side rules, the envelope mapping, and anything left claims-flavored.
