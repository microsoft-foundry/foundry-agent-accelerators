# Personal data and trace access

The sample uses synthetic records. For real data, keep the original in the system of record, grant access
only for the work that needs it, and leave native message capture off. The application drops fields before
they reach ordinary readers or the evaluation service. It does not try to guess whether each piece of text
contains a name or address.

The `Claims.Submit` role is a coarse intake permission; the sample does not verify that a caller owns a
particular record before updating its document-derived fields. Keep document intake behind a trusted backend
and do not grant this role directly to untrusted or cross-tenant callers. Before enabling independent submitters,
add authenticated record ownership checks inside the guarded read/write path and test them with separate principals.

## Where data goes

| Surface | Default and exceptions |
|---|---|
| Intake and system of record | Authorized submitters send the case and may receive their submission back. Records and references can contain names, contact information, addresses, customer and document IDs, amounts, and health or injury information. Store them in the approved system of record. Lists give every caller only an operational summary. |
| Event Grid, Service Bus, dead letters and routine input | Pass an opaque generated case ID and dispatch metadata, not the case, notes, or customer ID. Do not encode a name, account number or other business identifier in the pointer. |
| Agent context, tools, and model requests/responses | The hosted identity reads context using the scenario's `Read` and `ReadPersonal` roles. The selected Foundry model and tools process case text and structured facts, including retrieved policy and related history where needed. This is a business-processing path, not ordinary telemetry. Review the fields each tool and the model actually need before adapting the sample to real data. Keep customer data out of knowledge documents, search queries and tool definitions. |
| App logs and errors | Application-owned diagnostics emit operation names, status/error codes, exception types, timings and correlation IDs. They do not log raw input, result JSON, downstream error bodies or exception messages. HTTP access logging on the deployed API is off. Do not turn on verbose SDK, HTTP or proxy logging without reviewing what it records. |
| Native OpenTelemetry and Foundry | Keep spans, timings, status codes, token counts, route/outcome and opaque correlation IDs. Keep message capture off for custom and LangGraph spans. Agent-to-API calls emit a templated tool span rather than an automatic HTTP span with the concrete URL. Check platform and dependency instrumentation separately when upgrading or changing runtime. |
| Stored evidence, approvals and feedback | The case store keeps original decisions, notes, overrides, and agent/API evidence, including span inputs and outputs. This is an intentional exception for application reviewers; it is separate from native tracing. `ReadPersonal` gates the full content in the API, including on idempotent replays. `Approve` can authorize a decision or feedback without granting access to original text. |
| API, console audit, and JSON download | Without `ReadPersonal`, expose only projected case, reference, decision, event, approval, ticket and span fields. Do not send raw data to the browser and hide it only visually. The console joins native timing/status to API evidence by trace/span ID and uses the same response for JSON download. A hash comparison on restricted evidence verifies only matching metadata, not the hidden payload. |
| Evaluation and optimization | The optional [Foundry replay](evaluation.md#foundry-evaluations-of-recorded-decisions-opt-in-report-only) projects the same fields for the dry run and upload: approved boolean facts, related-record count, recognized section IDs, structured verdicts and opaque correlation fields. It does not upload the original interaction. Live test results and downloaded audit JSON are separate artifacts; don't reuse them as datasets. |

## What is retained and why

- **Drop** subject names and contacts, policy/account/employee identifiers, addresses, exact case dates, health details,
  narrative, prompt/tool content, rationale, citation explanations, arbitrary nested values, and human notes from
  ordinary reads and exports. Keep originals in the protected case store for authorized work. Evaluation rows
  also omit operational amounts and audit actors.
- **Keep** generated case/time/trace correlation, controlled categories, routes, recognized citation IDs, numeric
  metrics, business estimates or payouts needed by the operator console, and authenticated operator identity where
  needed for accountability. These are still potentially sensitive and linkable. Neither the summary nor the
  evaluation rows are anonymous. A pack can mark an otherwise permitted detail sensitive; remove or bucket amounts
  during adaptation if exact values are not needed. Use opaque identifiers instead of hashing names or contact fields.
- **Fail closed.** An unknown field, unapproved label, or mismatched value type is not substituted with the original.
  If an API request fails while building a view, it returns a sanitized error. If a judge row cannot be projected,
  skip it with a safe diagnostic; route checks can still use a saved verdict. There is no recognizer or remote
  detector required on the default path.

Field projection is deterministic and doesn't add detection calls, models, or credentials. It does not detect
personal details in the original content retained for authorized use. If a future workflow needs redacted free
text rather than omitting it, compare these options before expanding the policy:

| Option | Coverage and tradeoff |
|---|---|
| [Foundry guardrails](https://learn.microsoft.com/azure/foundry/guardrails/guardrails-overview) / [Azure AI Language PII detection](https://learn.microsoft.com/azure/ai-services/language-service/personally-identifiable-information/overview) | A supported model guardrail can filter model traffic; a separate PII detection call can recognize entities in the text it receives. Neither is a sanitizer for local exceptions, decision storage, arbitrary SDK span attributes or exports. Verify availability on the exact hosted-agent/model path and language. A separate service adds a data transfer, service cost and latency; approve its boundary before sending raw data. |
| [Presidio](https://microsoft.github.io/presidio/) | Can run inside the trust boundary, with generic recognizers and pack-specific rules for identifiers. It requires language models/rules and deployment and tuning work. It can miss domain identifiers or unusual text and wrongly remove useful content. It must run at each boundary that exports free text, not only on the model answer. |
| [Protected trace table](#optional-native-content-capture) | Restricts reading routed native content. It does not redact it or protect other copies. |

No detector accuracy, language coverage, throughput or latency is claimed here. Before enabling one, measure
false negatives and false positives by entity type and language with synthetic pack examples, including domain
IDs, nested attributes, and malformed text. Measure added latency under representative load, review licensing
and operating cost, and inject outages. The failure case must drop text and keep only safe metadata.

## Optional native content capture

Leave `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` off. For a time-bounded diagnostic with synthetic data in
an isolated deployment only, use the [agent setting](options.md#agent-srcagent-set-in-azureyaml-environmentvariables).
Record the owner, reason, environment and end time, use the shortest retention and access period allowed, and
turn it off and redeploy after the exercise. The default Bicep and Terraform deployments do not opt in or grant
privileged read roles. Before enabling any diagnostics, follow [Foundry's current migration and preview guidance](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/traces-sensitive-content):

1. Select the subscription, connected Application Insights resource and its Log Analytics workspace. Check
   both routing flags; do not register a flag just because it isn't registered:

   ```powershell
   az feature show --namespace Microsoft.Insights --name protectGenAISensitiveData --query properties.state -o tsv
   az feature show --namespace Microsoft.Insights --name optOutProtectGenAISensitiveData --query properties.state -o tsv
   az rest --method get --url "https://management.azure.com$workspaceResourceId/tables/AppGenAIContent?api-version=2025-02-01" --query "properties.{Protection:protectionLevel,RetentionDays:retentionInDays}"
   ```

   Set `$workspaceResourceId` to the linked workspace ARM resource ID. An absent protection value is not
   evidence of protection. Microsoft documents a migration starting September 30, 2026, and an opt-out ending
   September 30, 2027. Verify routing using newly ingested synthetic data; flags alone don't prove it.
2. In the workspace, go to **Settings > Tables > AppGenAIContent > Manage table** and set **Protection level**
   to **Protected**. Recheck it using the portal or the read above. Use the
   [Azure Monitor protection guide](https://learn.microsoft.com/en-us/azure/azure-monitor/logs/protected-tables-configure)
   for required permissions, inherited grants, and narrower ABAC conditions.
3. Grant **Privileged Monitoring Data Reader** to authorized reviewers at the **Application Insights resource**
   for Foundry/resource-centric access. Grant it at **workspace** scope only if they need direct workspace queries.
   Prefer eligible time-limited access (PIM) where available. Do not give this role or an equivalent custom/inherited
   grant to the dashboard, API, ordinary readers or the agent for ingestion.
4. Verify with the two identities below. Recognized sensitive `gen_ai.*` attributes should be stored in
   `AppGenAIContent` and only pointers should remain in ordinary tables for new data under dedicated routing.
   Never look up those pointers in the ordinary dashboard/export. Preview access control does not cover arbitrary
   custom attributes, stored evidence, exceptions, application logs or downloads.

## Verify with two identities

Deploy the branch to an isolated test environment with only synthetic data. Give both test identities an
ordinary monitoring reader role for the views they will use. Make one an API `Read` user (optionally also
`Approve`) and the other an API `Read` + `ReadPersonal` reviewer. Verify `/whoami` before each run. Keep
production authorization enabled; `AUTH_DISABLED=1` doesn't test access. For the local console use separate Azure
CLI profiles (`AZURE_CONFIG_DIR`) and start each process with a different `PORT`. Two tabs hitting the same
console do not test two identities: both inherit that process's CLI sign-in. A deployed console must enforce
authorization per caller rather than share a privileged proxy identity.

1. Submit a synthetic case with a unique marker in fields such as name, contact info, a nested detail and the
   narrative; add it to a review note. Record the generated case ID, trace ID and run window. Verify business
   routing and approval still work. Use a fresh case for each capture mode to avoid confusing historic data.
2. Test both identities against the list, detail, context, audit, trace, approval and ticket reads. Open the case
   in the console; inspect the audit network response and download JSON. Search the saved responses and downloads
   for the marker. The reader should have routes, known citations, timings, token counts and trace correlation but
   no marker, even in nested fields. The reviewer should see the original evidence and be able to check its hash
   when the matching native span ingests. If the first identity has `Approve`, verify that its decision and
   feedback work without responses echoing notes. Do not grant extra access to make the test pass.
3. With native capture off, verify both personas can see operational telemetry by trace ID in Foundry and
   Application Insights. Search telemetry for the synthetic marker (ordinary trace tables, exception messages,
   platform/Container Apps logs and custom attributes). Neither should find native message payloads. Run a
   Foundry evaluation `--dry-run` from synthetic live results and inspect the would-be rows for the same marker.
4. If opting into native content in the isolated environment, add the privileged monitoring grant to the second
   identity at Application Insights scope only. Run another synthetic case. In Foundry **Tracing** and Application
   Insights, both identities should see operational spans, but only the privileged identity should see raw content.
   Check the linked workspace separately using `AppGenAIContent | where TraceId == "<test trace id>" | count`.
   A standard workspace reader should get no matching rows or be denied; the resource-scoped privileged grant does
   not confer workspace-centric access. If workspace access is needed, grant it explicitly and confirm only the
   workspace-privileged reviewer gets matching rows. A zero count for both is not proof of successful protection:
   confirm that test content was actually ingested. Remove temporary grants and turn capture off after the check.

## Retention, exports and historical content

Set an owner, approved lifetime and deletion procedure for each copy. The sample provisions 30-day workspace
retention; table overrides and total retention can differ. Review the actual App Insights workspace, its
`AppGenAIContent` and ordinary telemetry tables, and any downstream archive or export. The simulator does not
automatically age out case, idempotency, approval, ticket, or evidence rows. For real use, implement retention
and subject deletion in the system of record, including backups per policy, linked evidence, and review notes.
Configure queue and dead-letter expiry separately. Keep downloads, local `results/`, submitted evaluations and
optimizer datasets in approved storage with access and expiry controls. Revoking a role does not recall a
download. Do not attach real evidence to a GitHub issue.

Changing capture or table protection is **not retroactive cleanup**. Inventory earlier ingestion windows, ordinary
tables/logs, case and evidence stores, and exports. Restrict access and stop further capture first. Under the
organization's incident, privacy and retention process, decide which data to delete, purge, expire or preserve
under hold, and verify the result with both identities. Do not enable a preview flag or delete content as a
substitute for that review.

For future trace harvesting or optimization, prefer recreating synthetic cases that retain just the routing facts.
Directly creating a dataset from portal traces bypasses this repository's projection. Keep it off for real records
unless a separately reviewed process projects inputs and human labels before persistence or upload and drops any
row it cannot safely transform.
