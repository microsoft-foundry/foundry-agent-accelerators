# Contributing

Contributions are welcome: bug fixes, new scenario packs, IaC improvements, docs.

## Pull requests

- Work on a feature branch and open a pull request against `main`. A code owner must approve, and the required
  checks must pass on an up-to-date branch.
- Most contributions require you to agree to a
  [Contributor License Agreement](https://cla.opensource.microsoft.com). A CLA bot comments on your first pull request.
- Keep each change inside one accelerator's folder (`accelerators/<name>/`) unless it is shared catalog work
  (`site/`, `schema/`, `.github/`).
- Report vulnerabilities through [SECURITY.md](SECURITY.md), not in public issues.

## Event-driven accelerator

Run these commands from `accelerators/event-driven`. Its [AGENTS.md](accelerators/event-driven/AGENTS.md) has the
repo map, invariants and gotchas.

### Setup

Use Python 3.11 or later.

```powershell
cd accelerators/event-driven
python -m venv .venv; .venv\Scripts\Activate.ps1      # or: source .venv/bin/activate
pip install -r requirements-dev.txt
```

Or open the [event-driven dev container](.devcontainer/event-driven/devcontainer.json), which has Python, azd, az,
Bicep and Terraform.

### Before you open a pull request

```powershell
python -m pytest -q tests                  # unit, invariant and example-pack tests
python evals/run_evals.py                  # offline eval gate
az bicep build --file infra/bicep/main.bicep --stdout > $null
terraform -chdir=infra/terraform fmt -check
terraform -chdir=infra/terraform init -backend=false; terraform -chdir=infra/terraform validate
```

The [event-driven CI workflow](.github/workflows/event-driven-ci.yml) runs the same checks, including tests and
offline evals on Python 3.11 and 3.14.

### Rules

- **Keep Bicep and Terraform in parity.** Every change to resources, roles, outputs or parameters goes into both flavors.
  `tests/test_repo_invariants.py` enforces outputs and parameters.
- **Document every setting** in `docs/options.md` (enforced by a test).
- **Keep the invariants** in [AGENTS.md](accelerators/event-driven/AGENTS.md#invariants-never-break-these). In particular, business rules stay server-side,
  and the agent identity never gets approve or admin roles.
- **Add an eval case** for every new route, rule or bug fix (`event-driven-add-eval-case` skill in `.claude/skills/`).
- **New scenario packs** go under `scenarios/<name>/` with a README (contract: `scenarios/README.md`), and must pass
  `tests/test_scenarios.py` and the offline eval gate when activated with `python scripts/select_scenario.py <name>`.
- Use synthetic data only. Never commit secrets, real customer data, `.azure/` or Terraform state.

AI coding agents are welcome contributors. [AGENTS.md](AGENTS.md) routes them to each accelerator's guide, and the
same rules apply.

## Code of conduct

This project follows the [Microsoft Open Source Code of Conduct](CODE_OF_CONDUCT.md).
