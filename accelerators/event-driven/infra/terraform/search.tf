# Optional Foundry IQ grounding (grounding_mode = "foundry-iq"). Mirrors infra/bicep/modules/search.bicep.
locals {
  knowledge_base_name = "triage-knowledge"
  search_name         = "srch-${local.name}-${local.token}"
  kb_mcp_url          = "https://${local.search_name}.search.windows.net/knowledgebases/${local.knowledge_base_name}/mcp?api-version=2026-11-01-preview"
  search_grants = local.foundry_iq ? merge(
    var.principal_id == "" ? {} : {
      deployer_index   = { id = var.principal_id, type = var.principal_type, role = local.role.search_index_contrib }
      deployer_service = { id = var.principal_id, type = var.principal_type, role = local.role.search_service_contrib }
    },
    { project_reader = { id = azapi_resource.project.identity[0].principal_id, type = "ServicePrincipal", role = local.role.search_index_reader } },
  ) : {} # the agent identity's Search Index Data Reader is declared in main.tf (azapi_resource_action.agent_role)
}

resource "azurerm_search_service" "search" {
  count                         = local.foundry_iq ? 1 : 0
  name                          = local.search_name
  location                      = var.search_location != "" ? var.search_location : var.location
  resource_group_name           = local.resource_group.name
  sku                           = var.search_sku
  local_authentication_enabled  = false
  semantic_search_sku           = "free"
  public_network_access_enabled = true
  tags                          = local.tags
  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_role_assignment" "search" {
  for_each           = local.search_grants
  scope              = azurerm_search_service.search[0].id
  role_definition_id = "${local.role_def}/${each.value.role}"
  principal_id       = each.value.id
  principal_type     = each.value.type
}

# MCP connection to the knowledge base, authenticated as the calling agent (for a Foundry Toolbox; docs/options.md).
resource "azapi_resource" "kb_connection" {
  count                     = local.foundry_iq ? 1 : 0
  type                      = "Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01"
  name                      = "kb-${local.knowledge_base_name}"
  parent_id                 = azapi_resource.project.id
  schema_validation_enabled = false
  body = {
    properties = {
      category      = "RemoteTool"
      target        = local.kb_mcp_url
      authType      = "AgenticIdentityToken"
      isSharedToAll = true
      audience      = "https://search.azure.com/"
      metadata      = { type = "knowledgeBase_MCP" }
    }
  }
}
