# Design decisions for governed event-driven agents

Start with [the pattern](pattern.md) for the short version. Use this reference when adapting the accelerator.
The recommendations below are choices to validate for your workload, not a list of shipped features.

## Event delivery and recovery

| Decision | Start here | When to choose differently |
|---|---|---|
| **1. Trigger and dispatch** | Use a documented native trigger when it fits the source and carries the pointer you need. | For arbitrary business events, use a dispatcher and keep buffering separate from invocation. The sample uses a [Routine adapter](architecture.md#why-dispatch-through-a-routine) whose `:dispatch_async` call is not a documented public contract. A direct invocation shifts identity, protocol, and run correlation to the caller. Polling adds delay and empty runs. |
| **2. Event payload** | Send a record ID and fetch fresh context under an authorized identity. | Full content saves a read but goes stale and copies sensitive data into delivery systems and run inputs. |
| **3. Buffering** | Buffer consequential work so you can survive bursts and recover failed deliveries. | A direct trigger can be simpler for low-volume work if it meets recovery and admission needs. The sample has [two dead-letter boundaries](operations.md#dead-letters). |
| **4. Ordering and concurrency** | Use guarded state transitions and idempotent writes. | If the domain requires per-record ordering, consider Service Bus sessions keyed by record ID. Sessions reduce parallelism and are not enabled in this sample. |
| **5. Failure posture** | Bound delivery retries, alert on dead letters, and give stalled work to a human. | Retrying delivery is not retrying an accepted agent run. See [recovery boundaries](architecture.md#reliability-and-recovery-from-event-to-governed-outcome) and the [partial-write runbook](operations.md#crash-after-partial-triage-writes). |

## Authority and human review

| Decision | Start here | When to choose differently |
|---|---|---|
| **6. Where rules live** | Enforce permissions, limits, and eligibility in the system-of-record API. | Prompts and host checks can guide or pre-screen proposals, but they cannot replace checks shared by every writer. |
| **7. Autonomy level** | Start with [L1 handoff](pattern.md#autonomy-ladder-earn-authority-one-step-at-a-time) and expand by segment. | Delegate automatic actions only where evaluations and reviewed outcomes support it. |
| **8. Approval state** | Store the approval in the system of record. Start a stateless invocation that reloads it and applies the human decision. | A checkpoint can preserve execution context, but it is not the authoritative approval record. See the [approval sequence](diagrams/03-hil-resume-sequence.svg). |
| **9. Approval channel** | Use the system's own UI or a structured card that binds the decision to an authenticated approver. | A chat reply lowers friction but is free text; channel membership is not approval authority. Recheck authorization in the system API. |
| **10. Run identity** | Use the agent's least-privilege identity and keep a business audit trail. | Use delegated user identity only where the agent genuinely needs the user's rights to data, not to make agent runs easier to see. |
| **11. Action boundary** | Use read-only model tools and deterministic post-proposal writes for a known sequence. | Consider a governed write tool only when the result is needed during investigation. See [action boundary](#action-boundary). |

## Agent, releases, and evidence

| Decision | Start here | When to choose differently |
|---|---|---|
| **12. Tool surface** | Use explicit, bounded tools with narrow permissions for domain reads. | Use OpenAPI or MCP connectors when their reuse is worth the added trust boundary. Verify tool-response controls for the actual integration; don't assume coverage. |
| **13. Agent topology** | Start with the shipped single-agent LangGraph runtime and structured output. | Add other agents only if you need separate responsibilities or boundaries. Multi-agent orchestration is not a shipped option. |
| **14. Model choice** | Use the simplest model that passes your live quality and cost targets. | Compare a faster model, a reasoning model, and tiering on the same cases before accepting the latency, cost, or orchestration overhead. |
| **15. Version binding** | Treat each deploy as a behavior change; evaluate before release and keep a [rollback path](operations.md#releases-and-rollback). | The sample observed Routines invoking the latest agent version. Verify explicit version routing before relying on pinning or canaries. |
| **16. Observability** | Use Foundry traces to debug runs and the system-of-record audit to prove business outcomes. | Link dispatch, approval, and reminder invocations by business record ID; they need not share one trace ID. |
| **17. Data protection** | Minimize trace content and validate access, retention, residency, and encryption requirements. | Verify that each service in the chosen path meets any customer-managed key or location requirement; review [data handling](security.md#data) before using real records. |

## Action boundary

**Read-only describes what the model can call, not what the hosted agent can do.** The
[bounded read-only investigation](architecture.md#bounded-read-only-investigation) uses read tools and returns a
structured proposal. [Host code](../src/agent/main.py) then chooses from a fixed set of actions. It checks that
cited policy sections were retrieved before attempting auto-resolution and creates a ticket only after the API
accepts a route. An eligible auto-resolution is a real state change in the simulator, not a model tool call,
a human approval, or a payment. Sequencing the writes outside the tool loop makes ordering and idempotency
explicit; it does not make them one transaction.

Consider governed write tools when an action's result determines the next investigative step, or when a
conversation needs an immediate, reversible change such as adding an internal label. A hybrid keeps
consequential changes in deterministic code and exposes only narrow actions to the model. In either case the
system API still evaluates permissions, current state, and limits. Neither extension ships here; see
[adding a governed action](customization.md#adding-a-governed-action).

**Allowed does not mean correct.** Moving writes out of the model's tool loop reduces the action surface. It
does not make the proposed route correct. Test wrong-but-permitted decisions separately from blocked actions.

## Further reading: Foundry and Azure documentation

- Foundry: [Routines](https://learn.microsoft.com/azure/foundry/agents/how-to/use-routines),
  [hosted agents](https://learn.microsoft.com/azure/ai-foundry/agents/concepts/hosted-agents?view=foundry),
  [human-in-the-loop](https://learn.microsoft.com/azure/foundry/agents/how-to/add-human-in-the-loop),
  [connectors](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/connectors), and
  [guardrail intervention points](https://learn.microsoft.com/azure/foundry/guardrails/intervention-points).
- Azure messaging: [Event Grid to Service Bus](https://learn.microsoft.com/azure/event-grid/handler-service-bus)
  and [Service Bus sessions](https://learn.microsoft.com/azure/service-bus-messaging/message-sessions).
