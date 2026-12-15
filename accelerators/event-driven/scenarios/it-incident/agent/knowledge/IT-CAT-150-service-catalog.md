---
id: IT-CAT-150
title: Service catalog and support scope
owner: IT Service Management
version: 1.0
effective: 2026-01-01
applies_to: all incidents
---

## IT-CAT-150.1 Supported services
An incident is in scope when the affected service is in the service catalog, is not retired, and the
detection date falls inside its support term. Tier 1 services are customer facing or revenue critical; tier 2
are internal business platforms; tier 3 are productivity tools.

## IT-CAT-150.2 Retired or out-of-support services
An incident on a retired or out-of-support service goes to change_review so the service owner decides whether
to restore support, migrate the user or decline. Do not auto-resolve and do not send it to the service desk.

## IT-CAT-150.3 Priority by tier
Default priority is P1 for tier 1 outages, P2 for tier 2 degradation or any multi-user tier 1 issue, P3 for
single-user issues and P4 for requests and questions.
