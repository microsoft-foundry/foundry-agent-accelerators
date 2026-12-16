# Private networking

Set `azd env set ENABLE_PRIVATE_NETWORKING true` before `azd provision`. Both Bicep and Terraform implement it the same way.

## What it changes

<a href="diagrams/architecture-l2-network.png"><img alt="L2 Network Flow and Isolation Options comparing Option 1 Default Public Entra-Only endpoints with Option 2 Fully Private Networking (VNet 10.40.0.0/16, snet-aca, snet-agent, snet-pe with Foundry, Table Storage, Event Grid, Service Bus Premium, Container Registry Premium, AMPLS and optional AI Search Private Endpoints, Private DNS zones, NAT Gateway for control-plane egress, and Event Grid DLQ Storage as the Azure-platform backbone exception)" src="diagrams/architecture-l2-network.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fmicrosoft-foundry%2Ffoundry-agent-accelerators%2Fmain%2Faccelerators%2Fevent-driven%2Fdocs%2Fdiagrams%2Farchitecture-l2-network.drawio) · [source (.drawio)](diagrams/architecture-l2-network.drawio)</sub>

The network flow view compares the default public Entra-only setup (**Option 1**) with the **fully private
production topology** (**Option 2**) built on VNet `vnet-<env>` (`10.40.0.0/16`): `snet-agent` (`/24`) hosts the
Foundry sandboxes via account `networkInjections`, `snet-aca` (`/23`) hosts the internal Container Apps environment,
and `snet-pe` (`/24`) hosts Private Endpoints backed by linked Private DNS zones.

To keep demo costs low, `ENABLE_PRIVATE_NETWORKING=true` in the shipped IaC deploys the core private foundation
(**VNet, internal Container Apps, VNet-injected agent sandboxes, Foundry PE, and Table Storage PE**) and leaves
high-SKU services (Service Bus Standard, ACR Basic, Event Grid, AI Search, and Azure Monitor) on Entra-only public
endpoints. The table below compares the default, the shipped `ENABLE_PRIVATE_NETWORKING=true` baseline, and the
fully private target shown in Option 2:

| Resource | Default | Shipped `ENABLE_PRIVATE_NETWORKING=true` | Fully private target (Option 2 diagram) |
|---|---|---|---|
| Claims API (Container Apps) | public ingress, Entra auth | **internal only** (`snet-aca`) | **internal only** (`snet-aca`) |
| Hosted agent sandboxes | Microsoft-managed | **injected into `snet-agent`** | **injected into `snet-agent`** |
| Foundry account & model | public, Entra only | **private endpoint** (`pe-ai-*`); public data plane limited to `ALLOWED_IP_ADDRESSES` (default deny) | **private endpoint** (`pe-ai-*`), `publicNetworkAccess: Disabled` |
| Table storage | public, Entra only | **private endpoint** (`pe-st*-table`), `publicNetworkAccess: Disabled` | **private endpoint** (`pe-st*-table`), `publicNetworkAccess: Disabled` |
| Event Grid Topic | public, Entra only | public, Entra MI | **inbound private endpoint** (`pe-egt-*`, `privatelink.eventgrid.azure.net`), `publicNetworkAccess: Disabled` |
| Service Bus | public (Standard), Entra only | public (Standard), Entra MI | **Premium SKU + private endpoint** (`pe-sb-*`, `privatelink.servicebus.windows.net`), `publicNetworkAccess: Disabled` |
| Container Registry | public (Basic), Entra MI | public (Basic), Entra MI | **Premium SKU + private endpoint** (`pe-cr-*`, `privatelink.azurecr.io`), `publicNetworkAccess: Disabled` |
| Azure AI Search (Foundry IQ) | public, Entra MI | public, Entra MI | **private endpoint** (`pe-srch-*`) + **Foundry shared private link**, `publicNetworkAccess: disabled` |
| App Insights & Log Analytics | public, Entra ingestion | public, Entra ingestion | **AMPLS private endpoint** (`pe-ampls-*`, private ingestion & query) |
| Event Grid DLQ Blob storage | public endpoint, default-deny + trusted bypass | **unchanged** (dedicated account, default-deny + trusted Azure services bypass) | **Azure platform exception** (dedicated account, default-deny + trusted Azure services bypass) |

### Event Grid inbound vs. outbound private networking

