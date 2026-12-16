# Architecture

This accelerator implements an **event-driven agent** on Microsoft Azure and Microsoft Foundry using a strict split
between **probabilistic judgment** and **deterministic authority**: an event triggers a hosted agent that reads
authorized context, retrieves policy, and proposes a cited route, while the **system-of-record API enforces**
business rules, limits, permissions, and human approvals.

Use [the pattern](PATTERN.md) to evaluate fit and [design decisions](design-decisions.md) to compare alternatives.
This page is organized for solution architects: progressive **L0 → L2 architecture views**, the **end-to-end data
flow**, **functional considerations**, and **non-functional considerations**.

---

## 1. Architecture Views (L0 → L2)

### L0 — System Context

At the system boundary, source systems and the local operator console submit business records. The platform
decouples intake from reasoning via a pointer-only event backbone, runs a least-privilege **Microsoft Foundry
hosted agent** to propose routes with policy citations, enforces every write in the **system-of-record API**, routes
high-stakes or adverse outcomes to **human approvers**, and streams telemetry to **Azure Monitor**.

<a href="diagrams/architecture-l0-context.png"><img alt="L0 System Context: Source systems and Operator Console feed the Event-Driven Agent Platform on Microsoft Azure (Pointer Event Backbone, Microsoft Foundry Hosted Agent, System-of-Record Enforcement API), with Human Approvers for high-stakes decisions and Azure Monitor for audit" src="diagrams/architecture-l0-context.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fcoreai-microsoft%2Ffoundry-event-driven-agent-accelerator%2Fmain%2Fdocs%2Fdiagrams%2Farchitecture-l0-context.drawio) · [source (.drawio)](diagrams/architecture-l0-context.drawio)</sub>

### L1 — Logical Architecture

The logical architecture separates five responsibilities so each layer can evolve or be replaced independently:
**Intake & Humans**, the **Event Backbone** (with separate pre-queue and post-queue dead-letter queues), the
**System-of-Record & Control Plane** (API enforcement, bounded dispatcher, SLA sweeper), the **Microsoft Foundry
Runtime** (Routine, LangGraph agent, model, grounding, and reminders), and **Observability**.

<a href="diagrams/architecture-l1-logical.png"><img alt="L1 Logical Architecture: Intake and humans, Event Grid and Service Bus with dual DLQs, Enforcement API with dispatcher and SLA sweeper, an optional adopter-managed shared write gate, Microsoft Foundry runtime with routine, LangGraph hosted agent, model, grounding and reminders, and Azure Monitor observability" src="diagrams/architecture-l1-logical.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fcoreai-microsoft%2Ffoundry-event-driven-agent-accelerator%2Fmain%2Fdocs%2Fdiagrams%2Farchitecture-l1-logical.drawio) · [source (.drawio)](diagrams/architecture-l1-logical.drawio)</sub>

