# Cost

Costs depend on the deployed model and version, region, grounding mode, request mix, concurrency, service SKUs,
retention and current contract pricing. Use the [Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/)
and the selected subscription's Cost Management data for your own estimates and actuals. The ballpark below is a
dated, conservative starting point for the default demo, not a quote.

## Ballpark for the default demo deployment

**Summary:** about **$60 a month (about $2 a day) when idle**. For **four hours with 100 events total** and then
teardown, estimate **about $2.20 total** and budget **$3**. This is a planning estimate, not a measured bill or a cap.

These figures assume the defaults: claims pack, Bicep, `bundled` grounding, no private networking,
`gpt-4.1-mini` (Global Standard) in East US 2. Prices are Azure retail list prices in USD from December 2026.
They exclude taxes, free grants, and subscription-wide plans such as Microsoft Defender for Cloud.

### Fixed cost, even when idle

| Resource | Default SKU or setting | Basis | Per month |
|---|---|---|---|
| Container App (API, dispatcher, SLA sweeper) | 0.5 vCPU, 1 GiB, `minReplicas: 1` | Billed at the active rate around the clock: 730 h × (0.5 × $0.0864 + 1 × $0.0108) | ~$39.40 |
| Service Bus | Standard | Base charge, $0.0134/h | ~$9.80 |
| Container Registry | Basic | $0.167/day | ~$5.10 |
| Log Analytics and Application Insights | Pay-as-you-go, 30-day retention | ~1 GB/month of idle telemetry at $2.76/GB, ignoring the free 5 GB | ~$2.80 |
| Alerts | 2 metric alerts, 2 log alerts (15-minute evaluation) | 2 × $0.10 + 2 × $0.50 | ~$1.20 |
| Storage (2 accounts), Event Grid, Foundry account | Standard LRS, Basic topic, AI Services S0 | Pay per use; no charge for the Foundry account or the model deployment itself | <$1 |
| **Total** | | | **~$60** |

The model and the hosted agent cost nothing while no events run. Hosted-agent compute drops to zero after its idle
sessions are suspended.

### Four-hour demo with 100 events total

Assume one agent run and one fresh hosted session per event, with no separate evaluation runs. The token estimate
uses about 23,100 input and 2,200 output tokens per run from mixed-workload telemetry, not a dedicated 100-event test.

