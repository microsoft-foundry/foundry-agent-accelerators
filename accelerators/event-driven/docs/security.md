# Security

## Identity: no keys or credential secrets

| Hop | Identity | How it's authorized |
|---|---|---|
| Deployer → Foundry, Search | your `az login` user | *Azure AI User*; *Search Index Data Contributor* and *Search Service Contributor* in `foundry-iq` mode |
| API → Table storage, Event Grid, Service Bus, ACR | the API's user-assigned managed identity | *Storage Table Data Contributor*, *EventGrid Data Sender*, *Service Bus Data Receiver*, *AcrPull* |
| API → routine dispatch | API managed identity | *Azure AI User* on the project |
| Event Grid → Service Bus | Event Grid topic's system identity | *Service Bus Data Sender* (queue) |
| Event Grid → dead-letter Blob | Event Grid topic's system identity | *Storage Blob Data Contributor* on the dedicated DLQ account |
| Agent → API | the **agent's own Entra identity** (Foundry agent identity) | Entra token for the Foundry audience, mapped to `AGENT_ROLES` by the API |
| Agent → model, Foundry IQ / Search | agent identity | *Azure AI User* (account) and *Search Index Data Reader* |
| Agent → Application Insights (traces) | agent identity | *Monitoring Metrics Publisher* |
| Project → Application Insights (traces) | project managed identity | *Monitoring Metrics Publisher*; the project's `appinsights` connection uses `ProjectManagedIdentity`, with no stored key |
| Project → Search | project managed identity | *Search Index Data Reader* |
| Container Apps → Log Analytics | platform diagnostic setting | Azure Monitor diagnostic settings. The workspace shared key is never read or passed |

Every role assignment is declared in Bicep and Terraform. The agent identity is the one exception at first deploy: it
doesn't exist until `azd deploy` creates it, so the postdeploy hook grants its roles once under the same deterministic
names that the IaC declares (`guid(scope, principal, role)`). It then records `AGENT_PRINCIPAL_ID`, and every later
`azd provision` owns them.

**Local (key) auth is disabled** on Foundry, Service Bus, Event Grid, Search, both Storage accounts, Application Insights
(Entra-only ingestion) and Log Analytics. No connection strings, keys or secrets exist in code, Container Apps settings,
the Foundry connection or the azd env. The App Insights connection string still appears in the Foundry connection metadata
and azd outputs, but with local auth disabled it is only an endpoint identifier and grants no access.

## API authorization (least privilege)

