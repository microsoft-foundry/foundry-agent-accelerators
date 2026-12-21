# Operations

Day-2 runbook. The **operator console** (`python src/console/server.py`, http://localhost:8770) puts most of these
actions behind buttons. Each one is also available on the API to callers with the `Claims.Admin` role.

## Health at a glance

See the [health dashboard](media/health-dashboard.png) and [decision audit](media/audit-injection.gif)
from a synthetic claims demo. The dashboard captures a light-load run, not a capacity benchmark.

- **Console → Live metrics**: **First action** measures submission to the earliest ticket, automatic resolution,
  or approval request. It includes time spent waiting to dispatch, but not later follow-ups or approval decisions.
- **Console → Outcomes & health**: business outcomes, local evaluation summaries and operations telemetry. The
  Operations leads with agent runs, success, latency and estimated cost from App Insights. **All · 24 h · 7 d** is
  shared with Business outcomes. Operations filters App Insights by span time, where **All** means all retained
  telemetry. Expand **Operational diagnostics** for dispatcher state, throttling, dead letters and API tool retries.
  The dispatcher view combines live state and retained throttle counters; the time filter does not change it.
  The dead-letter check peeks at up to 50 current messages, not historical redeliveries.
  The retry view reports only calls that recorded a retry count:
  **No retry measurements** is not the same as zero measured retries, and neither covers model SDK or queue retries.
  The console can open without App Insights because other views do not depend on it. If Operations reports
  **Could not load telemetry**, check the [console settings](options.md#operator-console-srcconsole-local) for
  the same deployment as the simulator API. `AZURE_APPLICATION_INSIGHTS_APP_ID` is the application ID, not the
  ARM resource ID; `AGENT_NAME` must match the deployed agent. A successful query with no agent runs is reported separately.
  Telemetry labels use service names rather than deployment names; open a native trace in the Azure portal for resource details.
- **Azure Monitor workbook** (deployed by both IaC flavors, `infra/shared/workbook.json`): agent latency, tokens,
  API errors, dead letters and decisions by route.
- **`GET /metrics`**: JSON metrics, including dispatcher diagnostics. `workers.dispatched` counts only dispatches
  from the serving API replica since it started; it is not a total across replicas.

### Routing outcomes

The Outcomes & health dashboard shows mutually exclusive dispositions for the first recorded triage decision of each
record in the active scenario pack. The **Time range** filters by when the record was received; **All** means since
the last simulator reset. Business outcomes defaults to non-demo records. **Show simulated event data and simulated
outcomes** switches to the separate simulated cohort; the two cohorts are never blended in this view.

`GET /metrics` returns `routing.overall` and `routing.by_version[]` for non-demo records, and
`routing.demo.overall` and `routing.demo.by_version[]` for demo records. Each disposition has a `total` and category
`counts`. `routing_hours` applies to both cohorts; omit it for all retained records. Both cohorts expose `received`
and `review_sources` alongside their `overall` summary.

The view is built for the business owner deciding where the agent can be trusted with more autonomy:

- **Handled automatically**: share of all triaged records with no correction and no pending review, with a bar showing
  automatic, needed-a-person and not-routed records. These three groups are mutually exclusive and add up to triaged.
  Both demo and non-demo cards show the needed-a-person count so it can be cross-checked with the review panel below.
- **Reviewers kept the agent's proposal**: of the reviews a person has decided, how many kept the agent's proposal
  versus corrected it. Kept means an approval left unchanged (counted once decided, even before the resumed route
  lands). Corrected means an approval reassigned or rejected, a QA overturn, or ticket feedback naming a different
  queue. Only attributed human verdicts on non-demo records count toward reviewer agreement and autonomy signals. The
  demo view shows simulated and manual demo review counts separately and never shows an autonomy recommendation.
  Kept, corrected and waiting add up to **needed a person**; on non-demo data, reviews without a verified human
  source are called out rather than counted. A QA spot-check that *confirms* an automatic resolution leaves the record
  in **Automatic** and is reported on its own line (`automatic_spot_checks_confirmed`), so it never double-counts.
- **Median time to route**: receipt to queue route or auto-resolution, for automatic records versus approval-gated
  records that were routed.
- **Waiting on a person**: approvals or QA checks not yet decided; these records are already counted in triaged and
  needed-a-person totals. The demo received card separately shows records awaiting their first triage decision.
- **Outcomes by proposed route**: the same verdicts by the route the agent proposed. Each non-demo row has a signal:
  *Consider more autonomy* (at least 90% kept), *Watch* (70–89%), *Fix before expanding* (below 70%), or
  *Too few reviews* (fewer than 5 decided reviews for a route, or 10 overall). The columns are mutually exclusive, so
  a QA-confirmed auto-resolution is counted as **Handled automatically**. The agent's own close-out action appears as
  the **Resolve without a queue** row, so it is not confused with that column. Signals prompt a decision; they do not prove
  correctness or change policy themselves.

`GET /metrics` returns these as `routing.overall.reviews` (`accepted`, `corrected`, `pending`),
`routing.overall.by_proposed_route[]` and `routing.overall.time_to_route_s` (`automatic`, `with_person`, each with
`p50` seconds and `n`). Version-level counts and `applied_reroute` remain in the API but are not shown on the dashboard.

| Disposition | How it is counted |
|---|---|
| Automatically routed or resolved | First route or auto-resolution without a recorded correction or pending quality review. Does not mean the downstream business work is fully automated. |
| Human approved the proposed route | A human approved the proposed route and the resumed agent successfully applied it. |
| Human correction recorded | A changed approval decision, a different final route recorded on the matching handoff brief, or a QA overturn. Count each record at most once. A recorded correction is not necessarily an applied queue change. |
| Awaiting approval or quality review | Initial approval is still pending, or an auto-resolution is waiting for its sampled QA review. |
| Route rejected; no queue route | The first routing attempt was rejected by the API. |
| Other / incomplete outcome | A recognized first triage decision that does not match the categories above. |

History-only records are excluded. Received counts include records still waiting for a first triage decision;
the triaged denominator does not. Pending approvals and failed routes are in the triaged denominator.
Follow-up runs do not create new cohort entries. The API also retains the
legacy `straight_through`, `human_override`, and `applied_reroute` rates for clients; these are not mutually
exclusive, and `applied_reroute` uses successfully routed records as its denominator. Later feedback updates the
original cohort, so compare similarly aged cohorts with comparable workloads and review coverage; an unreviewed
decision is not proof of correctness. These are retained simulator outcomes, not a canary rollout.

### Populate the simulated cohort

In **Business outcomes → Simulate traffic**, start a batch of 1–100 intake records (default 60). The seed
repeats the pack's scenario mix and seeded variations; records still get fresh identifiers and dates are relative to
today. The runner paces submissions through the normal event pipeline and does not change mode, QA rate or the kill
switch. The console shows when startup checks are in progress and then reports how many records in the current batch
have been submitted. Start another batch after the current one finishes. The estimate covers initial model calls only.
This is intended for a demo environment, not live operations.

**Simulate approvals and quality reviews** is on by default. The runner reviews only pending approvals and sampled
quality checks from its own batch, using the pack's allowed routes as the answer key. Because a well-tuned pack can
route nearly every scenario correctly, **Reviewer corrections (%)** (default 15, up to 50) makes that share of
simulated reviews correct a proposal the answer key would accept: approvals are reassigned to another queue and
quality checks are overturned. This keeps corrections, re-routes and per-route review results visible in every demo
batch. Set it to 0 to review strictly against the answer key. Ambiguous corrections are left for the operator, and
the runner stops waiting after ten minutes. The API records simulated review provenance and
rejects simulated reviews of non-demo records. Human review of a synthetic record is still demo evidence.
Console scenario submissions (including the quick burst) are flagged synthetic; earlier simulator records with only
a scenario key are treated as demo records. Batch progress is local to the running console; the submitted records and
review provenance remain in the simulator. Update the simulator API as well as the console before using the new controls.

### Evaluation summaries and retry telemetry

The Quality & evals tab reads only the latest `results/eval-offline-*.json`, `results/eval-live-*.json` and
`results/foundry-eval-*.json` files on the machine running the local console. It shows aggregate metrics and gate
status, not record-level contents. It does not query the Foundry project; if the saved report contains portal links
for the judge and route-check runs, the card shows them separately. In a deployed console host, place results there
or add a shared report store before expecting them to appear. If a report cannot be loaded, the card identifies the
file; check the console logs for the error details.

The retry table counts retry attempts recorded on agent `execute_tool` spans for calls to the LOB API, grouped
without showing record URLs. It does not count model SDK retries or Service Bus redelivery. Those need separate
instrumentation; dead-letter messages are a current queue snapshot, not historical redelivery totals.

## Autonomy

Change these at runtime with `PUT /admin/config` (the console header has the kill switch and per-line mode selectors). No redeploy is needed.

| Setting | Effect |
|---|---|
| `kill_switch: true` | New records and approval-resume events are **held** and not dispatched. Auto-resolve, ticket writes, follow-up diary writes, new approval requests, and routes are blocked; held events are retained for release. |
| `modes.<line>: handoff` | The agent recommends a route and brief only. Approval requests (`HANDOFF_MODE`) and auto-resolve are rejected. |
| `modes.<line>: agent_driven` | The agent routes, requests approvals and may auto-resolve within limits. |
| `auto_limit` | Ceiling on auto-resolve amount (`AMOUNT_OVER_LIMIT` above it). |
| `qa_rate` | Fraction of auto-resolved records sampled for human QA. |
| `sla_minutes` | The sweeper moves records still untriaged after this long to `human_triage` with `sla_breach`. |

**Incident response:** turn the kill switch on, investigate and fix the issue, turn the switch off, then
**`POST /admin/release-held`**. This republishes held submissions and approval-resume events with their original
approval ID. Release is rejected while the switch is still on.

## Dead letters

There are **two separate dead-letter boundaries**:

- **Event Grid DLQ (before Service Bus):** failed CloudEvent delivery is written to the `eventgrid-deadletters` Blob
  container. Alert: Event Grid `DeadLetteredCount` (`alert-<env>-eventgrid-dead-letters`). The topic identity has
  `Storage Blob Data Contributor` on the dedicated dead-letter storage account. Operators need Storage Blob Data
  Reader on the container to inspect and download blobs, Reader on the topic to resolve its endpoint, and
  EventGrid Data Sender on the topic to replay.
  Event Grid normally waits about five minutes after the last delivery attempt before writing the blob. If the
  dead-letter destination remains unavailable, events can be dropped; monitor delivery and dead-letter failures too.
- The Blob account's firewall denies ordinary workstation traffic, even when the operator has data-plane permission.
  Use an approved network path. For example, an administrator with storage-account network configuration permission
  can temporarily allow an approved public IPv4 address (or a narrow CIDR). Obtain the address from your network team;
  for Azure clients in the same region, IP rules may not apply, so use an approved virtual network/service endpoint
  or private endpoint instead. Check the existing rules before adding one, and do not remove a pre-existing rule:

  ```powershell
  $rg = '<resource-group>'
  $account = '<EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME>'
  $operatorIp = '<approved-public-ip-or-cidr>'
  az storage account show --resource-group $rg --name $account --query "networkRuleSet.{defaultAction:defaultAction,ipRules:ipRules}" -o json
  az storage account network-rule add --resource-group $rg --account-name $account --ip-address $operatorIp
  ```

  Allow time for firewall and RBAC changes to propagate. When finished, if you added this exact rule for this operation,
  remove it with `az storage account network-rule remove --resource-group $rg --account-name $account --ip-address $operatorIp`.
  This does not change the default-deny setting or the trusted-service bypass used by Event Grid.
- List the exact blob names:

  ```powershell
  az storage blob list --account-name <EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME> --container-name eventgrid-deadletters --auth-mode login --query "[].name" -o tsv
  ```

- Preview one blob; this downloads only that blob, validates every CloudEvent belongs to this claims topic, shows
  each event's ID, type and subject, preserves its event ID, strips Event Grid's dead-letter metadata, and does not publish:

  ```powershell
  python scripts/ops/replay_eventgrid_dlq.py --storage-account <EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME> --blob-name <exact-blob-name> --topic-id <EVENT_GRID_TOPIC_ID>
  ```

- After reviewing the preview, add `--confirm` to republish that event batch to the topic. The tool never deletes the
  source blob; preserve it for audit and check the claim audit, `/metrics`, and dispatcher outcome before replaying
  another blob. A blob may contain multiple events; confirmation replays the entire validated batch. For a full
  payload review, use `az storage blob download` with `--auth-mode login` and handle the local copy according to your
  data policy. Event Grid accepting the publish is not proof the downstream workflow completed.
- **Optional disposable-environment recovery drill:** `scripts/ops/run_eventgrid_dlq_drill.py` is intended to exercise
  one synthetic `s1_glass_clean` claim end to end. It was live-verified on a disposable Bicep environment: a real
  `MaxDeliveryAttemptsExceeded` dead letter, operator-confirmed replay, and the claim reaching `auto_resolved` with the
  source blob retained (see [deployment verification](deployment.md#verification-snapshot)). The drill resolves the API only from the
  selected azd environment (inherited overrides are ignored), and a report-write failure fails the run. The drill requires a dedicated disposable azd environment and an exact
  resource-group opt-in tag; never run it against production, staging, or a shared environment. An administrator can mark
  only the disposable resource group:

  ```powershell
  $rg = '<disposable-resource-group>'
  az tag update --resource-id "/subscriptions/<subscription-id>/resourceGroups/$rg" --operation merge --tags allow-dlq-drill=true
  ```

  The operator needs Azure CLI access to that subscription, Reader on the topic/resource group, Storage Blob Data Reader
  on the DLQ container, EventGrid Data Sender on the topic, and permission to update the Event Grid subscription and
  Service Bus queue. If using `--operator-ip`, the operator also needs storage network-rule write permission. From the
  repository root, the default flow previews the captured event and prompts before replay:

  ```powershell
  azd env select <disposable-azd-environment>
  python scripts/ops/run_eventgrid_dlq_drill.py --environment <disposable-azd-environment> --confirm-disposable-environment <disposable-azd-environment> --confirm
  ```

  `--confirm` authorizes injecting the test claim; the group must also carry `azd-env-name`, `solution`, and
  `allow-dlq-drill=true` tags. The queue must be active with zero active, dead-lettered, scheduled, and transfer messages.
  The drill temporarily reduces Event Grid's retry
  limit to one attempt and disables Service Bus sends to force a real dead letter, then restores the queue and original
  retry policy before asking for replay confirmation. Use `--confirm-replay` only for an explicitly authorized
  non-interactive run. An optional `--operator-ip <ip-or-cidr>` opens only that public IPv4 address (bare address) or
  `/28`–`/30` range, and the drill removes only the rule it added; overlapping existing rules are rejected. Use the
  address **Azure Storage** sees: corporate NAT often egresses to Storage from a different IP than "what's my IP"
  sites report. If listing fails, run the failing `az storage blob list` with `--debug` and read `x-ms-error-code`:
  `AuthorizationFailure` is the network firewall (wrong IP), `AuthorizationPermissionMismatch` is missing RBAC. To find
  the Storage-observed IP, temporarily enable blob `StorageRead` diagnostics to Log Analytics and query
  `StorageBlobLogs | summarize by CallerIpAddress`, then remove the diagnostic setting. It does not delete the
  source DLQ blob or clean up the synthetic claim. Results are saved under `results/dlq-drill-*.json`; inspect
  `cleanup_errors` and resolve any reported restoration failure before continuing. If replay is not confirmed, the
  queue and retry policy are restored and the blob remains available for the standard manual replay workflow.
- The dedicated Blob account has public network access enabled only with a firewall default-deny and the trusted Azure
  services bypass, which Event Grid requires. It uses the topic's system-assigned identity; shared keys and public
  container access are disabled. Keep customer payloads out of events; the sample events contain pointers only.
- **Service Bus DLQ (after it accepts an event):** `GET /admin/dlq` lists these messages (console: **DLQ** button).
  `POST /claims/{id}/republish` re-emits a claim pointer. An atomic dispatch lease suppresses concurrent duplicates;
  Service Bus retries can reclaim a lease after dispatch fails or the lease expires.
- API idempotency keys replay completed results and reclaim abandoned pending keys after two minutes. The API and
  downstream side effect are not one transaction, so this is not an exactly-once delivery guarantee.
- If Service Bus messages dead-letter, check `last_dispatch_error` in `/metrics`. It's usually an agent identity or role
  change (see [troubleshooting](troubleshooting.md)). For Event Grid dead letters, inspect the Blob event's
  `deadletterreason` and `lastdeliveryoutcome` fields and the `DeadLetterReason` metric dimension to distinguish
  destination authorization from expiry.

## Agent failures

- The dispatcher records the routine dispatch outcome. Records whose agent run never acts are caught by the SLA sweeper
  and go to `human_triage` if they remain `new`, `held`, `dispatched` or `triaging` beyond `sla_minutes` from submission.
  Stale `routed` partial writes are also escalated after `sla_minutes` from `routed_at`; see
  [Crash after partial triage writes](#crash-after-partial-triage-writes).
- A `needs_info` record with no `follow_up` diary is escalated after `sla_minutes` from entering that state. A written
  diary is escalated only after its due time plus the same grace period. Check
  `follow_up_overdue_to_human` in the audit timeline for either fallback.
- Foundry portal → your project → Agents → `claims-triage` → **Runs / Traces** shows the tool calls, retrieved sections and
  model output for each run.
- Hosted agent container logs: `azd ai agent monitor` (streams logs; `azd ai agent show` for status; `azd ai agent doctor` to diagnose).
- A Routine marked `completed` can still have an error result. After dispatch is accepted, the queue does not
  requeue a failed agent run in this sample. Verify the business record and audit, not just the run phase.
- Keep reference runs short. A separate idle-timeout probe reclaimed a sandbox and left its response
  `in_progress`; this sample does not enable resilient execution. For long-running jobs, see
  [Foundry recovery guidance](https://learn.microsoft.com/azure/foundry/agents/how-to/recover-long-running-work).
- **API rejections** (`rejected_by_api` audit events with reason codes; console `/audit?record=<id>` or `GET /claims/{id}/audit`; workbook "Rule rejections") show where the agent proposed
  something the rules blocked. A few are healthy; a spike means the prompt or knowledge needs work.

## Crash after partial triage writes

The agent writes the route, optional ticket/follow-up, and decision as separate API operations. They are not one
transaction. The API uses per-operation idempotency keys, but the sample does not resume a Foundry run after it has
accepted the dispatch. A repeated `triage` invocation also skips records outside `new`, `held`, `dispatched` and
`triaging`. Do not interpret a completed Routine run as proof that all business writes completed.

| Crash point | Persisted state | Retry / idempotency | Recovery owner and timing |
|---|---|---|---|
| Before route write | The record is `triaging`; no route, ticket or decision from this run | A same-key API retry is safe for the operation, but Foundry does not automatically retry the accepted run | A caught agent exception attempts the human fallback route. After a hard crash, the API SLA sweeper moves the still-active record to `human_triage` after `sla_minutes` from submission (checked every 30 seconds) |
| After route, before ticket | Route and `routed` status persist; ticket and decision are absent | The route endpoint replays its saved response for the same idempotency key. A repeated full agent invocation skips the `routed` record; no automatic continuation occurs | After `sla_minutes` from `routed_at`, the sweeper moves it to `human_triage`, fences the old run, and records `recovered_partial`; it does not create a ticket or infer one |
| After ticket, before decision | Route, `routed` status and one ticket persist; decision is absent | The ticket endpoint replays the saved response for the same key; the simulator also enforces one ticket per record/route. A repeated full invocation skips the record | After `sla_minutes` from `routed_at`, the sweeper moves it to `human_triage`; it preserves the ticket and does not fabricate a decision |
| After decision persistence | Route, ticket when applicable, and one decision persist; the caller may not have received the response | A repeat of the decision write with the same key replays the saved result and does not append another decision. A full invocation skips the `routed` record | Operator verifies the audit record; no new model decision is needed |

For a routed record, the sweeper checks persisted state after `sla_minutes` from `routed_at` (default 10 minutes; the
sweeper polls every 30 seconds). A missing or invalid route, ticket missing for the stored route, or missing decision
causes a compare-and-swap transition to `human_triage`, `sla_breach=true`, and one `recovered_partial` event visible in
the audit timeline. Its stable ID is derived from the record ID and `routed_at`; it is stored with the guarded claim
update so repeated or concurrent sweeps cannot duplicate it. The event records the route, missing artifact names,
existing ticket IDs, and `escalated_to_human`. This deliberately escalates instead of creating a ticket from incomplete
agent output or synthesizing a decision. If `routed_at` is absent, the sweeper uses `submitted_at` as the age reference.

The transition is skipped if the claim is no longer `routed` or has human feedback, QA, or a resolution. A decided
approval is preserved; an incomplete routed record is still escalated without changing the approval. Competing sweeps
re-read after ETag conflicts; only one can change the status and record recovery evidence. Inspect the audit and
artifacts before any manual action; do not rerun the model to repair partial state. The separate resilience spike is
not integrated here. For long-running work, see
[Foundry's recovery guidance](https://learn.microsoft.com/azure/foundry/agents/how-to/recover-long-running-work).

## API errors

- Container Apps → `api` → Log stream, or the Log Analytics `ContainerAppConsoleLogs` table (column `Log`; delivered by the environment's diagnostic setting).
- `401/403` from the agent usually means a missing app role or principal-map entry (see [security](security.md)).
- Table storage `403` means the API UAMI is missing *Storage Table Data Contributor*. Re-run `azd provision`.

## Routine maintenance

| Task | How |
|---|---|
| Update the prompt, knowledge or scenario | edit, `python -m pytest -q tests`, `azd deploy`, `python evals/run_evals.py --live --tier smoke` |
| Swap the model | the `swap-model` recipe, then a full live eval |
| Reset demo data | `POST /admin/reset` (console: **Reset**) |
| Review audit | console `/audit?record=<id>`, or `GET /claims/{id}/audit` (events, decision, citations, rejections, approvals) |
| Rotate nothing | there are no keys: every hop uses managed identity or Entra tokens, and local auth is off everywhere ([security](security.md)) |
| Check follow-up reminders | each pending diary entry is a routine named `reminder-<agent>-<epoch ms>`. List them with `GET {project}/routines?api-version=v1`. The agent deletes each one after it fires. |
| Cancel a reminder | `DELETE {project}/routines/<name>?api-version=v1` (token scope `https://ai.azure.com/.default`). You rarely need to: a reminder for a record that has moved on is skipped (`follow_up_skipped` event). |
| Pause follow-ups | the kill switch holds them like any other agent action. To stop scheduling new ones, `azd env set ENABLE_REMINDERS false`, `azd provision`, `azd deploy triage-agent`. |

## Releases and rollback

- **Agent:** each `azd deploy` creates a new hosted agent **version**. To roll back, check out the previous commit and run
  `azd deploy triage-agent` (then `postdeploy` re-authorizes the agent identity if it changed). Gate releases with
  `python evals/run_evals.py --live`.
- **API:** Container Apps runs in single-revision mode. Roll back with
  `az containerapp revision list -n <API_CONTAINER_APP_NAME> -g <rg>` and then
  `az containerapp ingress traffic set ... --revision-weight <previous>=100`, or by redeploying the previous commit (`azd deploy api`).
- **Infrastructure:** `azd provision` is idempotent. Roll back by re-provisioning the previous commit.
- **Safe change order** for prompt, model or knowledge changes: kill switch on, or handoff mode for the affected line →
  deploy → live evals → back to agent-driven.

## Capacity and resiliency

| Component | Default | Limit / sizing guidance |
|---|---|---|
| Model (`AZURE_AI_MODEL_CAPACITY`) | 50K TPM GlobalStandard | Also check the deployment's RPM limit. Measure P95 model tokens and model requests per routine run for the selected pack, model and grounding mode; reserve a safety margin and remeasure after changes. |
| Dispatch calls | `MAX_CONCURRENT_DISPATCH=4` | Limits parallel HTTP calls to `:dispatch_async`, not agent runs. |
| Active agent runs | `MAX_INFLIGHT_AGENT_RUNS=4` | Shared Azure Table leases cap unfinished runs admitted through this API dispatcher across workers. Slots are reserved before queue receive, renewed every 30 seconds, and expire after 180 seconds without a heartbeat. Completion frees a slot; a crashed agent's slot is eventually reclaimed, and the run watchdog reclaims the slot of a run that exceeds `AGENT_RUN_TIMEOUT_SECONDS`. |
| API replicas | 1 (dispatcher and sweeper are in-process) | Table-backed run slots and cooldown are shared across replicas. The sample still runs its dispatcher/sweeper in the API process; horizontal scaling needs the worker lifecycle split or leader election. |
| Hosted agent | one session per record | Use the P95 routine duration from `scripts/perf/loadgen.py` output and model usage from the same model/region/grounding configuration. Do not infer throughput from another deployment. |
| Service Bus | Standard | Buffers queued events while all run slots are occupied or a model cooldown is active; it is not itself a model-quota limiter. Queue depth is the Service Bus `ActiveMessages` metric. |

Use the isolated load probe in [scripts/perf/README.md](../scripts/perf/README.md) to measure P95 model tokens per routine run (`T`), model requests per routine run (`R`), and routine duration in seconds (`W`). The report matches usage to Foundry runs by response ID; only use it when the usage sample count is nonzero and the routine-run lookup succeeded. With model quota `TPM` and `RPM`, and a utilization target `u` (start at `0.7`), estimate a steady safe run rate:

`lambda = u * min(TPM / T, RPM / R)` runs per minute.

Then start with `MAX_INFLIGHT_AGENT_RUNS = max(1, floor(lambda * W / 60))`, capped by your operational limit. This uses Little's Law and assumes token/request demand is reasonably distributed across a run; it is a starting point, not a no-throttling guarantee. If one run's P95 demand already exceeds the chosen budget, lower arrival rate, reduce workload/model cost, or obtain more quota. Recalibrate with representative bursts after changing the model, prompt, grounding, scenario mix, region or deployment quota.

For a workload benchmark, exercise both bursts and sustained arrivals in an isolated deployment. Measure
event-to-first-action and terminal-state latency, cold starts, retries, queue depth and oldest-message age.
Verify that every input reaches a terminal state or a documented human fallback and exercise both dead-letter
paths. Choose queue alerts against your business service-level objective. Record the synthetic dataset and
deployment settings with the results; a functional live eval is not a load test or an SLA.

When an actual model call exhausts retries with HTTP 429, the agent reports the model throttle to the API. The API persists one shared cooldown in Azure Table Storage, honors a valid `Retry-After` up to 24 hours, and otherwise uses a fixed 30-second fallback. Repeated signals extend but never shorten the cooldown. The dispatcher stops receiving new Service Bus messages during cooldown and resumes automatically; messages already queued are retained. The currently running agent follows its normal error/fallback path. Inspect `/metrics` → `backpressure` for the run cap, active slots, cooldown expiry, throttle count, resume count and last pause duration; dispatcher logs record pause and resume.

**Reading the backpressure signals.** `/metrics` → `backpressure` also reports:

- `active_agent_runs`: occupied slots for runs accepted by Foundry; idle receive reservations are excluded.
  `inflight_utilization` divides this count by `MAX_INFLIGHT_AGENT_RUNS`.
- `queue.oldest_message_age_s`: how long the oldest queued event has waited. A separate receiver samples it about every 15 seconds,
  including while it is paused, with `queue.sampled_at` showing when. A failed sample shows `queue.error` instead. The
  sample is per API replica and approximate: it also counts a message being dispatched at that moment.

Use them together with the Service Bus `ActiveMessages` metric (queue depth):

| Pattern | Meaning | Action |
|---|---|---|
| Utilization near 1, queue age rising, no model throttles | The cap, not the model, limits throughput. | Raise `MAX_INFLIGHT_AGENT_RUNS` in small steps, watching for model 429s. |
| Utilization near 1, queue age rising, throttle count rising | The model quota is the limit. | Keep or lower the cap; reduce per-run tokens or obtain more quota. |
| Utilization well below 1, queue age rising | Work is waiting but the dispatcher is not admitting it. | Check `model_cooldown_remaining_s`, `workers.dispatcher` and `workers.last_dispatch_error`. |
| Queue age near 0 | The backlog drains as it arrives. | No change needed. |

**Failure behavior:**

- Transient dispatch errors release the dispatch claim for retry; repeated Service Bus delivery failures dead-letter.
- Model calls retry with backoff (`MODEL_MAX_RETRIES`). Only a model-call 429 activates shared cooldown; throttling from unrelated services does not.
- When run slots are full or cooldown is active, the dispatcher does not receive additional queue messages. Existing runs complete/heartbeat normally; queued work drains after capacity returns.
- **Run watchdog.** Once Foundry accepts a run, Service Bus no longer retries it. The dispatcher records the run on the
  record before calling Foundry. The SLA sweeper treats it as failed when the agent released or stopped renewing its slot
  without reaching an outcome, or when it passes `AGENT_RUN_TIMEOUT_SECONDS`. Foundry response status is not used,
  because a reclaimed sandbox can leave a response `in_progress` indefinitely. A failed or human-escalated run is
  fenced: agent writes require its current run token, so missing or stale tokens are rejected (`INVALID_STATE`, status
  `superseded`), and its slot returns to the pool. The record then goes to
  human triage with a `run_watchdog_escalated` audit event. With `AGENT_RUN_RETRY=1`, the first failure instead
  re-dispatches once (`run_redispatched`) with its own idempotency keys. The retry is skipped when the overall SLA
  has already expired or the kill switch is on, and a second failure escalates. A retry still waiting when its
  deadline passes escalates, and its delayed message is ignored (`stale_retry_ignored`).
- **Before enabling `AGENT_RUN_RETRY`**, verify how the platform reports and ends runs. A fenced run cannot write, but
  it may still be executing and using model quota outside the in-flight cap until the platform stops it.
- Unfinished active records and `needs_info` records missing a diary or overdue reminder are moved to human triage by
  the SLA sweeper.

**Resiliency guidance for production:**

- **Zones:** use ZRS storage (`Standard_ZRS`), Service Bus Premium (zone redundant), and a zone-redundant Container Apps environment
  (needs the VNet, so enable private networking).
- **Region:** the model uses GlobalStandard routing. For regional DR, deploy a second azd environment in a paired region
  (`azd env new <name>-dr`) and fail over by sending events to its Event Grid topic. Records are region-local, so replicate the
  table or use your real system of record.
- **Quota:** check model quota per region before deploying (`az cognitiveservices usage list -l <region>`), and request increases
  ahead of peak seasons. For example, CAT events in insurance or major incidents in IT.

## Backup and retention

Records, tickets, approvals and audit events are in one Azure Table (`TABLE_NAME`, default `triagesor`). Turn on the storage account's soft delete and
point-in-time options to suit your retention policy, or export to your system of record. The Log Analytics retention default is 30 days
(`infra/*`). See [retention, exports and historical content](privacy.md#retention-exports-and-historical-content)
for the other copies and table-level overrides.
