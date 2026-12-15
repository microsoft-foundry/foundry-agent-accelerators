# Scenario packs

A **scenario pack** holds everything that ties this accelerator to one business: the agent's routes and prompt, the
policy it cites, the hard rules the API enforces, the demo records and the eval dataset. Everything else is shared
core: the agent runtime, the event pipeline, the system-of-record plumbing, identity, IaC and observability.

```
scenarios/
  ACTIVE                    # name of the pack currently copied into the build seams
  ap-invoice-exceptions/    # accounts payable invoice exceptions
  claims/                   # insurance FNOL claims (reference pack)
  it-incident/              # IT incident management
  retail-returns/           # retail returns and refund exceptions
  rfp-response/             # requests for proposal (RFPs) and security questionnaires
  <your-pack>/
```

| Pack | Industry | Agent | Record | Routes | Status |
|---|---|---|---|---|---|
| [ap-invoice-exceptions](ap-invoice-exceptions/) | Cross-industry finance / accounts payable | `ap-invoice` | Invoice `INV-…` | auto-approve for payment, accounts payable clerk, buyer, duplicate review, controller, payment security, needs info | Full LangGraph live gate passed on the shared demo deployment |
| [claims](claims/) | Insurance (P&C) | `claims-triage` | FNOL claim `CLM-…` | auto-resolve, fast track, adjuster, large loss, SIU, needs info, coverage question | Full LangGraph live gate passed on the shared demo deployment |
| [it-incident](it-incident/) | Cross-industry IT operations | `incident-triage` | Incident `INC-…` | self-service fix, service desk, platform on-call, major incident, security incident, needs info, change review | Full LangGraph live gate passed on the shared demo deployment |
| [retail-returns](retail-returns/) | Retail / e-commerce | `retail-returns` | Return request `RET-…` | auto-refund, customer care, returns inspection, carrier claim, store manager, loss prevention, needs info | Full LangGraph live gate passed on the shared demo deployment |
| [rfp-response](rfp-response/) | Cross-industry B2B sales | `rfp-response` | Request for proposal (RFP) `RFP-…` | security-pack auto-send, proposal desk, solution architect, bid committee, legal, needs info, bid/no-bid | Full LangGraph live gate passed on the shared demo deployment |

These live gates were run against the shared demo deployment with bundled grounding. They verify the demo configuration,
not production readiness or the optional Foundry IQ retrieval path.

## Switch scenarios

```powershell
python scripts/select_scenario.py --list           # lists packs; * marks the active one
python scripts/select_scenario.py it-incident      # copies the pack into the build seams and renames the Foundry agent
python -m pytest -q tests/test_scenarios.py        # checks the pack contract and the API contract for the active pack
python evals/run_evals.py                        # runs the offline evals for the active pack (expect GATE PASSED)
python scripts/select_scenario.py claims           # switches back; the files are byte-identical to before
```

Activating a pack copies its files into the **build seams**. These are the files that the agent container, the API
container, the console and the eval runner are built from:

| Pack file | Build seam | Read by |
|---|---|---|
| `agent/scenario.py` | `src/agent/scenario.py` | Hosted agent (`main.py`) |
| `agent/knowledge/*.md` | `src/agent/knowledge/` | Bundled retrieval and the Foundry IQ indexer (postprovision hook) |
| `api/rules.py` | `src/api/rules.py` | System-of-record API (`app.py`) |
| `console/scenarios.py` | `src/console/scenarios.py` | Operator console, `scripts/e2e.py` and live evals |
| `console/assets/*` (optional) | `src/console/assets/` | Console simulator's photo sets ([Simulated files](#simulated-files)) |
| `evals/dataset.jsonl` | `evals/dataset.jsonl` | `evals/run_evals.py` (offline and `--live`) |

Activation also sets the Foundry agent name (`agent_name` in `pack.json`) in `azure.yaml`, both IaC flavors and
`evals/eval.yaml`, synchronizes the event routine's placeholder input field from `WIRE.record_id_field`, and preserves
line endings. **Edit the pack, never the copies.** Both
`python scripts/select_scenario.py --check` and `tests/test_scenarios.py` fail if the copies drift from the pack.

