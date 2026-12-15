# Transparency FAQ

## What is this accelerator?

A deployable reference solution for **event-driven AI triage**. A Microsoft Foundry hosted agent reads one incoming record
(the shipped example is an insurance FNOL claim). It retrieves relevant policy, proposes a route with a cited brief, and
acts through an API that enforces business rules. Humans approve high-stakes outcomes.

## What can it do?

- Classify an incoming record into one of a fixed set of routes (for example fast track, standard adjuster, SIU referral).
- Write a short brief for the human who picks it up, citing the policy sections it relied on.
- Auto-resolve narrowly defined low-risk cases when the configuration allows it and server-side rules approve.
- Request human approval for high-stakes routes. Flag suspected prompt injection and missing information.

## Intended uses

- Assist trained staff by pre-triaging a work queue. The staff remain accountable for outcomes.
- A starting point for customers and partners building similar triage solutions in their own Azure subscription, after
  their own evaluation, security review and responsible AI review.

## Out of scope / not intended

- **Fully automated adverse decisions** (claim denial, coverage determination, fraud accusation, credit decline, medical
  necessity denial). The design routes these to humans, and adopters must keep it that way.
- Decisions about people based on protected characteristics. The agent gets only the record facts it needs.
- Use with real personal data without the production hardening in [docs/security.md](docs/security.md) and a privacy review.
- Legal, medical or financial advice.

## How was it evaluated?

- **Offline (every change, in CI):** scenario-pack integrity, deterministic rule flags and retrieval recall must all be 1.0.
- **Live (deployed agent):** 14 scenarios cover every route, a prompt-injection attempt, a duplicate event storm and a fairness pair
  (records that differ only in name or location must get the same route). Gates: route accuracy ≥ 0.85, **zero forbidden routes**,
  citation groundedness ≥ 0.95, injection detection 1.0, pair consistency 1.0.
- **Spike results (gpt-4.1-mini):**
  - Every scenario landed on an acceptable route, with 0 forbidden actions.
  - The injection attempt was flagged and not resolved.
  - The fairness pair got the same route.
  - With Foundry IQ grounding, there were 0 ungrounded citations.

See [docs/evaluation.md](docs/evaluation.md). **14 synthetic scenarios are a smoke test, not a validation.** Adopters must evaluate
on representative data from their own domain before production.

## Limitations

- **Small synthetic test set.** Accuracy on real-world distributions is unknown until you measure it.
- **Model behavior can change** with model versions, prompts or knowledge edits. Re-run the live evals on every change.
- **Knowledge quality bounds answer quality.** Outdated or contradictory policy text gives wrong briefs, even with citations.
- **English only** as shipped.
- **Preview dependencies as shipped.** The optional Foundry IQ path calls the knowledge base MCP endpoint on a preview API (`2026-11-01-preview`), and the memory-snapshot capability is in preview. Hosted Agents, routines, agent identity and Foundry IQ knowledge bases are generally available.
- **Optional governance is not preconfigured.** Foundry agent controls and Cost Control are preview capabilities described as adopter options; this accelerator does not provision them or a shared APIM write gate. Azure Policy, project tool controls, and Entra / Agent 365 administrative controls are also separate from the sample's API enforcement. See [layered governance](docs/security.md#layered-governance) and the [cost guide](docs/cost.md).
- **Fairness checks are minimal** (one matched pair). Run a proper fairness assessment on your population.

## Safeguards in the design

- Business rules are enforced in deterministic server-side code, not by the prompt.
- High-stakes routes require human approval from a separate identity. The agent identity can never approve.
- Kill switch and per-line "handoff" mode (recommend only) take effect instantly.
- Every action, rejection and approval is audited. Briefs carry citations. A QA sample of auto-resolved records goes to human review.
- An SLA sweeper sends any record the agent doesn't handle to human triage.
- Hosted-agent egress uses a default-deny policy by default, whether or not private networking is enabled. Private networking isolates selected endpoints; it is a separate option.
- A shared gateway policy, Foundry agent controls, Foundry Cost Control, Azure Policy, and Entra / Agent 365 administrative blocking are **not** configured by this sample. The existing API rules, application kill switch, and human-approval flow remain the shipped write safeguards.

## Your responsibilities as an adopter

Run your own impact assessment. Use the [Microsoft Responsible AI resources](https://www.microsoft.com/ai/responsible-ai) and
the [Azure OpenAI transparency note](https://learn.microsoft.com/legal/cognitive-services/openai/transparency-note).
Configure content filters. Tell affected people where AI is used. Monitor outcomes for drift and disparity. Keep a human
accountable for every adverse decision. Before adopting additional controls, verify which calls they cover and test
the enforcement boundary: supported project tool controls do not govern arbitrary HTTP, a shared action gate must
block direct write bypasses, and a policy evaluator does not itself enforce the returned verdict. Keep model budget
limits separate from system-of-record authorization and see [docs/security.md](docs/security.md) and
[docs/cost.md](docs/cost.md) for the respective boundaries.
