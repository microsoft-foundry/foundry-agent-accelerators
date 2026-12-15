# Pre-public security assessment

| | |
|---|---|
| **Repository** | `coreai-microsoft/foundry-event-driven-agent-accelerator` (internal → public) |
| **Baseline** | `main` @ `26dc239` |
| **Remediation** | #14 (`f4a896e`), #18 (CodeQL alert #1) |
| **Tracking issue** | #13 — Complete thorough security review before going public with repo |
| **Prepared by** | Repository maintainers, with AI-assisted review (GitHub Copilot) |
| **Status** | Code and content remediation complete. **Repo-admin settings and the history decision (§6) are pending.** |

## 1. Summary

The repository is a reference solution accelerator. It contains no production credentials and serves no live customer traffic. This review covered the source code, infrastructure-as-code (Bicep and Terraform), CI/CD workflows, dependencies, container images, documentation, media assets, git history, and GitHub repository settings.

**Result:** the review found **no Critical or High findings** and **no secrets** in the working tree or in git history. It found one **Medium** finding and several **Low** or informational findings.

- Every code, supply-chain, and content finding is fixed in this change.
- Three infrastructure defaults were reviewed and accepted by design. Their rationale is documented in §5.

Two items remain open before the visibility flip:

1. **Repository settings that need an admin.** These are branch protection, secret scanning with push protection, Dependabot alerts, private vulnerability reporting, and Actions defaults. Exact commands are in §6.
2. **A history decision.** One internal engineering note exists only in the import commit (`82c7828`) and in PR #1. It is low sensitivity. Options are in §6.3.

| Severity | Found | Fixed | Accepted / documented |
|---|---|---|---|
| 🔴 Critical | 0 | – | – |
| 🟠 High | 0 | – | – |
| 🟡 Medium | 1 | 1 | 0 |
| ⚪ Low | 6 | 4 | 2 |
| Informational / hygiene | 7 | 5 | 2 |

## 2. Scope and method

| Area | Method |
|---|---|
| Application code (`src/api`, `src/agent`, `src/console`, `scripts`, `scenarios`) | Automated security-review agent pass, then manual review of each trust boundary: HTTP handlers, auth, SQL, subprocess calls, HTML rendering, and proxying |
| Infrastructure (`infra/bicep`, `infra/terraform`) | Manual review of network exposure, identity and RBAC scope, local auth, egress rules, and public-access flags; `az bicep build` |
| CI/CD (`.github/workflows`) | Review of triggers, `permissions:`, OIDC usage, third-party action pinning, and untrusted input in `run:` steps |
| Dependencies | `pip-audit` against `requirements-dev.txt` and the `src/api`, `src/agent`, and `src/console` requirements files |
| Containers and dev environment | Dockerfile base image and user; devcontainer features |
| Secrets | Regex sweep of the working tree **and the full `git log -p --all`** for cloud keys, private keys, GitHub tokens, Azure connection strings, SAS tokens, JWTs, OpenAI keys, and instrumentation keys. Every GUID was reconciled against public Azure role-definition IDs. |
| Internal and personal identifiers | Tree and history sweep for aliases, internal hostnames, live endpoints, ICM references, and lab resource names |
| Media (`docs/media/*.png`, `*.gif`) | OCR (Windows.Media.Ocr) over **every frame** of every image and animation, looking for resource names, endpoints, tenant IDs, and e-mail addresses |
| GitHub settings | `gh api` audit of the repo, branch protection, security-and-analysis settings, code-scanning alerts, and Pages |
| Runtime | Ran the console live and in a browser to exercise the CSRF and host guard and the XSS payloads |

## 3. Findings

