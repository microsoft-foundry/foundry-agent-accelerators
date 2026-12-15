locals {
  token = substr(lower(sha1("${data.azurerm_subscription.current.id}|${var.environment_name}|${var.location}")), 0, 6)
  name  = lower(replace(var.environment_name, "_", "-"))
  tags = merge(
    { "azd-env-name" = var.environment_name, solution = "foundry-event-driven-agent-accelerator" },
    { for kv in split(",", var.resource_tags) : trimspace(split("=", kv)[0]) => trimspace(join("=", slice(split("=", kv), 1, length(split("=", kv))))) if strcontains(kv, "=") }
  )
  allowed_ips  = [for ip in split(",", var.allowed_ip_addresses) : trimspace(ip) if trimspace(ip) != ""]
  foundry_iq   = var.grounding_mode == "foundry-iq"
  private      = var.enable_private_networking
  account_name = "ai-${local.name}-${local.token}"
  project_name = "proj-${local.name}"
  resource_group = var.existing_resource_group == "" ? {
    id   = azurerm_resource_group.rg[0].id
    name = azurerm_resource_group.rg[0].name
    } : {
    id   = data.azurerm_resource_group.existing[0].id
    name = data.azurerm_resource_group.existing[0].name
  }
  role = {
    azure_ai_user          = "53ca6127-db72-4b80-b1b0-d745d6d5456d"
    acr_pull               = "7f951dda-4ed3-4680-a7ca-43fe172d538d"
    table_contributor      = "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"
    eventgrid_sender       = "d5a91429-5739-47e2-a06b-3470a27159e7"
    servicebus_receiver    = "4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0"
    servicebus_sender      = "69a216fc-b8fb-44d8-bc22-1f3c2cd27a39"
    search_index_reader    = "1407120a-92aa-4202-b7e9-c0e197c71c8f"
    search_index_contrib   = "8ebe5a00-799e-43f5-93ac-243d3dce84a7"
    search_service_contrib = "7ca78c08-252a-4471-8644-bb5ff32d4ba0"
    metrics_publisher      = "3913510d-42f4-4e42-8a64-420c390055eb"
    blob_data_contributor  = "ba92f5b4-2d11-453d-a403-e96b0029c9fe"
  }
  # ARM guid() namespace: uuidv5(this, "<scope>-<principal>-<role>") == Bicep guid(scope, principal, role).
  arm_guid_ns = "11fb06fb-712d-4ddd-98c7-e71bbd588830"
}

moved {
  from = azurerm_resource_group.rg
  to   = azurerm_resource_group.rg[0]
}

resource "azurerm_resource_group" "rg" {
  count    = var.existing_resource_group == "" ? 1 : 0
  name     = "rg-${var.environment_name}"
  location = var.location
  tags     = local.tags
}

data "azurerm_resource_group" "existing" {
  count = var.existing_resource_group == "" ? 0 : 1
  name  = var.existing_resource_group
}

# ---------------------------------------------------------------- monitoring
resource "azurerm_log_analytics_workspace" "law" {
  name                = "log-${local.name}-${local.token}"
  location            = var.location
  resource_group_name = local.resource_group.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  # Entra-only: no workspace shared keys (Container Apps logs arrive through a diagnostic setting, app.tf).
  local_authentication_enabled = false
  tags                         = local.tags
}

resource "azurerm_application_insights" "appi" {
  name                = "appi-${local.name}-${local.token}"
  location            = var.location
  resource_group_name = local.resource_group.name
  workspace_id        = azurerm_log_analytics_workspace.law.id
  application_type    = "web"
  # Entra-only ingestion; the project and agent identities publish with Monitoring Metrics Publisher.
  local_authentication_enabled = false
  tags                         = local.tags
}

