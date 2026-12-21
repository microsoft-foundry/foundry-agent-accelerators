---
name: event-driven-bring-your-own-knowledge
description: Ground the agent on a customer's own policy, runbook or guideline content - markdown, PDFs/Word converted to sections, or an existing Azure AI Search index / Foundry IQ knowledge base. Use when the user asks to change, import or point at knowledge.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

# Bring your own knowledge

Retrieval is `GROUNDING_MODE` = `bundled` (BM25 over `src/agent/knowledge/*.md`) or `foundry-iq` (a Foundry IQ
knowledge base on Azure AI Search). Citations are validated against `SECTION_ID` in the active pack's `scenario.py`,
so **every chunk needs a citable section id**.

## Documents → pack corpus (recommended to start)

1. Convert each source document to `scenarios/<pack>/agent/knowledge/<ID>-<slug>.md` with front matter (`id`, `title`,
   `owner`, `version`, `effective`, `applies_to`). Add one `## <ID>.<n> Title` per passage of about 50-250 words.
2. Keep only the current source of truth retrievable with the optional lifecycle fields: `status: draft|superseded|
   retired|withdrawn` (excluded), `effective` (excluded until that date, so a new version can be staged), `expires`
   (excluded from that date) and `supersedes: [OLD-DOC, OLD.SECTION]` (replaced while this document is in force).
   Bundled retrieval and the Foundry IQ upload apply the same rules, and every passage carries a
   `[doc-id; version; effective]` line the agent and reviewer can see.
3. Make sure `SECTION_ID` matches the ids and that `policy_queries()` returns queries that hit them.
4. Add `must_retrieve` / `should_cite` rows to `scenarios/<pack>/evals/dataset.jsonl`.
5. Run `python scripts/select_scenario.py <pack>; python evals/run_evals.py`. `retrieval_recall` must stay 1.00.
6. With `foundry-iq`, `scripts/hooks/postprovision.py` uploads the in-force corpus and prunes stale, superseded and
   expired sections. Re-run it when a staged document's `effective` date passes.

Facts that change per record or per day (certifications held, prices, entitlements) are system-of-record data, not
knowledge: expose them through `rules.rule_flags()` and, if the brief must not contradict them, `rules.brief_check()`.

## An existing search index or knowledge base

1. Create or reuse a Foundry IQ knowledge base over the customer's index (or SharePoint, OneLake or blob sources).
2. `azd env set GROUNDING_MODE foundry-iq`, then `azd provision` (the postprovision hook builds the knowledge base and the knowledge toolbox and sets `TOOLBOX_ENDPOINT` and `KB_MCP_URL`). To use your own knowledge base, point `KB_MCP_URL` (or `TOOLBOX_ENDPOINT`) at it. Grant the
   agent identity read access to the knowledge base and search.
3. Ensure each chunk's content starts with or contains its section id. If it doesn't, add an id field to the index
   and adapt the result mapping in `retrieve_foundry_iq()` in `src/agent/main.py`. An external index is not filtered
   by the lifecycle fields above; keep only in-force content in it (or filter on its own status/effective fields).
4. Run the live evals (`python evals/run_evals.py --live`). Citation groundedness and coverage show whether it works.

Keep `GROUNDING_FALLBACK_BUNDLED=1` during rollout so an empty or failed search falls back to the bundled corpus
instead of an ungrounded triage.