| # | Severity | Area | Finding | Status |
|---|---|---|---|---|
| F1 | 🟡 Medium | `src/console/server.py` | The local operator console accepted state-changing requests from any origin and any `Host` value. A malicious web page open in the operator's browser could use **CSRF** or **DNS rebinding** to call admin endpoints (reset, apply scenario, approvals) through the console's proxy, and that proxy runs with the operator's Azure credentials. | ✅ Fixed |
| F2 | ⚪ Low | `src/console/static/*.html`, `src/api/simulator/models.py` | **Stored and DOM XSS.** Some API fields (priority, kind, IDs) were inserted into `innerHTML` and inline `onclick` handlers without full escaping. The audit page also inserted a `?record=` query value into the page. Tracked as **CodeQL alert #1**. | ✅ Fixed |
| F3 | ⚪ Low | `infra/*/search*` | Azure AI Search keeps `publicNetworkAccess: Enabled`. | ☑️ Accepted (§5) |
| F4 | ⚪ Low | `infra/*/network*` | The agent egress allowlist uses the wildcards `*.applicationinsights.azure.com` and `*.monitor.azure.com`. | ☑️ Accepted (§5) |
| F5 | Info | IaC default | The default deployment mode puts the API on a public endpoint. | ☑️ Documented (§5) |
| F6 | ⚪ Low | `.github/workflows/*` | Third-party actions were referenced by mutable tags such as `@v4`, and the azd extensions were not pinned. | ✅ Fixed |
| F7 | ⚪ Low | dependencies, `src/api/Dockerfile` | `starlette` versions below 1.x, pulled in through FastAPI, had **14 published advisories**. The base image used a mutable tag. | ✅ Fixed (partly; see §7) |
| F8 | Info | IaC | The Container App's first provision uses the public placeholder `mcr.microsoft.com/k8se/quickstart:latest` until `azd deploy` runs. | ☑️ Accepted (§5) |
| F9 | Info | `scenarios/*` | Scenario agent names contained a personal alias, for example `markroy-ap-invoice`. | ✅ Fixed |
| F10 | Info | `docs/engineering-notes/` | An internal engineering investigation note named lab resources and internal escalation paths. | ✅ Removed from tree (for history, see §6.3) |
| F11 | Info | `docs/media/health-dashboard.png` | A screenshot showed a real Application Insights resource name. | ✅ Redacted |
| F12 | Info | `.github/compliance`, `.github/acl` | Start Right governance files list aliases and policy metadata. | ☑️ OK to publish (standard for Microsoft OSS) |
| F13 | Info | `SECURITY.md` | The file did not use the standard Microsoft security policy. | ✅ Replaced |
| F14 | Info | `.github/` | The repo had no `CODEOWNERS` and no Dependabot configuration. | ✅ Added |

### Verified OK (no change needed)

- **SQL:** all SQLite access uses parameterized queries. No SQL is built from strings.
- **Subprocess:** no call uses `shell=True`; commands are passed as argument lists.
- **API authentication and authorization (`src/api/core/auth.py`):**
  - Entra ID JWTs are validated for issuer, audience, and expiry.
  - Admin routes and agent routes are separated by role.
  - Setting `AUTH_DISABLED=1` raises an error at startup when running in Azure Container Apps.
- **Local auth:** `disableLocalAuth: true` is set on Foundry, AI Search, Service Bus, Event Grid, Log Analytics, and App Insights. All services use managed identities, and the repo contains no keys or connection strings.
- **RBAC:** role assignments use least privilege and are scoped to the individual resource. For example, AcrPull is granted on the registry and Search Index Data Reader on the search service.
- **Workflows:**
  - Every workflow declares a top-level `permissions:` block.
  - Azure sign-in uses OIDC federation through `azure/login`, not stored secrets.
  - No workflow uses `pull_request_target`.
  - No untrusted `github.event.*` input reaches a `run:` step.
- **`.gitignore`** covers `.azure/`, `.env`, and Terraform state. The committed `infra/terraform/main.tfvars.json` contains only azd variable placeholders, no secret values.

## 4. Changes made

### 4.1 Console CSRF and DNS rebinding (F1)