**On a deployed environment,** a different agent name creates a new Foundry agent. First review `azd provision main --preview` (Terraform: `azd provision --preview`);
only apply provisioning when the preview contains changes you intend to make. If it shows unrelated infrastructure
drift, do not apply it just to switch packs: deploy the required services individually (`triage-agent`, `api`, and
`rt-triage`) and verify the routine target. The postdeploy hook reads the new agent name from the active pack, saves it as
`AGENT_NAME` in the azd environment, updates the API container's `AGENT_NAME` and `AGENT_PRINCIPAL_IDS` in one revision,
and waits for that revision before probing the agent. With
`GROUNDING_MODE=foundry-iq`, re-run `python scripts/hooks/postprovision.py` after the change; it re-indexes the
knowledge base and deletes sections that are no longer in the corpus. To run two scenarios live at the same time, use a
separate azd environment and store for each. The simulator scopes record, ticket and approval views and its sweeper to
the active record prefix, but this is not data or security isolation: configuration, reference data and the event
queue are still shared, and `/admin/reset` deletes data across packs. Never reset a shared store you need to preserve.

When reusing a deployment, also review `/admin/config`: stored modes, autonomy limits, QA sampling and SLA settings
survive the pack switch. Apply the selected pack's `rules.DEFAULT_CONFIG` values intentionally through the operator
API, and restart the local console to reload the pack. Switching the source files alone does not update those settings.

## The pack contract

`tests/test_scenarios.py` checks everything below for every pack. It also runs a full swap round trip in a temporary
copy of the repo. A new pack is complete when that test file passes. Its `test_active_pack_api_contract` drives every
eval row of the active pack through the real API: the first `expected_routes` entry that is neither `auto_resolve` nor
an approval route must be accepted by `route_check` for that row's record, so list the route the record must reach first.

Some other test files are **reference-pack regression tests** for the shipped claims pack (marked
`@pytest.mark.reference_pack("claims")`). They are skipped, with a reason, while another pack is active. Run
`python scripts/select_scenario.py claims` before relying on them.

### `pack.json`

| Field | Required | Meaning |
|---|---|---|
| `name`, `title`, `industry` | ✅ | Identity, shown by `--list` |
| `agent_name` | ✅ | Foundry agent name; must equal `scenario.AGENT_NAME` |
| `record_noun`, `record_prefix` | ✅ | For example "incident" and "INC"; must match `RECORD_NOUN`, `rules.RECORD_PREFIX` and `RECORD_ID` |
| `wire` | ✅ | Public API paths, pointer/context aliases, accepted intake field names, event names and app-role names |
| `reference_entity` | ✅ | What each record is checked against: a policy, service-catalog entry, account, contract and so on |
| `routes`, `approval_routes` | ✅ (tested) | Must equal `scenario.ROUTES` and `APPROVAL_ROUTES` |
| `risk_signals`, `optional_features`, `status` | – | Documentation only |

### `agent/scenario.py`: what the agent knows

Required: `AGENT_NAME`, `PROMPT_VERSION`, `RECORD_ID` (a regex), `KNOWLEDGE_LABEL`, `SECTION_ID` (the citation-id
regex), `ROUTES` (must include `auto_resolve` and `needs_info`), `APPROVAL_ROUTES`, `SYSTEM` (must describe every
route), `SCHEMA` (a strict JSON schema whose `route` enum equals `ROUTES`) and `policy_queries(ctx)`.

Optional hooks. `src/agent/main.py` reads these with `getattr` and falls back to domain-neutral defaults:

| Hook | Default | Purpose |
|---|---|---|
| `RECORD_NOUN` | `"record"` | The noun used in the agent's user message |
| `FALLBACK` | Every key `"supervisor_review"`, `risk_markers=()`; the pack's dict is merged over it (keys `auto_resolve_rejected`, `risk_route`, `risk_markers`, `default`) | Where the agent sends a record when the API rejects its first choice or the model call fails. Route values must be queues and **must not be approval routes** (the API blocks direct routes there) |
| `APPROVAL_KINDS` | `{}` | The approval `kind` label for each approval route (default `"route"`) |
| `FOLLOW_UP`, `MISSING_LABELS`, `follow_up_message()` | Off | The missing-information diary, which uses Foundry reminders. `FOLLOW_UP` keys: `route`, `minutes`, `max_requests`, `escalate_route`, optional `section` (knowledge id cited in diary rationales). Omit `FOLLOW_UP` to turn it off |
| `WIRE` | Pack `wire` contract | Public record/reference paths, record-id field, context aliases and API input aliases |

#### How the agent runtime uses the pack (LangGraph)

