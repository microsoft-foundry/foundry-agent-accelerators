# Troubleshooting

Each entry gives the symptom, the cause and the fix. Many of these were found while building the spike. They're kept here so you don't
rediscover them.

## Local setup

| Symptom | Cause | Fix |
|---|---|---|
| `pip install` reports *"No matching distribution found"* for `langchain-openai` or another dependency, or a wheel download returns 404 | The virtual environment uses an unsupported Python version, or your enterprise package feed (Azure Artifacts, Artifactory, Nexus, or a pip proxy) lags PyPI or doesn't carry every platform wheel (arm64 is often missing) | Check `python --version` and recreate the virtual environment with Python 3.11 or later if needed. If the error persists, point pip at your approved feed (`pip config set global.index-url <feed-url>` or `PIP_INDEX_URL`) and ask the feed owner to sync the versions required by the relevant requirements file. Don't loosen the requirements to make the install pass. |
| `pip install` fails with `SSL: CERTIFICATE_VERIFY_FAILED` or a TLS handshake error | A corporate proxy intercepts TLS, or direct access to `pypi.org` is blocked | Use your organization's feed (row above), or trust the corporate root CA with `pip config set global.cert <ca-bundle.pem>` (or `PIP_CERT`; the standard-library azd hooks read `SSL_CERT_FILE`). Don't use `--trusted-host` to skip verification. |

These local settings only affect your machine. `azd deploy` builds the API image remotely in Azure Container Registry
(`src/api/Dockerfile`), and Foundry builds the hosted agent from `src/agent/requirements.txt` in Azure. By default both builds install
from public PyPI. If your organization also blocks public PyPI from Azure, point those builds at a feed they can reach. For example,
add a `--index-url` line for your feed to the requirements file, and test one deploy before you roll it out. The azd hooks use only
the Python standard library, so they need no packages; behind a TLS-inspecting proxy they still need the CA trust above.

## Provisioning