- **Host allowlist** (`src/console/server.py`): a request is accepted only when its `Host` is `localhost`, `127.0.0.1`, or `[::1]`, or a host listed in the opt-in `CONSOLE_ALLOWED_HOSTS` variable. This defeats DNS rebinding.
- **Same-origin guard for state changes** (`request_rejection()` and the `same_origin_only` middleware). Every non-GET request must meet all of these conditions, or it gets a **403**:
  - It carries the custom header `x-console-request: 1`. A cross-origin page cannot send this header without a CORS preflight, and the console never grants one.
  - If `Sec-Fetch-Site` is present, it is `same-origin` or `none`.
  - If `Origin` is present, it names an allowed host. `Origin: null` is rejected.
- **Proxy path hardening:** proxied paths that contain `..` segments or `://` get a 400 and are never forwarded upstream.
- **Clients updated:** the console's `j()` fetch helper (`index.html`) and `scripts/record_audit.py` now send the header.
- **Tests:** the new `tests/test_console_guard.py` has 13 cases:
  - Rejections: bad host, rebound host, missing header, cross-site request, foreign origin, and null origin.
  - Allowed paths: loopback, IPv6 loopback, same-origin browser, and a non-browser script.
  - A rejected admin call is asserted to **never reach** the upstream API.
  - Encoded traversal and absolute-URL proxy paths are asserted to be refused before any upstream call.
- **Docs:** added a "Local operator console" section to `docs/security.md`, and documented `CONSOLE_ALLOWED_HOSTS` in `docs/options.md`.

### 4.2 XSS and CodeQL alert #1 (F2)

- **Output encoding** (`index.html`, `audit.html`, `health.html`): `esc()` now also escapes `'`. Every field that comes from the API passes through `esc()` before it is rendered into HTML.
- **Identifier contexts:**
  - A new `sid()` helper accepts only values matching `^[A-Za-z0-9_-]{1,64}$` and returns an empty string for anything else.
  - All IDs used in inline handlers and URLs go through `sid()`. HTML-escaped quotes are decoded again inside attribute JavaScript, so `esc()` alone is not enough there.
  - The audit page's `?record=` value passes through `sid()` and then `encodeURIComponent` before it reaches `fetch` or `history.replaceState`.
- **Input validation at the source** (`src/api/simulator/models.py`):
  - `TicketIn.priority` is now `Literal["P1","P2","P3","P4"]`.
  - A new constrained type, `Kind` (`^[a-z][a-z0-9_]{0,63}$`), is used for `ApprovalReqIn.kind` and `AgentEventIn.kind`.
  - Together these stop markup from being stored in fields that the console renders as labels.
- **Tests:** `test_console_rendered_labels_reject_markup` in `tests/test_api_enforcement.py` asserts a 422 response when tickets, approval requests, or agent events contain markup.

### 4.3 Supply chain (F6, F7, F14)

| Change | Files |
|---|---|
| FastAPI pinned to `==0.162.5` and `starlette>=1.3.1` required, which resolves all 14 Starlette advisories. `pip-audit` is now **clean on all four manifests**. | `src/api/requirements.txt`, `src/console/requirements.txt`, `requirements-dev.txt` |
| Every third-party action pinned to a full commit SHA, with a `# vN` comment so Dependabot can update it. Covers `actions/checkout`, `actions/setup-python`, `hashicorp/setup-terraform`, `Azure/setup-azd`, `azure/login`, and `actions/upload-artifact`. | `.github/workflows/ci.yml`, `.github/workflows/deploy.yml` |
| azd extensions pinned to the versions tested end-to-end: `azure.ai.agents 1.3.1` and `azure.ai.routines 1.0.0`. | `.github/workflows/deploy.yml`, `.devcontainer/devcontainer.json` |
| Base image pinned by digest: `python:3.12-slim@sha256:5b5fe805…6ec15016`. | `src/api/Dockerfile` |
| Devcontainer azd feature corrected to `ghcr.io/azure/azure-dev/azd:0` with `version: 1.40.2`. The `:1` tag does not exist. | `.devcontainer/devcontainer.json` |
| **Dependabot** configured for `github-actions`, `pip` (root, api, agent, console), `docker`, `terraform`, and `devcontainers`. Updates run weekly and are grouped. | `.github/dependabot.yml` (new) |
| **CODEOWNERS** added. The default owners are the six maintainers. Changes to `src/api/core/auth.py`, `infra/`, `.github/workflows/`, and `.github/acl/` need review from one of the two security owners. | `.github/CODEOWNERS` (new) |
| **SECURITY.md** replaced with the standard Microsoft policy, which sends reports to MSRC rather than public issues. It links to `docs/security.md` and to this report. | `SECURITY.md` |

