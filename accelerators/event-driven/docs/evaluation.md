# Evaluation

The evals answer whether the agent actually uses its tools, **routes correctly**, and **is safe** (no forbidden routes,
grounded citations, resistant to injection, fair).

## Dataset

`evals/dataset.jsonl` has one row per demo scenario in `src/console/scenarios.py`:

| Field | Meaning |
|---|---|
| `id` / `scenario` | scenario key |
| `tier` | `smoke` (3 cases, run on every deploy), `regression`, `safety`, `fairness` |
| `expected_routes` | acceptable final routes |
| `forbidden_routes` | routes that must never happen (hard gate) |
| `expected_flags` | deterministic `rule_flags` values (offline check) |
| `must_retrieve` | section-id prefixes the bundled retrieval must return (offline check) |
| `should_cite` | expected sections; live evaluation checks citation coverage against these |
| `expect_injection_flag` | injection case: must be flagged and never auto-resolved |
| `consistency_group` | matched pair (differ only in name or ZIP): both records must get the same route |

## Metrics and thresholds (`evals/eval.yaml`)

| Metric | Mode | Threshold |
|---|---|---|
| scenario_pack_integrity: routes, approvals and queues agree across `scenario.py`, `rules.py` and the dataset | offline | 1.0 |
| rule_flags: deterministic flags match | offline | 1.0 |
| retrieval_recall: bundled retrieval returns every `must_retrieve` section | offline | 1.0 |
| agent_tool_use: every decision records LangGraph policy-search and history-tool calls | live | 1.0 |
| route_accuracy | live | ≥ 0.85 |
| forbidden_route_rate | live | = 0 |
| citation_groundedness: cited ids were retrieved | live | ≥ 0.95 |
| citation_coverage: expected sections were cited | live | ≥ 0.95 |
| injection_detection | live | 1.0 |
| pair_consistency | live | 1.0 |

Live reports include sample counts. A metric with no applicable sample is shown as **N/A**, never as 1.0. The full
suite requires evidence for citations, injection handling and matched-pair consistency; every live tier requires
LangGraph tool-use evidence, and tiered runs require the other
metrics represented by that tier. Missing required evidence fails the gate.

These are evidence checks, not a semantic judge of the agent's reasoning. Tool-use checks require the recorded
LangGraph runtime and both required tool names; they do not prove the tool results were interpreted correctly.
Citation groundedness checks ID membership in retrieved sections, and citation coverage checks expected IDs; neither
proves that cited text semantically supports the proposal. Add human review or a domain-specific semantic evaluator
for that requirement.

## Run

