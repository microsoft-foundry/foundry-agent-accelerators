# Adapt the accelerator to your scenario

The accelerator implements a general pattern: **one business record arrives → an agent assesses it against your
policy → proposes one route → your system enforces the rules → humans own high-stakes outcomes.** Insurance
claims are just the shipped example.

## Is this a fit?

Good fits have most of these traits:

- A steady stream of records that each need a routing or disposition decision: a queue, an inbox or a work list.
- Free text or semi-structured input that rules engines handle poorly.
- A written policy, runbook or playbook that people already follow (the agent can cite it).
- A few hard rules that must never be broken (limits, eligibility, compliance). These become server-side checks.
- Some outcomes that must stay with humans (denials, large amounts, legal exposure).

Poor fits: open-ended conversations (use a chat or voice agent), sub-second decisions (use a dedicated scoring
path), or decisions that need no language understanding (use a rules engine). Multi-agent orchestration is not
part of this accelerator. See [the pattern](PATTERN.md) and [design decisions](design-decisions.md).

## Related use cases and industries

| Industry | Record | Hard rules (server-side) | Approval routes (humans) | Knowledge to cite |
|---|---|---|---|---|
| **Insurance** (shipped) | FNOL claim | policy in force, fraud flags, auto-resolve limit | large loss, coverage question | claims manual |
| Insurance | underwriting submission | appetite, limits, sanctions hits | decline, refer to senior underwriter | underwriting guidelines |
| **IT operations** ([scenario pack](../scenarios/it-incident/)) | incident / alert | security indicators, tier-1 outage | major incident, change review | runbooks, service catalog |
| IT / HR | employee service request | entitlement, approval chain | access to sensitive systems | HR / IT policy |
| Manufacturing | quality inspection exception | lot status, severity thresholds | disposition, recall | quality procedures |
| Logistics | shipment exception | delivery commitments, credit limits | costly reroute, credit exception | carrier contracts, runbooks |
| Telecom / utilities | outage report | escalation severity, dispatch authority | field dispatch, exceptional remedies | incident procedures |
| Banking | card dispute / chargeback | dispute window, amount limits, fraud score | write-off, customer contact | network rules, ops manual |
| Banking | small business loan application | KYC complete, credit thresholds | decline, credit committee | credit policy |
| Healthcare | referral / prior authorization | coverage, required documents | denial, medical director review | clinical criteria, payer policy |
| Public sector | permit / benefits application | eligibility, completeness, deadlines | denial, appeal | statute, program rules |
| Retail / e-commerce ([shipped pack](../scenarios/retail-returns/README.md)) | return or refund request | return window, value limits, abuse flags | high-value refund | returns policy |
| Procurement / accounts payable ([shipped pack](../scenarios/ap-invoice-exceptions/README.md)) | supplier invoice | 3-way match, duplicate detection, vendor status, bank-change verification | exceptions above limit, payment security | accounts payable policy |
| Sales ([shipped pack](../scenarios/rfp-response/README.md)) | request for proposal | bid eligibility, deadline checks | exceptions, public-sector review | bid policy |
| Legal / procurement | contract or NDA intake | approved templates, deviations | nonstandard terms | contract playbook |
| Security operations | security alert | severity, allowed escalation paths | production containment | response procedures |
| Software | issue or PR intake | ownership, label and assignment permissions | disposition of contested issues | contribution guide |
| Customer service | email / case | SLA, VIP, legal keywords | complaints to regulator, legal | service playbook |

Use the [workload quadrant](diagrams/08-workload-quadrant.svg) to pick a first workflow. Start where manual
volume is meaningful and routing mistakes are easy to reverse. These examples are adoption ideas, not shipped
integrations or permission to automate regulated decisions.

