---
id: IT-SS-200
title: Self-service fixes
owner: Service Desk
version: 1.0
effective: 2026-01-01
applies_to: workplace incidents
---

## IT-SS-200.1 Approved self-service fixes
Password reset, MFA re-registration and browser cache clearing have approved self-service articles. When a
single user reports one of these on a supported workplace service, with no security indicator, the incident may
be auto-resolved by sending the self-service link. The IT service management system enforces the allow-list.

## IT-SS-200.2 When self-service is not allowed
Never send a self-service link when more than one user is affected, when a security indicator is present (a
password reset after a phishing click is a security incident, see IT-SEC-300), or when the service is out of
support. Route those to the service desk or the matching specialist queue.

## IT-SS-200.3 Duplicate reports
Repeated notifications about the same incident produce one ticket and one decision. Later notifications are
recorded on the incident timeline only.
