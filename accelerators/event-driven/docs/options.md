# Options reference

Every deployment choice is an **azd environment value**. Set them with `azd env set NAME value` before
`azd provision`. Both IaC flavors read the same names (`infra/bicep/main.parameters.json`
and `infra/terraform/main.tfvars.json`), and `tests/test_repo_invariants.py` fails if a setting is added
to one flavor without the other or without a row here.

## Deployment settings (azd env)

| Setting | Default | Options / format | What it changes |
|---|---|---|---|
| `AZURE_LOCATION` | prompted | a region with Foundry hosted agents and your model, e.g. `eastus2`, `swedencentral` | Region for every resource. See [deployment.md](deployment.md#regions). |
| `EXISTING_RESOURCE_GROUP` | none | name of a group in the target subscription | Use an existing group without creating or retagging it. Set before the first provision of the environment. Otherwise the templates create `rg-<environment name>`. See [deployment.md](deployment.md#use-an-existing-resource-group). |
| `RESOURCE_TAGS` | none | `key=value,key=value` | Extra tags merged onto resources and the resource group if created by the templates. The `azd-env-name` tag is always added to those resources. |
| `AZURE_AI_MODEL_NAME` | `gpt-4.1-mini` | model with tool calling and JSON-schema structured outputs through the Azure Foundry Responses API | The model the LangGraph agent calls. See the [swap-model skill](../../../.claude/skills/event-driven-swap-model/SKILL.md). |
| `AZURE_AI_MODEL_VERSION` | `2025-04-14` | model version string | Model version for the deployment. |
| `AZURE_AI_MODEL_SKU` | `GlobalStandard` | `GlobalStandard`, `DataZoneStandard`, `Standard` | Deployment type (data residency vs. capacity). |
| `AZURE_AI_MODEL_CAPACITY` | `50` | integer, thousands of tokens per minute | Model quota. Measure token use for the deployed model, pack and grounding mode; a run can include multiple tool-selection turns plus structured output. See [cost.md](cost.md). |
| `GROUNDING_MODE` | `bundled` | `bundled`, `foundry-iq`, `none` | `bundled`: keyword search over `src/agent/knowledge` inside the agent, no extra resources. `foundry-iq`: deploys Azure AI Search and a Foundry IQ knowledge base built from the same files. `none`: no policy grounding (not recommended). |
| `SEARCH_SKU` | `basic` | `basic`, `standard` | Azure AI Search tier, only when `GROUNDING_MODE=foundry-iq`. |
| `SEARCH_LOCATION` | same as `AZURE_LOCATION` | any Azure AI Search region | Region for the Search service, only when `GROUNDING_MODE=foundry-iq`. Set it if provisioning fails with `InsufficientResourcesAvailable` (the region is out of Search capacity). The agent reaches Search over its public, Entra-only endpoint, so a different region works; expect a few ms of extra latency. |
| `STORAGE_SKU` | `Standard_LRS` | `Standard_LRS`, `Standard_ZRS` | Redundancy for both Table Storage and Event Grid dead-letter storage. For a new environment that needs zone redundancy, run `azd env set STORAGE_SKU Standard_ZRS` before provisioning in a [region that supports ZRS](https://learn.microsoft.com/azure/storage/common/storage-redundancy#zone-redundant-storage). For an existing environment, review the [Azure migration guidance](https://learn.microsoft.com/azure/storage/common/redundancy-migration) before changing the setting. Networking is unchanged. |
| `ENABLE_PRIVATE_NETWORKING` | `false` | `true`, `false` | VNet + NAT, private endpoints for Foundry and Table storage, VNet-injected hosted agents, internal-only API (Service Bus, Event Grid, Search stay public with Entra-only auth). See [private-networking.md](private-networking.md). |
| `ALLOWED_IP_ADDRESSES` | none | comma-separated IPs/CIDRs | With private networking on: public IPs (your workstation, CI runner) that may still reach the Foundry account for `azd deploy`. |
| `EGRESS_MODE` | `Enforced` | `Enforced`, `Audit` | Hosted-agent network egress policy (default deny, works with or without private networking). The allow-list is the claims API, the Foundry account, the Search service (`foundry-iq`) and Azure Monitor; add hosts in `infra/bicep/modules/egress.bicep` / `infra/terraform/main.tf`. `Audit` logs unlisted calls instead of blocking them. Test with `EGRESS_CANARY_URL`. |
| `ALERT_EMAIL` | none | email address | Sends the Event Grid/Service Bus dead-letter, agent-failure and API-error alerts to this address. Alerts exist without it. |
| `MAX_INFLIGHT_AGENT_RUNS` | `4` | positive integer | Global cap on unfinished agent runs admitted through this API dispatcher. Shared Azure Table slots are reserved before queue receive; agent heartbeats renew slots, and completion releases them. Size from measured per-run model usage, duration and quota; see [load testing](../scripts/perf/README.md#quota-based-sizing). |
| `AGENT_NAME` | `claims-triage` | lowercase, digits, `-` | Hosted agent name. Must equal `AGENT_NAME` in `src/agent/scenario.py` and the names in `azure.yaml`. |
| `ROUTINE_NAME` | `rt-triage` | lowercase, digits, `-` | Routine the dispatcher calls. Must equal the routine service name in `azure.yaml`. |
| `ENABLE_REMINDERS` | `true` | `true`, `false` | The postprovision hook creates a Foundry toolbox with the **reminder tool** (preview) so the agent can run the `needs_info` follow-up diary. `false` turns the diary off; the SLA sweeper still hands stale `needs_info` records to a human. See [architecture.md](architecture.md#follow-up-diary-reminders). |
| `REMINDER_TOOLBOX_NAME` | `tb-<AGENT_NAME>-reminder` | lowercase, digits, `-` | Name of that toolbox. |
| `FOLLOW_UP_MINUTES` | `2` | integer, 1-43200 | Delay before the agent checks a `needs_info` record again. `2` is demo pace; a real claims desk would use days (for example `4320`). |
| `FOLLOW_UP_MAX_REQUESTS` | `3` | integer | Requests to the claimant before the agent escalates to an adjuster (CM-DOC-600.4). |

Set automatically (do not set by hand): `AZURE_ENV_NAME`, `AZURE_PRINCIPAL_ID`, `AZURE_PRINCIPAL_TYPE`,
`SERVICE_API_IMAGE_NAME` (by azd) and `AGENT_PRINCIPAL_ID` (by the postdeploy hook). The preprovision hook clears
the last two when the environment has no API Container App with a ready revision.

`AZD_CONFIRM_FOUNDRY_CLEANUP` is a shell variable for an unattended **full teardown** only, not a persistent azd
setting. Set it to the exact environment name to authorize the predown hook; see [Tear down](deployment.md#tear-down).

## IaC flavor

| Choice | How |
|---|---|
| Bicep (default) | `python scripts/select_iac.py bicep` |
| Terraform | `python scripts/select_iac.py terraform` (needs Terraform >= 1.9 on PATH). State is local by default; for teams, add a `backend` block in `infra/terraform/providers.tf`. |

Both flavors deploy the same resources, roles and outputs. Pick one per environment; do not switch an
environment that is already provisioned.

## Runtime settings

These are wired by the IaC and hooks. Change them only for advanced scenarios.

### Agent (`src/agent`, set in `azure.yaml` `environmentVariables`)

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_DEPLOYMENT_NAME` | `gpt-4.1-mini` | Model deployment to call. |
| `TRIAGE_API_URL` | none | System-of-record API base URL (`CLAIMS_API_URL` accepted for spike compatibility). |
| `GROUNDING_MODE` | `bundled` (or `foundry-iq` when a KB URL is set) | Retrieval mode, as above. |
| `KB_MCP_URL` | none | Foundry IQ knowledge base MCP endpoint (`foundry-iq` mode). |
| `KB_TOP` | `6` | Foundry IQ passages handed to the model per policy search (deduplicated by section id), matching bundled retrieval's top 6 so token use stays comparable. |
| `TOOLBOX_ENDPOINT` | set by the postprovision hook when `GROUNDING_MODE=foundry-iq` | MCP endpoint of the knowledge toolbox (`tb-<agent>-knowledge`), which wraps the `kb-<knowledge base>` connection with the agent's identity. The agent tries it first, then `KB_MCP_URL` directly. |
| `REMINDER_TOOLBOX_ENDPOINT` | set by the postprovision hook | MCP endpoint of the reminder toolbox. Unset turns the follow-up diary off. |
| `FOLLOW_UP_MINUTES` / `FOLLOW_UP_MAX_REQUESTS` | `2` / `3` | Follow-up diary pace and request limit, as above. |
| `GROUNDING_FALLBACK_BUNDLED` | `1` | If Foundry IQ returns nothing or fails, fall back to bundled retrieval rather than triaging ungrounded. |
| `MODEL_MAX_RETRIES` | `6` | Retries on model 429/5xx. An exhausted model HTTP 429 reports its `Retry-After` to the API's shared dispatch cooldown; unrelated API/search 429s do not trigger it. |
| `EGRESS_CANARY_URL` | none | Diagnostic only: URL the agent probes to prove egress rules work. |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` | off | `true` enables payload recording in native spans. Use only for a time-bounded synthetic diagnostic in an isolated environment. Off keeps operational IDs, routes, outcomes, timings and token counts. See [optional native content capture](privacy.md#optional-native-content-capture) before enabling. |

### API and dispatcher (`src/api`, set on the container app)

| Variable | Default | Purpose |
|---|---|---|
| `TABLE_ENDPOINT` / `TABLE_NAME` | none / `triagesor` | Azure Table storage for records. Without an endpoint the API uses an in-memory store (`STORE_BACKEND=memory`). |
| `EG_TOPIC_ENDPOINT` | none | Event Grid topic the API publishes pointer events to. |
| `EVENT_TYPE_PREFIX` / `EVENT_SOURCE` | `Contoso.Claims` / `/contoso/claims` | CloudEvent type prefix and source. Change per scenario. |
| `SB_NAMESPACE` / `SB_QUEUE` | none / `triage-events` | Service Bus queue the dispatcher reads. |
| `PROJECT_ENDPOINT`, `ROUTINE_NAME` | none / `rt-triage` | Where the dispatcher sends `:dispatch_async`. |
| `MAX_CONCURRENT_DISPATCH` | `4` | Maximum parallel API calls to Foundry `:dispatch_async`; these calls are short and do **not** limit active agent runs. |
| `AGENT_RUN_TIMEOUT_SECONDS` | `300` | Positive integer deadline for a dispatched run to reach a terminal outcome. After it, or as soon as the run's slot is released or stops being renewed without an outcome, the SLA sweeper's run watchdog fences the run and escalates the record (or retries once, below). Set it above your P95 run duration; keep it below the SLA (`sla_minutes`) so the watchdog acts first. |
| `AGENT_RUN_RETRY` | `0` | `0` or `1`. `1` lets the watchdog re-dispatch a failed run once, through Service Bus and the in-flight cap, before escalating. Leave it off until you have verified how your platform reports and ends runs: a run judged failed may still be executing. See [operations](operations.md#capacity-and-resiliency). |
| `WORKERS_ENABLED` | `1` | `0` disables the dispatcher and SLA sweeper (tests, read-only replicas). |
| `ADMIN_PRINCIPAL_IDS`, `AGENT_PRINCIPAL_IDS`, `SERVICE_PRINCIPAL_IDS` | from IaC | Comma-separated Entra object ids mapped to the admin, agent and service role sets (see [API authorization](#api-authorization)). |
| `ROLE_MAP_B64` / `ROLE_MAP` | none | Extra grants as `{"<object id>": {"name": "...", "kind": "user", "roles": ["Claims.Read", ...]}}` (base64 avoids shell quoting). |
| `API_AUDIENCES` | `https://ai.azure.com` | Accepted token audiences. The Foundry agent identity requests `https://ai.azure.com`. |
| `AUTH_DISABLED` | unset | `1` disables auth for local development. Refused when running in Azure Container Apps. |

### API authorization

The API validates a real Entra token on every call and authorizes with app roles (`src/api/core/auth.py`; the
top-level `src/api/auth.py` remains a compatibility import):

| Role set | Roles | Who |
|---|---|---|
| admin | `Claims.Read`, `Claims.ReadPersonal`, `Claims.Submit`, `Claims.Route`, `Tickets.Write`, `Claims.RequestApproval`, `Claims.AutoResolve`, `Claims.Approve`, `Claims.Admin` | the deployer (`AZURE_PRINCIPAL_ID`) |
| agent | `Claims.Read`, `Claims.ReadPersonal`, `Claims.Route`, `Tickets.Write`, `Claims.RequestApproval`, `Claims.AutoResolve` (never approve or administer) | the hosted agent identity, set by the postdeploy hook |
| service | `Claims.Read`, `Claims.Submit` | the API's managed identity (dispatcher, SLA sweeper) |

**Personal details.** `Claims.Read` lets a caller list and open records, but only `Claims.ReadPersonal` returns
personal details: the submitter, reference identifiers, case text, human notes and stored span payloads.
Without it, the API returns allowlisted metadata and sets `personal_details_hidden` on case detail.
List responses (`GET /claims`) never include them, whatever the caller's roles. To let a reviewer see them, grant
both roles, for example
`ROLE_MAP_B64` = base64 of `{"<object id>": {"name": "reviewer", "kind": "user", "roles": ["Claims.Read", "Claims.ReadPersonal"]}}`,
or assign the app role in `app-roles` mode. Other packs use their own prefix (`Incidents.ReadPersonal`, ...).
This is separate from Azure Monitor permissions. See [privacy](privacy.md).

Two modes, which can be combined:

- **principal-map** (default, no app registration): tokens for audience `https://ai.azure.com`; the caller's
  `oid` is mapped to a role set by the settings above. Good for dev/test and tenants that restrict app registrations.
- **app-roles** (recommended for production): register an Entra app that exposes the roles above, assign
  users/groups/the agent identity to them, and set `API_AUDIENCES` to the app id URI. The token's `roles`
  claim is used. See [security.md](security.md#production-hardening).

### Operator console (`src/console`, local)

Reads `azd env get-values` automatically. Overrides: `API_URL` / `TRIAGE_API_URL`, `AZURE_AI_PROJECT_ENDPOINT`,
`ROUTINE_NAME`, `AGENT_NAME`, `AZURE_APPLICATION_INSIGHTS_RESOURCE_ID`, `AZURE_APPLICATION_INSIGHTS_APP_ID`, `PORT` (default `8770`),
`CONSOLE_ALLOWED_HOSTS` (extra hostnames, comma-separated, beyond loopback; see [security.md](security.md#local-operator-console)).

### Evaluations (`evals/`, local)

`run_evals.py --live` and `--foundry` read `azd env get-values` like the console.

| Setting | Default | Allowed values | Notes |
|---|---|---|---|
| `EVAL_JUDGE_DEPLOYMENT` | `AZURE_AI_MODEL_DEPLOYMENT_NAME` (the agent's model) | a chat model deployment in the same Foundry account | Judge for `run_evals.py --foundry`. The rubric evaluator runs only when this deploys a [supported rubric judge](https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/quality-rubric-evaluators#choose-a-judge-model) such as `gpt-4.1` or `gpt-5.4-mini`. Local only, not passed to the IaC. See [evaluation.md](evaluation.md#foundry-evaluations-of-recorded-decisions-opt-in-report-only). |

## Scenario options (code, not settings)

| To change | Edit | Guide |
|---|---|---|
| Routes, prompt, output schema, retrieval queries | `src/agent/scenario.py` | [customization.md](customization.md) |
| Business limits, queues, approvals, deterministic flags | `src/api/rules.py` | [customization.md](customization.md#business-rules) |
| Policy / runbook knowledge | `src/agent/knowledge/*.md` | [customization.md](customization.md#knowledge) |
| Whole scenario (IT incidents, loans, referrals, ...) | all of the above | [adapt-to-your-scenario.md](adapt-to-your-scenario.md) |
| Autonomy per line of business, kill switch, auto-resolve limit, QA sampling | API `PUT /admin/config` or the console | [operations.md](operations.md#autonomy) |
