---
name: event-driven-enable-private-networking
description: Deploy the event-driven agent accelerator with private networking. Use when the user asks for network isolation, private endpoints or a virtual network.
---

> Work in `accelerators/event-driven/`: run commands from that folder, and read its `AGENTS.md` first. Paths below are relative to it.

Deploy with network isolation. Read docs/private-networking.md first and tell the user what changes.

1. `azd env set ENABLE_PRIVATE_NETWORKING true`.
2. `azd env set ALLOWED_IP_ADDRESSES <your public IP>[,<CI runner IPs>]` so `azd deploy` can still reach the
   Foundry account from outside the VNet (find yours with `curl https://api.ipify.org`).
3. `azd provision`: adds a VNet with a NAT gateway, private endpoints + private DNS for the Foundry account and
   Table storage (storage public access off), VNet injection for hosted agents, and an internal-only Container
   Apps environment for the API. Service Bus (Standard), Event Grid and AI Search stay on public endpoints with
   Entra-only auth; moving them private needs Service Bus Premium and extra endpoints (docs/private-networking.md).
4. `azd deploy`.
5. The local console can't reach the internal API from outside the VNet. Use a jumpbox/VPN/Bastion, or run
   `python evals/run_evals.py --live` from a runner inside the VNet.

Make infrastructure edits in both infra/bicep/modules/network.bicep and infra/terraform/network.tf.