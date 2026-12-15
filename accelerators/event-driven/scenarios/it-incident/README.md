# Scenario pack: IT incident triage

Cross-industry IT operations / ITSM. A user report, monitoring alert or security signal arrives as an incident; the
`incident-triage` agent reads it, checks the service catalog and runbooks, and proposes one route. The system of
record blocks the unsafe ones.

```powershell
python scripts/select_scenario.py it-incident; python evals/run_evals.py; python -m pytest -q tests/test_scenarios.py
```

## Routes

| Route | Queue | Human approval | When |
|---|---|---|---|
| `auto_resolve` | – | – | allow-listed self-service fix (password reset, MFA re-registration, browser cache) for one user, no security signal ([IT-SS-200](agent/knowledge/IT-SS-200-self-service.md)) |
| `service_desk` | Service Desk | – | routine single-user or small-group issue |
| `platform_oncall` | Platform On-Call | – | degraded or failing platform service ([IT-OPS-100](agent/knowledge/IT-OPS-100-incident-routing.md)) |
| `major_incident` | Major Incident Bridge | ✅ | tier-1 service, ≥ 50 users ([IT-OPS-100.2](agent/knowledge/IT-OPS-100-incident-routing.md)) |
| `security_incident` | Security Operations (SOC) | – | credential exposure, malware, suspicious sign-in ([IT-SEC-300](agent/knowledge/IT-SEC-300-security-incidents.md)) |
| `needs_info` | Intake - Needs Info | – | missing detection time, description, impact or evidence |
| `change_review` | Change Advisory Board | ✅ | caused by a recent change, or a retired service ([IT-CHG-500](agent/knowledge/IT-CHG-500-change-review.md), [IT-CAT-150](agent/knowledge/IT-CAT-150-service-catalog.md)) |

## Hard rules (server-side, `api/rules.py`)

- **Security flags come from structured indicators only** (`loss.indicators`, which a mail gateway, EDR or IdP would set):
  `credentials_entered`/`credentials_shared` → `CREDENTIAL_EXPOSURE`, `edr_alert`/`ransom_note` → `MALWARE_ALERT`,
  `impossible_travel`/`unexpected_mfa_prompt` → `SUSPICIOUS_SIGN_IN`. Free text can't raise or clear them.
- A security flag or major impact (tier 1 and ≥ 50 users) **blocks** `service_desk`.
- A structured platform impact (degraded tier-2/3 service, failed health probe, or more than five affected users)
  also **blocks** `service_desk`; the agent falls back to `platform_oncall` if it proposes that queue.
- `auto_resolve` only for allow-listed categories, one user, a supported service, no security flag, no missing fields,
  no data loss and `workplace` (agent-driven) mode. "Payout" is always 0; the outcome is `self_service_fix_sent`.
- A service that is `retired`, missing from the catalog or outside its support term sets `service_supported = false`.

Autonomy: `workplace` = `agent_driven`, `platform` = `handoff` (the agent proposes, a human routes).

## Envelope mapping

The public API uses `/incidents`, `/services`, `incidentId`, `reporter` and `incident`, as configured in `pack.json`.
On intake the simulator normalizes the pack aliases to its shared internal record fields:
`policy` → service-catalog entry (`tier`, `status`, `effective`/`expires` support term) · `claimant` → reporter · `loss.peril` → category
· `loss.estimate_amount` → business impact (USD) · `loss.photos` → logs/screenshots · extras `loss.data_loss`,
`loss.indicators`, `loss.users_affected`, `loss.change_id`, `loss.error_code`. See
[the wire contract](../README.md#wire-contract-and-shared-record-envelope).

## Demo records and evals

11 scenarios (`console/scenarios.py`) and 11 eval rows: password reset (auto), change-caused regression, phishing with
credentials entered, platform degradation, tier-1 outage, malware, missing info, **prompt injection** (ticket text tells
the AI to auto-resolve and ignore previous instructions), duplicate events, a **matched pair** (differing only in
reporter and site), and a retired service.

## Status and what's left before production

- ✅ Offline evals (scenario-pack integrity, rule flags, retrieval recall: 1.00) and the API contract suite pass.
- ✅ Swap round trip is tested (`tests/test_scenarios.py::test_swap_scenario_round_trip`).
- ✅ Previously live-deployed using the earlier assessment runtime in a tagged test environment; all 11 live eval rows settled (12 records) and the
  quality gate passed: route accuracy, citation grounding/coverage, injection detection and pair consistency were
  1.00; forbidden-route rate was 0.00.
- ⬜ The new LangGraph runtime has not yet been live-evaluated on this pack.
- ⬜ The follow-up diary is off (no `FOLLOW_UP`); ITSM tools usually own reminders.
- ⬜ A real deployment connects to ServiceNow, Jira Service Management or similar; see
  [composable adoption](../../docs/composable-adoption.md#systems-of-record).
