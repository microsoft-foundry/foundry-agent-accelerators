---
name: event-driven-swap-model
description: Swap the model the event-driven agent accelerator's triage agent calls. Use when the user wants a different model, model version or capacity.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

Change the model the triage agent calls.

1. Confirm the model supports tool calling and structured outputs (JSON schema) through the Azure Foundry Responses API, and is available in the environment's region
   with quota: `az cognitiveservices model list -l <region>` and the Foundry portal quota page.
2. `azd env set AZURE_AI_MODEL_NAME <model>`, `azd env set AZURE_AI_MODEL_VERSION <version>`, and if needed
   `AZURE_AI_MODEL_SKU` (GlobalStandard | DataZoneStandard | Standard) and `AZURE_AI_MODEL_CAPACITY` (K TPM).
   The deployment name equals the model name, and it flows to the agent as MODEL_DEPLOYMENT_NAME.
3. Update the defaults only if the user wants a new default for everyone: infra/bicep/main.parameters.json,
   infra/terraform/main.tfvars.json and variables.tf, docs/options.md, and the price constants at the top of
   src/console/health_queries.py (cost per record on the health page).
4. `azd provision` then `azd deploy triage-agent`.
5. Compare quality before/after: run `python evals/run_evals.py --live` on both and report route accuracy,
   forbidden-route rate, required tool-use evidence and citation metrics. Bump PROMPT_VERSION in the active pack's
   `agent/scenario.py` if you also
   change the prompt.