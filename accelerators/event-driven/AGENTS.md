# AGENTS.md — guide for AI coding agents (GitHub Copilot, Claude Code, Cursor, Codex)

Read this first. It is the fastest way to understand and safely change this repo. Humans should start with
[README.md](README.md); everything here is also true for them.

## What this repo is

An **event-driven agent** on Microsoft Foundry: a business record arrives, an event is published, a
Foundry **routine** runs a **hosted agent** that reads the record, retrieves policy, proposes one route with
citations, and a **system-of-record API enforces** the business rules. Humans approve high-stakes routes.
Shipped scenario: insurance FNOL claims triage. Designed to be re-targeted (IT incidents, loan applications,
patient referrals, disputes, supplier invoices, ...).

```
API (src/api) --pointer event--> Event Grid --> Service Bus --> dispatcher (in API) --:dispatch_async--> routine
     ^                                                                                                   |
     |------------- agent reads record, proposes route, writes decision (Entra agent identity) <-- hosted agent (src/agent)
```

## Repo map (where to change what)

**Everything scenario-specific lives in `scenarios/<pack>/`; `scripts/select_scenario.py` copies the active pack into the `src/` and `evals/`
seams below. Edit the pack, never the copies** (`--check` and `tests/test_scenarios.py` fail on drift). Contract:
[scenarios/README.md](scenarios/README.md).

