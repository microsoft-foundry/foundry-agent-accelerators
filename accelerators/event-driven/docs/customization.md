# Customization

Settings (region, model, grounding, networking, tags, alerts) are azd environment values. See [options.md](options.md).
This page covers **code-level** customization. For a whole new use case, see [adapt-to-your-scenario.md](adapt-to-your-scenario.md).

> **Scenario packs.** The scenario-specific files below are *copies* of the active pack in
> [`scenarios/<pack>/`](../scenarios/README.md). Make the change in the pack (for example `scenarios/claims/agent/scenario.py`),
> then run `python scripts/select_scenario.py <pack>` to refresh the copies. `--check` and the tests fail if the copies
> drift. To reuse what a customer already has (system of record, search index, event bus, agent), see
> [composable-adoption.md](composable-adoption.md).

> With an AI coding agent: the recipes below and bigger integration jobs exist as `event-driven-*` skills in
> [`.claude/skills/`](../../../.claude/skills/) at the repository root, which GitHub Copilot and Claude Code both load.
> [AGENTS.md](../AGENTS.md) gives the agent the repo map and invariants.

## Where things live

| Change | File | Notes |
|---|---|---|
| System prompt, route definitions | `src/agent/scenario.py` `SYSTEM` | Bump `PROMPT_VERSION`. It's recorded on every decision and in traces. |
| Routes | `scenario.py` `ROUTES` + `src/api/rules.py` `QUEUES` | Recipe: `add-route` |
| Which routes need human approval | `APPROVAL_ROUTES` in **both** files | Tests check that they match. |
| Output fields | `scenario.py` `SCHEMA` | Strict JSON schema. New required fields need a matching use in `main.py`. |
| Retrieval queries | `scenario.py` `policy_queries()` | Built from deterministic fields first, then free text. |
| Follow-up diary for `needs_info` | `scenario.py` `FOLLOW_UP`, `MISSING_LABELS`, `follow_up_message()` | Pace, request limit, escalation route and the wording sent to the requester. Remove `FOLLOW_UP` to turn the diary off for a pack. See [architecture](architecture.md#follow-up-diary-reminders). |
| Fallback routes, record wording | `scenario.py` `FALLBACK`, `RECORD_NOUN`, `APPROVAL_KINDS` | Where the agent sends a record when the API rejects its first choice or the model call fails. |
| Record id prefix, resolution outcome, history shown to the agent | `rules.py` `RECORD_PREFIX`, `RESOLUTION_OUTCOME`, `history_view()` | |
| Knowledge | `src/agent/knowledge/*.md` | See [Knowledge](#knowledge). |
| Business rules | `src/api/rules.py` | See [Business rules](#business-rules). |
| Model and capacity | azd settings | Recipe: `swap-model` |
| Demo data | `src/console/scenarios.py` | |
| Dashboards and alerts | `infra/shared/workbook.json`, `infra/*/alerts.*` | Change both IaC flavors. |

## Prompt

`SYSTEM` defines each route in one line, how to treat rule flags (authoritative), grounding instructions (cite only
retrieved section ids), and the security paragraph (record text is untrusted data). Keep these four parts when you
edit it. After any prompt change:

1. Bump `PROMPT_VERSION`.
2. Run `python evals/run_evals.py --live` and compare the route accuracy and forbidden-route rate with the previous version.

## Business rules

`src/api/rules.py` is the enforcement layer. The agent can't get past it:

- `rule_flags()`: deterministic facts computed on the server (policy in force, fraud flags, missing fields, injury,
  amount). They're sent to the agent as authoritative and re-computed on every write.
- `auto_resolve_check()`: every condition that must hold before the agent may auto-resolve (allow-listed perils, amount
  limit, policy active, no injury or fraud, complete).
- `route_check()`: per-route blocks, for example fraud flags block `fast_track`.
- `DEFAULT_CONFIG`: kill switch, autonomy mode per line of business, auto-resolve limit, QA sampling rate and SLA.
  These can be changed at runtime with `PUT /admin/config` or in the console.

Put every limit here, not in the prompt. Add a test in `tests/test_api_enforcement.py` for each new limit.

## Knowledge

Each file in `src/agent/knowledge/` has front matter (`id`, `title`, `owner`, `version`, `effective`, `applies_to`)
and one `## <SECTION-ID> Title` heading per citable passage. Section ids must match `scenario.SECTION_ID`.

- **bundled** mode ships the files inside the agent container, so redeploy with `azd deploy triage-agent`.
- **foundry-iq** mode indexes the same files into Azure AI Search. Re-index with `python scripts/hooks/postprovision.py`.
- To ground on an existing corpus (SharePoint, Blob, OneLake), create a Foundry IQ knowledge source for it in the
  portal, set `KB_MCP_URL`, and keep citable ids in the content.

Add a `must_retrieve` entry in `evals/dataset.jsonl` for new sections that a case depends on.

## Autonomy

Each line of business runs in a mode (`DEFAULT_CONFIG["modes"]`):

| Mode | Workflow behavior | Humans |
|---|---|---|
| `handoff` | route, create tickets, draft briefs. No auto-resolve or approval flow. | own every outcome |
| `agent_driven` | host code may submit auto-resolve requests within limits and request approvals for approval routes | approve high-stakes routes, sample QA |

Start new lines of business in `handoff`. Move to `agent_driven` only when representative evaluations,
reviewed human outcomes and risk sign-off support the delegated authority. The claims demo defaults are
`auto=agent_driven` and `property=handoff`, not a recommendation to launch a new segment with automatic resolution.

The [presentation-ready autonomy levels](pattern.md#autonomy-ladder-earn-authority-one-step-at-a-time)
([SVG for slides](diagrams/05-autonomy-ladder.svg)) distinguish adoption guidance from implemented behavior:
`handoff` demonstrates L1; `agent_driven` covers both human approval for gated actions (L2) and bounded auto-resolution
(L3), depending on the case. L0 shadow mode, measured promotion gates and automatic demotion are not implemented.
The console's **QA samples** tab lets reviewers confirm or overturn sampled automatic resolutions. Those verdicts
are not a promotion gate.

Auto-resolve is a real action, not just an agent recommendation. The agent investigates using read-only tools
and proposes an action; deterministic host code submits it to the system API. The API enforces delegated authority
and business rules before closing the claim and recording the payout amount. Eligible auto-resolutions do not wait for
human approval; high-stakes routes use the separate approval flow.

## Model

Use a model that supports tool calling and structured outputs (`swap-model` recipe). To use two models (a small one for easy records and a large one for complex
records), branch on `rule_flags` in `main.py` before the model call. Record the model on the decision; the field
already exists.

## Adding a tool

The LangGraph runtime exposes only read tools to the model. The hosted agent can still take deterministic actions
after the model returns its proposal; these are enforced by the system API. To add a read tool:

1. Define a typed `@tool` function in `src/agent/langgraph_runtime.py`; validate and bound its arguments and return a
   concise result. Add it to the explicit `tools` list and preserve the six-call budget, including the requirement
   that `search_policy` and `inspect_related_history` both run.
2. Pass the tool's callback from `src/agent/main.py` using an authenticated, least-privilege API adapter. The model
   must not receive credentials or direct access to write endpoints.
3. Update the active pack's instructions if the tool changes domain behavior. Add focused graph tests for valid,
   invalid, failing and budget-exhausted calls; then add live eval cases that prove the tool is selected and its
   result affects the proposal.
4. Run offline tests/evals and the live gate against an isolated deployment. Review traces for tool arguments and
   returned data before using real records.

Keep this boundary unless your workload needs actions during reasoning. In the shipped sample, route, resolve,
ticket and approval-request actions are deterministic API calls after the graph returns its structured proposal.
See the [action-boundary tradeoffs](design-decisions.md#action-boundary).

## Adding a governed action

This is an extension, not a feature switch. Prefer a deterministic post-proposal action when the write and its
ordering are already known. If a model-callable write is necessary:

1. **Enforce the action in the system API first.** Add a narrow operation with least-privilege authorization,
   validation against current record state and business rules, and kill-switch enforcement. Call that operation
   through the authenticated adapter, never directly against the data store. Expose a typed tool for that one
   operation, not a generic write tool or credentials.
2. **Make retries safe.** Require the API to enforce idempotency. Derive a stable key in trusted code from the
   record, action, and intent version, not from model output or a run ID. Replaying the same intent must not
   repeat the side effect; a new action intent must not be mistaken for a retry.
3. **Gate consequential actions.** Keep irreversible or adverse commits out of the model's direct reach. Let the
   agent propose the action; have the API persist and verify approval by an authorized human for that action and
   target before deterministic code commits it. Treat record text and tool results as data, not authorization.
4. **Update the threat model and evaluations before enabling the tool.** Cover untrusted input inducing a write,
   privilege scope, retries and partial failures. Audit the requested action, actor, approval (if any), API verdict
   and outcome. Test denied actions, replay, and kill-switch behavior in the API, and add cases where the model
   chooses the wrong *permitted* action, not just cases where enforcement blocks a forbidden one.
