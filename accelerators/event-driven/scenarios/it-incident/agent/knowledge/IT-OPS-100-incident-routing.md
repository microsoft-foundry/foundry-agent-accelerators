---
id: IT-OPS-100
title: Incident triage and routing
owner: IT Operations
version: 1.0
effective: 2026-01-01
applies_to: all incidents
---

## IT-OPS-100.1 Route precedence
Apply the first matching route: security_incident, major_incident, change_review, needs_info, platform_oncall, service_desk, auto_resolve. A security flag always outranks availability impact.

## IT-OPS-100.2 Major incident criteria
Declare a major incident when a tier-1 service is down or degraded for more than 50 users, when data loss is suspected, or when a customer-facing SLA will breach within 60 minutes. Major incidents require incident-commander approval before the bridge is opened.

## IT-OPS-100.3 Platform on-call
Degraded tier-2 or tier-3 services, failing health probes, or more than five users reporting the same symptom go to the owning platform on-call rotation with priority P2.

## IT-OPS-100.4 Service desk and self-service
Single-user issues go to the service desk. Password resets, MFA re-registration and browser cache issues with an approved knowledge article may be auto-resolved by sending the self-service link.

## IT-OPS-100.5 Missing information
An incident needs the affected service, the business impact (users or transactions affected) and either reproduction steps or an error message. Route to needs_info and draft a request for the missing items.