`src/agent/langgraph_runtime.py` runs a bounded LangGraph loop: the model gets `SYSTEM` and the record facts, may call
**read-only** tools (at most `max_tool_calls=6`; both tools are required before it answers), then returns `SCHEMA` via
strict JSON-schema output so required routing fields stay at the expected level. A pack never edits the runtime; it steers the tools through hooks:

| Tool | What it does | Pack hook that shapes it |
|---|---|---|
| `search_policy(query)` | Retrieves in-force knowledge sections (bundled BM25 or Foundry IQ) | `policy_queries(ctx)` is appended to every search; list the most claim-specific query last (Foundry IQ accepts 3 variants, so it sends the model's query plus your last two); `SECTION_ID` defines what is citable |
| `inspect_related_history()` | `GET <record>/context`: reference data, prior records (`history_view`) and `rule_flags` | `rules.rule_flags()` and `history_view()` |

Citations are accepted only for section ids the tools actually returned. All writes (route, ticket, approval request,
resolve) happen afterwards in `main.decide()` through the API, never from a tool. To give the model a new fact that
must be true (an attestation registry, an entitlement, a credit limit), prefer exposing it as a `rule_flags` key: it
reaches the model through `inspect_related_history` and the API can enforce it in `route_check` or `brief_check`.
Add a new tool only for genuinely new read sources: a read-only `@tool` in `run_assessment`, its callback from
`assess_with_langgraph` in `main.py`, and a test in `tests/test_langgraph_runtime.py`.

### `api/rules.py`: what the system of record enforces

Required:

- `QUEUES`: every route except `auto_resolve`, **plus `needs_info` and `supervisor_review`**. The core API uses those
  two queues for the diary and for rejected approvals.
- `APPROVAL_ROUTES`.
- `DEFAULT_CONFIG`: `modes` per `lob`, `auto_limit`, `qa_rate` and `kill_switch`.
- `now()`.
- `rule_flags(record, reference, all_records) -> dict`. The core reads only two keys: `missing` (required, a list of
  missing items; it drives the follow-up diary) and `amount` (optional, numeric; kept out of the agent context).
  Every other flag is named by the pack in its own vocabulary (claims: `policy_active`, `hard_fraud_flags`, `injury`;
  IT: `service_supported`, `security_indicators`, `data_loss`, `major_impact`). The agent sees all of them through
  `inspect_related_history` (context key `prior_records` for prior records), and `route_check`/`auto_resolve_check`
  enforce them.
- `auto_resolve_check(record, reference, flags, config, mode) -> (ok, reasons, payout)`.
- `route_check(route, flags) -> [violations]`: hard blocks that hold even if the model is manipulated.

Optional hooks: `RESOLUTION_OUTCOME` (default `"resolved"`), `REFERENCE_DEFAULTS` (fields set on a reference record
when the caller omits them; claims uses it for default coverages, deductibles and limits),
`history_view(record) -> dict`, which controls how prior records appear in the agent's context,
`PERSONAL_DETAIL_FIELDS` (use it to remove case fields from the default list/detail projection, e.g. if exact
`estimate_amount` is sensitive in your pack), and
`brief_check(record, flags, brief) -> [problems]`. The API calls `brief_check` on every ticket and approval request to
check the model-written brief against the system of record (for example, a proposal commitment to a certification the
registry says is not held). Problems are stamped on the item as `brief_check`, shown in the console and audited as
`brief_flagged_by_api`. They do not block the write, because the human still needs the work item.
`WIRE` is required and must match `pack.json`; it drives API paths, the pointer field, context aliases, event
source/type prefix and role checks.

**Privacy when adapting a pack.** Read the [data policy](../docs/privacy.md). The `read_personal` role is
separate from read and approve. Use opaque generated record IDs and keep personal data out of policy section
IDs, retrieval queries, demo scenario keys and route labels. The selector generates the API's allowlist of
policy IDs and demo scenario keys; optional `pack.json` fields `public_categories` and `public_close_outcomes`
allow only those approved operational labels in ordinary reads. Update them when adding a category or close
outcome. Never include customer-specific labels. Re-run `scripts/select_scenario.py` after changing the pack.
Opt into `EVAL_RULE_FLAGS` only for named boolean facts safe to share with evaluation. Other structured values
and free text stay in the original record or authorized evidence. Test new fields with synthetic values in
ordinary and reviewer responses before publishing the pack.

#### `EVIDENCE` (optional)

`EVIDENCE` declares which documents a record needs before the API will resolve it automatically. Each key is a
document type:

```python
EVIDENCE = {
    "repair_estimate": {"label": "Estimate, quote or tow invoice", "fills": ["estimate_amount"],
                        "required_for": ["resolve"], "min_confidence": 0.85},
    "police_report": {"label": "Police report", "fills": ["police_report"], "required_for": ["resolve"],
                      "when": lambda record: record["loss"].get("peril") == "theft"},
}
```

- `fills`: detail fields the document supplies. Their extracted values are copied onto the record (`loss`), so
  `rule_flags` and the checks above see them without changes. For anything more complex, define
  `apply_document(record, entry)` and the API calls it instead.
- `required_for`: actions that need the document. `"resolve"` (automatic resolution) is enforced today.
- `min_confidence`: extracted `fills` values below this confidence block the action, just as a missing document does.
- `when`: optional `callable(record) -> bool`. The document is required only when it returns `True`.

Documents arrive with the record (`evidence` on intake) or later through `POST /{records}/{id}/documents` as
`{"documents": [...]}`. Each document carries `doc_type`, optional `doc_id` (used for de-duplication), `content_type`,
`pages`, `analyzer`, `ref`, `sha256` and `fields` (`{name: {value, confidence, page}}`). That endpoint accepts
documents at any point until the record is closed. It also accepts a multipart upload with `doc_type`, `file`, and
optional `doc_id`, `pages` and JSON-encoded `fields`. Uploaded files are limited to PDF, JPEG or PNG and 10 MiB by
default (`MAX_EVIDENCE_BYTES`); their SHA-256 and private blob reference are stored with the evidence entry. The
reference is not returned in agent context or public record responses. Unknown document types, or documents sent to a
pack without a manifest, get `422`.

The API rejects automatic resolution with `MISSING_EVIDENCE:<doc_type>` or `LOW_CONFIDENCE:<doc_type>.<field>`, and
those reasons are audited like every other rejection. The agent's context gets an `evidence` block listing what
arrived, what is missing and which fields were read with low confidence, but never the `min_confidence` value. The
record detail exposes the same block as `evidence_status`, which the console shows as an evidence strip. Both
views require `read_personal`. Packs without `EVIDENCE` behave exactly as before.

For attached PDF, JPEG and PNG files, the caller needs both `read` and `read_personal`, and the file must belong to
the requested record. The endpoint verifies the stored content type and SHA-256 before returning the file, emits a
`document_read` audit event, and never exposes a storage URL. The console uses this endpoint to display the original
document beside extracted fields; field citations can open the cited PDF page. The local console renders PDF
pages to bounded PNG previews with PDFium rather than depending on a browser PDF plug-in, and displays JPEG/PNG
files as images. Previous/next controls navigate PDFs, download retains the original file, and loading or read
failures appear in the viewer instead of leaving a blank frame. Previews are generated in memory with no-store
headers through the same authenticated, audited document read; they are not saved to Blob Storage.
Agents may also call the bounded,
read-only `read_document` tool: PDFs expose searchable text from up to 10 pages (4,000 characters per page and 20,000
total), while photos are passed to the vision model up to 5 MiB. Scanned-PDF OCR is not provided. Document content is
untrusted input, and the final brief retains only citations to document pages the agent actually read.

#### `DOCUMENTS` (optional)

`DOCUMENTS` controls what happens when evidence arrives after intake:

```python
DOCUMENTS = {"on_arrival": "retriage"}  # or "diary"
```

The default is `diary`: the API still publishes `{EVENT_PREFIX}.DocumentReceived`, but the record waits for its
scheduled follow-up. `retriage` dispatches a fresh agent run only when the record is waiting on information; a
supplement to a routed record is held for human review. Document events carry document IDs, never file bytes or
storage URLs. Duplicate `doc_id`s publish at most one effective re-triage. Documents already attached at intake also
produce arrival events, marked as part of the initial submission so they do not cause a second triage run.

The claims pack derives its manifest from CM-DOC-600.2. Its `s11_glass_unclear_quote` scenario shows the effect: a
$440 windshield claim that would normally resolve automatically goes to a person because the quote was read with
62% confidence.

#### Simulated files

Scenario evidence can carry an optional `file` spec, and the console's simulator turns it into real bytes. Pack
authors write **data, not rendering code**: the scenario-neutral renderer `src/console/documents.py` does the work.
Two kinds are supported:

```python
{"doc_type": "repair_estimate", "fields": {...}, "pages": 2,
 "file": {"kind": "pdf", "issuer": "Northwind Collision Center", "issuer_lines": ["Austin 78701"],
          "title": "Repair estimate", "scan": False,
          "pages": [{"heading": "...", "fields": [["Customer", "..."]],
                     "table": {"columns": ["Description", "Amount"], "rows": [["Bumper", "USD 480.00"]]},
                     "totals": [["Total", "USD 2,350.00"]], "text": ["Paragraph..."]}]}}
{"doc_type": "damage_photos", "fields": {...},
 "file": {"kind": "photos", "asset": "auto-collision.jpg", "count": 3, "taken": "2026-12-11"}}
```

- `pdf` renders a short, plain business document. Its text layer is real, so the agent's `read_document` tool can read
  and cite it. `scan: true` renders the same pages as an image-only, skewed, blurred scan with no text layer. Use it
  when the scenario's extraction confidence is low (Claims `s11` does this). Every page is stamped "SYNTHETIC DEMO
  DOCUMENT". `{record_id}` in any string is replaced with the record's ID.
- `photos` builds a phone-style photo set (a contact sheet of up to 6 crops with date stamps) from one image in the
  pack's optional `console/assets/` folder. Activation copies that folder to `src/console/assets/`. A missing asset
  renders a labelled placeholder instead of failing.

The console declares the document (metadata, extracted fields) in the intake POST, then uploads the rendered file to
the same `doc_id`. The API attaches the file to that entry (`evidence_file_attached` audit event) without publishing a
second `DocumentReceived`. The agent normally starts seconds later, so it sees `has_file: true`. If the upload loses
that race, the agent sees the extracted fields only. A different file for an already-attached `doc_id`, or a mismatched
`doc_type`, gets `409`. Upload failures are logged and never block submission. "Add seeded sample evidence" works the
same way from `CONSOLE["sample_documents"]`.

Packs without `file` specs or `console/assets/` keep metadata-only evidence, which still drives the evidence rules.
Seeded extraction fields and confidence values are synthetic inputs, separate from the agent reading the file. Use
"Upload PDF or photo" (or the multipart API) to attach your own file. The console sends no extracted fields for a
manual upload: it does not run OCR, infer confidence or populate structured loss fields. Keep assets small (≤ 800 px
JPEGs), free of people and readable plates, and clearly synthetic or licensed for redistribution.

**Risk signals come from structured fields, not free text.** The IT pack raises `CREDENTIAL_EXPOSURE` only from
`loss.indicators`, which a mail gateway, EDR or identity provider sets. It never reads the signal from the
description, because an attacker controls that text.

### `console/scenarios.py` and `evals/dataset.jsonl`

`console/scenarios.py` defines `SCENARIOS` (key → label), `BURST_MIX` and
`build(key, *, rng=None) -> {"policies": [...], "history": [...], "claims": [...], "republish": n}` (keys follow
the shared internal envelope). The demo batch runner shuffles and repeats `BURST_MIX`. Supply a mix with at least one
single-record scenario so the runner can reach any requested count without splitting matched pairs. Use the supplied
`random.Random` for reproducible variations that preserve scenario intent and expected routes. With no `rng`, keep
the original fixtures for the console and eval suite. IDs remain unique across batches.
Each scenario can include an optional `icon` emoji displayed beside its title in the console.

Optional `CONSOLE` dict: domain labels for the operator console, which injects them as `window.PACK`. Without it the
console uses neutral labels and the `pack.json` `title`, `agent_name` and `record_noun`. Keys: `title`,
`submitter_label`, `reference_label`, `detail_labels` (envelope `loss` key → label), `mode_labels` (lob → label),
`category_label` (what a lob is called, e.g. "Line of business"), `category_icons` (lob → emoji shown on cards),
`brief_labels`, `closer_label` (the human role that records the final decision), `close_outcomes` (the decisions that
role can record when closing a record, e.g. `["paid", "denied", "withdrawn"]`; the first is the default),
`highlight_routes`, `highlight_lobs`, `approval_hint` and
`sample_documents` (the body of the "uploads missing documents" demo button; omit it to hide the button). Queue
labels come from `rules.QUEUES` via `GET /admin/config`. The console never hard-codes domain words or icons, so a new
pack gets its own vocabulary by editing this dict only. The human's decision, the role and an optional reason are
stored on the record's `resolution` and in the `closed` audit event.

`evals/dataset.jsonl` has one row per scenario, with `expected_routes`, `forbidden_routes`, `expected_flags`,
`must_retrieve` and `should_cite`. It needs at least one `expect_injection_flag` row and one matched pair that shares
a `consistency_group`. Every route must appear in at least one row's `expected_routes`, and every `must_retrieve` or
`should_cite` id must exist in the corpus.

### `agent/knowledge/*.md`

Each file has front matter (`id`, `title`, `owner`, `version`, `effective`, `applies_to`) and one
`## <SECTION-ID> Title` heading per citable passage. Section ids must match `SECTION_ID`. Short, specific sections
retrieve and cite best.

Only **in-force** knowledge is searched (bundled) or indexed (Foundry IQ). Optional lifecycle fields:

| Field | Effect |
|---|---|
| `status` | `draft`, `superseded`, `retired` or `withdrawn` excludes the document |
| `effective` | ISO date; excluded until then, so a new version can be staged ahead of time |
| `expires` | ISO date; excluded from then |
| `supersedes` | `[doc-id, SECTION.ID, ...]` replaced by this document while it is in force |

Every retrieved passage carries a `[doc-id; version X; effective YYYY-MM-DD]` line, so the agent and the human can see
which version of the source of truth was used.

## Wire contract and shared record envelope

The public names vary by pack. Claims uses `/claims`, the `claimId` pointer, `Claims.*` app roles and
`Contoso.Claims.*` event types. IT incidents uses `/incidents`, `incidentId`, `Incidents.*` and
`Contoso.IT.Incidents.*`. Both map onto a shared internal record envelope:

| Envelope field | Claims | IT incident | Loan application (sketch) |
|---|---|---|---|
| `policy_id` (reference entity) | Policy | Service-catalog entry | Product or credit policy |
| `lob` (autonomy mode key) | auto / property | workplace / platform | consumer / small business |
| `claimant` | Policyholder | Reporter | Applicant |
| `loss.date` | Loss date | Detection time | Application date |
| `loss.peril` | glass, collision, water… | password, outage, phishing… | Product type |
| `loss.estimate_amount` | Repair estimate | Business impact (USD) | Amount requested |
| `loss.description` | Narrative (untrusted) | Ticket text (untrusted) | Applicant statement (untrusted) |
| `loss.photos` | Damage photos | Screenshots or logs | Documents |
| `loss.injury` | Bodily injury | Data loss | Adverse-action risk |
| Extra `loss.*` or reference fields | – | `indicators`, `users_affected`, `change_id`, `service_tier` | `kyc_status`, `bureau_score` |

The `wire` object in `pack.json` defines the record/reference routes, record-id field, context keys, intake aliases,
CloudEvent source/type prefix and API roles. For example, the IT pack accepts `service_id`, `reporter` and `incident`
on intake, then normalizes them into the shared internal `policy_id`, `claimant` and `loss` fields. The context
response uses pack-specific record/reference keys, so the agent sees `incident` and `service` rather than
`claim` and `policy`. Extra record fields pass through unchanged for `rule_flags()` to inspect.

The internal shape remains a constraint. If a real system uses a materially different data model or API contract,
adapt it behind a façade or replace `simulator/app.py` with an adapter rather than silently changing the shared
record model; see [composable adoption](../docs/composable-adoption.md#systems-of-record).

**Console coverage:** the console, audit and health pages take their scenario labels from the active pack. A local
smoke run across four packs (every scenario plus a burst) showed no claims wording outside the claims pack. The
architecture page shows the shared L1 logical view from the [architecture guide](../docs/architecture.md); it does
not change when you switch packs.

## Author a new pack

The fastest way: in Copilot or Claude Code, use the **`new-scenario-pack`** skill (`.github/skills/new-scenario-pack/`)
or the `new-scenario-pack` prompt, and describe the business. To do it by hand:

```powershell
Copy-Item -Recurse scenarios/it-incident scenarios/loan-origination   # start from the closest pack
# edit pack.json (including wire), agent/scenario.py, api/rules.py, agent/knowledge/*.md, console/scenarios.py, evals/dataset.jsonl
python -m pytest -q tests/test_scenarios.py                          # contract and swap round trip for every pack
python scripts/select_scenario.py loan-origination; python evals/run_evals.py; python -m pytest -q tests/test_scenarios.py
```

Work in this order:

1. Routes: 4–8 of them, in precedence order, with approval routes marked.
2. Hard rules: decide which are flags and which are limits.
3. Knowledge: citable sections.
4. Demo records: cover every route, plus one injection attempt and one matched pair.
5. Eval rows.
6. The prompt.