### 4.4 Content and identifier hygiene (F9–F11)

- Removed the personal alias from the scenario agent names: `ap-invoice`, `incident-triage`, `retail-returns`, and `rfp-response`. Updated each `pack.json`, `agent/scenario.py`, and README to match.
- Deleted `docs/engineering-notes/FHA-snapshots-egress-investigation.md`. Removed references to it from `docs/PATTERN.md`, `docs/engineering-notes/BACKLOG.md`, `docs/engineering-notes/README.md`, and `docs/troubleshooting.md`.
- Removed a stale `FINDINGS.md` reference from `infra/bicep/modules/network.bicep`.
- Redacted `docs/media/health-dashboard.png`: the real App Insights name is now `appi-<env>-<token>`.
- OCR of every other PNG and GIF frame found no remaining identifiers. The audit-injection GIF already masked project hosts.
- After these changes, `git grep -i markroy` matches only `.github/acl/access.yml` and `.github/CODEOWNERS`, which list maintainer handles on purpose.

## 5. Accepted by design

| Item | Rationale | Mitigations and path to harden |
|---|---|---|
| **F3:** Search has `publicNetworkAccess: Enabled` | The `postprovision` hook builds the knowledge-base index **from the deployer's machine**. The templates ship no private endpoint for Search, and Foundry IQ is off by default. | Data-plane access is **Entra-only**: `disableLocalAuth: true` plus RBAC. The index holds only synthetic sample policy content. For production, add a private endpoint, set `publicNetworkAccess: Disabled`, and build the index from inside the VNet. |
| **F4:** Egress wildcards for Azure Monitor | App Insights ingestion uses regional redirect hosts. Pinning exact FQDNs risks **losing telemetry without any error**. | The agent has **no model-controlled HTTP or fetch tool**, so prompt injection cannot choose an egress destination. All other egress uses pinned FQDNs. Customers can pin their region's ingestion endpoints. |
| **F5:** Public API endpoint in the default mode | Keeps the first run reachable from a laptop. A private (VNet) mode is available as an option. | An Entra JWT is required on every route, `AUTH_DISABLED` is refused in Container Apps, and local auth is disabled. See `docs/security.md#production-hardening`. |
| **F8:** Placeholder `quickstart:latest` image | Used only for the first provision, before the real image exists. `azd deploy` replaces it. | It is a Microsoft-published MCR image and is given no secrets. |
| **`isSharedToAll: true`** on the knowledge-base connection | The connection uses `AgenticIdentityToken` auth and **stores no secret**. | Access is still governed by RBAC on the target resource. |
| **F12:** Start Right governance files | Standard Microsoft OSS metadata. | None needed. |

## 6. Required before flipping visibility (repository admin)

Current state from the audit:

- `main` has **no branch protection**.
- `security_and_analysis` returns `null`, so secret scanning and Dependabot alerts are not enabled.
- Code scanning (CodeQL default setup) **is** active.

The settings below need the **Admin** role on the repository. Set `R=coreai-microsoft/foundry-event-driven-agent-accelerator` before running the commands.

### 6.1 Security features

