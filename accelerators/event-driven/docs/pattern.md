# The pattern: let the agent propose, not authorize

When work arrives as free text, the next step often needs judgment: read the record, find the right policy,
and decide where it belongs. The same workflow may also have rules that must never depend on judgment:
a refund limit, a required approval, or a restriction on who can act.

**Give the agent the first job and the system of record the second.** An event starts the investigation. The
agent reads authorized context and returns a proposal. Deterministic host code submits the action; the system
of record decides whether it can take effect. People own high-stakes decisions and exceptions. You can reuse
this split even if you replace the event bus, agent runtime, or system of record.

## Follow one decision

Consider a return outside the normal window. The event carries the record ID, not the customer's details.
The agent reads the record under its own identity, retrieves the returns policy, and proposes a route with a
citation. If the agent proposes an automatic refund for this out-of-window return, the API rejects it; a
person can decide whether to make an exception. For an eligible return in an enabled segment, the host can
submit the action without waiting for approval, but the API still checks the current rules. The
[shipped returns pack](../scenarios/retail-returns/README.md) simulates the refund; it does not move money.

<a href="diagrams/architecture-l1-logical.png"><img alt="L1 Logical Architecture: A pointer event starts a hosted agent; the agent reads context, the system of record enforces writes, and humans review exceptions" src="diagrams/architecture-l1-logical.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fcoreai-microsoft%2Ffoundry-event-driven-agent-accelerator%2Fmain%2Fdocs%2Fdiagrams%2Farchitecture-l1-logical.drawio) · [source (.drawio)](diagrams/architecture-l1-logical.drawio)</sub>

## Design principles that carry over

The returns example depends on seven principles. They apply even if you replace every component in this
accelerator. Together, they keep the agent's judgment useful while its authority stays bounded, retry-safe, and
reviewable.

1. **Send a pointer, not the record.** Keep business content out of event payloads. Fetch the current record
   under a scoped identity when the agent runs.
2. **Enforce authority in the system of record.** The prompt guides judgment. The system of record checks identity,
   eligibility, current state, and limits. **Allowed is not the same as correct:** an API can reject a forbidden
   queue without knowing which of two permitted queues best fits. Evaluate both errors separately.
3. **Make writes safe to retry.** Use a stable idempotency key per record, action, and decision version. This
   helps with duplicate delivery; it does not make a series of writes atomic or guarantee exactly-once execution.
4. **Keep high-stakes decisions with people.** Persist approvals in the system of record. In this reference
   implementation, a separate stateless invocation reloads and applies the human decision.
5. **Give overdue work a human owner.** A successful agent run is not proof of business completion. Check
   persisted state, and hand stalled or partially handled records to a human rather than inventing missing work.
6. **Delegate authority by segment.** Start with handoff for one queue or line of business. Expand only where
   representative cases and reviewed outcomes support it.
7. **Treat behavior changes like policy releases.** Evaluate changes to the model, prompt, knowledge, and rules.
   Keep business decision evidence separate from diagnostic traces, and know how to return to handoff.

### Extend the pattern when agents share an API

When multiple agents call the same system, a customer may add a **shared action gate** in front of its write API.
The gate applies agent-specific policy consistently (for example, limits or actions that require approval) before
forwarding an allowed proposal. The system of record still checks current state, business rules, permissions, and
human authorization. The gate must be mandatory for protected writes; a direct route around it defeats the shared
policy.