| Symptom | Cause | Fix |
|---|---|---|
| `InsufficientQuota` / `DeploymentModelNotSupported` on the model deployment | No quota for the model, SKU or region | Lower `AZURE_AI_MODEL_CAPACITY`, choose another `AZURE_LOCATION` (see [deployment](deployment.md#regions)), or change `AZURE_AI_MODEL_NAME`. Check with `az cognitiveservices usage list -l <region>`. |
| Event subscription create fails: *"Managed Identity does not have authorization to deliver to the deadletter endpoint"* (or to the Service Bus queue) | Event Grid checks the topic identity's roles when the subscription is created. A brand-new role can take a minute or two to propagate. A dead-letter role granted at **container** scope never passes this check | The IaC grants the Blob role at storage-account scope and deploys the subscription after the slowest modules, so a first deploy normally passes. If it doesn't, wait two minutes and re-run `azd provision`. Keep the dead-letter role at account scope if you change it. |
| `postprovision`: *"event subscription ... not found"* or *"dead-letter destination missing"* | The IaC-declared subscription didn't deploy (see the row above), or someone changed it by hand | Re-run `azd provision`. Terraform environments created before the subscription moved into the IaC need a one-time `terraform import` of `azurerm_eventgrid_event_subscription.to_queue` (topic id + `/providers/Microsoft.EventGrid/eventSubscriptions/to-triage-events`). |
| `scheduledQueryRules`: *"Failed to resolve table ... ContainerAppConsoleLogs"* | Log tables appear only after the first logs arrive | Already handled: the alert rules set `skipQueryValidation`. If you add alert rules, set it too. |
| `RoleAssignmentExists` on `azd provision` | A role assignment for the agent identity exists under a different name than the IaC's deterministic `guid(scope, principal, role)` (environments deployed before the roles moved into the IaC) | Run `azd hooks run postdeploy` once. It replaces the old assignment with the deterministic name. Then re-run `azd provision`. |
| `PrincipalNotFound` in hooks | Entra replication delay for a new identity | Role assignment is idempotent, so re-running is safe. Wait a minute and run `azd hooks run postdeploy`. |
| Terraform provisioning stops and asks for `infra/terraform/provider.conf.json` | azd treats the state as remote if **any** `*.tf` file contains the text `backend "`, even in a comment | Keep that string out of comments. To use remote state on purpose, add `backend "azurerm" {}` and a `provider.conf.json` ([deployment](deployment.md)). |
| `terraform plan` shows changes on every run that nobody made (for example a new `Created` tag on the resource group) | An Azure Policy in your subscription modifies resources after deployment | That drift belongs to your environment, not the template. Exempt the RG, or add the tag to `tags` in your fork. The template itself plans clean on a re-run. |
| `az storage blob list` on the DLQ container: *"blocked by network rules"* | The CLI shows this message for both firewall and RBAC failures | Re-run with `--debug` and read `x-ms-error-code`: `AuthorizationFailure` means firewall (see the drill's `--operator-ip` notes in [operations](operations.md)); `AuthorizationPermissionMismatch` means you need Storage Blob Data Reader. |
| `postdeploy`: 404 for the agent or routine | `AGENT_NAME` / `ROUTINE_NAME` in the azd env don't match the service names in `azure.yaml` | These values don't rename deployed services. Set them back to the `azure.yaml` names, or rename in `azure.yaml` too. |
| Role assignment fails with *"role definition ... not found"* | A role **name** was used where a role **ID** is needed (role names are localized) | The hooks use the GUIDs in `scripts/hooks/_common.py` (`ROLE`). Use IDs if you add more. |
| `NoRegisteredProviderFound` / API version errors on `Microsoft.CognitiveServices` or `Microsoft.Search` | Preview API version not available in your cloud or region yet | Change the version in `infra/bicep/modules/*.bicep` and `infra/terraform/*.tf` (keep them in sync). This repo uses `2026-09-01` for Foundry, `2025-05-01` for Search and `2026-11-01-preview` for the knowledge base MCP endpoint (the GA data-plane API is `2026-10-01`). |
| Tags or IP lists arrive mangled | azd substitutes env values as text | Pass them as plain comma-separated strings (`RESOURCE_TAGS=Owner=me,CostCenter=42`). The IaC parses them. |
| Terraform: `azd` uses Bicep anyway | `infra.provider` in `azure.yaml` | `python scripts/select_iac.py terraform` (see [deployment](deployment.md#bicep-or-terraform)). |
| `MANIFEST_UNKNOWN` for an `azd-deploy-...` image after teardown and same-name redeploy | `azd down` can leave the old image and agent identity in the local azd environment. The recreated registry doesn't contain the image. | Update the checkout and run `azd up`. If the old deployment is gone but the hook can't check Azure, verify the target subscription and sign-in. On older checkouts, clear `SERVICE_API_IMAGE_NAME` and `AGENT_PRINCIPAL_ID` with `azd env set <key> ""` before redeploying. |

## Deploying the agent and routine

| Symptom | Cause | Fix |
|---|---|---|
| `service host 'azure.ai.agent' ... is unsupported` from `azd up` or `azd deploy` | An older checkout's custom `up` workflow didn't see the registered host, or the Foundry extension is missing or outdated. | Update the checkout, check `azd version` and `azd extension list --installed` against the [minimum versions](deployment.md#prerequisites), then run `azd up` from the repo root. |
| `409` *"The project workspace identity changed during version creation"* or persistent `404` *"Project not found"* after a same-name redeploy | Foundry objects left behind by the previous account can interfere with the recreated project. | For dedicated deployments, [confirm the predown cleanup](deployment.md#tear-down) during full teardown. For a deployment already affected, deleting a leftover agent may clear the `409`, but it did not restore the invocation endpoint in testing. If the `404` persists, use a new environment name. |
| Routine has a timer trigger set years in the future | Routines need a trigger, and custom triggers accept only `teams` today | Expected. Real runs come from the API's `:dispatch_async` calls. Don't delete the trigger. |
| `postdeploy`: *"agent has no instance_identity.principal_id yet"* | The agent identity is created asynchronously | Wait a minute, then run `azd hooks run postdeploy`. |
| `postdeploy` fails with *"hosted agent readiness failed"* | The model role or the agent's `AGENT_PRINCIPAL_IDS` registration has not propagated, or the model/API probe failed | Fix the reported check and rerun `azd hooks run postdeploy`. The hook now fails rather than reporting a successful deployment with an unready agent. In private-networking mode, run a smoke check from inside the VNet because the local hook skips the private endpoint probe. |
| Agent calls to the API return **401** | Token audience or tenant mismatch | `API_AUDIENCES` must include `https://ai.azure.com` (default), and `AZURE_TENANT_ID` must be the agent's tenant. |
| Agent calls to the API return **403** (no role) | `AGENT_PRINCIPAL_IDS` on the container app doesn't match the agent's current identity (for example after the agent was re-created) | Run `azd hooks run postdeploy`. It re-reads the agent identity and updates the app setting. |
| Foundry IQ tool calls fail or return nothing | Agent identity lacks *Search Index Data Reader*, or the knowledge base or knowledge toolbox wasn't created | Re-run `postdeploy` (roles) and `postprovision` (knowledge base and toolbox). Check `TOOLBOX_ENDPOINT` and `KB_MCP_URL` in `azd env get-values`; the Audit page's Knowledge row lists each failed attempt. |
| Knowledge tools only work from the agent | The Foundry IQ toolbox / MCP endpoint authorizes the **agent identity** | Expected. Test retrieval from a deployed agent, or locally with `GROUNDING_MODE=bundled`. |
| `preview feature "agents.memory_snapshot" is disabled` from `azd deploy` / `azd ai agent …` | `azure.yaml` enables memory snapshots, which azd still gates behind an alpha flag. | Set `AZD_ALPHA_ENABLE_AGENTS_MEMORY_SNAPSHOT=true` in the shell (CI sets it in `event-driven-deploy.yml`). |
| `cannot read $ref file ".azure/egress-policy.json"` or missing `EGRESS_POLICY_ID` | The policy reference hasn't been written for this checkout or the selected environment hasn't finished provisioning. | Run `azd provision` for that environment, then `azd deploy`. A placeholder can be used for local packaging, but not for deployment. |
| Hosted agent returns 500 `session_creation_failed` with snapshots + egress | A platform interaction that has since been fixed. | Retest; if it reappears, set `enableMemorySnapshot: false` in `azure.yaml` and keep egress on while you raise it with the Foundry team. |
| `azd deploy` to Foundry fails with **403** with private networking | Your IP isn't in `ALLOWED_IP_ADDRESSES` | Add your public IP (`curl ifconfig.me`) and run `azd provision`. |

## Running

| Symptom | Cause | Fix |
|---|---|---|
| Records stay `submitted` | The kill switch is on, the dispatcher isn't running, or the dispatch failed | Console header (kill switch), then `GET /metrics` → `workers.last_dispatch_error`, then the DLQ. See [operations](operations.md#dead-letters). |
| Records go to `human_triage` with `sla_breach` | The agent didn't act within `sla_minutes` | Check the agent run in Foundry Traces (failure or timeout). Records are never silently dropped. |
| A `needs_info` claim has no `follow_up` diary | The run may have stopped after routing but before writing the diary | The SLA sweeper sends it to `human_triage` after `sla_minutes` from entering `needs_info`. Inspect the claim audit and agent trace to find the failed step. |
| Many `rejected_by_api` events | The agent proposes actions the rules block | Normal at a low rate. Otherwise check the prompt or knowledge, and add eval cases. |
| `needs_info` records show `follow_up_scheduled` with `"scheduled": false`, or go to `human_triage` with `follow_up_overdue_to_human` | The reminder toolbox is missing or the call failed (the error is in the event and the `execute_tool schedule_reminder` span) | Run `azd hooks run postprovision` to recreate the toolbox and set `REMINDER_TOOLBOX_ENDPOINT`, then `azd deploy triage-agent`. Calls from outside the hosted agent fail with *Missing required header 'x-aml-agent-name'*: that's expected. |
| An old `reminder-*` routine is still in the routines list | The agent deletes each fired reminder that matches the record's current diary round, even if the record has moved on (for example after a sweeper hand-off). A routine stays only if that best-effort delete failed (see the `execute_tool delete_reminder_routine` span) or its diary entry was never recorded | Harmless: a fired reminder never fires again. Delete them with `DELETE {project}/routines/<name>?api-version=v1` (see [operations](operations.md#routine-maintenance)). |
| Local tests fail with JWKS or network errors | Auth isn't disabled in local runs | Tests set `AUTH_DISABLED=1` and `STORE_BACKEND=memory` (`tests/conftest.py`). Run from the repo root. |
| Setting JSON env vars from PowerShell breaks quoting | PowerShell's JSON quoting | Use `ROLE_MAP_B64` (base64 JSON) instead of `ROLE_MAP`. |
| Console `/health` is empty | No telemetry yet, or no App Insights read access | Run a few records and wait 2–5 minutes for ingestion. Your user needs *Monitoring Reader* or *Log Analytics Reader*. |

## Getting help

Run `azd ai agent doctor` to diagnose the agent project. For agent run details, use the Foundry portal → project → Agents → Traces.
Ask an AI coding agent in this repo: *"diagnose why records stay submitted"*. `AGENTS.md` gives it the map.
