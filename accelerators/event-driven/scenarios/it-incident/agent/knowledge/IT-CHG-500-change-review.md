---
id: IT-CHG-500
title: Change-related incidents
owner: Change Advisory Board
version: 1.0
effective: 2026-01-01
applies_to: all incidents
---

## IT-CHG-500.1 Incidents caused by a change
When an incident references a recent production change (a change ID is attached) route it to change_review.
The change advisory board approves a rollback or an emergency change before anyone modifies production.

## IT-CHG-500.2 Fixes that need a change
If the only fix is a non-standard production change (configuration, firewall rule, schema, certificate
replacement outside the standard catalog) route to change_review rather than the on-call queue.

## IT-CHG-500.3 Emergency changes
An emergency change still needs CAB approval; the approval is recorded on the incident and the ticket is
created only after it is granted.