| Path | What | Change it to... |
|---|---|---|
| `scenarios/<pack>/` | **Scenario pack** (source of truth): `pack.json`, `agent/scenario.py`, `agent/knowledge/`, `api/rules.py`, `console/scenarios.py`, `evals/dataset.jsonl`. Ships `claims`, `it-incident`, `rfp-response`, `ap-invoice-exceptions` and `retail-returns` | change or add a business scenario |
| `scenarios/ACTIVE` | name of the active pack | written by `select_scenario.py` only |
| `src/agent/scenario.py` | *copy of the active pack's* agent pack: agent name, routes, system prompt, output JSON schema, retrieval queries, citation id regex, optional `RECORD_NOUN`/`FALLBACK`/`APPROVAL_KINDS`/`FOLLOW_UP` | edit `scenarios/<pack>/agent/scenario.py` instead |
| `src/agent/knowledge/*.md` | *copy of the active pack's* corpus. One passage per `## <SECTION-ID> Title` heading. Indexed by both grounding modes | edit `scenarios/<pack>/agent/knowledge/` |
| `src/agent/main.py` | Scenario-agnostic Responses host, LangGraph wiring, enforcement-aware actions and tracing | rarely; prefer the pack |
| `src/agent/langgraph_runtime.py` | Bounded LangGraph reason-and-act graph with required read-only policy/history tools | add or adapt investigation tools; preserve the budget and API enforcement |
| `src/agent/knowledge_local.py` | Bundled BM25 retrieval (`GROUNDING_MODE=bundled`) and the knowledge lifecycle (`in_force_sections`: status/effective/expires/supersedes) shared with the Foundry IQ upload | tune retrieval |
| `src/api/rules.py` | *copy of the active pack's* **business rules**: queues, approval routes, deterministic flags (`rule_flags`), server-side limits (`route_check`), autonomy config, `RECORD_PREFIX` | edit `scenarios/<pack>/api/rules.py` |
| `src/api/simulator/app.py` | Demo system-of-record API + dispatcher + SLA sweeper; public paths and aliases come from the active pack's `WIRE` | replace with a customer adapter (`connect-system-of-record` skill) |
| `src/api/core/` | Shared auth, storage and idempotency mechanisms; top-level `auth.py`, `store.py` and `app.py` preserve import compatibility | preserve core invariants when adapting |
| `src/console/` | Local operator console (submit scenarios, approvals, audit, health). `scenarios.py` = *copy of the active pack's* demo data. Colors are light/dark tokens in `static/theme.css` (no hex in pages); the architecture page reuses the L1 PNG from [the architecture docs](docs/architecture.md) | console UX |
| `infra/bicep/` and `infra/terraform/` | **Two equivalent IaC flavors.** Same resources, roles, settings and outputs | any infra change: **change both** |
| `infra/shared/workbook.json` | Azure Monitor workbook used by both flavors | dashboards |
| `scripts/hooks/` | azd `preprovision` (clear stale API image and agent identity), `predown` (confirmed Foundry cleanup for dedicated deployments), `postprovision` (verify event subscription; seed reminder toolbox, Foundry IQ knowledge base (pruning stale sections) and knowledge toolbox) and `postdeploy` (bootstrap agent identity roles, health/readiness check) | deployment lifecycle |
| `scripts/select_iac.py` / `select_scenario.py` | Switch Bicep <-> Terraform / switch the active scenario pack | |
| `evals/` | `dataset.jsonl` (*copy of the active pack's*; one row per scenario), `eval.yaml` (thresholds), `run_evals.py` (offline + `--live`, opt-in `--foundry` report via `foundry_evals.py`) | add a case per new behavior, in the pack |
| `../../.claude/skills/event-driven-*` | Agent skills at the repository root (Copilot and Claude Code both load `.claude/skills/`): task recipes and bigger integration jobs | |
| `docs/` | Human docs; [options.md](docs/options.md) lists every setting; [composable-adoption.md](docs/composable-adoption.md) for brownfield | keep in sync |

## Commands (all verified; run from `accelerators/event-driven`)

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
python -m venv src\agent\.venv
src\agent\.venv\Scripts\python -m pip install -r src\agent\requirements.txt
.\.venv\Scripts\python -m pytest -q tests               # offline. MUST pass (reference_pack("claims") tests skip when another pack is active)
.\.venv\Scripts\python evals\run_evals.py               # offline evals (scenario pack, rule flags, retrieval). MUST pass
.\.venv\Scripts\python evals\trend.py --mode offline --check
.\.venv\Scripts\python scripts\select_scenario.py --check
.\.venv\Scripts\python scripts\select_scenario.py it-incident # switch pack; use claims to switch back
az bicep build --file infra/bicep/main.bicep --stdout > $null      # if you touched Bicep
terraform -chdir=infra/terraform fmt -check; terraform -chdir=infra/terraform init -backend=false; terraform -chdir=infra/terraform validate   # if you touched Terraform
azd up                                                 # deploy; see minimum versions in docs/deployment.md
python evals/run_evals.py --live                       # live evals against the deployed agent
# pip fails behind an enterprise feed or TLS proxy? See docs/troubleshooting.md#local-setup. Never loosen the pins.
python evals/run_evals.py --foundry                    # opt-in: score the latest live run in Foundry (report only; --dry-run builds rows only)
python scripts/e2e.py --scenarios s1_glass_clean      # one live end-to-end scenario (default: all)
python src/console/server.py                           # operator console on http://127.0.0.1:8770
```

## Invariants (never break these)

1. **The agent proposes, the API enforces.** Limits, approvals and permissions live in `src/api/rules.py`
   and `auth.py`, never only in the prompt. If you add a route, add its queue and any limit in `rules.py`.
2. **Pointer events only.** Events and routine inputs carry a record id, never record content or PII.
3. **Idempotent side effects.** Every write from the agent passes an idempotency key `(record, action, version)`.
4. **Humans own adverse outcomes.** Routes in `APPROVAL_ROUTES` need human approval; the agent never denies.
5. **Untrusted input stays data.** Record text is never treated as instructions; injection is flagged, not obeyed.
6. **Citations must be grounded.** The agent may cite only section ids it retrieved; ungrounded ones are recorded.
7. **IaC parity.** Bicep and Terraform expose the same settings and outputs (enforced by tests).
8. **Names agree.** `scenario.AGENT_NAME` = `azure.yaml` agent `name` and routine `agentName` = `AGENT_NAME` default
   in both IaC flavors (enforced by tests).
9. **No secrets.** Managed identity / Entra everywhere. No keys, connection strings or tenant ids in code.
10. **Packs are the source of truth.** Domain changes go in `scenarios/<pack>/`; core changes must keep every pack
    passing `tests/test_scenarios.py` (the core never hard-codes a pack's routes; use the pack hooks).

## Common tasks (agent skills)

Step-by-step skills live in `.claude/skills/` at the repository root. GitHub Copilot and Claude Code load them on
demand (or invoke one with `/` in chat):

| Task | Skill |
|---|---|
| Re-target to a new use case or industry | `event-driven-new-scenario-pack` |
| Add or change a route | `event-driven-add-route` |
| Swap the model | `event-driven-swap-model` |
| Switch Bicep <-> Terraform | `event-driven-switch-iac` |
| Turn on Foundry IQ (Azure AI Search) grounding | `event-driven-enable-foundry-iq` |
| Turn on private networking | `event-driven-enable-private-networking` |
| Add an eval case / investigate a failing eval | `event-driven-add-eval-case` |
| Connect a real system of record | `event-driven-connect-system-of-record` |
| Ground on your own knowledge | `event-driven-bring-your-own-knowledge` |
| Trigger from a new event source | `event-driven-add-event-source` |

## Do / don't

- **Do** use `.venv` for development/tests and `src\agent\.venv` for hosted-agent dependencies; their FastAPI/Starlette requirements are incompatible.
- **Do** run `pytest` and offline evals after every change; they encode the invariants above.
- **Do** change Bicep and Terraform together, and add new settings to `docs/options.md`.
- **Do** add a `evals/dataset.jsonl` row for each new route or rule.
- **Don't** use engineering investigation notes as current implementation or performance guidance without revalidating them; keep limits out of the prompt.
- **Don't** add API keys or `AUTH_DISABLED=1` to anything that deploys.
- **Don't** run `azd down`, delete resource groups or change role assignments without the user asking.

## Gotchas (details in docs/troubleshooting.md)

- Routines need a trigger; custom triggers only accept `teams` today, so `azure.yaml` uses a far-future timer.
  Real runs come from the dispatcher's `:dispatch_async`.
- The agent's Entra identity exists only after the first `azd deploy`. The postdeploy hook bootstraps its roles under
  the IaC's deterministic names (`guid(scope, principal, role)`) and records `AGENT_PRINCIPAL_ID`, and later provisions
  declare the same roles. If you add an agent role, add it to the IaC **and** to `agent_role_grants` in
  `scripts/hooks/postdeploy.py`.
- The Event Grid subscription lives in the IaC. Its dead-letter role must stay at storage-account scope, because Event
  Grid rejects a container-scoped grant at create time.
- The Foundry IQ toolbox endpoint accepts only the agent identity, so local runs fall back to bundled retrieval.
- The reminder tool (follow-up diary) works only inside a hosted agent run, which must forward `x-agent-foundry-call-id`.
  In the deployed sample, reminders invoked the latest agent version; keep the reminder input format backward compatible
  (docs/architecture.md#follow-up-diary-reminders).
- Event Grid -> Service Bus delivery with managed identity can fail on the first provision (RBAC propagation);
  rerun `azd provision`.