This separation is independent of vendor or runtime: lifecycle hooks say **when** to inspect a proposed action;
a policy specification says **what context and policy** to evaluate; an evaluator returns a decision; and the
integrated gateway or host must enforce it. This extension is not deployed by the accelerator, and a policy
decision does not move business authority out of the system of record. See
[layered governance and the integration boundary](security.md#layered-governance).

<a name="24-autonomy-ladder"></a>

## Autonomy ladder: earn authority one step at a time

No team should give an agent full authority on day one. The autonomy ladder shows how to expand the agent's role
as evidence builds. First the agent observes. Next it routes work for people to finish. Then it can request
approval. Finally, it can complete eligible cases within enforced limits. Each step changes **who may act**: a
person, or the host on the agent's behalf, with the system of record checking every write.

Each step up is a business decision for a specific queue or segment, backed by reviewed outcomes. It is not a
setting to change across the whole system. If results slip, return that segment to handoff. The L0–L4 labels below
describe autonomy, not the L0–L2 views in the [architecture guide](architecture.md).

| Adoption step | What the accelerator demonstrates |
|---|---|
| **L0: Shadow** | A proposal is recorded without affecting the real workflow. This is an adoption option, not a shipped mode. |
| **L1: Handoff** | `handoff` can route work and prepare a ticket or brief. People own the outcome. |
| **L2: Approval** | `agent_driven` can request approval. A human decides; the system stores that decision before a separate invocation applies it. |
| **L3: Bounded execution** | `agent_driven` can also resolve eligible cases within enforced limits. The simulator records the result; it does not issue payment. |
| **L4: Wider scope** | Extending to more actions or segments requires its own policy, evaluation, and risk review. It is not a runtime switch. |

<a href="diagrams/05-autonomy-ladder.png"><img alt="Five levels of delegated authority, showing what the system may commit and where a person retains approval" src="diagrams/05-autonomy-ladder.png" width="100%"></a>

<sub>Click to enlarge · [slide-ready SVG and editable source](diagrams/05-autonomy-ladder.svg)</sub>

### Use outcomes to decide the next step

Increasing autonomy is an ongoing cycle of testing, evaluation, monitoring and human review, not a one-time
graduation. Start at L1 for one queue or segment. Establish a baseline for how quickly work reaches the right
team, how often people must intervene, and how often the initial assignment needs correcting.

The operator console's **Business outcomes** page reports those results: the share handled automatically, time to
route, work waiting for review, and proposals people kept, corrected or have yet to review. The breakdown by
proposed route shows where automation is working and where people still step in.

<a href="media/business-outcomes-dashboard.png"><img alt="Routing outcomes for simulated retail returns: 61.1% handled automatically, a median time to route of 3 minutes 13 seconds, 10 records waiting for review, review decisions with 2 corrections, outcomes by the agent's proposed route and the routes that always require approval" src="media/business-outcomes-dashboard.png" width="100%"></a>

<sub>Click to enlarge. This synthetic retail returns example shows 116 received records, 108 triaged and 32 simulated
review decisions, including 2 simulated corrections. Routes tagged "Approval required" always go to a person by policy.
It illustrates the reporting, not evidence for granting more authority. "Handled automatically"
means the initial routing or resolution needed no correction or pending review, not that all downstream work was automated.</sub>

Use the reports alongside the [evaluation guide](evaluation.md) to repeat this cycle:

1. **Test before changing behavior.** Add representative cases, past mistakes and safety checks to the evaluation
   dataset. Test changes to policies, prompts, knowledge or business rules offline and through the deployed agent
   before releasing them.
2. **Monitor after release.** Compare similar workloads over comparable periods, including sample sizes and review
   coverage. Inspect human corrections and spot-check automatic outcomes; no correction is not proof of correctness.
3. **Choose a narrow next step.** A segment with consistently good evaluations, few corrections and sufficient human
   review may be a candidate for less manual approval. Frequent corrections point to policy, prompt or retrieval
   improvements before more automation. Faster handling alone is not enough.
4. **Evaluate again and keep watching.** Turn reviewed mistakes into new test cases. After an approved change, check
   whether automatic handling increases without more wrong assignments or weaker safeguards. If results worsen,
   tighten approval requirements or return the segment to handoff.

With recorded reviews from real (non-simulated) work, the route table adds a per-route signal for routes with enough
reviews. Signals prompt a review; they do not authorize a change. People decide whether to
expand or reduce authority through [mode and approval configuration](customization.md#autonomy). The sample does not
automatically promote or demote segments or turn human feedback into prompt or policy updates. See
[metric definitions and review-count requirements](operations.md#routing-outcomes) before interpreting the reports.

## Is this pattern a fit for your workload?

Use it when records arrive continuously, the first read needs language understanding, policy can be cited, and
an authoritative system can enforce writes. You also need a team that owns the exceptions. Use a rules engine
for fully deterministic work, or a dedicated scoring path for sub-second decisions. If nothing can enforce
writes yet, build that boundary before giving the agent authority.

| What you need next | Where to go |
|---|---|
| Choose where to enforce rules, how to dispatch, or whether tools should write | [Design decisions](design-decisions.md) |
| See what runs on Foundry and Azure | [Architecture](architecture.md) and [one event end to end](event-walkthrough.md) |
| Pick a workload and connect your existing systems | [Adapt the accelerator](adapt-to-your-scenario.md) and [composable adoption](composable-adoption.md) |
| Decide what must change before using real data | [Production readiness](production-readiness.md), [security](security.md), [operations](operations.md), and [cost](cost.md) |

### Where document processing (IDP) fits

Intelligent document processing (IDP) answers *"what does this document say?"* This pattern answers *"what happens
next, and is the agent allowed to do it?"* They are complementary, not competing. Use IDP, such as Azure Content
Understanding or Document Intelligence, to extract fields, confidence scores and page references from forms,
invoices, estimates and IDs. The event-driven agent then decides what to do with the record those documents belong
to. It cites policy and proposes an action. The system of record enforces the result.

The planned evidence flow applies the same principles to documents. Events carry a document ID, not the file. Each
scenario pack declares which evidence an action requires and how confident the extraction must be. Missing or
low-confidence evidence is a reason to request information or hand off, not to act. The agent reads documents only
through a record-scoped, audited tool, and reviewers see the same pages the agent cited.

<a href="media/document-evidence-flow.png"><img alt="Planned evidence flow: document sources upload to the Records API, which stores files in a private Blob Storage evidence container, optionally calls Azure Content Understanding for fields, confidence and page references, checks the scenario pack's evidence manifest and publishes DocumentReceived through Event Grid and Service Bus to the dispatcher and Foundry hosted agent. The agent reads documents with a record-scoped get_document tool and proposes an action back to the API. Reviewers open documents in the console through short-lived links, and the agent never receives storage URLs." src="media/document-evidence-flow.png" width="100%"></a>

<sub>Click to enlarge. This is the planned evidence flow, tracked in
[issue #53](https://github.com/coreai-microsoft/foundry-event-driven-agent-accelerator/issues/53). Today the claims
pack accepts document details, such as photos and an estimate amount, for a claim waiting on information;
it does not store files or call an analyzer. Content Understanding
stays optional, and any IDP service that produces fields with confidence fits the same contract.</sub>
