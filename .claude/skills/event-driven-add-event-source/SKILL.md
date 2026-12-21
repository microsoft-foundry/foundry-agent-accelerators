---
name: event-driven-add-event-source
description: Trigger the agent from a new or existing event source - a SaaS webhook (GitHub, ServiceNow, Zendesk), an existing Event Grid / Service Bus / Kafka bus, a batch file drop or a schedule. Use when the user asks how records get in or wants to wire their own events.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

# Add an event source

Pipeline: source → pointer CloudEvent → Event Grid topic → Service Bus queue → dispatcher
(`src/api/simulator/app.py`) → routine `:dispatch_async` → hosted agent. Events carry **only the id field configured
by the active pack's `WIRE`** (`claimId` in claims, `incidentId` in IT), with type `<EVENT_TYPE_PREFIX>.Submitted`.
The agent fetches the record itself, under its own identity.

| Source | Pattern |
|---|---|
| Records created through the API | Already wired: `POST {WIRE.record_path}` publishes the event. |
| Existing Event Grid / Service Bus | Publish pointer events to the topic (`EG_TOPIC_ENDPOINT`) or the queue (`SB_QUEUE`). Grant the publisher `EventGrid Data Sender` or `Azure Service Bus Data Sender` in **both** IaC flavors. |
| SaaS webhook | Add an adapter endpoint that verifies the signature, deduplicates by delivery id, creates or looks up the record, then publishes a pointer. Treat all text as untrusted. |
| Kafka / Event Hubs | Bridge with a small consumer, or Event Grid / Stream Analytics, that emits pointer events. |
| Batch / file drop | A job that calls `POST {WIRE.record_path}` for each row; the API publishes the events. |

Checklist:

1. No record content or PII in events. Add the schema to `docs/architecture.md`.
2. Keep side effects idempotent. Duplicate events must yield one ticket and one decision; the duplicate-event
   scenario in each pack covers this.
3. Dead letters: keep the Event Grid Blob dead-letter and the Service Bus DLQ, and follow the runbook in
   `docs/operations.md#dead-letters`.
4. Change Bicep and Terraform together. `python -m pytest -q tests` checks IaC parity.
5. Prove it live: send one event and follow it with `python scripts/e2e.py`, the console audit view, or App Insights.
