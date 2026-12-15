# Copilot instructions

This repo is a Microsoft Foundry solution accelerator (event-driven agent). Read and follow
[AGENTS.md](../AGENTS.md) for the repo map, verified commands, invariants and gotchas.

Key rules:

- Scenario-specific code lives in **scenario packs** under `scenarios/<pack>/` (contract: `scenarios/README.md`).
  `scripts/select_scenario.py` copies the active pack into `src/agent/scenario.py`, `src/agent/knowledge/`,
  `src/api/rules.py`, `src/console/scenarios.py` and `evals/dataset.jsonl`. Edit the pack, not the copies. Prefer
  changing packs over the runtime (`src/agent/main.py`).
- Business limits and approvals are enforced in `src/api/rules.py`, never only in the prompt.
- Any infrastructure change must be made in **both** `infra/bicep` and `infra/terraform`; every new azd
  setting needs a row in `docs/options.md`.
- Use managed identity and Entra auth; never add keys or secrets.
- Validate with `python -m pytest -q tests` and `python evals/run_evals.py` (both offline, a few seconds).
- Task recipes: `.github/prompts/*.prompt.md`. Skills for bigger jobs: `.github/skills/*/SKILL.md`.