| Item | Basis | Estimated cost |
|---|---|---|
| Model tokens | 2.31M input × $0.40/M (uncached) + 0.22M output × $1.60/M | $1.28 |
| Hosted-agent compute | 100 sessions × (3/60 hours) × $0.0615/h, based on 0.5 vCPU and 1 GiB per session. Assumes one minute of work plus the configured two-minute [billable idle timeout](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-agent-costs#understand-how-session-compute-adds-up). | $0.31 |
| Baseline infrastructure | Four hours of the default stack; assumes teardown afterward | ~$0.40 |
| Logs, messaging and storage | Allowance for usage above the idle baseline | ~$0.20 |
| **Total** | | **~$2.20** |

Approval continuations, retries, or longer runs can increase usage. Separate evaluation runs add model and compute
costs. Infrastructure keeps accruing charges until you tear it down.

### Stop a session after a run

The accelerator does not stop each sandbox explicitly. To automate earlier shutdown, use a separate cleanup worker
after dispatch. Correlate the stored dispatch ID with the Foundry routine run and use the run's `session_id`.
Do not treat the accelerator's `/dispatch-runs/{run_token}/complete` call as the stop signal: it releases a
dispatcher slot before the agent emits its final response. After Foundry reports the run and its response are
complete and the business writes are committed, use an identity authorized to manage that session to
[stop that session](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-sessions#stop-a-session):
`POST /agents/{agentName}/endpoint/sessions/{sessionId}:stop?api-version=v1` relative to the Foundry project endpoint.
Stop ends compute without deleting the session; it is not a way to cancel just one response.

Start with terminal, one-shot events. Do not stop from inside the agent handler or while work is still in flight.
Leave sessions with pending reminders or other follow-ups on the idle timeout until you verify that those paths
resume correctly after an explicit stop.

### Add-ons

- **Foundry IQ grounding** adds Azure AI Search Basic: about $74 a month ($0.101/h), plus its query and indexing usage.
- **Private networking** adds a NAT gateway, private endpoints and private DNS zones. Price these in the calculator for
  your region.

### Idle cost cross-check

On an internal subscription, an idle default deployment billed about $1 a day at internal rates. That is about $1.70 a
day at list, which rises to about $2 a day once you add the Service Bus base charge. That cross-check is for the
idle baseline only; it does not validate the four-hour demo estimate.

## Measure the workload

1. Deploy the target scenario and run representative synthetic cases through the live pipeline.
2. Use Foundry traces and the operator console to capture input/output tokens, cached tokens, model turns, run time
   and retrieval activity for each record. LangGraph tool selection can create multiple model turns per record.
3. Calculate model usage with the current price for the exact model deployment and region. Include cached-input
   pricing only when the deployment's current price list provides it.
4. Estimate hosted-agent compute and shared services separately. The console uses a proxy for active compute and
   omits idle sandbox time and shared or fixed service charges; it is not an invoice.
5. Test peak arrival patterns and concurrency. Check actual quotas, throttling, queue age, logs, network and
   monitoring costs before projecting monthly totals.

Record the pack, model deployment/version, grounding mode, dataset, sample size and pricing date with every estimate
so another developer can reproduce it.

## Cost levers

- **Model choice:** use the [swap-model skill](../../../.claude/skills/event-driven-swap-model/SKILL.md), then run the live evals
  before adopting a cheaper model.
- **Grounding:** `bundled` avoids provisioning Azure AI Search; Foundry IQ adds search resources and may change token
  usage. Measure both with the same dataset rather than assuming a ratio.
- **Prompt and context size:** keep policy sections and record history relevant; evaluate quality and usage together.
- **Hosted-agent idle compute:** the accelerator sets the minimum two-minute timeout in [azure.yaml](../azure.yaml).
  Existing deployments need a new agent version to pick it up. Shorter timeouts can mean more cold starts.
- **Scale the API to zero** when idle (`minReplicas: 0`) only for demos or workloads where paused dispatch is
  acceptable; the dispatcher and SLA sweeper run in the API process.
- **Tear down:** `azd down --purge` deletes provisioned resources, including the soft-deleted Foundry account.

## Enforcing model budgets

[Foundry cost controls (public preview)](https://learn.microsoft.com/azure/foundry/concepts/cost-controls)
are optional and aren't configured by this accelerator. They track supported model usage in **USD or tokens**,
reset daily, weekly, or monthly, and can alert or block new matching requests. Configure them in the Foundry portal
under **Manage → Cost → Cost Control** for the Foundry resource or **Monitor → Cost Control** for a project, or
use the [REST API](https://learn.microsoft.com/azure/foundry/how-to/create-cost-controls#create-cost-controls-programmatically).
These are separate from Foundry agent controls, which evaluate proposed tool calls, and from network egress policy.

| What you want to limit | Where to enforce it |
|---|---|
| Weekly or monthly model use per agent | Select **Budget per Agent** so each agent gets its own USD or token allowance. For both weeks and months, create separate controls; either can block. |
| Model use per hosted-agent session | Select **Budget per Session**, optionally filtered to an agent. This is a session budget, not a per-run budget: stopping and resuming a session doesn't reset usage, and one workflow can span multiple sessions. |
| Model use per workflow run | For a stricter ceiling, add a run-scoped allowance in the application and check remaining tokens or estimated model cost before each model call. Share the allowance across retries and approval continuations if they count as part of the same run. This isn't implemented here. |
| Total Azure spend | Use **Azure Cost Management** to track billed spend and alert on the resource group. Foundry counts supported model usage only, not hosted session compute, separately billed tools, or shared services. Azure Cost Management budgets don't block requests. |

Start by tracking usage without blocking in a demo environment. Verify that the accelerator's actual model requests
count against the intended agent or session, especially if you add an AI gateway. A resource-level budget filtered to
the model deployment can cover requests that aren't attributed to an agent or session, but shares the budget across
matching callers. APIM/AI Gateway token limits on the model path can complement this; they aren't USD budgets.

Before enabling **Block usage**, test with a small budget and confirm the blocked request is surfaced for operators
without treating it as transient capacity throttling. On a nonstreaming request, look for `429` with
`x-ms-budget-cause: budget_exceeded`. The call that crosses the threshold can finish, and a call can proceed if Foundry
can't check the budget in time, so don't treat the budget as a hard invoice cap. If you enable native Foundry alerts,
they require a CloudEvents v1.0 Event Grid topic that allows key-based authentication; the demo's Entra-only intake topic
isn't suitable for that purpose.

## Tracking spend

The accelerator's console gives a quick estimate. Use Foundry and Azure Cost Management for actual spend; both read
the same billing data. See the [Foundry cost and FinOps overview](https://learn.microsoft.com/azure/foundry/concepts/manage-costs).

| Question | Where to look |
|---|---|
| What is the workload using right now? | The operator console's `/health` page estimates tokens and cost from configured rates. Foundry **Manage → Operations** (preview) shows [runs, requests, tool calls, and tokens](https://learn.microsoft.com/azure/foundry/control-plane/monitor-operations). |
| What did the project, agent, or model deployment cost? | Foundry **Monitor → Cost** in the project (preview). See [view project, agent, and model costs](https://learn.microsoft.com/azure/foundry/how-to/view-project-costs). |
| What did the whole deployment cost, and who should be charged? | Azure Cost Management **Cost analysis**, filtered by resource group or the tags in `RESOURCE_TAGS`. You can also export the data. See [analyze Foundry costs in Cost Management](https://learn.microsoft.com/azure/foundry/how-to/analyze-costs-cost-management). |
| Are we heading over plan? | A [Cost Management budget](https://learn.microsoft.com/azure/cost-management-billing/costs/tutorial-acm-create-budgets) on the resource group and [anomaly alerts](https://learn.microsoft.com/azure/cost-management-billing/understand/analyze-unexpected-charges). These send alerts only. To block model use, see [Enforcing model budgets](#enforcing-model-budgets). |
| Where can cost per request come down? | The agent's [Insights](https://learn.microsoft.com/azure/foundry/observability/how-to/agent-insights) tab, plus the [cost levers](#cost-levers) above and Foundry's [cost optimization guidance](https://learn.microsoft.com/azure/foundry/concepts/optimize-costs). |

Billed cost appears 8 to 24 hours after usage, so use usage views for near-real-time monitoring. Breakdowns by
project, agent, or model deployment include only tagged model charges, so they usually add up to less than the
resource group total. Foundry roles don't grant access to cost data. Grant **Cost Management Reader** on the resource
group to see project costs, or on the subscription to also see agent and model deployment costs. See
[permissions for cost data](https://learn.microsoft.com/azure/foundry/concepts/cost-management-permissions).
