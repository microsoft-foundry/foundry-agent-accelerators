# Load testing the claims scenario

`loadgen.py` submits synthetic claims through the deployed event-driven pipeline and
measures API, dispatch, agent and first-action timings from server-side timestamps.
The current Hosted Agent runs the bounded LangGraph investigation. There are no
published latency or throughput baselines for this runtime; measure the exact model,
region, grounding mode and infrastructure you intend to operate.

## Run

The deterministic local burst/admission test needs no Azure account, network or model deployment. It models a queue
while driving the same shared run-slot admission functions as the dispatcher, and verifies that a 17-message burst
never exceeds a cap of three, keeps the remaining simulated messages queued while slots are occupied, and drains
after simulated agent completions:

```powershell
python -m pytest -q tests\test_dispatch_backpressure.py
```

Use an isolated non-production environment with the claims scenario selected and
deployed. The generator submits records, approves only approvals created by its own
synthetic claims, and writes its results under `scripts/perf/results/`. It does not clean up
those records or resources.

From the repository root in PowerShell:

```powershell
python scripts\perf\loadgen.py --steps 2x4,6x4,12x4 --tag langgraph
```

For a cold-start probe, first leave the agent idle for the intended interval, then run:

```powershell
python scripts\perf\loadgen.py --cold-probe --steps 2x4,6x4,12x4 --tag langgraph-cold
```

The `--steps` value is a comma-separated list of `records_per_minute x minutes`.
For a short smoke load, use `--steps 4x2`. `--drain` sets the maximum seconds to wait
for submitted work to settle. Do not run this generator against production: it
creates work items, approves generated approvals, consumes model quota and incurs cost.

## Quota-based sizing

Use a representative, isolated run with the exact deployment model, region, grounding
mode, prompt and scenario mix. The JSON report matches recorded model usage to Foundry
routine runs by response ID, and reports P95 tokens and model requests per run plus P95
duration for completed runs. Use the per-run figures only when `routine_runs.usage_n`
is nonzero and `routine_runs.lookup_error` is null; missing usage is not treated as
zero. Resolve lookup errors and rerun before using the measurements. Let
`T` be P95 tokens/run, `R` be P95 model requests/run, `W` be P95 routine duration in
seconds, and `TPM`/`RPM` the actual deployment limits. Start with a utilization
target `u = 0.7`:

```text
safe_runs_per_minute = u * min(TPM / T, RPM / R)
MAX_INFLIGHT_AGENT_RUNS = max(1, floor(safe_runs_per_minute * W / 60))
```

Cap the result to your operational limit. This steady-state estimate assumes token
and request demand is distributed over each run; bursts can still produce 429s, so
keep the safety margin and validate with the observed throttle/cooldown metrics. It
does not promise zero throttling. Change the Bicep parameter
`maxInflightAgentRuns` or Terraform variable `max_inflight_agent_runs` to set the
cap; `MAX_CONCURRENT_DISPATCH` only limits parallel `:dispatch_async` HTTP calls.

The deterministic local test above validates slot admission and queue retention, not
the target Foundry quota. For live capacity evidence, run the load probe below in an
isolated non-production environment, save the report with the quota/model/region
noted, and inspect actual 429s and `/metrics` → `backpressure`.

## Interpret results

The JSON report includes configuration and scenario mix, completion counts, errors,
nonterminal claims, routine-run statuses and duration, token/model-request counts,
model timings, and percentiles for the recorded pipeline phases. Compare runs only when their model deployment,
scenario mix, region, infrastructure, configuration and load shape match.

Check that every submitted record reaches a terminal state or the documented human
fallback, then review errors, queue age, both dead-letter paths, model throttling and
the audit trail. The generator is a load probe, not a quality evaluation: use the
scenario's offline and live evaluation gates to verify routes, safety, grounding and
LangGraph tool-use evidence. A live evaluation is not a load test or an SLA.
