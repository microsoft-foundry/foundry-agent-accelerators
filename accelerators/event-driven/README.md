# Microsoft Foundry Event-Driven Agent Accelerator

**Earn autonomy. Keep control.** Give every incoming claim, invoice, incident, or request a first read.
The agent proposes the next step, your system of record enforces the rules, and people own the
high-stakes decisions.

[Read the pattern](docs/pattern.md) · [See it run](#see-it-run) · [Quickstart](#quickstart) ·
[Adapt it](#adapt-it-to-your-scenario) · [Production path](docs/production-readiness.md)

## Why this matters

With manual intake, cases can sit untouched in a queue, and specialists spend time gathering context
instead of resolving exceptions. When a case arrives, the agent can read the record and its history,
check the applicable policies, and recommend what happens next: send it to the right team, flag missing
information, or resolve it automatically if the rules allow.

Start with one type of case, such as refund requests. Let the agent make recommendations while people
stay in charge. Compare with your current process: **Are cases assigned or resolved sooner? Do people
have fewer steps to do by hand? Do fewer cases need to be sent to a different team?**

If the results support it, let the agent handle routine cases within limits you set. Keep human approval for
higher-risk actions. The [autonomy ladder](docs/pattern.md#autonomy-ladder-earn-authority-one-step-at-a-time) shows how to make that shift
one step at a time.

## See it run

Watch the four-minute demo to see the accelerator resolve a windshield claim automatically and send
a towing claim with lapsed coverage to a person for review. Follow the policy citations in the audit
view, then see how the Outcomes dashboard tracks automatic handling and reviewer corrections.
The closing repo tour shows the refreshed layered architecture, then selects a scenario pack with one
command and shows contract tests and offline evaluations gating the change before deployment.

<!-- Keep the attachment URL on its own line for GitHub's video player. -->
https://github.com/user-attachments/assets/4cd92365-1cef-4416-b924-2789b8f12f63

[Quick console GIF](docs/media/console-demo.gif) · [Dark version](docs/media/console-demo-dark.gif)

## How it works

<a href="docs/architecture.md">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/hero-dark.svg">
    <img alt="How it works: a record arrives, a Foundry routine starts the agent, the agent recommends a next step, the system-of-record API enforces the rules, and a human approves high-stakes actions." src="docs/diagrams/hero-light.svg" width="100%">
  </picture>
</a>

1. **An event starts the work.** It carries a record ID, not the record's contents. Event Grid and
   Service Bus deliver it to the dispatcher.
2. **The agent investigates and proposes.** A Foundry Hosted Agent uses read-only LangGraph tools to
   read policies and case history, then recommends a next step and explains why, with policy citations.
3. **The system of record decides what can take effect.** Deterministic host code submits the action.
   The API checks permissions, limits, and required approvals. The audit records the outcome, not
   just whether the agent ran.

[Architecture](docs/architecture.md) explains how this implementation works, including approvals and
recovery. [Design decisions](docs/design-decisions.md) compares the options if you're building your own.
For how organization, agent, shared-action and business controls fit together, see
[layered governance](docs/security.md#layered-governance).

## Quickstart

This demo uses synthetic data and a simulated system of record. It does not send customer messages
or issue payments. See [Production readiness](docs/production-readiness.md) before using it with real workloads.

After cloning the catalog repository, open `accelerators/event-driven` as your workspace or change into
that folder before running the commands below. You'll need an Azure subscription with
[deployment permissions and model quota](docs/deployment.md#prerequisites). First check the CLI
and extension prerequisites in that guide. Deployment can incur charges.

```bash
azd auth login
az login
azd env new my-triage
export AZD_ALPHA_ENABLE_AGENTS_MEMORY_SNAPSHOT=true
azd up
```

Requires azd 1.40.2+, `azure.ai.agents` 1.3.1+, and `azure.ai.routines` 1.0.0+
([prerequisites](docs/deployment.md#prerequisites)).
On Windows, use PowerShell 7 and replace the `export` line with
`$env:AZD_ALPHA_ENABLE_AGENTS_MEMORY_SNAPSHOT = "true"`. The defaults are claims, Bicep, and bundled
policy retrieval. See [deployment options](docs/options.md#deployment-settings-azd-env) for region,
private networking, and optional Foundry IQ grounding.

After deployment, [start the local console](docs/deployment.md#start-the-operator-console), try a
windshield claim and a tow on a lapsed policy, and [verify the workflow](docs/deployment.md#verify-the-deployed-workflow).

Follow [one event from intake to outcome](docs/event-walkthrough.md) to trace the flow through the code.
Then explore the [architecture](docs/architecture.md) and the [design choices](docs/design-decisions.md)
behind it. When you no longer need the Azure environment, the [teardown guide](docs/deployment.md#tear-down)
explains how to remove the demo resources.

**What it costs.** At list prices in East US 2, the default deployment costs about **$60 a month (about $2 a
day) even when idle**, mostly for the always-on API container. For **four hours with 100 events total**, then
teardown, the estimate is **about $2.20 total; budget $3**. This assumes one agent run and one hosted session
per event, with no separate evaluation runs. Foundry IQ grounding and private networking cost extra.
See [Cost](docs/cost.md) for the assumptions and breakdown.

## Adapt it to your scenario

A [scenario pack](scenarios/README.md) bundles the policies, business rules, work queues, sample
records, and tests for one use case. You can switch packs or build your own without rewriting the
core workflow. The accelerator includes five packs: **insurance claims**, **IT incidents**,
**requests for proposal**, **accounts payable invoice exceptions**, and **retail returns**.

All five packs passed [live workflow tests](docs/evaluation.md) on a shared demo deployment.
The tests check how the agent handles sample cases and whether the safeguards work, not how the
system performs in production.

To select another pack before deploying, run `python scripts/select_scenario.py it-incident` from
the repo root. For a deployed environment, follow the [live-switch instructions](scenarios/README.md#switch-scenarios).
To build your own, use the [adaptation guide](docs/adapt-to-your-scenario.md) or open the repo in your
coding assistant and use the **event-driven-new-scenario-pack** skill.

Each pack also includes an **event generator** (`console/scenarios.py`) that creates realistic synthetic
records for that use case, so you don't need real data to see the workflow run. In the operator console, run a
single scenario, or use **Business outcomes → Simulate traffic** to
[send a batch of up to 100 events](docs/operations.md#populate-the-simulated-cohort) through the live pipeline.
The batch can also simulate reviewer approvals and corrections, so the dashboard fills with auto-routed,
reviewed, and re-routed work. When you build your own pack, its generator drives this traffic too. For load
testing, use the [load generator](scripts/perf/README.md).

These events land in a simulated system of record that enforces the pack's rules and approvals. The
[composable adoption guide](docs/composable-adoption.md) shows how to bring your own system of record,
event source, or knowledge base.

## Documentation

| I want to... | Start here |
|---|---|
| Decide if the pattern fits | [Pattern](docs/pattern.md) and [design decisions](docs/design-decisions.md) |
| Understand what runs where | [Architecture](docs/architecture.md) and the [event walkthrough](docs/event-walkthrough.md) |
| Deploy or change settings | [Deployment](docs/deployment.md), [options](docs/options.md), and [troubleshooting](docs/troubleshooting.md) |
| Change the business behavior | [Customization](docs/customization.md) and [evaluation](docs/evaluation.md) |
| Prepare for real workloads | [Production readiness](docs/production-readiness.md), [security](docs/security.md), [operations](docs/operations.md), and [cost](docs/cost.md) |

## Contributing and support

See the repository [contribution guide](../../CONTRIBUTING.md) and [security policy](../../SECURITY.md). For how
identities, authorization, guardrails and network options work here, see [security](docs/security.md). This sample
is provided as-is under the [MIT License](../../LICENSE) and is not an officially supported Microsoft product.

## Responsible AI

See the [transparency FAQ](docs/transparency-faq.md) for intended uses, limitations, and evaluation results.