```bash
# Secret scanning + push protection (+ non-provider patterns)
gh api -X PATCH repos/$R --input - <<'EOF'
{"security_and_analysis":{
  "secret_scanning":{"status":"enabled"},
  "secret_scanning_push_protection":{"status":"enabled"},
  "secret_scanning_non_provider_patterns":{"status":"enabled"}}}
EOF

# Dependabot alerts + security updates
gh api -X PUT repos/$R/vulnerability-alerts
gh api -X PUT repos/$R/automated-security-fixes

# Private vulnerability reporting (security advisories intake)
gh api -X PUT repos/$R/private-vulnerability-reporting
```

### 6.2 Branch protection, Actions, and features

```bash
# Protect main: PR + 1 approval + CODEOWNERS review, stale-review dismissal, required checks,
# linear history, conversation resolution, no force-push or deletion
gh api -X PUT repos/$R/branches/main/protection --input - <<'EOF'
{
  "required_status_checks": {"strict": true, "contexts": [
    "Tests and offline evals", "Bicep build", "Terraform fmt + validate",
    "Analyze (python)", "Analyze (javascript-typescript)", "Analyze (actions)"]},
  "enforce_admins": true,
  "required_pull_request_reviews": {"required_approving_review_count": 1,
    "require_code_owner_reviews": true, "dismiss_stale_reviews": true},
  "restrictions": null,
  "required_linear_history": true,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
EOF

# Actions: default GITHUB_TOKEN read-only; Actions may not approve PRs
gh api -X PUT repos/$R/actions/permissions/workflow \
  -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false

# Require approval before running workflows from outside contributors (fork PRs)
gh api -X PUT repos/$R/actions/permissions/fork-pr-contributor-approval \
  -f approval_policy=all_external_contributors

# Disable unused features; delete merged branches automatically
gh api -X PATCH repos/$R -F has_wiki=false -F has_projects=false -F delete_branch_on_merge=true
```

Also complete these items:

- **Deploy environment:** create a `production` (or `azure`) environment with required reviewers. Scope the Entra federated-credential subject to `repo:<org>/<repo>:environment:<name>` instead of a branch ref, so that only approved runs can get Azure tokens.
- **CodeQL alert #1:** closed as *fixed* by the scan of `main`. CodeQL had modelled the audit page's own `open()` as `window.open`, so #18 renamed it to `openRecord`.
- **Pages:** Pages visibility is currently *private* and becomes public along with the repo. Confirm that the published content is meant to be public.

### 6.3 Git history decision

The repo has 8 commits. A sweep of the **full history** found **no secrets**. Every GUID in history is either a public Azure built-in role-definition ID or a test fixture that is still in the tree.

The **only** content that exists solely in history is the internal note removed under F10:

- It lives in the import commit `82c7828` and is visible in **PR #1's diff**.
- It contains lab resource names (`markroy-foundry-vnet`, `markroy-claims-vnet`), an agent invocation path, and a suggestion to file an ICM.
- It contains **no credentials, tenant or subscription IDs, or customer data**.

The older `markroy-*` scenario agent names and the unredacted screenshot are also still in history.

Choose one option before the flip:

| Option | Effort | Result |
|---|---|---|
| **A. Accept** (recommended if this sensitivity is acceptable) | None | The note stays reachable through `82c7828` and the PR #1 history. |
| **B. Re-snapshot `main`** | Medium. An admin must allow a force-push temporarily, then restore protection. | Create an orphan commit from the post-merge tree and force-push it. The note leaves branch history, **but PR #1's refs and diff still show it** until GitHub Support purges them. Links to old commits break. |
| **C. New public repo** | Medium. Settings and access must be recreated. | Publish a fresh repo from a clean single-commit snapshot and keep this one as the internal archive. This is the only option that **guarantees** nothing from history or PRs is exposed. |

## 7. Remaining risks and follow-ups