- **Inbound publishing (supports Private Endpoints):** An Event Grid Topic supports a Private Endpoint
  (`pe-egt-<env>-<tok>`, `privatelink.eventgrid.azure.net`) with `publicNetworkAccess: Disabled`, so `ca-<env>-api`
  publishes pointer events privately from `snet-aca`.
- **Outbound push delivery (Microsoft backbone, not PE):** Event Grid is a multi-tenant PaaS service whose outbound
  push delivery does not traverse your VNet:
  - **Event Grid → Service Bus:** delivers over Microsoft's Azure backbone using the topic's Managed Identity
    (requires `allowTrustedServiceAccess: true` on Service Bus Premium when public access is disabled).
  - **Event Grid → DLQ Blob storage (`stdlq<env><tok>`):** Event Grid cannot write dead-letters through a Storage
    Private Endpoint. Azure requires a default-deny storage firewall with **Trusted Azure Services bypass**
    (`bypass: AzureServices`). Keeping `stdlq` as a dedicated account (separate from private Table storage, with
    shared-key and anonymous access disabled) isolates that exception to dead-letter delivery only.

### Hardening from the shipped baseline to fully private

In the shipped baseline, every remaining public service still has local/key auth disabled and requires an authorized
Entra identity. To reach the fully private topology shown in Option 2 for production:

- **Service Bus:** upgrade from `Standard` to `Premium` (~$670/mo), add `pe-sb-<env>-<tok>` +
  `privatelink.servicebus.windows.net`, set `publicNetworkAccess: Disabled`, and keep trusted-service bypass enabled
  for Event Grid push delivery.
- **Event Grid Topic:** add `pe-egt-<env>-<tok>` + `privatelink.eventgrid.azure.net` and set
  `publicNetworkAccess: Disabled`.
- **Container Registry:** upgrade from `Basic` to `Premium` (~$50/mo), add `pe-cr-<env>-<tok>` +
  `privatelink.azurecr.io`, and set `publicNetworkAccess: Disabled` (with `networkRuleBypassOptions: AzureServices`).
- **Azure AI Search (Foundry IQ):** add `pe-srch-<env>-<tok>` + `privatelink.search.windows.net`, disable public
  access, and add a Foundry shared private link.
- **Observability (App Insights & Log Analytics):** deploy an Azure Monitor Private Link Scope (AMPLS) with
  `pe-ampls-<env>` and the Azure Monitor Private DNS zones (`monitor`, `oms.opinsights`, `ods.opinsights`, `agentsvc`).
- **Foundry:** set `publicNetworkAccess: Disabled` and run `azd deploy` from a VNet-hosted CI runner or jump box.

Use the `enable-private-networking` recipe (`.github/prompts/enable-private-networking.prompt.md`) with an AI coding agent
to make these changes in both IaC flavors.

## Operating a private deployment

- **Deploys:** `azd deploy` pushes the agent definition to the Foundry data plane. With the shipped baseline, put
  your workstation or CI runner's public IP in `ALLOWED_IP_ADDRESSES`, or run from inside the VNet. In the fully
  private target (`publicNetworkAccess: Disabled` on Foundry, ACR, and AI Search), run `azd provision` and
  `azd deploy` from inside the VNet (self-hosted runner, Bastion, or VPN).
- **Operator console and live evals** need to reach the internal API (and App Insights `/health` when AMPLS is
  enabled). Run them from inside the VNet, or add a jump box or VPN.
- **The agent subnet is immutable** once the first hosted agent exists. Change the address space (`addressPrefix` in `infra/bicep/modules/network.bicep`, `local.address_prefix` in `infra/terraform/network.tf`) *before* first deploy if 10.40.0.0/16 collides with your network. Changing it later
  means a new Foundry account.
- **NAT Gateway:** In the shipped baseline, outbound calls to public Entra services (Event Grid, Service Bus, ACR)
  egress via `nat-<env>` (`pip-<env>-nat`). In the fully private target, all service data planes use Private Link and
  NAT handles only Entra ID token / Azure control-plane egress (or can be replaced by Azure Firewall for strict FQDN
  egress control).

For Foundry network isolation options (managed VNet, BYO VNet, hybrid), see
[Configure private link for Foundry](https://learn.microsoft.com/azure/foundry/how-to/configure-private-link).