The API checks a real Entra token (signature, issuer = your tenant, audience) on every call. Then it checks a **role** for
each endpoint ([options.md](options.md#api-authorization)):

- **Agent** (`AGENT_ROLES`): read, route, write tickets, request approval, auto-resolve *within limits*. It can **never** approve,
  administer or submit.
- **Operators** (`ADMIN_PRINCIPAL_IDS`): all roles, including `Claims.Approve` and `Claims.Admin`.
- **Service** (API identity, console intake): read and submit.

Role sources:

- `principal-map` (default, zero app registrations): object ids come from infra-controlled settings, never from data the agent can
  write.
- `app-roles` (recommended for production): register an Entra app with the roles and set `API_AUDIENCES`. Roles from the token
  and the map are merged.

`AUTH_DISABLED=1` exists only for local tests. The API **refuses to start** with it inside Azure Container Apps.

## Layered governance

Controls have different scopes and enforcement points; a compliance view or a policy verdict is not itself a
runtime enforcement boundary.

| Layer | What it governs | Enforcement boundary |
|---|---|---|
| **Organization** | Which supported models, agent configurations, tools, or egress settings are permitted | Azure Policy evaluates supported resource configurations; policy coverage and availability vary. Foundry [**Manage → Compliance**](https://learn.microsoft.com/azure/foundry/control-plane/overview) brings governance signals together; it is not a runtime enforcer. |
| **Agent access and reach** | Whether an agent can run, which supported Foundry tools it can use, and where it can connect | [Entra / Agent 365 administrative blocking](https://learn.microsoft.com/azure/foundry/control-plane/govern-agent-infrastructure-entra-admin) is distinct from the application's kill switch and has propagation and legacy-agent caveats. Foundry project [`toolControls`](https://learn.microsoft.com/azure/foundry/control-plane/govern-tools) apply to supported tool paths, not arbitrary HTTP from custom hosted-agent code. The demo's hosted-agent [egress policy](#network) applies with or without a VNet. |
| **Shared action policy** | Agent-specific limits and actions that require approval across agents calling the same API | **Proposed, not deployed.** A mandatory write gateway such as Azure API Management (APIM) checks shared policy and enforces the verdict before forwarding. |
| **Business authority** | Current record state, domain rules, human authorization, idempotency, and audit | The system-of-record API remains authoritative. Its existing rules and human approval flow cannot be replaced or overridden by a gateway policy. A shared gate is effective only if agents cannot bypass it to reach protected writes. |

### Shared policy: hooks, evaluation, and enforcement

[Agent Hooks](https://github.com/responsibleai/agent-hooks) define **when** to intervene. The
[Agent Control Specification (ACS)](https://github.com/responsibleai/agent-control-spec) describes **what** context and
policy to evaluate at that point. For example, an ACS policy can select `pre_tool_call` and evaluate a Rego rule
against the authenticated agent and its proposed `auto_resolve` call. Several agents can use the same policy
without copying the rule into each prompt or host.

[Foundry agent controls](https://learn.microsoft.com/azure/foundry/agent-controls/overview) (preview) can evaluate
the policy centrally; a self-hosted ACS runtime or a separately operated Rego evaluator is an alternative. The
current LangGraph host does not automatically invoke the hook or evaluator. An adopter must wire the host or gateway
to supply the actual call context and enforce the returned decision. An approval-required verdict keeps the write
blocked; reusing the existing human workflow requires explicit integration. See the
[architecture](architecture.md#optional-shared-action-gate) for the proposed boundary.

**FinOps is a separate model-path control.** [Foundry Cost Control](https://learn.microsoft.com/azure/foundry/concepts/cost-controls)
(preview) can govern supported model usage; it does not authorize tool writes or cover every separately billed service.
API Management acting as an AI Gateway for model traffic can apply token policies, but those are not dollar budgets or
a substitute for the write gate. See the [cost guide](cost.md). The accelerator does not configure either service for this purpose.

## Guardrails against a wrong or manipulated agent

Deterministic code enforces the rules. The prompt doesn't.

- **Business rules run on the server** (`rules.py`). Over-limit, fraud-flagged, incomplete, injury or non-allowlisted records cannot
  be auto-resolved, whatever the model says. Each rejection is audited with a reason code.
- **Approval routes** (high-stakes outcomes) can only be completed by a human with `Claims.Approve`. An approver's rejection
  sends the record to `supervisor_review`.
- **Minimal context.** `/claims/{id}/context` gives the agent only what it needs. No thresholds, QA sampling flags or other
  claimants' data.
- **Personal details need their own role.** Record lists never include the submitter or free-text details. Opening a
  record returns them only to callers with `Claims.ReadPersonal` (the agent and, by default, the deployer); other
  readers see the record with them removed. See [options](options.md#api-authorization).
- **Approval and ticket details.** Lists, approval decisions, and ticket feedback responses return operational fields
  such as status and route without briefs or notes unless the caller has `Claims.ReadPersonal`. `Claims.Approve`
  still controls who can submit decisions and feedback.
- **Prompt injection.** Record text is treated as data. The agent flags `injection_suspected`, and the API blocks unsafe actions anyway.
  The live evals include an injection case.
- **Kill switch and handoff modes** let operators remove autonomy instantly ([operations](operations.md#autonomy)).
- **Pointer events.** Events carry ids, not PII. The agent fetches content through the authorized API.
- **Idempotency.** Every write has an idempotency key. Duplicate events are counted and ignored.
- **Full audit.** Every agent action, rejection, approval and human change is an audit event with actor and time.

## Content safety

The model deployment uses the Foundry **default content filter** (`Microsoft.DefaultV2`). It covers hate, sexual, violence and
self-harm at medium severity, with prompt-shield jailbreak detection, on both input and output. To use a custom policy:
create it in the Foundry portal (Guardrails + controls), then set `raiPolicyName` on the model deployment in
`infra/bicep/modules/foundry.bicep` and the same `raiPolicyName` property in the `azapi_resource.model` body in `infra/terraform/main.tf`.
Turn on **indirect attack (document) detection** in that policy, because record narratives are untrusted text.

## Data

See the [privacy policy and verification procedure](privacy.md) for the full data inventory, allowed fields,
protected-table configuration, and handling of previously captured data and downloads.

- Demo data is synthetic. Records live in your subscription (Table storage). Model calls go to your Foundry deployment.
- Foundry IQ mode indexes only the `knowledge/*.md` files you provide.
- Telemetry (App Insights) holds spans, token counts, ids, routes and outcomes. **Message content is off by default**,
  following [Foundry's tracing guidance](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-agent-framework#security-and-privacy):
  prompts, model replies, tool arguments/results and exception messages stay off the native spans, including LangGraph
  auto-tracing. Set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` on the agent to record them while you
  debug with synthetic data ([options](options.md#agent-srcagent-set-in-azureyaml-environmentvariables)).
- If you keep content in traces, also [route it to the protected `AppGenAIContent` table](https://learn.microsoft.com/azure/foundry/observability/how-to/traces-sensitive-content)
  (preview) and grant **Privileged Monitoring Data Reader** only to people who need it. That limits who can read the
  content; it does not remove it or relocate existing traces. Check actual table retention and any exported copies.
- The full evidence copy of each span (what the agent read and wrote) is kept with the record in the system of record,
  so auditors can see exactly what the model saw. The API returns it only to callers with `Claims.ReadPersonal`.
- Ordinary case and audit readers receive operational fields, but free-text notes, rationales, briefs and event details
  are removed by the API before the audit page or its JSON download receives them. Reviewers with `Claims.ReadPersonal`
  can see the full audit content. The download uses the same server-filtered audit response.

Application diagnostics use operation names, status codes, error codes, exception types, and correlation IDs.
Agent logs do not include routine input, full results, or exception messages. Dispatcher health and failure events
omit downstream error bodies. The API and console return safe validation and unexpected-error responses instead of
echoing rejected input or stack traces. These controls are separate from the permission-gated trace evidence copy.

## Network

Hosted-agent egress is governed by the Foundry egress policy (`EGRESS_MODE=Enforced` by default, with a default-deny allow-list)
whether or not private networking is enabled. Egress limits outbound destinations; it does not authorize a business write.
`ENABLE_PRIVATE_NETWORKING=true` is a separate network-isolation option: Foundry and claims Table Storage use private
endpoints, hosted-agent sandboxes are VNet-injected, and the API becomes internal. Other services remain as described in
[private-networking.md](private-networking.md). The dedicated Event Grid DLQ Blob account remains firewall-protected
with only the trusted Azure services bypass enabled so Event Grid can write dead letters.

## Local operator console

`src/console/server.py` proxies the browser to the API with **your** `az login` token, which maps to the operator
(all roles). It binds to `127.0.0.1` only and refuses any request whose `Host` isn't loopback (DNS rebinding). Any
state-changing request must also carry the `x-console-request: 1` header and come same-origin (`Sec-Fetch-Site` and
`Origin`), so another web page open in your browser can't drive it (CSRF). If you put the console behind a proxy
under a different hostname, add that name to `CONSOLE_ALLOWED_HOSTS` (comma-separated). The console pages escape
every record field before rendering, and the API constrains the labels it displays (`priority`, event and approval
`kind`).

## Production hardening

Before you use real data:

| Threat | Review before launch |
|---|---|
| **Spoofing:** fake events or approvals | Authenticate publishers and validate event schema. Resolve pointers under the agent's identity. Require an authorized human identity at the approval API; a message saying "approved" is not authorization. |
| **Tampering:** untrusted text tries to change the decision | Keep business checks on the server. Test injection with realistic narratives and uploads; test that rejected actions cannot take effect. |
| **Repudiation:** a decision is disputed | Retain the proposal, citations, rule result, actor and outcome in the system of record. Correlate the trace by record ID. Use an approved immutable audit store if required. |
| **Information disclosure:** sensitive content appears in logs | Keep content out of event payloads, minimize trace and evaluation data, and review residency, retention, and access. |
| **Denial of service:** bursts or repeatedly failing records | Size admission limits to measured model quota. Test both dead-letter paths, alerting, and the human fallback. |
| **Elevation of privilege:** an agent or dispatcher can do too much | Use narrow app roles and a dedicated Foundry project per workload. Review project-scoped dispatch access and separate approval, deployment, and runtime identities. |

- [ ] Switch to `app-roles` with a dedicated Entra app registration. Assign approvers through groups.
- [ ] Grant `Claims.ReadPersonal` only to reviewers who need personal details. The deployer gets every role by
  default; override its entry in `ROLE_MAP_B64` with a role list that leaves it out if developers deploy.
- [ ] Turn on private networking, and extend it to Service Bus Premium, Event Grid and Search if your policy needs it.
- [ ] Restrict console access (it's a demo operator UI). Run it behind your SSO, or build your own UI on the API.
- [ ] Review the content filter and RAI policy on the model deployment.
- [ ] Set storage soft delete and retention. Set Log Analytics retention to your policy.
- [ ] Review the Event Grid DLQ storage firewall exception and configure Blob retention/soft delete for your recovery policy.
- [ ] Turn on Defender for Cloud (containers, storage, AI) and Azure Policy for your landing zone.
- [ ] Run the full live eval suite plus your own red-team cases. Re-run it on every prompt, model or knowledge change.
- [ ] Verify the kill switch at dispatch and at the API; disabling a routine alone is not a business-write control.
- [ ] Test that duplicate events do not duplicate business writes and that overdue work reaches a human without
  overwriting their decisions. Confirm the agent cannot see whether a record has been sampled for QA.
- [ ] Complete a responsible AI impact assessment ([TRANSPARENCY_FAQ.md](../TRANSPARENCY_FAQ.md)).

See Microsoft's [indirect prompt injection guidance](https://learn.microsoft.com/security/zero-trust/sfi/defend-indirect-prompt-injection).

Report vulnerabilities through [SECURITY.md](../SECURITY.md).
