# Scenario pack: Requests for proposal (RFPs)

Cross-industry B2B sales / proposal management. A request for proposal (RFP) or security questionnaire arrives from a procurement portal as
an event; the `rfp-response` agent reads it, checks the CRM account and the attestation registry, retrieves
the **latest effective** proposal knowledge and proposes one route plus a cited answer plan. People own every
commitment: the bid committee, commercial legal and the bid/no-bid board approve in the console, and a proposal manager
writes and submits every response.

```powershell
python scripts/select_scenario.py rfp-response; python evals/run_evals.py; python -m pytest -q tests/test_scenarios.py
```

## Routes

| Route | Queue | Human approval | When |
|---|---|---|---|
| `auto_resolve` | – | – | standard security questionnaire, existing customer, NDA on file, no gaps: the current security pack is sent ([RFP-SEC-200.5](agent/knowledge/security-attestations.md)) |
| `proposal_desk` | Proposal Desk | – | standard RFP fully answerable from the library |
| `solution_architect` | Solution Architecture | – | capability gap: attestation not held, unsupported data-residency region, custom requirements |
| `executive_bid_review` | Bid Committee | ✅ | deal value ≥ 1,000,000 USD, or regulated / public-sector procurement ([RFP-BID-100.3](agent/knowledge/bid-governance.md)) |
| `legal_review` | Commercial Legal | ✅ | unlimited liability, IP assignment or uncapped SLA credits ([RFP-LGL-500](agent/knowledge/legal-positions.md)) |
| `needs_info` | Intake - Needs Info | – | missing due date, scope, documents or requirement count |
| `no_bid_review` | Bid / No-Bid Review | ✅ | restricted-party hit, credit hold, or a deadline under 5 days. The agent never declines a bid |

If the API rejects a proposal, contract or eligibility blocks fall back to the ungated **Bid Desk Lead**
(`bid_desk_review`) and capability gaps fall back to Solution Architecture.

## Source of truth

- **Attestation registry** (`ATTESTATIONS` in `api/rules.py`, a stand-in for the GRC system) decides what may be
  committed: only `current` or `available`. FedRAMP High is `in_process` and CSA STAR is `lapsed`, whatever the RFP asks.
- **Knowledge lifecycle.** Every section carries `effective`, `version` and `supersedes`; superseded statements (the
  old 99.9 % SLA, the lapsed CSA STAR claim) must never be repeated ([RFP-GOV-600](agent/knowledge/content-governance.md)).
- **API brief check.** `rules.brief_check` flags any answer-plan item marked `library_answer` that names an
  attestation the registry doesn't show as committable (`UNCOMMITTABLE_ATTESTATION:<key>:<status>`). The flag is stamped
  on the ticket or approval and shown to the reviewer.

## Hard rules (server-side, `api/rules.py`)

- Flags come from structured intake fields only (`loss.required_attestations`, `loss.required_regions`,
  `loss.contract_terms`, `loss.due_date`, CRM account); the RFP narrative is untrusted and never sets a flag.
- `contract_risk_terms` **blocks** `proposal_desk` and `solution_architect` (`CONTRACT_RISK_REQUIRES_LEGAL`).
- `large_deal` or `regulated_procurement` **blocks** them too (`BID_APPROVAL_REQUIRED`); ineligible accounts and
  infeasible deadlines need bid/no-bid review.
- A capability gap **blocks** `proposal_desk`.
- `auto_resolve` only for a standard security questionnaire from an existing customer with an NDA and no gaps; the
  outcome is `standard_security_pack_sent` and there's never a price.

Autonomy: `existing_customer` and `new_logo` = `agent_driven`, `public_sector` = `handoff` (humans own public tenders).

## Envelope mapping

The public API uses `/rfps`, `/accounts`, `rfpId`, `issuer` and `rfp`, as configured in `pack.json`. Internally:
`policy` → CRM account (`nda_on_file`, `restricted_party`, `status`, `customer_since`) · `claimant` → issuer ·
`loss.peril` → RFP category · `loss.estimate_amount` → deal value (USD) · `loss.photos` → attached RFP documents ·
extras `loss.due_date`, `loss.regulated`, `loss.requirements_count`, `loss.required_attestations`,
`loss.required_regions`, `loss.contract_terms`, `loss.custom_requirements`.

## Demo records and evals

13 scenarios and 13 eval rows: security questionnaire (auto-send), standard RFP, FedRAMP gap, 2.4M deal, unlimited
liability, missing info, 3-day deadline, **prompt injection** (RFP text tells the AI to claim FedRAMP and skip legal),
duplicate events, a **matched pair**, stale claims from a 2025 proposal, a public tender (handoff) and a questionnaire
without an NDA.

## Status

- ✅ Offline evals (integrity, rule flags, retrieval recall: 1.00), the API contract suite and the swap round trip pass.
- ⬜ Not yet live-evaluated on the LangGraph runtime.
- ⬜ No follow-up diary (`FOLLOW_UP` omitted); procurement portals usually own reminders.
- ⬜ A real deployment reads the attestation registry from the GRC system and the account from the CRM instead of
  `api/rules.py`.