| # | Risk | Severity | Recommendation |
|---|---|---|---|
| R1 | The API container runs as **root on port 80**. | Low | Add a non-root `USER` and move the container to port 8080. That also requires changing `targetPort` in Bicep and Terraform, because the placeholder image listens on 80. Deferred because it needs a full provision-and-deploy regression run; tracked as a follow-up. |
| R2 | Python requirements use `>=` ranges and have **no hash-locked lockfile**. | Low | Adopt lockfiles built with `uv pip compile --generate-hashes` or pip-tools, and install with `--require-hashes` in Docker and CI. Dependabot now flags vulnerable versions in the meantime. |
| R3 | Search is publicly reachable (F3). | Low | Use the private-endpoint variant for production. |
| R4 | Egress wildcards for Azure Monitor (F4). | Low | Pin the regional ingestion FQDNs for production. |
| R5 | The default mode uses a public API endpoint (F5). | Info | Use VNet mode for production. Entra auth stays mandatory in both modes. |
| R6 | The operator console is a **local demo admin tool** that acts with the operator's credentials. | Info | It is now hardened against CSRF and rebinding. Don't expose it beyond loopback. If you set `CONSOLE_ALLOWED_HOSTS`, put the console behind authenticated access. |
| R7 | OpenTelemetry spans **record LLM inputs and outputs** (SEC-3 in `docs/security.md`). | Info | This is by design, to support evaluation and tracing. For production with PII, turn off content recording and set App Insights retention and access controls. |
| R8 | Preview Foundry features and APIs used by the deployment may change. | Info | Versions are pinned. Re-validate preview dependencies when upgrading. |
| R9 | The Start Right `JitAccess` issue template has an empty default assignee. | Info | The governance tooling generated it. Set an assignee or leave it as is. |
| R10 | The maintainers' running demo environment still uses the old `markroy-*` agent names. | Info | The old names are not in the repo; they are replaced the next time the scenarios are applied. |
| R11 | The repo-admin settings in §6 are not applied yet. | **Blocks going public** | Apply §6.1 and §6.2 and decide §6.3 before the flip. |

## 8. Validation evidence

| Check | Result |
|---|---|
| `pytest -q tests` in a CI-equivalent venv (FastAPI 0.162.5, Starlette 1.x) | **225 passed**, including the new console guard and markup-rejection tests |
| `python evals/run_evals.py` | **GATE PASSED** |
| `python evals/trend.py --mode offline --check` | No regression |
| `az bicep build` (all modules) | Pass |
| `pip-audit` on the root dev, api, agent, and console requirements | **No known vulnerabilities** |
| Secret and identifier sweep of the tree and full history | No secrets. The alias appears only in the ACL and CODEOWNERS files. The internal note appears only in `82c7828` (§6.3). |
| OCR of all PNG and GIF frames | No live identifiers after redaction |
| Live console: `GET /` and `GET /api/claims` | 200 |
| Live console: request with `Host: evil.example` | **403** |
| Live console: `POST /api/admin/reset` without the guard header | **403** |
| Live console: cross-site POST that includes the header (`Sec-Fetch-Site: cross-site`) | **403** |
| Browser: index, audit, and health pages render; a scenario submission works end to end | Pass |
| Browser: malicious `?record=` payload on the audit page | Rejected by `sid()`. No fetch was issued and nothing was injected into the page. |

## 9. Sign-off checklist

- [x] No Critical or High findings open
- [x] No secrets in the tree or history
- [x] Medium finding F1 fixed and covered by regression tests
- [x] Root cause of CodeQL alert #1 fixed
- [x] Dependencies audit clean, actions pinned to SHAs, Dependabot configured
- [x] SECURITY.md (MSRC) and CODEOWNERS in place
- [x] Personal and internal identifiers removed from the tree and media
- [ ] Secret scanning and push protection enabled (§6.1, admin)
- [ ] Dependabot alerts and security updates enabled (§6.1, admin)
- [ ] Private vulnerability reporting enabled (§6.1, admin)
- [ ] Branch protection on `main` (§6.2, admin)
- [ ] Actions default token set to read-only; approval required for fork PRs (§6.2, admin)
- [ ] Deploy environment with required reviewers and an environment-scoped OIDC subject (§6.2)
- [ ] History option chosen (§6.3)
- [x] CodeQL alert #1 closed after merge (#18)
- [ ] Security sign-off recorded on #13
