# Private networking

Set `azd env set ENABLE_PRIVATE_NETWORKING true` before `azd provision`. Both Bicep and Terraform implement it the same way.

## What it changes

<a href="diagrams/architecture-l2-deployment.png"><img alt="L2 Azure Deployment and Network Topology showing the optional VNet 10.40.0.0/16 with snet-aca, snet-agent, snet-pe, Private Endpoints, Private DNS zones and NAT Gateway" src="diagrams/architecture-l2-deployment.png" width="100%"></a>

<sub>Click image to enlarge · [Edit in draw.io](https://app.diagrams.net/#Uhttps%3A%2F%2Fraw.githubusercontent.com%2Fcoreai-microsoft%2Ffoundry-event-driven-agent-accelerator%2Fmain%2Fdocs%2Fdiagrams%2Farchitecture-l2-deployment.drawio) · [source (.drawio)](diagrams/architecture-l2-deployment.drawio)</sub>

The L2 view shows the optional VNet (`10.40.0.0/16`). `snet-agent` (`/24`) hosts the Foundry sandboxes via account
`networkInjections`, `snet-aca` (`/23`) hosts the internal Container Apps environment, and both use NAT egress.
`snet-pe` (`/24`) hosts the Foundry and Table Storage private endpoints. Private DNS covers Cognitive Services,
OpenAI, Foundry (`services.ai`), Table Storage, and the internal Container Apps domain.

| Resource | Default | With private networking |
|---|---|---|
| Foundry account | public, Entra only | **private endpoint**; public data plane limited to `ALLOWED_IP_ADDRESSES` (default deny) |
| Hosted agent sandboxes | Microsoft-managed | **injected into `snet-agent`**, so they reach the internal API privately |
| Claims API (Container Apps) | public ingress, Entra auth | **internal only** (VNet) |
| Table storage | public, Entra only | **private endpoint**, public access disabled |
| Event Grid DLQ Blob storage | public endpoint, firewall default-deny | **unchanged**: firewall default-deny with the trusted Azure services bypass required for Event Grid dead-letter delivery |
| Service Bus (Standard), Event Grid, AI Search | public, Entra only | **unchanged**: public, local auth disabled |

### Why some services stay public

- **Event Grid DLQ storage** needs the trusted Azure services firewall bypass for Event Grid to write with its managed identity. It is a dedicated account, separate from private Table storage; shared-key access and public container access are disabled. The exception permits trusted Azure service traffic, not anonymous access.
- **Service Bus private endpoints** need the Premium tier (about $670/month), which is too much for a demo default.
- **Event Grid push delivery** to Service Bus uses the topic's managed identity on Microsoft's backbone.
- **AI Search** (Foundry IQ mode) is called by Foundry with managed identity.

All three have local (key) auth disabled, so access needs an authorized Entra identity. To make them private for production:

- **Service Bus:** upgrade to Premium and add a private endpoint (plus the `privatelink.servicebus.windows.net` zone).
- **Event Grid:** add a private endpoint for publishing (the API publishes from the VNet).
- **AI Search:** add a private endpoint and a shared private link from Foundry.

Use the `enable-private-networking` recipe (`.github/prompts/enable-private-networking.prompt.md`) with an AI coding agent
to make these changes in both IaC flavors.

## Operating a private deployment

- **Deploys:** `azd deploy` pushes the agent definition to the Foundry data plane. Put your workstation or CI runner's public IP in
  `ALLOWED_IP_ADDRESSES`, or run from inside the VNet (self-hosted runner, Bastion/VPN).
- **Operator console and live evals** need to reach the internal API. Run them from inside the VNet, or add a jump box or
  VPN. The console's `/health` page queries App Insights, which stays public.
- **The agent subnet is immutable** once the first hosted agent exists. Change the address space (`addressPrefix` in `infra/bicep/modules/network.bicep`, `local.address_prefix` in `infra/terraform/network.tf`) *before* first deploy if 10.40.0.0/16 collides with your network. Changing it later
  means a new Foundry account.
- Outbound traffic from the sandboxes and the API goes through the NAT gateway (static egress IP for allow-lists).

For Foundry network isolation options (managed VNet, BYO VNet, hybrid), see
[Configure private link for Foundry](https://learn.microsoft.com/azure/foundry/how-to/configure-private-link).
