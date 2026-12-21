---
name: event-driven-switch-iac
description: Switch the event-driven agent accelerator's infrastructure as code between Bicep and Terraform. Use when the user prefers Terraform or wants to return to Bicep.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

Switch this repo's infrastructure provider.

1. `python scripts/select_iac.py terraform` (or `bicep`). It rewrites only the `infra:` block of azure.yaml.
2. For Terraform: Terraform >= 1.9 must be on PATH. Validate with
   `terraform -chdir=infra/terraform init -backend=false` and `terraform -chdir=infra/terraform validate`.
   For shared environments, add a remote `backend "azurerm"` block to infra/terraform/providers.tf.
3. Use a **new** azd environment (`azd env new <name>`) rather than switching an already-provisioned one; the two
   flavors don't share state.
4. Run `azd up`. The outputs and settings are identical, so the hooks, agent and console work unchanged.

If the user asks to change infrastructure, make the change in BOTH infra/bicep and infra/terraform and run
`python -m pytest -q tests` (test_repo_invariants checks setting and output parity).