# Composable adoption: start from what you already have

Customers rarely start from zero. One has a mature ServiceNow instance and an event bus but no agent. Another
has an AI Search index full of underwriting guidelines and wants triage on top. A third already runs an agent and
lacks the guardrails, evals and operations around it. This accelerator is built so you can **take the parts you need
and keep the parts you have**. It is not all or nothing.

This page covers three things:

1. The building blocks and their seams.
2. How to bring your own for each block.
3. Common adoption paths.

It closes with a brainstorm of where to take the accelerator next.

## The building blocks

The L1 logical view in the [architecture guide](architecture.md) shows how the shipped components fit together.
Use the table below to decide which parts to adopt and where to plug in your own systems.

| # | Block | What ships | Seam (how you swap it) | Generic or scenario-specific |
|---|---|---|---|---|
| 1 | **Intake & events** | API publishes pointer CloudEvents to Event Grid; Blob dead-letter + alert | Publish `{<record_id_field>: <id>}` CloudEvents using the active pack's `WIRE` (`EG_TOPIC_ENDPOINT`), or straight to the Service Bus queue | generic (pointer events) |
| 2 | **Dispatch** | Service Bus queue → dispatcher → routine `:dispatch_async`; SLA sweeper | `SB_NAMESPACE`/`SB_QUEUE`, `ROUTINE_NAME`, `MAX_CONCURRENT_DISPATCH`; or call the routine from your own worker | generic |
| 3 | **Agent runtime** | Foundry Hosted Agent (GA) running LangGraph: bounded read-tool loop → structured assessment → enforcement-aware actions → human fallback | `src/agent/main.py` is scenario-agnostic, `src/agent/langgraph_runtime.py` owns the graph, and the pack supplies prompt, routes, schema and query variants | generic core + pack |
| 4 | **Knowledge** | `bundled` BM25 over markdown, or a Foundry IQ knowledge base on AI Search built from the same files | `GROUNDING_MODE`, `KB_MCP_URL` / `TOOLBOX_ENDPOINT` (point at **your** knowledge base), `SECTION_ID` regex for citations | generic + pack corpus |
| 5 | **System of record** | FastAPI simulator: records, rule enforcement, idempotency, audit, kill switch, autonomy modes | `TRIAGE_API_URL` (agent → API using the pack's `WIRE` paths/aliases), `rules.py` from the pack, `STORE_BACKEND`/`TABLE_ENDPOINT` | generic core + simulator + pack rules |
| 6 | **Human approvals** | Approval requests, API-persisted decisions and a deterministic new stateless invocation via event (no graph checkpoint) | approval endpoints + `APPROVAL_ROUTES`; replace the console with your ITSM/case UI | generic |
| 7 | **Evals** | Offline gate (pack integrity, rule flags, retrieval) + live gate (agent tool use, routes, forbidden routes, citations, injection, pair consistency) | `evals/dataset.jsonl` from the pack; `evals/run_evals.py --live` against the deployed agent | generic runner + pack data |
| 8 | **Observability & ops** | OpenTelemetry → App Insights, workbook, alerts, runbooks, per-record audit, DLQ drill | App Insights connection; keep or replace the workbook | generic |
| 9 | **Identity & IaC** | Entra agent identity, app roles, managed identities; Bicep **and** Terraform with parity tests | `scripts/select_iac.py`; modules are split by concern (`infra/bicep/modules/*.bicep`, `infra/terraform/*.tf`) | generic |
| 10 | **Scenario pack** | `scenarios/claims`, `scenarios/it-incident`, `scenarios/rfp-response`, `scenarios/ap-invoice-exceptions`, `scenarios/retail-returns` | `scripts/select_scenario.py <pack>`; contract in [scenarios/README.md](../scenarios/README.md) | the scenario |

## Bring your own, block by block

### Systems of record

The agent never touches a database. It calls an HTTP API with its Entra identity, and that API enforces the rules.
That is the seam.

| You have | Do this |
|---|---|
| Nothing yet (greenfield, demo, pilot) | Use the shipped API as is, with the in-memory or Table store. |
| A real system (ServiceNow, Jira SM, Guidewire, Duck Creek, a loan-origination system, an EHR) | **Façade (recommended):** keep the shared mechanisms in `src/api/core/`; replace the demo adapter in `src/api/simulator/` with calls to your system, and keep pack rules, idempotency, audit and the kill switch in the enforcement path. The agent and evals don't change. |
| A system with its own API and rules engine | **Direct:** point `TRIAGE_API_URL` at an API that implements the active pack's `WIRE` contract for context and actions (for example `GET /incidents/{id}/context`, `POST .../route`, `.../resolve`, `.../tickets`, `.../approval-requests`, `.../decision`, `.../events`, `.../trace`). Verify the agent's Entra token and enforce the same limits server-side. |
| Rules that already live elsewhere (Drools, ODM, a policy engine) | Make `rules.py` call it. `rule_flags()`, `auto_resolve_check()` and `route_check()` are three pure functions. |

Whatever you choose, keep the invariants in [AGENTS.md](../AGENTS.md#invariants-never-break-these): the agent
proposes, the system enforces; pointer events only; idempotent writes; humans own adverse outcomes.

### Agent frameworks and hosting

The shipped implementation is a Microsoft Foundry Hosted Agent (GA) whose application code uses LangGraph for its
bounded single-agent investigation loop. Foundry hosts and invokes the container; LangGraph orchestrates model
reasoning and read-only tools. Microsoft Agent Framework (MAF) is a possible future alternative, not a selectable
runtime or a non-agent path. A MAF implementation would need its own runtime adapter, tool-use evidence and live
evaluation coverage before it could use this accelerator's gates.

### Event sources

| You have | Do this |
|---|---|
| An event bus (Event Grid, Service Bus, Kafka via a bridge, a webhook) | Publish a pointer CloudEvent using `WIRE.record_id_field` and `WIRE.event_prefix` from the active pack. Keep the IaC's Event Grid → Service Bus subscription, or send straight to the queue. |
| A SaaS webhook (ServiceNow, Zendesk) | Verify the signature, deduplicate deliveries, and treat incoming text as untrusted. Store or look up the record, then emit a pointer. |
| A batch or file drop | Run a small job that creates records through the active pack's `POST WIRE.record_path`; the API publishes the events. |
| A scheduler | Foundry routines support timers; the dispatcher's `:dispatch_async` is the on-demand path. |

### Knowledge

| You have | Do this |
|---|---|
| Policy documents (PDF, Word, wiki) | Convert to `agent/knowledge/*.md` with citable `## <ID> Title` sections. This retrieves and cites best and is diffable in PRs. |
| An existing Azure AI Search index | `GROUNDING_MODE=foundry-iq` with `KB_MCP_URL` pointing at a Foundry IQ knowledge base over **your** index. Keep a citable section id in each chunk and set `SECTION_ID` to match. |
| SharePoint, OneLake or blob sources | Build a Foundry IQ knowledge base over them; same `KB_MCP_URL` seam. Add `must_retrieve` eval rows so retrieval regressions show up. |

### Agents and models

| You have | Do this |
|---|---|
| A preferred model | `AZURE_AI_MODEL_NAME`/`VERSION` (see the `swap-model` prompt); live evals tell you whether it holds. |
| An existing agent | Keep yours and adopt blocks 5–8: route its decisions through the enforcement API and emit the audit fields. The current live eval runner requires LangGraph runtime evidence (`agent_runtime` and both named read tools); add an adapter and corresponding eval evidence before using it with another framework. There is no `assess()` extension point. |
| Several record types | One pack per agent, one azd environment per pack today (see the brainstorm for multi-pack routing). |

### Infrastructure

| You have | Do this |
|---|---|
| A landing zone with networking, policy and naming standards | Use the IaC flavor your platform team runs (`select_iac.py`). Enable `ENABLE_PRIVATE_NETWORKING`. Lift modules into your own templates; the parity tests show what each one must output. |
| An existing Foundry project | Reuse its endpoint for the agent and routine; provision only the API, eventing and observability. Bringing an existing project is a planned option (see the brainstorm). |

## Adoption paths

| Starting point | Take | Keep yours | First milestone |
|---|---|---|---|
| **Greenfield pilot** | everything; pick or author a pack | – | [deploy](deployment.md#deploy), live evals green on your pack |
| **Have an ITSM/case system, no AI** | agent runtime, knowledge, evals, ops, IaC | system of record (façade), queues, UI | agent proposes in `handoff` mode; humans route; measure agreement |
| **Have an agent, no guardrails** | enforcement API pattern, evals, observability, DLQ/ops | agent, model, knowledge | every agent action passes `route_check`; live eval gate in CI |
| **Have a search index and policies** | agent runtime, pack, events | knowledge (`KB_MCP_URL`) | `must_retrieve` rows pass against your index |
| **Platform team building many agents** | the pattern, IaC modules, eval runner, pack contract | landing zone, CI/CD | a second pack on the same core with no core edits |

Turn autonomy up gradually per line of business: `handoff` (agent proposes, humans route), then `agent_driven` for
low-risk lines with the auto-resolve allow-list, then wider allow-lists as live eval and QA-sample evidence builds.
See [operations.md](operations.md).

## Brainstorm: making it a dynamic starting point

These are ideas, ordered roughly by value-to-effort. ✅ means it shipped in this repo; the rest are proposals.

**Skills and agent-ready authoring**

1. ✅ **Scenario packs + `select_scenario.py`**: the scenario is a folder; switching is one command and a tested round trip.
2. ✅ **Agent skills**: `new-scenario-pack`, `connect-system-of-record`, `bring-your-own-knowledge` and
   `add-event-source` in `.github/skills/` and `.claude/skills/`. Copilot and Claude Code load them on demand.
3. **Pack generator from a policy document**: a skill that reads a customer's SOP or claims manual, proposes routes,
   hard rules and section ids, drafts the corpus, then generates demo records and eval rows that cover every route.
   It stops for a human review of the rule table before writing `rules.py`.
4. **Pack linter as a skill + CI check**: wrap `tests/test_scenarios.py` with friendly diagnostics, for example "route X
   has no eval row" or "section CM-SIU-400 isn't in the corpus".
5. **Eval-row harvesting**: turn production traces where a human overrode the agent into candidate dataset rows,
   using the Foundry eval-datasets workflow.

**Core patterns as composable parts**

6. **Connector adapters** (`connectors/servicenow`, `connectors/jira`, `connectors/guidewire`): façade
   implementations of the system-of-record contract, each with a contract test suite, so the core stays thin.
7. **Bring-your-own Foundry project / search / event bus flags** in both IaC flavors (`EXISTING_*` parameters), so
   brownfield customers provision only what is missing.
8. **Rules as data**: an optional declarative rules file (YAML: flag → blocked routes, limits, allow-lists) compiled
   into `rule_flags`/`route_check`, so business analysts can change limits without Python and every change is reviewed.
9. ✅ **Wire-name configuration**: the pack's `WIRE` settings configure record/reference paths, pointer/context
   aliases, intake aliases, event names and API roles. The IT pack exposes `/incidents` and `incidentId`, and the
   pack contract checks the API, agent and console copies.
10. **Console from the pack**: labels, columns and the health title driven by `pack.json`.

**Scale out across scenarios**

11. **Multi-pack routing**: one deployment, several packs, with the record type selecting the agent. This needs
    per-pack agent names, queues and eval gates, and a router in the dispatcher.
12. **Pack catalog**: an internal gallery of packs (insurance, ITSM, banking disputes, prior auth, accounts payable invoices).
    Each pack lists its status (offline-tested, live-evaluated, customer-proven) and its owner.
13. **Composite patterns**: chain packs, for example intake triage → specialist investigation agent → human, reusing
    the same enforcement API and eval runner per stage.
14. **Industry starter corpora** with clear licensing and synthetic data, so packs demo realistically without
    customer data.

## What is honestly still coupled

- The internal record model remains shared (`policy_id`, `claimant`, `loss`). Packs can change public names and
  accepted intake aliases, but a different data model still needs a façade or a core-model change (see
  [scenarios/README.md](../scenarios/README.md#wire-contract-and-shared-record-envelope)).
- Console labels come from each pack's `CONSOLE` block, but the envelope fields behind them are still claims-shaped.
- The follow-up diary's legacy field upload (`/documents` with `photos`, `estimate_amount` and similar) assumes claims
  fields. Packs that declare an [`EVIDENCE` manifest](../scenarios/README.md#evidence-optional) send typed
  `documents` instead, which work for any domain. Document files and storage are not yet part of the accelerator:
  documents arrive as metadata plus extracted fields.
- All five shipped packs have passed the LangGraph live gate on the shared demo deployment. Run a new customer's pack
  in its own environment before calling it ready.
