# Microsoft Foundry Solution Accelerators

**Start with a working agent workflow, then adapt it to your business.** Microsoft Foundry Solution
Accelerators are reference implementations for teams building agents that work with real business
processes. See how an agent gets the context it needs, where your application enforces policy, and
when a person should take over.

[Explore the catalog](#accelerator-catalog) · [See it run](#see-it-run) ·
[Get started](#get-started) · [Adapt it to your workflow](#adapt-it-to-your-workflow)

## Why use an accelerator?

A claim, an invoice, and an IT incident have different policies and data, but they share the same
workflow: something arrives, the agent gathers evidence, and the application decides what action
is allowed. You don't need a different architecture for every use case.

Start with the pattern that matches how work reaches your agent. Use the reference implementation
to evaluate the design before adapting it to your own systems. The goal is to reuse the parts that
are hard to get right, such as policy enforcement, evaluations, and operational visibility, while
keeping business rules and integrations specific to your organization.

## Accelerator catalog

| Solution family | Choose it when... | Availability |
| --- | --- | --- |
| [Event-driven agents](accelerators/event-driven/README.md) | A new record or business event needs triage. An agent recommends an action, the system of record enforces policy, and a person handles exceptions. | **Available.** Includes scenario packs for insurance claims, IT incidents, requests for proposal, accounts payable invoice exceptions, and retail returns. |
| [Real-time voice agents](accelerators/voice/README.md) | The interaction is a live conversation, such as a service desk call, where latency, interruptions, and human handoff matter. | No implementation available in this repository. |
| [Multi-agent front door](accelerators/front-door/README.md) | Customers or employees need one entry point to reach specialists across domains, such as HR, IT, and finance, without giving up each domain's access controls. | No implementation available in this repository. |

Voice and front door solve different problems. Voice handles the real-time conversation; a front
door routes requests to the right specialist. A front door can use voice as one channel, but
neither pattern requires the other.

## See it run

[Watch the four-minute event-driven demo](accelerators/event-driven/README.md#see-it-run). A
windshield claim is handled automatically within policy; a towing claim with lapsed coverage goes
to a reviewer. The same demo shows the evidence behind each decision and how the operator console
tracks routing outcomes and reviewer corrections.

Follow [one event from intake to outcome](accelerators/event-driven/docs/event-walkthrough.md) to
see how the agent recommends an action without taking ownership of the business decision.

## Get started

1. **Understand the design.** Read the [event-driven pattern](accelerators/event-driven/docs/pattern.md)
   and [architecture](accelerators/event-driven/docs/architecture.md) to see what the agent,
   application, and system of record each own.
2. **Run the sample.** Follow the [quickstart](accelerators/event-driven/README.md#quickstart) from
   `accelerators/event-driven`. The demo uses synthetic data and a simulated system of record.
   Review the [Azure prerequisites](accelerators/event-driven/docs/deployment.md#prerequisites),
   [cost estimates](accelerators/event-driven/docs/cost.md), and
   [teardown steps](accelerators/event-driven/docs/deployment.md#tear-down) before deploying.
3. **Try a workflow closer to yours.** Select a
   [scenario pack](accelerators/event-driven/scenarios/README.md) and compare what changes in the
   workflow with what stays the same in the core.

## Adapt it to your workflow

Scenario packs let you change the sample records, policies, work queues, business rules, and
tests without rebuilding the event-driven workflow. Start from a pack or create your own with the
[adaptation guide](accelerators/event-driven/docs/adapt-to-your-scenario.md). When you're ready to
connect an existing system, see how to
[bring your own event source, knowledge base, or system of record](accelerators/event-driven/docs/composable-adoption.md).

Start with the agent recommending actions and people making decisions. Use
[evaluations](accelerators/event-driven/docs/evaluation.md) and
[operational measures](accelerators/event-driven/docs/operations.md) to look for fewer reroutes,
faster assignment, and how often reviewers correct the agent. Consider automating routine actions
only when the evidence supports it, and keep human review for higher-risk decisions.

These are reference implementations, not turnkey production deployments. Before connecting real
workloads, review [security](accelerators/event-driven/docs/security.md),
[production readiness](accelerators/event-driven/docs/production-readiness.md), and the
[responsible AI FAQ](accelerators/event-driven/TRANSPARENCY_FAQ.md).

## Contributing and support

Search [GitHub Issues](https://github.com/microsoft-foundry/foundry-agent-accelerators/issues) for
known problems or to report a bug or suggest an improvement. For an event-driven contribution, see the
[contribution guide](accelerators/event-driven/CONTRIBUTING.md). Report vulnerabilities privately
using the [security policy](SECURITY.md). The repository is available under the [MIT License](LICENSE).

This project welcomes contributions and suggestions. Most contributions require you to agree to a
Contributor License Agreement (CLA) declaring that you have the right to, and actually do, grant us
the rights to use your contribution. For details, visit [Contributor License Agreements](https://cla.opensource.microsoft.com).

When you submit a pull request, a CLA bot will automatically determine whether you need to provide
a CLA and add the appropriate status to the PR. Follow the bot's instructions. You only need to do
this once across repositories using our CLA.

This project has adopted the [Microsoft Open Source Code of Conduct](CODE_OF_CONDUCT.md). For
more information, see the [Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/)
or contact [opencode@microsoft.com](mailto:opencode@microsoft.com).

## Trademarks

This project may contain trademarks or logos for projects, products, or services. Authorized use of Microsoft
trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause confusion or imply Microsoft sponsorship.
Any use of third-party trademarks or logos is subject to those third parties' policies.
