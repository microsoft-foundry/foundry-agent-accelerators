---
name: event-driven-connect-system-of-record
description: Connect the agent to a customer's real system of record (ServiceNow, Jira Service Management, Guidewire, a loan-origination system, an EHR, a custom API) instead of the bundled simulator. Use when the user asks to integrate, wrap, or replace src/api.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

# Connect a system of record

The agent calls one HTTP API with its Entra agent identity (`TRIAGE_API_URL`); that API **enforces** the rules. Pick
a pattern (details in `docs/composable-adoption.md#systems-of-record`):

- **Façade (default).** Replace the demo adapter in `src/api/simulator/app.py` with a façade over the customer system.
  Keep the shared helpers in `src/api/core/` and preserve their methods and invariants. Keep pack rules, idempotency,
  audit, the kill switch and autonomy modes in the façade. The agent, evals and IaC don't change.
- **Direct.** The customer API implements the contract that `src/agent/main.py` calls using the active pack's
  `WIRE.record_path`: `GET {record_path}/{id}/context`, then route, resolve, tickets, approval, decision, events and
  trace endpoints. Set `TRIAGE_API_URL`. It must validate the agent's token (audience `https://ai.azure.com`) and
  enforce the same limits.

Steps:

1. Read `src/api/core/store.py` (`Store` and `MemoryStore`, chosen by `make_store`) and the agent calls in `src/agent/main.py`.
2. Write an adapter that maps the customer's record to the envelope (`scenarios/README.md`) and back. Never send
   record content in events; publish a pointer using `WIRE.record_id_field`.
3. Keep the writes idempotent. Store the `Idempotency-Key`, or derive the customer-side key from `(record, action, version)`.
4. Add tests with a fake of the customer API. Keep `tests/test_api_enforcement.py` and
   `tests/test_scenarios.py::test_active_pack_api_contract` green.
5. Secrets: none. Use a managed identity to call the customer system, or Key Vault references; never connection strings.

Invariants: the agent proposes, the system enforces; pointer events only; humans own adverse outcomes (AGENTS.md).