| Component | Azure resource | Code | Architectural role |
|---|---|---|---|
| System-of-record API | Container App `ca-<env>-api` (+ ACR, user-assigned MI) | `src/api/simulator/app.py`, `src/api/core/` | Persists records (Azure Table), publishes pointer events, and **enforces** rules, approvals, idempotency, kill switch, and decision audit. Replace the simulator adapter with your real system of record. |
| Event backbone | Event Grid topic + Service Bus queue `triage-events`; dedicated Blob DLQ | `infra/bicep/`, `infra/terraform/`, postprovision hook | Carries `{id, type}` pointer CloudEvents with zero PII. Event Grid dead-letters pre-queue delivery failures to Blob storage; Service Bus maintains a separate DLQ for post-acceptance failures. |
| Dispatcher | In-process loop inside API | `src/api/simulator/app.py` (`dispatcher_loop`) | Consumes Service Bus, acquires atomic per-record leases, records each run before calling Foundry (so the SLA sweeper's run watchdog can fence and escalate—or retry once—a run that ends or times out without an outcome), applies concurrency caps, shared 429 cooldown, and kill switch, and invokes `rt-triage:dispatch_async`. |
| SLA sweeper | In-process loop inside API | `src/api/simulator/app.py` (`sweeper_loop`) | Escalates records without a decision past `sla_minutes` (including overdue `needs_info` follow-ups) directly to `human_triage`. |
| Routine | Foundry routine `rt-triage` | `azure.yaml` | Adapter from an accepted event to a single hosted-agent invocation with Foundry run history. |
| Hosted agent | Foundry hosted agent (named by active pack) | `src/agent/` | Bounded LangGraph reason-and-act loop using read-only history and policy tools; returns structured route + citations. |
| Model | Foundry model deployment (`gpt-4.1-mini` default) | IaC | Tool calling during bounded investigation and JSON-schema structured output for the final proposal. |
| Grounding | Bundled BM25 corpus **or** Foundry IQ (Azure AI Search MCP) | `src/agent/knowledge_local.py`, `scripts/hooks/postprovision.py` | Retrieves in-force policy sections that the agent must cite. |
| Observability | Log Analytics, App Insights, Workbook, Metric/Query Alerts | IaC, `infra/shared/workbook.json` | End-to-end OpenTelemetry traces, custom metrics, operations dashboard, and DLQ/failure alerts. |
| Operator console | Local web UI (not deployed) | `src/console/` | Demo intake, human approvals, audit inspection, health, and cost visibility. |

#### Why dispatch through a Routine

The event front end and the Routine own different boundaries. Event Grid and Service Bus handle arbitrary business
events, buffering, retries, dead letters, and pointer-only delivery; the API adds deduplication, rate limits, the
kill switch, and business-state checks. A Foundry Routine is the adapter from an accepted event to a configured
Foundry agent action: the dispatcher calls `:dispatch_async`, receives a run ID, and the invocation appears in
Foundry's run history. The dispatcher's managed identity needs Azure AI User on the Foundry project to dispatch;
that role is project-scoped, so a dedicated project limits which agents it can invoke. The agent runs with its own
Entra identity and narrowly scoped business API roles, separating event-ingress credentials from domain authority.

A Routine is not an event bus, a durable business workflow, or the system of record. The API still owns delivery
recovery, idempotency, approval state, and business-outcome audit; correlate the Routine run ID to the work item
rather than treating run history as proof of business completion. A direct agent invocation can be appropriate when
a Routine limitation requires it, provided the caller owns invocation integration, identity boundaries, protocol
handling, and run-to-work-item observability.

### L2 — Azure Deployment

Both `infra/bicep/` and `infra/terraform/` deploy identical Azure resources into `rg-<env>`. Local/key auth is
disabled across all services in favor of Microsoft Entra ID and Managed Identities. This view maps each L1 logical
layer to its concrete Azure resources, SKUs, Entra identities/RBAC roles, and optional governance add-ons:
**Foundry IQ** (`groundingMode=foundry-iq`), **Foundry Cost Control** (optional FinOps policy on model requests,
not deployed), and the adopter-managed **shared write gate** (not deployed). See
[Enforcing model budgets](cost.md#enforcing-model-budgets) for agent and session budgets, per-run limits, and
Azure Cost Management.

<a href="diagrams/architecture-l2-deployment.png"><img alt="L2 Azure Deployment: External Intake and Humans feeding Resource Group rg-env across System-of-Record and Control Plane (Container Apps API, Managed Identity, Table Storage, Container Registry), Event Backbone (Event Grid, Event Grid DLQ Blob Storage, Service Bus Standard and DLQ), Microsoft Foundry and Grounding (Foundry Project, Routine, Reminder Toolbox, Hosted Agent Sandboxes, Agent Identity, gpt-4.1-mini model, optional Foundry Cost Control, optional Foundry IQ Azure AI Search and Knowledge Base MCP), Azure Monitor Observability, and optional adopter-managed Shared Action Gate" src="diagrams/architecture-l2-deployment.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fmicrosoft-foundry%2Ffoundry-agent-accelerators%2Fmain%2Faccelerators%2Fevent-driven%2Fdocs%2Fdiagrams%2Farchitecture-l2-deployment.drawio) · [source (.drawio)](diagrams/architecture-l2-deployment.drawio)</sub>

### L2 — Network Flow & Isolation Options

Networking is broken out separately to compare the two target topologies side by side: **Option 1 — Default
(Public, Entra-Only)** with zero VNet overhead, and **Option 2 — Fully Private Networking** with VNet
`10.40.0.0/16`, VNet-injected agent sandboxes, internal Container Apps ingress, Private Endpoints across all
data-plane services (Foundry, Table Storage, Event Grid, Service Bus Premium, ACR Premium, AMPLS, and optional AI
Search), Private DNS, and only the Event Grid DLQ Storage trusted-services backbone exception. See
[private networking](private-networking.md) for what the shipped `ENABLE_PRIVATE_NETWORKING=true` baseline deploys
today and the steps to harden it to the fully private topology.

<a href="diagrams/architecture-l2-network.png"><img alt="L2 Network Flow and Isolation Options: Side-by-side comparison of Option 1 Default Public Entra-Only endpoints versus Option 2 Fully Private Networking with VNet 10.40.0.0/16, snet-aca, snet-agent, snet-pe with Foundry, Table Storage, Event Grid, Service Bus Premium, Container Registry Premium, AMPLS and optional AI Search Private Endpoints, Private DNS Zones, NAT Gateway for control-plane egress, Event Grid DLQ Storage backbone exception, and Observability" src="diagrams/architecture-l2-network.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fmicrosoft-foundry%2Ffoundry-agent-accelerators%2Fmain%2Faccelerators%2Fevent-driven%2Fdocs%2Fdiagrams%2Farchitecture-l2-network.drawio) · [source (.drawio)](diagrams/architecture-l2-network.drawio)</sub>

### Optional shared action gate

The dashed gate in L1/L2 is an **adopter-managed proposal**, not a resource this accelerator deploys. It belongs on
every protected agent-to-API write path: the gateway receives the proposal, calls a policy evaluator, enforces the
verdict, and forwards only permitted calls. Configure protected endpoints to accept writes only through the gate.
The host's HTTP writes are not intercepted automatically. This is separate from controls on the model path.

The system-of-record API remains the final authority for business rules, identity, record state, approval, and
idempotency. An approval-required deny stays blocked until an explicit human workflow safely resumes the exact
pending action. Persist and bind that action to the authenticated caller, operation and arguments, record, and
idempotency key; on continuation, revalidate authorization and current policy/state and reject mismatches or
duplicate execution. Keep the gate non-bypassable; do not treat an evaluator's verdict as authorization by itself. See
[layered governance](security.md#layered-governance) and the [vendor-neutral pattern](PATTERN.md#extend-the-pattern-when-agents-share-an-api).

---

## 2. End-to-End Data Flow

The dataflow separates the **primary governed execution path (Steps 1–7)** from **asynchronous human and follow-up
loops (Steps 8–9)** and **resilience backstops (Step 10)**. Business content never travels on the event bus; the
agent always fetches current state directly from the system of record under its own Entra identity.

<a href="diagrams/architecture-dataflow.png"><img alt="End-to-End Dataflow: steps 1 to 7 from intake, pointer CloudEvent, Service Bus, dispatcher lease, hosted agent context and LangGraph reasoning, idempotent API enforcement and audit; step 8 human approval loop; step 9 follow-up diary reminder loop; step 10 Event Grid DLQ, Service Bus DLQ, and SLA sweeper backstops" src="diagrams/architecture-dataflow.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fcoreai-microsoft%2Ffoundry-event-driven-agent-accelerator%2Fmain%2Fdocs%2Fdiagrams%2Farchitecture-dataflow.drawio) · [source (.drawio)](diagrams/architecture-dataflow.drawio)</sub>

### Primary path (Steps 1–7)

1. **Intake & persist:** `POST /claims` (or the active pack's wire endpoint) validates and persists the record in
   Table Storage and returns `201 Created`.
2. **Pointer CloudEvent:** The API publishes a minimal CloudEvent (`{record_id, type}`, zero PII) to Event Grid
   using its user-assigned managed identity.
3. **Durable queue buffering:** Event Grid pushes the pointer event to Service Bus queue `triage-events` using its
   system-assigned managed identity (10-minute duplicate detection, 2-minute lock, up to 5 delivery attempts).
4. **Lease & routine dispatch:** The in-process dispatcher acquires an atomic per-record lease, enforces concurrency
   and 429 cooldown, marks the record `dispatched`, and calls `POST {project}/routines/rt-triage:dispatch_async`
   with only the record ID.
5. **Context fetch & bounded reasoning:** The hosted agent authenticates with its **Entra Agent Identity** (`agent`
   role), calls `GET /context` to retrieve the record, history, and deterministic `rule_flags`, and runs its
   [bounded read-only investigation](#bounded-read-only-investigation) to produce a structured route + citations.
6. **Idempotent proposal & server-side enforcement:** Host code submits the proposed action (`POST /route`,
   `/tickets`, `/resolve`, or `/approval-requests`) with `Idempotency-Key (record, action, version)`. The API
   re-evaluates `rules.py` limits, `APPROVAL_ROUTES`, role permissions, and the kill switch. Rejected routes return
   HTTP 403 and trigger a safe fallback handoff.
7. **Audit & telemetry:** `POST /decision` persists the proposal, enforced outcome, grounded/ungrounded citations,
   rule flags, token usage, model, and trace ID in Table Storage; OpenTelemetry spans stream to App Insights and
   Log Analytics.

### Asynchronous loops & recovery (Steps 8–10)

- **Step 8 — Human approval loop:** Routes in `APPROVAL_ROUTES` (or above autonomy limits) pause in Table Storage.
  A human approves, rejects, or reassigns in the console (`admin` role); the API persists the decision and publishes
  `ApprovalDecided`. A fresh stateless invocation reloads and applies the decision without re-running investigation
  or resuming a graph checkpoint ([detailed sequence](diagrams/03-hil-resume-sequence.svg)).
- **Step 9 — Follow-up diary loop:** When a record lands in `needs_info`, the runtime schedules a one-time Foundry
  reminder (see [Follow-up diary (reminders)](#follow-up-diary-reminders)).
- **Step 10 — Resilience backstops:** Pre-queue failures dead-letter to Event Grid Blob storage, post-queue failures
  dead-letter to the Service Bus DLQ, and stalled or overdue records are escalated to `human_triage` by the SLA
  sweeper (see [Reliability and recovery](#reliability-and-recovery-from-event-to-governed-outcome)).

For state transitions of a single work item, see [04-work-item-lifecycle](diagrams/04-work-item-lifecycle.svg).

---

## 3. Functional Considerations

### Separation of judgment and authority

Prompts guide *judgment*; code enforces *authority*. Every business rule—dollar/risk thresholds, required approvals,
valid queue transitions, and per-segment autonomy modes—lives in `src/api/rules.py` and `src/api/core/auth.py`. Even
if the model hallucinates a forbidden route or follows a prompt injection, the API rejects the write with HTTP 403.
See the [autonomy ladder](PATTERN.md#24-autonomy-ladder) for expanding authority incrementally per queue or segment.

### Bounded read-only investigation

Foundry hosts and invokes the agent; [LangGraph](../src/agent/langgraph_runtime.py) runs the investigation. The
accelerator ships one single-agent runtime. The model chooses the read order and search query, but the graph
requires both read-only tools before returning a proposal:

- `inspect_related_history()` reads current reference data and related records from the system-of-record API.
- `search_policy(query)` searches bundled BM25 knowledge or Foundry IQ using the model's query and the active pack's
  query variants.

The graph caps tool calls at six. If it cannot complete the required reads, it fails the assessment rather than
falling back to an ungrounded model call, and the host hands the record to a human. Neither tool can mutate business
state; approval and reminder events bypass the graph. Decision records capture runtime metadata, tool calls,
citations, and retrieved section IDs so [live evaluation](evaluation.md#metrics-and-thresholds-evalsevalyaml) can
verify groundedness. Traces can include record and tool content—review [data handling](security.md#data) before
using production data.

### Follow-up diary (reminders)

Events handle what *happens*; reminders handle what *doesn't*. When a record lands in `needs_info`, nothing arrives
to wake the agent if the requester never replies, so the runtime schedules a check-back via the Foundry **reminder
tool**. Foundry Hosted Agents are GA; the reminder-tool capability has its own lifecycle.

<a href="diagrams/09-follow-up-reminders.png"><img alt="Follow-up reminder sequence: agent schedules a one-time reminder, ends its run; the reminder fires, the agent deletes it, reloads the record and skips, re-triages, re-requests or escalates" src="diagrams/09-follow-up-reminders.png" width="100%"></a>

<sub>Click to enlarge · source [09-follow-up-reminders.mmd](diagrams/09-follow-up-reminders.mmd)</sub>

1. After routing to `needs_info`, host runtime code (not the model) calls `schedule_reminder` on Foundry toolbox
   `tb-<agent>-reminder` with `minutes = FOLLOW_UP_MINUTES` and a pointer-only payload (`record_id`, `round`).
2. The agent logs the diary entry (`POST /claims/{id}/follow-ups`); the API accepts it only while the record is in
   `needs_info`.
3. When the one-time reminder fires, the agent reloads the current record, compares rounds, and deletes the fired
   routine (`DELETE {project}/routines/<name>?api-version=v1`). Stale or duplicate reminders become a no-op
   (`follow_up_skipped`).
4. If missing items have arrived (`POST /claims/{id}/documents`), the agent re-triages from current facts with
   earlier verdicts stripped to avoid anchoring. Otherwise it records the next simulated request or escalates after
   `FOLLOW_UP_MAX_REQUESTS`.
5. **Backstop:** If scheduling fails or reminders are disabled, the SLA sweeper escalates overdue `needs_info`
   records to `human_triage` (`follow_up_overdue_to_human`).

**Implementation constraints:** The reminder tool works only inside a hosted agent run and requires forwarding
`x-agent-foundry-call-id` (from `get_request_context().call_id`). In deployed environments, reminders invoke the
latest agent version, so keep the reminder input schema backward compatible.

### Scenario-pack extensibility

Domain logic is isolated in **scenario packs** (`scenarios/<pack>/`) so the runtime, messaging, enforcement engine,
and IaC remain reusable across industries:

| Scenario-agnostic core (reuse as is) | Scenario-specific pack (replace when adapting) |
|---|---|
| `src/agent/main.py`, `langgraph_runtime.py`, `knowledge_local.py`, `infra/bicep/`, `infra/terraform/`, hooks, dispatcher, sweeper, idempotency, auth, store, evals runner, workbook, alerts | `scenarios/<pack>/agent/scenario.py`, `agent/knowledge/`, `api/rules.py` (routes, limits, `WIRE` paths), `console/scenarios.py`, `evals/dataset.jsonl` |

---

## 4. Non-Functional Considerations

### Security, identity, and zero-secret posture

No API keys, SAS tokens, or connection-string secrets are provisioned or stored. Foundry, Service Bus, Event Grid,
AI Search, Storage, Application Insights, and Log Analytics all disable local auth. Every hop authenticates via
Microsoft Entra ID and least-privilege RBAC / API app roles:

| Identity | Created by | Azure RBAC | API app roles |
|---|---|---|---|
| Deployer (user or CI) | `azd` (`AZURE_PRINCIPAL_ID`) | Azure AI User (Foundry account); with `foundry-iq`: Search Index Data Contributor & Search Service Contributor | `admin` (all) |
| API managed identity (`id-<env>-api`) | IaC | AcrPull, Storage Table Data Contributor, EventGrid Data Sender, Service Bus Data Receiver, Azure AI User (project, for `:dispatch_async`) | `service` (`Claims.Read`, `Claims.Submit`) |
| Hosted agent identity (`AGENT_PRINCIPAL_ID`) | Foundry on first `azd deploy` | Azure AI User (account), Monitoring Metrics Publisher (App Insights), Search Index Data Reader (`foundry-iq`). Bootstrapped by postdeploy hook under deterministic IaC role names | `agent` (read, route, ticket, request approval, auto-resolve; **never approve or administer**) |
| Event Grid topic MI | IaC | Service Bus Data Sender (queue); Storage Blob Data Contributor (dedicated DLQ storage account—account-scoped as required by Event Grid) | none |
| Foundry project MI | IaC | Monitoring Metrics Publisher (App Insights); Search Index Data Reader (`foundry-iq`) | none |

See [security.md](security.md) for threat model details and [07-identity-map](diagrams/07-identity-map.png) for a
visual RBAC matrix.

### Trust boundaries and prompt-injection defense

- **Record content is untrusted data:** External text is isolated as data in prompts and checked for injection
  signals, but safety never relies on model compliance—the API independently enforces every limit and role check.
- **Knowledge corpus is trusted:** Owned by policy authors with effective/expiry/supersedes lifecycle checks
  (`in_force_sections`); cited IDs are verified against retrieved sections.
- **Least-privilege agent:** The hosted agent cannot approve adverse outcomes, alter configuration, or read unrelated
  records. See [06-trust-boundaries](diagrams/06-trust-boundaries.png).

### Reliability and recovery: from event to governed outcome

<a href="diagrams/10-reliability-recovery.png"><img alt="From event to governed outcome: Event Grid, Service Bus, dispatcher, hosted agent, enforcement API and business state; separate recovery paths show both DLQs, shared model-throttle cooldown, SLA sweeper and human escalation" src="diagrams/10-reliability-recovery.png" width="100%"></a>

<sub>Click to enlarge · source [10-reliability-recovery.svg](diagrams/10-reliability-recovery.svg)</sub>

| Control | Implemented behavior and boundary |
|---|---|
| **Two dead-letter boundaries** | Event Grid pre-queue delivery failures go to a dedicated Blob DLQ (`stdlq*`); post-acceptance failures move to the separate Service Bus DLQ (`maxDeliveryCount=5`). Recovery requires operator inspection and explicit replay. |
| **Duplicate protection at two layers** | Atomic Table-backed dispatch leases suppress concurrent duplicate dispatch; per-operation `Idempotency-Key` headers replay completed writes. Neither guarantees exactly-once execution or multi-write transactions. |
| **Shared backpressure & 429 cooldown** | Lease caps bound concurrent unfinished runs. Exhausted model 429 retries trigger a shared cooldown that pauses new Service Bus receives while retaining queued messages. |
| **Enforcement outside the model** | Host code submits proposals; the API validates identity, rules, authority limits, approvals, kill switch (`AUTONOMY_MODE=paused`), and valid state transitions. |
| **Business-state recovery (SLA sweeper)** | Accepted dispatch is not proof of business completion. The SLA sweeper escalates stalled work, partial writes, and overdue follow-ups to `human_triage` (it does not resume crashed runs). |

These are implemented resilience mechanisms, not a production-readiness certification. Today the dispatcher,
enforcement API, and SLA sweeper share one Container App process (`ca-<env>-api`, 1 replica). For production
scaling, review [dead-letter recovery](operations.md#dead-letters),
[partial-write recovery](operations.md#crash-after-partial-triage-writes),
[capacity and cooldown](operations.md#capacity-and-resiliency), and the
[production-readiness checklist](production-readiness.md).

### Network isolation and egress governance

The hosted agent's default-deny FQDN egress policy (`egress-<env>`, `EGRESS_MODE=Enforced`) applies with or without
private networking; `Audit` logs unlisted calls instead of blocking them. This is separate from network isolation:
setting `ENABLE_PRIVATE_NETWORKING=true` deploys `vnet-<env>` (`10.40.0.0/16`) with three subnets (`snet-aca /23`
internal Container Apps, `snet-agent /24` VNet-injected hosted-agent sandboxes, `snet-pe /24` Private Endpoints for
Foundry and Table Storage), Private DNS Zones, and a static-IP NAT Gateway (`nat-<env>`). See
[private-networking.md](private-networking.md) for trade-offs and production hardening (e.g., Service Bus Premium
private endpoints). Egress limits destinations; it does not authorize business actions.

### Observability, auditability, and operations

Business audit evidence and diagnostic telemetry are intentionally separated:

- **Business audit (Table Storage):** Durable per-record decision history—proposed vs. enforced route, rule flags,
  grounded/ungrounded citations, approval decisions, and version history.
- **Diagnostic telemetry (App Insights & Log Analytics):** OpenTelemetry spans across API, dispatcher, Routine, and
  LangGraph tool calls, plus ACA diagnostic logs (`PerGB2018`, 30-day retention).
- **Dashboards & alerts:** Shared Azure Monitor Operations Workbook (`infra/shared/workbook.json`) and four alerts
  routed to Action Group `ag-<env>` (Service Bus DLQ > 0, Event Grid DLQ > 0, agent failures, API 5xx).
