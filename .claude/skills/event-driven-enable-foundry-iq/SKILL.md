---
name: event-driven-enable-foundry-iq
description: Turn on Foundry IQ knowledge base grounding (Azure AI Search) for the event-driven agent accelerator. Use when the user wants managed retrieval instead of the bundled keyword search.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

Switch grounding from the bundled keyword search to a Foundry IQ knowledge base on Azure AI Search.

1. `azd env set GROUNDING_MODE foundry-iq` (optionally `azd env set SEARCH_SKU standard`; set `SEARCH_LOCATION`
   if the main region has no Search capacity).
2. `azd provision`: deploys Azure AI Search with a managed identity and a Foundry connection. The
   postprovision hook (scripts/hooks/postprovision.py) then builds the index, knowledge source and knowledge
   base from src/agent/knowledge/*.md, runs a retrieval smoke test, and creates the knowledge toolbox
   `tb-<agent>-knowledge` over the `kb-<knowledge base>` connection (sets TOOLBOX_ENDPOINT).
3. `azd deploy triage-agent`: the agent gets TOOLBOX_ENDPOINT (primary) and KB_MCP_URL (direct fallback); the
   postdeploy hook bootstraps Search Index Data Reader for its identity (deterministic name); the next
   `azd provision` declares the same assignment in IaC.
4. Verify: `python evals/run_evals.py --live --tier smoke`; in the console Audit page the decision record shows
   `knowledge.grounding_mode = foundry-iq`, `knowledge.via = toolbox`, and no ungrounded citations.

After editing knowledge files later, re-run `python scripts/hooks/postprovision.py` to re-index (idempotent).
Bundled retrieval stays as the fallback (GROUNDING_FALLBACK_BUNDLED=1). Costs: docs/cost.md.