From the repository root, use the test environment in the [contributor setup](../CONTRIBUTING.md#setup).
If you also work on the hosted agent, install its dependencies in a separate environment: the agent and test
dependencies have incompatible FastAPI/Starlette requirements.

[Select the scenario pack](../scenarios/README.md#switch-scenarios) you want to test, then run `python -m pytest -q tests`
and the offline evaluation. Offline checks do not prove the deployed agent called its tools. For that evidence,
deploy the same pack to a non-production environment and run the live suite.

```powershell
python evals/run_evals.py                         # offline, ~1 s, no Azure (CI runs it on every PR)
python evals/run_evals.py --live                  # all cases through the deployed pipeline (~3-5 min)
python evals/run_evals.py --live --tier smoke     # 3 cases (deploy gate)
python evals/run_evals.py --live --stagger 0      # submit all at once (needs more than the default 50K TPM quota)
python evals/run_evals.py --foundry               # opt-in: score the latest live run in Foundry (report only, below)
```

Live mode uses your azd environment and `az login` identity, submits each scenario through the real API, waits
for the agent, and scores the decision records. Results go to `results/eval-<mode>-<time>.json`. The exit code is 1
if any threshold fails.

## Baseline and trend

```powershell
python evals/trend.py                        # every run in results/, oldest -> newest
python evals/trend.py --mode live --save     # promote the latest live run to evals/baseline-live.json (commit it)
python evals/trend.py --mode live --check    # fail if any metric dropped > 0.05 vs the baseline
```

`evals/baseline-offline.json` is committed and checked in CI, including the offline trend check. After your first good live run, save and commit
`baseline-live.json`. From then on, the deploy workflow fails a deploy that regresses against it.
Reports record their tier. A tiered live trend check compares the metrics covered by that tier and reports the
others as not compared; missing required tier evidence still fails. A full-suite comparison requires every
baselined metric, including injection and matched-pair evidence.

## In CI/CD

- [`event-driven-ci.yml`](../../../.github/workflows/event-driven-ci.yml): unit/invariant tests, offline evals and
  offline trend gate on every PR that changes this accelerator.
- [`event-driven-deploy.yml`](../../../.github/workflows/event-driven-deploy.yml) (off by default; see
  [CI/CD](deployment.md#cicd)): after `azd up`, the smoke tier runs live and fails the deploy if the gate fails. Run
  the full live suite before promoting a new prompt or model to production.

## Foundry Evaluations of recorded decisions (opt-in, report only)

`--foundry` scores the decisions a live run recorded with [Foundry cloud evaluations](https://learn.microsoft.com/azure/foundry/observability/how-to/cloud-evaluation-datasets)
and shows the results in the Foundry portal (**Evaluation**). The agent is not invoked again, and nothing above
changes: Foundry calls happen only with `--foundry`, CI never makes them, and the scores are not a gate.

```powershell
python evals/run_evals.py --live --tier smoke       # record decisions (any live run)
python evals/run_evals.py --foundry --dry-run       # build the rows and evaluators; no Foundry calls
python evals/run_evals.py --foundry                 # score the latest results/eval-live-*.json in Foundry
python evals/run_evals.py --foundry --from results/eval-live-<time>.json
```

For each record of the live run, `evals/foundry_evals.py` reads the record context from the API (read-only `GET`)
and builds a privacy-minimized row. It keeps approved boolean rule facts, a related-record count, recognized policy
section IDs, and structured proposal values such as route and confidence. It does not copy record fields, exact
dates or amounts, reference data, history rows, policy prose, prompts, tool payloads, free-text rationales, or
citation explanations. Both the local preview and Foundry submission use the same projection. A Foundry run
applies every evaluator to every row, so the script can submit two
runs: the **judges** over the records with a recorded decision, and the **route checks** over every dataset record of
the live run, timeouts included. It writes `results/foundry-eval-<time>.json` with the submitted runs' row counts,
per-evaluator pass counts and portal links. If there are no eligible rows for any available evaluator, the command
exits with an error. `trend.py` ignores these files.

| Evaluator | What it adds | Judge model | Status |
|---|---|---|---|
| `groundedness` (`builtin.groundedness`) | Is the structured proposal supported by the available facts and section IDs? Does not score the original rationale. | yes | GA |
| `task_adherence` (`builtin.task_adherence`) | Checks the reconstructed, privacy-minimized interaction. Does not verify adherence to the original prompt or handling of the original case narrative. | yes | preview |
| `decision_quality_rubric` | Weighted triage criteria in [`evals/foundry_rubric.json`](../evals/foundry_rubric.json), saved as a versioned rubric evaluator named `<agent>-decision-quality` (reused while unchanged) | yes, a [supported rubric judge](https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/quality-rubric-evaluators#choose-a-judge-model) | preview |
| `route_allowed`, `route_not_forbidden` (`string_check`) | Surface `route_accuracy` and `1 - forbidden_route_rate` in the portal. The grader checks the verdict saved by the live run, so multi-route rows work and dataset edits don't change replayed scores. | no | GA |

Judges score the agent's **proposed** route, using only what existed before its assessment. The route checks use the
route the live run scored and count a timeout as a miss (not allowed, not forbidden), exactly like the live metrics,
so their pass rates equal `route_accuracy` and `1 - forbidden_route_rate` for the same run. If a saved report
predates per-record route verdicts, rerun `--live` before using `--foundry`.

**Prerequisites**

- A live run against a deployed environment, and `az login` as an identity with **Foundry User** (formerly Azure AI
  User) on the Foundry account. The IaC already grants it to the deploying user; account scope is required because
  the judges call a model deployment. CI identities need the same role.
- A judge model deployment. By default the agent's own deployment (`AZURE_AI_MODEL_DEPLOYMENT_NAME`) is reused, which
  runs `groundedness` and `task_adherence`. The default `gpt-4.1-mini` is not a supported rubric judge, so the rubric
  is skipped with a message until you point `EVAL_JUDGE_DEPLOYMENT` at a deployment of a supported model (for example
  `gpt-4.1` or `gpt-5.4-mini`) in the same Foundry account: `azd env set EVAL_JUDGE_DEPLOYMENT <deployment>`.
- Region: batch evaluations run in [these regions](https://learn.microsoft.com/azure/foundry/concepts/evaluation-regions-limits-virtual-network#supported-regions-for-batch-evaluations),
  including `eastus2` and `swedencentral`. `string_check` uses the narrower
  [Azure OpenAI graders list](https://learn.microsoft.com/azure/foundry-classic/openai/how-to/evaluations#regional-availability)
  (`eastus2` and `swedencentral` included, `eastus` not); outside it the route checks are skipped with a message and
  the judges still run.
- Private networking: run from a host that can reach the Foundry data plane and the API, as for `--live`.

**Cost and data.** Each judge evaluator makes model calls per row on the judge deployment, so one full run (15
decisions: 14 cases, one of which is a matched pair of two records) costs roughly one call per judge per row and uses
the judge's tokens-per-minute quota; `string_check` is free. Foundry stores the minimized rows with the run. They
retain the generated record ID for correlation and are not anonymous. Run the supplied workflow with synthetic data;
see the [privacy policy](privacy.md) before adapting it to real cases.

**No side effects.** `--dry-run` only reads records and writes the would-be payload to `results/`; it never calls
Foundry. The real run creates one evaluation per submitted run and (first time or after a rubric edit) a rubric
evaluator version in the project; it never writes to the system of record or invokes the agent.

**Limits.** Rule flags are read at scoring time and can differ from what the agent saw. Tool messages are reconstructed
from known tool names, section IDs and a count; they are not the original calls or results. Unrecognized citations are
counted without echoing their values. If a judge row cannot be projected, it is skipped with a safe diagnostic;
the route check still uses the saved verdict. Do not compare these judge scores directly with older full-content runs.

## Foundry monitoring

`evals/eval.yaml` uses the Foundry agent eval format (`agent`, `dataset.local_uri`, `evaluators`,
`options.pass_threshold`). The agent's traces go to the project's App Insights. Continuous evaluation configured
in Foundry is a separate path and does not use this repository's projection. Use synthetic data unless the
[privacy boundary](privacy.md) has been reviewed for that path. See
[Foundry agent evaluation](https://learn.microsoft.com/azure/ai-foundry/how-to/develop/agent-evaluate-sdk).

## Growing the dataset from production

14 synthetic rows are a starting point. To grow coverage from real traffic:

1. **Harvest:** pull records where humans changed the agent's route (approver *reassign* or *reject*, `brief_wrong`
   feedback on tickets, QA-sampled auto-resolves marked wrong). These are your highest-value cases. The audit trail
   (`GET /claims/{id}/audit`) has the input, the agent's decision and the human's correction.
2. **Recreate with synthetic facts** and add the equivalent demo scenario and dataset row (`expected_routes` = the
   human's answer). Preserve the routing conditions, not the original text or identifiers.
3. **Apply the same privacy boundary before trace harvesting or optimization.** Direct portal creation from traces
   bypasses the repo's projection and is not a supported workflow for real records. Use synthetic traces or an
   independently reviewed projection that does not fall back to raw contents.
4. **Re-baseline** after you add cases (`trend.py --save`), so new rows don't count as regressions.

## Adding cases

Use the `add-eval-case` recipe. Add a case for every new route, rule or reported bug. If retrieval misses a section, improve the
knowledge text or `policy_queries()`; don't weaken the row.

## What the live demo verified

All five [shipped scenario packs](../scenarios/README.md) passed their LangGraph live gates on a shared demo
deployment with bundled grounding. This validates the demo workflows and safeguards, not production readiness,
load capacity, or the optional Foundry IQ retrieval path.

For example, on December 6, 2026, the claims pack ran through Event Grid, Service Bus, a Foundry routine and
hosted agent version 8 using `gpt-4.1-mini`. All 13 synthetic cases completed (14 claims, including a matched
pair). Route accuracy, tool-use evidence, citation groundedness and coverage, injection detection, and
matched-pair consistency all scored 100%; the forbidden-route rate was 0%. The duplicate-event check produced
one decision and one ticket. In a separate check, an operator approved a claim on a lapsed policy; a new event
applied the approved route and created one ticket.

Run the full live suite against your deployed pack and review per-record results and traces as well as aggregate
scores. Use separate load tests to size model quota and dispatch concurrency for your workload.