# Same workbook as Bicep (infra/shared/workbook.json).
resource "azurerm_application_insights_workbook" "ops" {
  name                = uuidv5("url", azurerm_application_insights.appi.id)
  location            = var.location
  resource_group_name = local.resource_group.name
  display_name        = "Triage agent operations (${local.name})"
  source_id           = lower(azurerm_application_insights.appi.id)
  category            = "workbook"
  data_json           = file("${path.module}/../shared/workbook.json")
  tags                = local.tags
}

# ---------------------------------------------------------------- Foundry (azapi: newest resource shapes)
resource "azapi_resource" "account" {
  type                      = "Microsoft.CognitiveServices/accounts@2026-09-01"
  name                      = local.account_name
  parent_id                 = local.resource_group.id
  location                  = var.location
  tags                      = local.tags
  schema_validation_enabled = false
  identity {
    type = "SystemAssigned"
  }
  body = {
    kind = "AIServices"
    sku  = { name = "S0" }
    properties = merge({
      customSubDomainName    = local.account_name
      allowProjectManagement = true
      disableLocalAuth       = true
      publicNetworkAccess    = "Enabled"
      }, [for _ in(local.private ? [1] : []) : {
        networkAcls = {
          defaultAction       = "Deny"
          bypass              = "AzureServices"
          ipRules             = [for ip in local.allowed_ips : { value = ip }]
          virtualNetworkRules = []
        }
        # Hosted-agent sandboxes join snet-agent. Immutable once the first hosted agent exists.
        networkInjections = [{ scenario = "agent", subnetArmId = azurerm_subnet.agent[0].id, useMicrosoftManagedNetwork = false }]
    }]...)
  }
  response_export_values = ["properties.endpoint"]
}

resource "azapi_resource" "project" {
  type                      = "Microsoft.CognitiveServices/accounts/projects@2026-09-01"
  name                      = local.project_name
  parent_id                 = azapi_resource.account.id
  location                  = var.location
  tags                      = local.tags
  schema_validation_enabled = false
  identity {
    type = "SystemAssigned"
  }
  body = {
    properties = { displayName = "Triage agent (${local.name})", description = "Event-driven triage hosted agent" }
  }
}

resource "azapi_resource" "model" {
  type                      = "Microsoft.CognitiveServices/accounts/deployments@2026-09-01"
  name                      = var.model_name
  parent_id                 = azapi_resource.account.id
  schema_validation_enabled = false
  body = {
    sku        = { name = var.model_sku_name, capacity = var.model_capacity }
    properties = { model = { format = "OpenAI", name = var.model_name, version = var.model_version } }
  }
  depends_on = [azapi_resource.project]
}

# Project tracing: hosted agents export OpenTelemetry here (Foundry portal > Tracing). Entra-authenticated:
# https://learn.microsoft.com/azure/foundry/observability/how-to/trace-ingestion-entra-authentication
resource "azapi_resource" "appinsights_connection" {
  type                      = "Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01"
  name                      = "appinsights"
  parent_id                 = azapi_resource.project.id
  schema_validation_enabled = false
  body = {
    properties = {
      category = "AppInsights"
      target   = azurerm_application_insights.appi.id
      authType = "ProjectManagedIdentity"
      # The service stores false for identity-auth connections; declaring true would drift on every apply.
      isSharedToAll = false
      metadata = {
        ApiType                             = "Azure"
        ResourceId                          = azurerm_application_insights.appi.id
        ApplicationInsightsConnectionString = azurerm_application_insights.appi.connection_string
      }
    }
  }
}

resource "azurerm_role_assignment" "project_telemetry" {
  name               = uuidv5(local.arm_guid_ns, "${azurerm_application_insights.appi.id}-${azapi_resource.project.id}-${local.role.metrics_publisher}")
  scope              = azurerm_application_insights.appi.id
  role_definition_id = "${local.role_def}/${local.role.metrics_publisher}"
  principal_id       = azapi_resource.project.identity[0].principal_id
  principal_type     = "ServicePrincipal"
}

