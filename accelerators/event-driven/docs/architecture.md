# Architecture

When a business record arrives, an event starts a Microsoft Foundry hosted agent. The agent reads the record and
relevant policy, then recommends a route and cites the policy it used. The system-of-record API checks the rules,
permissions, and approval requirements before it changes the record.

Use [the pattern](pattern.md) to evaluate fit and [design decisions](design-decisions.md) to compare alternatives.

---

## 1. Architecture Views (L0 → L2)

### L0 — System Context

Source systems and the local operator console submit records to the API. The agent proposes what to do next, but
only the API can apply that proposal. People handle high-stakes decisions in the console, and Azure Monitor
collects logs and metrics.

<a href="diagrams/architecture-l0-context.png"><img alt="Source systems and operators submit records. A Foundry agent recommends a route, the API checks it, and people handle decisions that need approval. Azure Monitor receives logs and metrics." src="diagrams/architecture-l0-context.png" width="100%"></a>

<sub>Click image to enlarge · [source (.drawio)](diagrams/architecture-l0-context.drawio)</sub>

### L1 — Logical Architecture

Follow an event from the API through Event Grid and Service Bus to the dispatcher. The dispatcher and the API run
in the same Container App, but they do different jobs: the dispatcher starts the Foundry routine, and the API
handles the hosted agent's requests to read or change records. The diagram also shows where failed messages go
and what happens when a record is overdue.

<a href="diagrams/architecture-l1-logical.png"><img alt="The API sends record IDs through Event Grid and Service Bus to the dispatcher, which starts a Foundry routine. The hosted agent calls the API to read records and propose changes. The diagram also shows approval, overdue work, and failed message paths." src="diagrams/architecture-l1-logical.png" width="100%"></a>

<sub>Click image to enlarge · [source (.drawio)](diagrams/architecture-l1-logical.drawio)</sub>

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

The deployment diagram shows which Azure resources run the system and which identities they use. Bicep and
Terraform deploy the same resources into `rg-<env>` and use Microsoft Entra ID instead of service keys. The API
and dispatcher share a Container App and its managed identity; the hosted agent has its own identity.
Foundry IQ is optional (`groundingMode=foundry-iq`). Foundry Cost Control is shown for reference and isn't deployed;
see [Enforcing model budgets](cost.md#enforcing-model-budgets).

<a href="diagrams/architecture-l2-deployment.png"><img alt="The API and dispatcher share a Container App and managed identity. Event Grid and Service Bus carry events to the dispatcher, which calls the Foundry routine. The hosted agent uses its own identity to call the API." src="diagrams/architecture-l2-deployment.png" width="100%"></a>

<sub>Click image to enlarge · [source (.drawio)](diagrams/architecture-l2-deployment.drawio)</sub>

### L2 — Network Flow & Isolation Options

**Option 1** shows the default deployment: public endpoints that require Microsoft Entra authentication.
**Option 2** shows a production target, not what the accelerator deploys today.

Setting `ENABLE_PRIVATE_NETWORKING=true` makes the API internal to the VNet, puts the hosted agents in that VNet,
and adds private endpoints for Foundry and Table Storage. The shipped templates still deploy **Service Bus
Standard** and **Azure Container Registry Basic**. Both services require Premium for private endpoints, and the
templates don't deploy those tiers. Event Grid, optional Azure AI Search, and Azure Monitor also keep public
endpoints in the shipped baseline. See [Private networking](private-networking.md#hardening-from-the-shipped-baseline-to-fully-private)
for the upgrades and the trusted-services exception for Event Grid dead-letter storage.

<a href="diagrams/architecture-l2-network.png"><img alt="Option 1 shows the shipped public layout with Entra authentication. Option 2 shows the fully private production target, which requires Premium Service Bus and Container Registry plus additional private endpoints. Event Grid dead-letter storage still needs the trusted-services exception." src="diagrams/architecture-l2-network.png" width="100%"></a>

<sub>Click image to enlarge · [source (.drawio)](diagrams/architecture-l2-network.drawio)</sub>

---

## 2. End-to-End Data Flow

Steps 1–7 follow a record from submission to a decision. Steps 8–10 show what happens when a person must approve
the route, more information is needed, or a message fails. The event carries a record ID, not the record itself.
The agent fetches the latest record from the API using its own Entra identity.

<a href="diagrams/architecture-dataflow.png"><img alt="The API stores the record and sends its ID through Event Grid and Service Bus. The dispatcher starts the agent, which reads the record and policy, then submits a proposal for the API to check and log. Separate paths show approvals, reminders, and recovery." src="diagrams/architecture-dataflow.png" width="100%"></a>

<sub>Click image to enlarge · [source (.drawio)](diagrams/architecture-dataflow.drawio)</sub>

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
5. <a name="bounded-read-only-investigation"></a> **Read the record and check policy:** The agent uses its Entra
   identity to fetch the record and rule flags, then reads related history and searches policy before proposing
   a route with citations. It can make up to six read-only tool calls. If it can't complete the required reads,
   the host sends the record to a human instead of asking the model to guess.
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
- <a name="follow-up-diary-reminders"></a> **Step 9 — Follow-up reminder:** When a record lands in `needs_info`,
  the hosted agent schedules a one-time Foundry reminder. When it fires, the agent checks the latest record and
  either re-triages it, requests the missing information again, or sends it to a human. See the
  [reminder sequence](diagrams/09-follow-up-reminders.png) and the [reminder settings](options.md#runtime-settings).
- **Step 10 — Resilience backstops:** Pre-queue failures dead-letter to Event Grid Blob storage, post-queue failures
  dead-letter to the Service Bus DLQ, and stalled or overdue records are escalated to `human_triage` by the SLA
  sweeper (see [Reliability and recovery](#reliability-and-recovery-from-event-to-governed-outcome)).

For state transitions of a single work item, see [04-work-item-lifecycle](diagrams/04-work-item-lifecycle.svg).

---

## 3. Non-Functional Considerations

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

<a href="diagrams/10-reliability-recovery.png"><img alt="Failed messages go to separate Event Grid and Service Bus dead-letter queues. The dispatcher pauses when the model is throttled, and the SLA sweeper sends stalled or overdue records to a person." src="diagrams/10-reliability-recovery.png" width="100%"></a>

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

The hosted agent's outbound policy applies with or without private networking. `EGRESS_MODE=Enforced` blocks
requests to hosts outside the allowlist; `Audit` logs them instead. This controls where the agent can connect, not
what it can do. See [the network diagram](#l2--network-flow--isolation-options) and the
[private networking guide](private-networking.md) for what the templates deploy and what still uses public endpoints.

### Observability, auditability, and operations

Business audit evidence and diagnostic telemetry are intentionally separated:

- **Business audit (Table Storage):** Durable per-record decision history—proposed vs. enforced route, rule flags,
  grounded/ungrounded citations, approval decisions, and version history.
- **Diagnostic telemetry (App Insights & Log Analytics):** OpenTelemetry spans across API, dispatcher, Routine, and
  LangGraph tool calls, plus ACA diagnostic logs (`PerGB2018`, 30-day retention).
- **Dashboards & alerts:** Shared Azure Monitor Operations Workbook (`infra/shared/workbook.json`) and four alerts
  routed to Action Group `ag-<env>` (Service Bus DLQ > 0, Event Grid DLQ > 0, agent failures, API 5xx).
