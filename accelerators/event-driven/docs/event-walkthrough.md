# Anatomy of one event

Follow one record from intake to outcome. The code names below are the active implementation; pack-specific public
names come from `WIRE` (for example, `/claims` + `claimId` in claims and `/incidents` + `incidentId` in IT).

## The event lifecycle

1. **Accept and publish a pointer.** [`submit_claim`](../src/api/simulator/app.py#L599) normalizes the pack's intake aliases,
   stores the record and publishes `<event_prefix>.Submitted`. [`publish`](../src/api/simulator/app.py#L142) emits only the active pack's record-id
   field and a subject path. Event Grid routes the pointer to Service Bus.
2. **Buffer and dispatch.** The API's [`dispatcher_loop`](../src/api/simulator/app.py#L390) receives the Service Bus message and calls [`handle_message`](../src/api/simulator/app.py#L334).
   That function reads `WIRE.record_id_field`, applies the kill switch, claims a lease for the event, and invokes
   [`dispatch_to_routine`](../src/api/simulator/app.py#L260) with the pointer. [`claim_dispatch`](../src/api/simulator/app.py#L270) suppresses concurrent duplicate dispatch; a failed delivery is
   abandoned for retry and eventually reaches the Service Bus DLQ.
3. **Parse the pointer and reload authorized context.** The agent's [`parse_pointer`](../src/agent/main.py#L153) validates the pack's pointer key
   and record-id regex. [`triage`](../src/agent/main.py#L544) fetches `WIRE.record_path/{id}/context` with its Entra identity; the queue never
   carries the record itself. The API returns pack-specific context keys and deterministic rule flags, but does not
   reveal thresholds or unrelated records.
4. **Ground and assess.** [`decide`](../src/agent/main.py#L562) invokes the
   [LangGraph reason-and-act loop](../src/agent/langgraph_runtime.py). The agent reads policy and history through
   tools before returning a structured proposal. The pack supplies the prompt, output schema and query variants.
   Citations are checked against the actual retrieved sections before a decision is recorded. See the
   [bounded read-only investigation](architecture.md#bounded-read-only-investigation) for the read limits and failure path.
5. **Propose; enforce on the server.** The agent calls the configured [`route_claim`](../src/api/simulator/app.py#L633), ticket, [`auto_resolve`](../src/api/simulator/app.py#L764) or approval-request endpoint using `record_url`. The API recomputes flags and invokes the pack's `route_check` or
   `auto_resolve_check`; it checks approvals, role, kill switch and `Idempotency-Key` before changing state.
   [`Idempotency`](../src/api/core/idempotency.py#L14) replays completed results and recovers abandoned leases. A rejected proposal is not treated
   as an accepted business action.
6. **Pause for a human when required.** [`request_approval`](../src/api/simulator/app.py#L738) creates a pending approval. A human with the pack's
   approve role records a decision through [`decide`](../src/api/simulator/app.py#L853). The API persists it and publishes an `ApprovalDecided` pointer;
   a separate stateless routine invocation reloads the record and decision through [`resume`](../src/agent/main.py#L705). This does not resume a LangGraph
   checkpoint; the agent cannot approve its own request.
7. **Record evidence and handle failure.** Agent spans and the decision record are correlated to the work-item id.
   The SLA [`sweeper_loop`](../src/api/simulator/app.py#L424) and [`sweep_claim`](../src/api/simulator/app.py#L437) route unhandled or overdue work to humans; Event Grid's pre-acceptance dead-letter path and
   Service Bus's post-acceptance DLQ cover different failure boundaries. Use the
   [dead-letter operations runbook](operations.md#dead-letters) before replaying.

## Where each invariant is implemented and tested

| Invariant | Implementation | Guard |
|---|---|---|
| Pointer events, pull data | [`publish`](../src/api/simulator/app.py#L142), [`handle_message`](../src/api/simulator/app.py#L334), [`parse_pointer`](../src/agent/main.py#L153), [`triage`](../src/agent/main.py#L544) | [`test_pack_contract`](../tests/test_scenarios.py#L48) exercises each pack's wire contract; [`test_full_drill_replays_once_restores_settings_and_writes_report`](../tests/test_eventgrid_dlq_drill.py#L370) validates guarded replay |
| Agent proposes, API enforces | [`route_claim`](../src/api/simulator/app.py#L633), [`auto_resolve`](../src/api/simulator/app.py#L764), pack `route_check` / `auto_resolve_check` | [`test_api_enforcement.py`](../tests/test_api_enforcement.py), [`test_active_pack_api_contract`](../tests/test_scenarios.py#L114) |
| Idempotent writes and duplicate dispatch protection | [`Idempotency`](../src/api/core/idempotency.py#L14); [`claim_dispatch`](../src/api/simulator/app.py#L270) / [`handle_message`](../src/api/simulator/app.py#L334) | [`test_concurrent_duplicate_events_only_dispatch_once`](../tests/test_api_enforcement.py#L199), [`test_failed_dispatch_releases_lease_for_redelivery`](../tests/test_api_enforcement.py#L224) |
| Humans own approvals | [`request_approval`](../src/api/simulator/app.py#L738), [`decide`](../src/api/simulator/app.py#L853), [`resume`](../src/agent/main.py#L705); distinct approve role | [`test_agent_needs_human_approval_for_high_impact_routes`](../tests/test_api_enforcement.py#L71), [`test_token_app_roles_are_honoured_and_filtered`](../tests/test_auth.py#L21) |
| Human safety fallback | [`sweeper_loop`](../src/api/simulator/app.py#L424), [`sweep_claim`](../src/api/simulator/app.py#L437) | [`test_missing_follow_up_diary_goes_to_human_after_sla`](../tests/test_api_enforcement.py#L316), [`test_overdue_follow_up_diary_goes_to_a_human`](../tests/test_api_enforcement.py#L351) |
| Autonomy changes are evidence-gated | pack `DEFAULT_CONFIG`, [`evals/run_evals.py`](../evals/run_evals.py) | [`test_scenarios.py`](../tests/test_scenarios.py), [`test_eval_evidence.py`](../tests/test_eval_evidence.py); offline and live eval gates |
| Pack wire names stay aligned | `pack.json` `wire`, mirrored `WIRE` in the agent, rules and console seams | [`test_pack_contract`](../tests/test_scenarios.py#L48), [`test_build_seams_match_the_active_pack`](../tests/test_scenarios.py#L42), [`test_swap_scenario_round_trip`](../tests/test_scenarios.py#L216) |

The API implementation is intentionally a demo composition: `src/api/simulator/app.py` still owns the simulator's
routes and background loops. The reusable `src/api/core/` package isolates authentication, storage and idempotency
mechanisms; replace the simulator with a customer adapter without weakening those controls.

For the explicit boundary between the runnable demo and production work, use the
[path-to-production checklist](production-readiness.md).
