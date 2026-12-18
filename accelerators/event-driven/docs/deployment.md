# Deployment

Run the commands in this guide from `accelerators/event-driven`, the folder that contains `azure.yaml`.

## Prerequisites

| Need | Why |
|---|---|
| Azure subscription with **Owner**, or **Contributor + User Access Administrator** (or Role Based Access Control Administrator) | The templates create role assignments for the managed identities. |
| Quota for the model (default `gpt-4.1-mini` GlobalStandard, 50K TPM) | Check the Foundry portal **Quota** page, or lower `AZURE_AI_MODEL_CAPACITY`. |
| Azure Developer CLI (`azd`) **1.40.2 or later**, `azure.ai.agents` **1.3.1 or later**, and `azure.ai.routines` **1.0.0 or later** | These are the minimum versions for this quickstart, based on the combination verified with `azd up`. |
| `az` CLI, Bicep CLI (`az bicep install`) for the default Bicep flavor, Python 3.11+ | Required by the templates and deployment hooks. |
| PowerShell 7 (Windows only) | azd launches the Python hooks through `pwsh` on Windows. macOS and Linux use `sh` and need nothing extra. |
| Terraform 1.9+ (only for the Terraform flavor) | |

The [original dev container configuration](../.devcontainer/) is retained for reference. It is not configured at the
catalog repository root. If your organization routes pip through an internal package feed, see
[Local setup](troubleshooting.md#local-setup) before you install the Python requirements.

## Regions

Pick a region that offers **Foundry hosted agents**, **routines** and your model. At the time of writing, `eastus2`,
`swedencentral` and `northcentralus` are good choices. Check the current list in the
[hosted agents documentation](https://learn.microsoft.com/azure/ai-foundry/agents/concepts/hosted-agents?view=foundry).
The template deploys every resource to one region.

## Feature availability

Foundry Hosted Agents, routines, agent identity and Foundry IQ knowledge bases are generally available.
The sample's optional Foundry IQ knowledge base MCP integration (`GROUNDING_MODE=foundry-iq`) uses API version
`2026-11-01-preview`. The reminder tool and memory snapshots have separate release lifecycles from the hosted agent.
The template enables memory snapshots with an Enforced egress policy; see the required azd flag below.

## Deploy

Check your azd version and install the Foundry extensions before the first deployment:

```powershell
azd version
azd extension install azure.ai.agents --version 1.3.1
azd extension install azure.ai.routines --version 1.0.0
```

If the extensions are already installed, check them with `azd extension list --installed` and use
`azd extension upgrade <extension-id>` for any extension below the minimum.

```powershell
azd auth login; az login
azd env new <name>                 # e.g. contoso-triage-dev
azd env set AZURE_LOCATION eastus2 # optional; azd prompts otherwise
$env:AZD_ALPHA_ENABLE_AGENTS_MEMORY_SNAPSHOT = "true"  # azure.yaml turns on memory snapshots (azd preview flag)
azd up
```

Set `AZD_ALPHA_ENABLE_AGENTS_MEMORY_SNAPSHOT=true` (`export` on macOS/Linux) in every shell that runs `azd up`,
`azd deploy` or `azd ai agent …` against this project. Without it, azd stops with
`preview feature "agents.memory_snapshot" is disabled`.

`azd up` provisions the infrastructure and deploys the services. No separate `azd provision` is needed. To run the
phases separately, use `azd provision` followed by `azd deploy --all`. The older custom `up` workflow that failed to
recognize the Foundry extension on Windows was removed in
[#9](https://github.com/coreai-microsoft/foundry-event-driven-agent-accelerator/pull/9).

`azd up` runs these steps:

1. **preprovision hook**: if the environment has no API Container App with a ready revision, clears any old
   `SERVICE_API_IMAGE_NAME` and `AGENT_PRINCIPAL_ID` values. This prevents reprovisioning from referencing an image
   or identity removed by teardown. The hook keeps the values if the Azure lookup fails and prepares the egress
   policy reference.
2. **provision**: Bicep (or Terraform) provisions the infrastructure ([architecture.md](architecture.md)).
   The API's managed identity is regionally isolated. Event Grid's subscription deploys after the slower modules
   because Event Grid checks the topic identity's roles when the subscription is created. Bicep uses two
   [azd layers](https://learn.microsoft.com/azure/developer/azure-developer-cli/layered-provisioning) (preview):
   `main` (`infra/bicep`) creates everything else, then `egress` (`infra/bicep/egress`) creates the default-deny egress
   policy (`EGRESS_MODE`) with the API hostname that `main` output. Azure validates the allow-list before a deployment
   starts, so the policy can't be in the same deployment that creates the API. Terraform creates the policy in its
   single layer after the API hostname is known.
3. **postprovision hook** (runs after the last layer): writes the real policy ID to `.azure/egress-policy.json` (the
   `$ref` in `azure.yaml`), verifies the event subscription and its dead-letter destination, then seeds the data-plane
   objects that aren't ARM resources: the Foundry Toolbox for the reminder tool and, with `GROUNDING_MODE=foundry-iq`,
   the Foundry IQ index, knowledge source and knowledge base from `src/agent/knowledge`.
4. **deploy**: requires a real egress policy ID for the selected environment before deploying. The temporary
   `$ref` used before provision or when packaging locally cannot pass this check. azd builds the API image
   remotely in ACR, deploys the hosted agent with its egress policy attached, and creates or updates the routine.
5. **postdeploy hook**: bootstraps the new agent identity's roles under the IaC's deterministic names, then registers it
   with the API as the `agent` principal and records `AGENT_PRINCIPAL_ID`. From then on, `azd provision` declares those
   roles and the API setting in Bicep/Terraform. For public networking, it invokes `readiness-probe` until both a model call and an authorized API call succeed. If readiness still fails after retries, the hook exits unsuccessfully instead of reporting a completed deployment. With private networking, the local hook cannot reach the private agent endpoint and skips this probe; verify from a host inside the VNet before sending events. The hook also checks API health and prints next steps.

### How long it takes

Plan for about **15 minutes** from an empty subscription to a ready agent with the default (public networking,
Bicep) configuration. These times come from a fresh deployment in `eastus2` in December 2026. Region, quota and
service load can change them.

| Step | Typical time | Notes |
|------|--------------|-------|
| Provision (first phase of `azd up`) | ~10–11 min | `main` layer ~9 min (the Foundry account alone takes ~5–6 min, the API's Container Apps module ~2 min); `egress` layer < 1 min; postprovision hook < 1 min |
| Deploy (second phase of `azd up`) | ~3–4 min | Hosted agent ~2–3 min (activation polling), API image build and revision ~1 min, routine seconds; postdeploy readiness probe adds < 1 min |
| Redeploy one pack's services after a [scenario switch](../scenarios/README.md) | ~5 min | Agent ~2 min, API ~1 min, routine seconds; no new infrastructure |
| `azd down --purge` | ~20–30 min | Mostly Container Apps environment removal and purging the soft-deleted Foundry account |

Private networking (`ENABLE_PRIVATE_NETWORKING=true`) and `GROUNDING_MODE=foundry-iq` add resources (VNet, private
endpoints, Azure AI Search), so expect longer provisioning. If `azd provision` stays on the Foundry account for more
than 15 minutes, check the deployment in the portal before you cancel it.

`azd env refresh` refreshes one layer at a time; use `azd env refresh --layer egress` to restore `EGRESS_POLICY_ID`
in a refreshed or newly restored Bicep environment.

Re-running provisioning and deployment is safe because everything is idempotent. One exception is Routine identity: Foundry applies
`authorization.identity` when a Routine is created, but does not change it when updating an existing Routine. If an
existing deployment must adopt the agent identity configured in `azure.yaml`, recreate the Routine during a planned
maintenance window.

Event Grid dead-lettering uses a dedicated storage account with shared-key access disabled, a private Blob container,
and network firewall default-deny with the trusted Azure services bypass. That bypass is required for Event Grid
dead-letter delivery; the account is separate from the Table account, which remains private when private networking
is enabled. The topic identity's Blob Data Contributor role is scoped to the dedicated storage account, following
[Event Grid's managed-identity guidance](https://learn.microsoft.com/azure/event-grid/managed-service-identity).
If upgrading an earlier deployment, the old container-scoped role assignment may remain after reprovisioning and
can be removed after verifying the account-scoped assignment. The installed Azure CLI currently marks
`--deadletter-identity` as preview; verify its support status and syntax before provisioning, especially in production
environments. See [dead-letter operations](operations.md#dead-letters).

## Use an existing resource group

Before the first `azd up` (or `azd provision`) for a new environment:

```powershell
azd env set EXISTING_RESOURCE_GROUP <group-name>
```

The group must already exist in the selected subscription. Neither template creates or retags it. This is not a
resource migration: don't change this setting on an environment that's already provisioned. Bicep's entry point
still runs a subscription-scope deployment, so the deployer also needs permission to run deployments at that scope.

## Start the operator console

From the repository root, open a second terminal. In PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r src\console\requirements.txt
.\.venv\Scripts\python src\console\server.py
```

On macOS, Linux, or Codespaces:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r src/console/requirements.txt
python src/console/server.py
```

Open [http://127.0.0.1:8770](http://127.0.0.1:8770). In the default claims pack, submit the clean glass
and lapsed-policy tow scenarios to see automatic resolution and human approval side by side. The console
uses your local Azure CLI identity. See [console security](security.md#local-operator-console).

## Verify the deployed workflow

Before using real records, keep native message capture off and complete the
[two-identity privacy check](privacy.md#verify-with-two-identities) in an isolated environment with synthetic data.

```powershell
python scripts/e2e.py --scenarios s1_glass_clean,s2_tow_lapsed --decide approve
python evals/run_evals.py --live
```

Inspect the E2E result in `results/`: the clean glass claim should be `auto_resolved`, and the lapsed-policy claim
should be `routed` to `coverage_question` after approval. Check the claim audit and timings too; the E2E script
records timeouts rather than enforcing every expected outcome. The live evaluation has its own pass/fail gate.
For a quicker check, run `python evals/run_evals.py --live --tier smoke` (use `.\.venv\Scripts\python` on
Windows if you have not activated the environment). In fresh deployment tests, the first claims took about two to
three minutes to dispatch; subsequent claims settled in seconds. See [evaluation](evaluation.md#run) for the suite and reports.
The [dead-letter runbook](operations.md#dead-letters) covers inspecting and replaying failed deliveries.

### Verification snapshot

On 2026-12-10, a clean East US 2 deployment on Windows with Bicep and azd 1.39.1 completed
`azd provision && azd deploy --all` without manual Azure or RBAC changes. The clean-glass and approval-resume
scenarios reached their expected outcomes, and all three claims passed the live smoke gate. Terraform was
validated locally, not deployed in this test.

On 2026-12-14 and 2026-12-15, plain `azd up` succeeded on Windows in East US 2 with Bicep, azd 1.40.2,
`azure.ai.agents` 1.3.1, and `azure.ai.routines` 1.0.0. The live smoke gate passed on both a fresh and a same-name
deployment. An interrupted teardown needed a manual account purge before the successful same-name redeploy.
See the [verification record](https://github.com/coreai-microsoft/foundry-event-driven-agent-accelerator/issues/6).

In a separate disposable environment, a controlled Event Grid delivery failure produced a Blob dead letter that
was previewed and replayed; the claim then auto-resolved. The test temporarily set the delivery attempt limit to
one, restored the normal retry policy, and retained the source blob until cleanup.

## Bicep or Terraform

Both live in the repo and produce the same resources, settings and outputs. Bicep is the default.

```powershell
python scripts/select_iac.py terraform   # rewrites the infra: block in azure.yaml
azd env new <name>-tf
azd up
```

Terraform keeps local state in `.azure/<env>/infra/` by default. For teams and CI, add a remote backend (`backend "azurerm" {}`)
to `infra/terraform/providers.tf` **and** an `infra/terraform/provider.conf.json` with the state account values
(`resource_group_name`, `storage_account_name`, `container_name`, `key`, which may use `${AZURE_ENV_NAME}`). azd finds
the backend by text-scanning the `.tf` files for `backend "`, so keep that string out of comments in local-state setups.
Don't switch flavors on an environment that's already provisioned.

## Validate before you deploy

```powershell
python -m pytest -q tests && python evals/run_evals.py
az bicep build --file infra/bicep/main.bicep --stdout > $null
az bicep build --file infra/bicep/egress/main.bicep --stdout > $null
azd provision main --preview       # what-if, one layer at a time (Bicep); Terraform: azd provision --preview
azd provision egress --preview
```

## CI/CD

- The [repository CI workflow](../../../.github/workflows/event-driven-ci.yml) runs unit and invariant tests, offline
  evals, `bicep build`, and Terraform `fmt` and `validate`. It needs no Azure credentials. It starts on every pull
  request so its required checks always report, but skips the checks when nothing under `accelerators/event-driven/`
  or the workflow itself changed.
- The [deploy workflow](../../../.github/workflows/event-driven-deploy.yml) runs `azd up --no-prompt` after OIDC sign-in,
  with azd 1.40.2 and `azure.ai.agents` 1.3.1, then requires the live smoke eval. It runs on pushes to `main` that
  change this accelerator's code, infrastructure, scripts, evals or deployment requirements (not docs), or manually.
  The deploy job is restricted to `main`, including manual runs. **It is off by default.**
  See [repository setup](../../../.github/repository-setup.md) before enabling it:
  1. Create a GitHub environment named `event-driven` and set `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
     `AZURE_SUBSCRIPTION_ID`, `AZURE_ENV_NAME` and `AZURE_LOCATION` as environment variables, plus any of
     `EXISTING_RESOURCE_GROUP`, `RESOURCE_TAGS`, `GROUNDING_MODE`, `ENABLE_PRIVATE_NETWORKING` and `ALERT_EMAIL`.
     Environment variables keep this accelerator's settings separate from other accelerators in the repository.
  2. Give the deployment identity a federated credential with the subject
     `repo:<owner>/<repo>:environment:event-driven`, because the job runs in that environment.
  3. Restrict the `event-driven` environment to deployments from `main` (and configure any required reviewers).
  4. Before enabling automatic deploys, run a disposable smoke deployment and review the hook output for
     operational identifiers such as agent principal IDs and Foundry toolbox URLs. GitHub environment settings
     do not make Actions logs private. Redact any identifiers that should not appear in the run history.
  5. Set the repository variable `EVENT_DRIVEN_DEPLOY_ENABLED` to `true` only after that review. The workflow
     skips live smoke evals in private mode. Before using it for private deployments, configure a runner with
     VNet access and an equivalent live verification gate.

## Multiple environments

Use one azd environment per stage (`azd env new contoso-triage-test`, `-prod`) with its own settings. Typical production
settings:

```powershell
azd env set ENABLE_PRIVATE_NETWORKING true
azd env set GROUNDING_MODE foundry-iq
azd env set ALERT_EMAIL ops@contoso.com
azd env set AZURE_AI_MODEL_SKU DataZoneStandard
```

Also switch the API to app-role authorization ([security.md](security.md#production-hardening)).

## Tear down

Run `azd down --purge` only for a **full teardown of a dedicated resource group created by the templates**.
It removes the Azure resources and purges the soft-deleted Foundry account. Never use it on an existing or shared
group: it can delete the whole group, including resources not created by this deployment. Follow your organization's
cleanup process instead. Teardown usually takes 20–30 minutes.

Before Azure resource deletion, the `predown` hook can delete all routines, agents (including active sessions),
and toolboxes in the verified deployment project. These objects can survive account purge and block a same-name
redeploy. The hook runs **before azd's own confirmation**, so type the environment name at the hook's prompt only
if you're proceeding with a full teardown. Press Enter to skip the hook if you're only removing a layer.
For unattended full teardown, set the shell variable `AZD_CONFIRM_FOUNDRY_CLEANUP` to the exact environment name
for that invocation, in addition to azd's own confirmation options. The hook logs incomplete cleanup without
blocking Azure resource deletion.

Azure can leave the resource group in `Deleting` while Container Apps finishes removing its environment.
Verify the group is gone with `az group exists --name rg-<environment> --subscription <subscription>` before reusing
the same environment name. If teardown was interrupted, also check that the Foundry account was purged.

For a same-name redeploy, run `azd up` again. `azd down` can clear `AZURE_LOCATION`; choose the original region
when prompted, or set it first with `azd env set AZURE_LOCATION <region>`. See [troubleshooting](troubleshooting.md#provisioning)
if stale state or leftover Foundry objects block the redeploy.
