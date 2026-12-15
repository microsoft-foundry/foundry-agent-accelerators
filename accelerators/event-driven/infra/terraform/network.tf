# Optional private networking (enable_private_networking = true). Mirrors infra/bicep/modules/network.bicep.
locals {
  address_prefix = "10.40.0.0/16"
  foundry_zones  = ["privatelink.cognitiveservices.azure.com", "privatelink.openai.azure.com", "privatelink.services.ai.azure.com"]
  all_zones      = concat(local.foundry_zones, ["privatelink.table.core.windows.net", "privatelink.blob.core.windows.net"])
}

resource "azurerm_public_ip" "nat" {
  count               = local.private ? 1 : 0
  name                = "pip-${local.name}-nat"
  location            = var.location
  resource_group_name = local.resource_group.name
  sku                 = "Standard"
  allocation_method   = "Static"
  tags                = local.tags
}

resource "azurerm_nat_gateway" "nat" {
  count                   = local.private ? 1 : 0
  name                    = "nat-${local.name}"
  location                = var.location
  resource_group_name     = local.resource_group.name
  sku_name                = "Standard"
  idle_timeout_in_minutes = 10
  tags                    = local.tags
}

resource "azurerm_nat_gateway_public_ip_association" "nat" {
  count                = local.private ? 1 : 0
  nat_gateway_id       = azurerm_nat_gateway.nat[0].id
  public_ip_address_id = azurerm_public_ip.nat[0].id
}

resource "azurerm_virtual_network" "vnet" {
  count               = local.private ? 1 : 0
  name                = "vnet-${local.name}"
  location            = var.location
  resource_group_name = local.resource_group.name
  address_space       = [local.address_prefix]
  tags                = local.tags
}

# Foundry hosted-agent sandboxes (account networkInjections, scenario 'agent'). Immutable after the first agent.
resource "azurerm_subnet" "agent" {
  count                = local.private ? 1 : 0
  name                 = "snet-agent"
  resource_group_name  = local.resource_group.name
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [cidrsubnet(local.address_prefix, 8, 0)]
  delegation {
    name = "aca"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "pe" {
  count                = local.private ? 1 : 0
  name                 = "snet-pe"
  resource_group_name  = local.resource_group.name
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [cidrsubnet(local.address_prefix, 8, 1)]
}

resource "azurerm_subnet" "aca" {
  count                = local.private ? 1 : 0
  name                 = "snet-aca"
  resource_group_name  = local.resource_group.name
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [cidrsubnet(local.address_prefix, 7, 1)]
  delegation {
    name = "aca"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet_nat_gateway_association" "agent" {
  count          = local.private ? 1 : 0
  subnet_id      = azurerm_subnet.agent[0].id
  nat_gateway_id = azurerm_nat_gateway.nat[0].id
}

resource "azurerm_subnet_nat_gateway_association" "aca" {
  count          = local.private ? 1 : 0
  subnet_id      = azurerm_subnet.aca[0].id
  nat_gateway_id = azurerm_nat_gateway.nat[0].id
}

resource "azurerm_private_dns_zone" "zones" {
  for_each            = local.private ? toset(local.all_zones) : toset([])
  name                = each.value
  resource_group_name = local.resource_group.name
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "links" {
  for_each             = azurerm_private_dns_zone.zones
  name                 = "link-vnet-${local.name}"
  private_dns_zone_id  = each.value.id
  virtual_network_id   = azurerm_virtual_network.vnet[0].id
  registration_enabled = false
  tags                 = local.tags
}

resource "azurerm_private_endpoint" "foundry" {
  count               = local.private ? 1 : 0
  name                = "pe-${local.account_name}"
  location            = var.location
  resource_group_name = local.resource_group.name
  subnet_id           = azurerm_subnet.pe[0].id
  tags                = local.tags
  private_service_connection {
    name                           = "foundry"
    private_connection_resource_id = azapi_resource.account.id
    subresource_names              = ["account"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [for z in local.foundry_zones : azurerm_private_dns_zone.zones[z].id]
  }
}

resource "azurerm_private_endpoint" "table" {
  count               = local.private ? 1 : 0
  name                = "pe-${azurerm_storage_account.st.name}-table"
  location            = var.location
  resource_group_name = local.resource_group.name
  subnet_id           = azurerm_subnet.pe[0].id
  tags                = local.tags
  private_service_connection {
    name                           = "table"
    private_connection_resource_id = azurerm_storage_account.st.id
    subresource_names              = ["table"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [azurerm_private_dns_zone.zones["privatelink.table.core.windows.net"].id]
  }
}

resource "azurerm_private_endpoint" "blob" {
  count               = local.private ? 1 : 0
  name                = "pe-${azurerm_storage_account.st.name}-blob"
  location            = var.location
  resource_group_name = local.resource_group.name
  subnet_id           = azurerm_subnet.pe[0].id
  tags                = local.tags
  private_service_connection {
    name                           = "blob"
    private_connection_resource_id = azurerm_storage_account.st.id
    subresource_names              = ["blob"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [azurerm_private_dns_zone.zones["privatelink.blob.core.windows.net"].id]
  }
}
