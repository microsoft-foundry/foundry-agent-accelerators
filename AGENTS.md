# AGENTS.md — guide for AI coding agents

This repository is a catalog of Microsoft Foundry agent accelerators. Each accelerator is self-contained under
`accelerators/<name>/` with its own `AGENTS.md`, `azure.yaml`, tests and docs. Before changing an accelerator, read its
guide and run its commands from its folder.

| Path | What |
|---|---|
| [accelerators/event-driven/](accelerators/event-driven/AGENTS.md) | Event-driven agent accelerator: read its `AGENTS.md` first |
| `.claude/skills/<accelerator>-*` | Task skills for each accelerator (GitHub Copilot and Claude Code both load this folder) |
| `site/`, `schema/` | Catalog site and the `accelerator.yaml` schema |
| `.github/workflows/<accelerator>-*.yml` | Per-accelerator CI; `pages.yml` builds the catalog site |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Pull request process and per-accelerator checks |

Keep changes inside one accelerator unless the work is shared catalog work. Never commit secrets, real customer data,
`.azure/` or Terraform state.