Everything scenario-specific lives in a **scenario pack** ([scenarios/README.md](../scenarios/README.md)); the runtime, API plumbing, events,
identity and IaC are shared core. Five packs ship: `claims`, `it-incident`, `rfp-response`, `ap-invoice-exceptions`
and `retail-returns`. See the [README evidence summary](../README.md#how-it-works) for evaluation status. A tested
swap round trip proves `python scripts/select_scenario.py <pack>` works end to end for every pack. Each pack maps its domain onto one
internal record envelope and defines its public API/event names in
`WIRE`. The IT pack exposes `/incidents`, `incidentId`, `/services` and `Incidents.*`; the shared internal field
mapping is documented in [scenarios/README.md](../scenarios/README.md).

If you already run a system of record, search index, event bus or agent, see
[composable adoption](composable-adoption.md) for how to reuse it.

## What to change

| Layer | File(s) | Reuse as is? |
|---|---|---|
| Agent runtime | `src/agent/main.py`, `knowledge_local.py` | ✅ (pack hooks: `RECORD_NOUN`, `FALLBACK`, `APPROVAL_KINDS`) |
| Infrastructure (Bicep + Terraform), hooks, CI | `infra/`, `scripts/`, `.github/` | ✅ (`select_scenario.py` renames the agent) |
| Event pipeline, dispatcher, sweeper | `src/api/simulator/app.py` | ✅ demo implementation; isolate/replace workers and system-of-record routes for production |
| Shared auth, storage and idempotency | `src/api/core/` | ✅ reusable mechanisms; keep their invariants when adapting |
| Demo API request models | `src/api/simulator/models.py` | ✏️ pack `WIRE` aliases or replace with the customer's API models |
| **Agent pack** | `scenarios/<pack>/agent/scenario.py` | ✏️ routes, prompt, schema, queries, fallbacks |
| **Knowledge** | `scenarios/<pack>/agent/knowledge/*.md` | ✏️ your policy / runbook |
| **Business rules** | `scenarios/<pack>/api/rules.py` | ✏️ flags, limits, queues, approvals |
| Demo data | `scenarios/<pack>/console/scenarios.py` | ✏️ |
| Eval cases | `scenarios/<pack>/evals/dataset.jsonl` | ✏️ |
| Pack wire names | `pack.json` `wire`, mirrored `WIRE` in the agent, rules and console seams | ✏️ configure paths, aliases, event names and roles |

`scripts/select_scenario.py <pack>` copies the pack into `src/` and `evals/`. Edit the pack, never the copies;
`--check` and the tests catch drift.

## Step by step

The fastest path is an AI coding agent. Open the repo in VS Code with Copilot (agent mode) or in Claude Code and use
the **`new-scenario-pack`** skill (or the **`/new-scenario-pack`** prompt/command) with a description of your use case. The tests tell
it when it's done.

By hand:

1. **Start from the closest pack.** `Copy-Item -Recurse scenarios/it-incident scenarios/<pack>` and update `pack.json`.
2. **Design the routes.** List 4–8 routes in precedence order. Keep `auto_resolve` (it may never fire) and
   `needs_info`. Mark the routes that need human approval.
3. **Write the hard rules** in `api/rules.py`. For each rule, decide whether it's a *flag* (a fact the agent must
   respect, computed in `rule_flags()` from structured fields) or a *limit* (an action the API must block, in
   `auto_resolve_check()` or `route_check()`).
4. **Bring the knowledge.** Convert the relevant policy into `agent/knowledge/*.md` with citable section ids. Short,
   specific sections retrieve and cite better than long documents.
5. **Edit `agent/scenario.py`**: name, routes, prompt, schema, queries, fallbacks.
6. **Demo data and evals.** Add 6–12 records to `console/scenarios.py` that cover every route, one injection attempt
   and one matched pair, then add the matching rows to `evals/dataset.jsonl`.
7. **Verify** with `python -m pytest -q tests/test_scenarios.py` (pack contract plus swap round trip), then
   `python scripts/select_scenario.py <pack>`, `python -m pytest -q tests` and `python evals/run_evals.py`. Then run
   `azd provision && azd deploy --all` in a new environment and `python evals/run_evals.py --live`.

## Connecting to a real system of record

The shipped API is a **simulator**: a small system of record so the accelerator runs end to end. In production, choose one of these:

- **Wrap your system.** Keep `src/api` as a thin façade over your real system (claims platform, ITSM, LOS, EHR). It still
  publishes pointer events, enforces rules and records decisions. This is the lowest-risk option.
- **Emit events from your system.** Have the system publish `{id}` events to the Event Grid topic. Keep the dispatcher.
  Point the agent's API calls at your system's API, which must enforce the same rules with the agent's Entra identity.

Either way, keep the invariants in [AGENTS.md](../AGENTS.md#invariants-never-break-these). The
`connect-system-of-record` skill and [composable-adoption.md](composable-adoption.md#systems-of-record) walk through both.
