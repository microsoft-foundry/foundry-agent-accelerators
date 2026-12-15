# CLAUDE.md

Follow [AGENTS.md](AGENTS.md): repo map, verified commands, invariants and gotchas for this repo.
Task recipes are in `.claude/commands/` (use them as slash commands); skills for bigger jobs are in `.claude/skills/`.
Scenario-specific changes go in `scenarios/<pack>/` (see `scenarios/README.md`), never in the copies under `src/`.
Before finishing any change run:

```
python -m pytest -q tests
python evals/run_evals.py
```
