# Contributing

Contributions are welcome: bug fixes, new scenario packs, IaC improvements, docs.

## Setup

Use Python 3.11 or later.

```powershell
python -m venv .venv; .venv\Scripts\Activate.ps1      # or: source .venv/bin/activate
pip install -r requirements-dev.txt
```

Or open the repo in the dev container (`.devcontainer/`), which has Python, azd, az, Bicep and Terraform.

## Before you open a pull request

```powershell
python -m pytest -q tests                  # unit, invariant and example-pack tests
python evals/run_evals.py                  # offline eval gate
az bicep build --file infra/bicep/main.bicep --stdout > $null
terraform -chdir=infra/terraform fmt -check
terraform -chdir=infra/terraform init -backend=false; terraform -chdir=infra/terraform validate
```

CI ([`event-driven-ci.yml`](../../.github/workflows/event-driven-ci.yml) at the repository root) runs the same checks,
including tests and offline evals on Python 3.11 and 3.14.

## Rules

- **Keep Bicep and Terraform in parity.** Every change to resources, roles, outputs or parameters goes into both flavors.
  `tests/test_repo_invariants.py` enforces outputs and parameters.
- **Document every setting** in `docs/options.md` (enforced by a test).
- **Keep the invariants** in [AGENTS.md](AGENTS.md#invariants-never-break-these). In particular, business rules stay server-side,
  and the agent identity never gets approve or admin roles.
- **Add an eval case** for every new route, rule or bug fix (`.github/prompts/add-eval-case.prompt.md`).
- **New scenario packs** go under `scenarios/<name>/` with a README (contract: `scenarios/README.md`), and must pass
  `tests/test_scenarios.py` and the offline eval gate when activated with `python scripts/select_scenario.py <name>`.
- Use synthetic data only. Never commit secrets, real customer data, `.azure/` or Terraform state.

AI coding agents are welcome contributors. `AGENTS.md` is their guide, and the same rules apply.

## Code of conduct

This project follows the [Microsoft Open Source Code of Conduct](CODE_OF_CONDUCT.md).