# Hosted agent identity roles. The identity exists only after the first `azd deploy`; the postdeploy hook grants these
# with the same deterministic names (ARM guid()), then records AGENT_PRINCIPAL_ID so every later provision declares
# them here. PUT is idempotent, so the hook-created assignments are adopted instead of failing with RoleAssignmentExists.
locals {
  agent_grants = var.agent_principal_id == "" ? {} : merge(
    {
      ai_user   = { scope = azapi_resource.account.id, role = local.role.azure_ai_user }
      telemetry = { scope = azurerm_application_insights.appi.id, role = local.role.metrics_publisher }
    },
    local.foundry_iq ? { search_reader = { scope = azurerm_search_service.search[0].id, role = local.role.search_index_reader } } : {}
  )
}

resource "azapi_resource_action" "agent_role" {
  for_each    = local.agent_grants
  type        = "Microsoft.Authorization/roleAssignments@2022-04-01"
  resource_id = "${each.value.scope}/providers/Microsoft.Authorization/roleAssignments/${uuidv5(local.arm_guid_ns, "${each.value.scope}-${var.agent_principal_id}-${each.value.role}")}"
  method      = "PUT"
  body = {
    properties = {
      principalId      = var.agent_principal_id
      principalType    = "ServicePrincipal"
      roleDefinitionId = "${local.role_def}/${each.value.role}"
    }
  }
}

resource "azurerm_role_assignment" "deployer_ai_user" {
  count              = var.principal_id == "" ? 0 : 1
  scope              = azapi_resource.account.id
  role_definition_id = "/subscriptions/${data.azurerm_subscription.current.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/${local.role.azure_ai_user}"
  principal_id       = var.principal_id
  principal_type     = var.principal_type
}

# Hosted-agent network egress policy (default deny), same as infra/bicep/modules/egress.bicep. azure.yaml attaches it
# through EGRESS_POLICY_ID. Foundry's required platform connectivity is allowed separately by the service.
locals {
  egress_hosts = concat(
    [azurerm_container_app.api.ingress[0].fqdn],
    local.foundry_iq ? ["${local.search_name}.search.windows.net"] : [],
    [for s in ["services.ai.azure.com", "openai.azure.com", "cognitiveservices.azure.com"] : "${local.account_name}.${s}"],
    ["*.applicationinsights.azure.com", "*.monitor.azure.com"],
  )
}

resource "azapi_resource" "egress" {
  type                      = "Microsoft.CognitiveServices/accounts/raiPolicies@2026-09-01"
  name                      = "egress-${local.name}"
  parent_id                 = azapi_resource.account.id
  schema_validation_enabled = false
  body = {
    properties = {
      mode           = "Blocking"
      basePolicyName = "Microsoft.DefaultV2"
      contentFilters = [for f in setproduct(["Hate", "Sexual", "Violence", "Selfharm"], ["Prompt", "Completion"]) :
      { name = f[0], source = f[1], severityThreshold = "Medium", blocking = true, enabled = true }]
      egressPolicy = {
        mode          = var.egress_mode
        defaultAction = "Deny"
        rules = [for i, h in local.egress_hosts :
        { name = "allow-${i}", ruleType = "Fqdn", match = { host = h }, action = { actionType = "Allow" } }]
      }
    }
  }
}

# ---------------------------------------------------------------- system of record (Table Storage, Entra-only)
resource "azurerm_storage_account" "st" {
  name                            = substr("st${replace(local.name, "-", "")}${local.token}", 0, 24)
  location                        = var.location
  resource_group_name             = local.resource_group.name
  account_kind                    = "StorageV2"
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  public_network_access           = local.private ? "Disabled" : "Enabled"
  default_to_oauth_authentication = true
  # Public mode relies on the service default (Allow); an explicit Allow block reads back empty and drifts.
  dynamic "network_rules" {
    for_each = local.private ? [1] : []
    content {
      default_action = "Deny"
      bypass         = ["AzureServices"]
    }
  }
  tags = local.tags
}

