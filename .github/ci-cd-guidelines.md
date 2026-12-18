# CI/CD guidelines for accelerators

- **Put workflows at the repo root.** GitHub Actions reads `.github/workflows/`, not workflow folders inside accelerators. Name workflows `<accelerator>-ci.yml` and `<accelerator>-deploy.yml`, and run commands from `accelerators/<accelerator>/`. Path filters and action inputs such as artifact paths are relative to the repo root, not the working directory.
- **Run CI only where it matters.** Check changes to the accelerator, its workflow, and any shared code it depends on. If a check is required for merging, keep the workflow running on every pull request and skip the unneeded work inside it. Keep required check names stable; skip the steps rather than the whole job when the name comes from a matrix. Run the checks if the changed files can't be determined.
- **Deploy separately.** Limit automatic deployments to `main` and to changes that affect that accelerator's deployment. Exclude docs-only changes and allow manual runs. Keep deployment off until the accelerator has an approved GitHub environment with its own Azure settings, federated identity (OIDC), and any required approvals. Serialize deployments to the same environment.
- **Verify both paths.** Check that a relevant pull request runs the full CI and that an unrelated one skips the work without leaving required checks pending. Verify that unrelated and docs-only changes don't match deploy triggers. Run a smoke check after deployment.

See [Event Driven CI](workflows/event-driven-ci.yml) and [Event Driven deploy](workflows/event-driven-deploy.yml) for examples.