resource "azurerm_storage_container" "eventgrid_dlq" {
  name                  = "eventgrid-deadletters"
  storage_account_id    = azurerm_storage_account.eventgrid_dlq.id
  container_access_type = "private"
}

resource "azurerm_storage_container" "evidence" {
  name                  = "evidence"
  storage_account_id    = azurerm_storage_account.st.id
  container_access_type = "private"
}

resource "azurerm_storage_account" "eventgrid_dlq" {
  name                            = substr("stdlq${replace(local.name, "-", "")}${local.token}", 0, 24)
  location                        = var.location
  resource_group_name             = local.resource_group.name
  account_kind                    = "StorageV2"
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  public_network_access           = "Enabled"
  default_to_oauth_authentication = true
  network_rules {
    default_action = "Deny"
    bypass         = ["AzureServices"]
  }
  tags = local.tags
}

# ---------------------------------------------------------------- business events: Event Grid -> Service Bus
resource "azurerm_eventgrid_topic" "topic" {
  name                = "egt-${local.name}-${local.token}"
  location            = var.location
  resource_group_name = local.resource_group.name
  input_schema        = "CloudEventSchemaV1_0"
  local_auth_enabled  = false
  identity {
    type = "SystemAssigned"
  }
  tags = local.tags
}

resource "azurerm_servicebus_namespace" "sb" {
  name                = "sb-${local.name}-${local.token}"
  location            = var.location
  resource_group_name = local.resource_group.name
  sku                 = "Standard"
  local_auth_enabled  = false
  minimum_tls_version = "1.2"
  tags                = local.tags
}

resource "azurerm_servicebus_queue" "events" {
  name                                    = "triage-events"
  namespace_id                            = azurerm_servicebus_namespace.sb.id
  max_delivery_count                      = 5
  lock_duration                           = "PT2M"
  requires_duplicate_detection            = true
  duplicate_detection_history_time_window = "PT10M"
  dead_lettering_on_message_expiration    = true
}

resource "azurerm_role_assignment" "topic_to_queue" {
  scope              = azurerm_servicebus_queue.events.id
  role_definition_id = "/subscriptions/${data.azurerm_subscription.current.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/${local.role.servicebus_sender}"
  principal_id       = azurerm_eventgrid_topic.topic.identity[0].principal_id
  principal_type     = "ServicePrincipal"
}

resource "azurerm_role_assignment" "topic_to_eventgrid_dlq" {
  scope              = azurerm_storage_account.eventgrid_dlq.id
  role_definition_id = "${local.role_def}/${local.role.blob_data_contributor}"
  principal_id       = azurerm_eventgrid_topic.topic.identity[0].principal_id
  principal_type     = "ServicePrincipal"
}

# Event Grid validates the topic identity's delivery and dead-letter roles when the subscription is created; depending on
# the container app (the slowest resource) gives those roles time to propagate on a first deploy. The dead-letter role
# must be at storage-account scope: Event Grid rejects a container-scoped grant.
resource "azurerm_eventgrid_event_subscription" "to_queue" {
  name                  = "to-triage-events"
  scope                 = azurerm_eventgrid_topic.topic.id
  event_delivery_schema = "CloudEventSchemaV1_0"
  service_bus_queue_id  = azurerm_servicebus_queue.events.id
  delivery_identity {
    type = "SystemAssigned"
  }
  dead_letter_identity {
    type = "SystemAssigned"
  }
  storage_blob_dead_letter_destination {
    storage_account_id          = azurerm_storage_account.eventgrid_dlq.id
    storage_blob_container_name = azurerm_storage_container.eventgrid_dlq.name
  }
  retry_policy {
    max_delivery_attempts = 30
    event_time_to_live    = 1440
  }
  depends_on = [
    azurerm_role_assignment.topic_to_queue,
    azurerm_role_assignment.topic_to_eventgrid_dlq,
    azurerm_container_app.api,
  ]
}