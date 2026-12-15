# System-of-record API + dispatcher on Azure Container Apps. Mirrors infra/bicep/modules/app.bicep.
locals {
  role_def = "/subscriptions/${data.azurerm_subscription.current.subscription_id}/providers/Microsoft.Authorization/roleDefinitions"
}

resource "azurerm_user_assigned_identity" "api" {
  name                = "id-${local.name}-api"
  location            = var.location
  resource_group_name = local.resource_group.name
  isolation_scope     = "Regional"
  tags                = local.tags
}

resource "azurerm_container_registry" "acr" {
  name                = substr("cr${replace(local.name, "-", "")}${local.token}", 0, 50)
  location            = var.location
  resource_group_name = local.resource_group.name
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

locals {
  api_grants = {
    acr      = { scope = azurerm_container_registry.acr.id, role = local.role.acr_pull }
    table    = { scope = azurerm_storage_account.st.id, role = local.role.table_contributor }
    evidence = { scope = azurerm_storage_container.evidence.id, role = local.role.blob_data_contributor }
    eg       = { scope = azurerm_eventgrid_topic.topic.id, role = local.role.eventgrid_sender }
    sb       = { scope = azurerm_servicebus_namespace.sb.id, role = local.role.servicebus_receiver }
    project  = { scope = azapi_resource.project.id, role = local.role.azure_ai_user }
  }
}

resource "azurerm_role_assignment" "api" {
  for_each           = local.api_grants
  scope              = each.value.scope
  role_definition_id = "${local.role_def}/${each.value.role}"
  principal_id       = azurerm_user_assigned_identity.api.principal_id
  principal_type     = "ServicePrincipal"
}

resource "azurerm_container_app_environment" "env" {
  name                = "cae-${local.name}-${local.token}"
  location            = var.location
  resource_group_name = local.resource_group.name
  # Logs flow through the diagnostic setting below, so no workspace shared key is handed to the platform.
  logs_destination               = "azure-monitor"
  infrastructure_subnet_id       = local.private ? azurerm_subnet.aca[0].id : null
  internal_load_balancer_enabled = local.private ? true : null
  tags                           = local.tags
  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

resource "azurerm_monitor_diagnostic_setting" "env_logs" {
  name                           = "to-log-analytics"
  target_resource_id             = azurerm_container_app_environment.env.id
  log_analytics_workspace_id     = azurerm_log_analytics_workspace.law.id
  log_analytics_destination_type = "Dedicated" # ContainerAppConsoleLogs / ContainerAppSystemLogs tables
  enabled_log {
    category_group = "allLogs"
  }
  lifecycle {
    ignore_changes = [log_analytics_destination_type] # Azure doesn't echo it back for this resource type
  }
}

resource "azurerm_private_dns_zone" "aca" {
  count               = local.private ? 1 : 0
  name                = azurerm_container_app_environment.env.default_domain
  resource_group_name = local.resource_group.name
  tags                = local.tags
}

resource "azurerm_private_dns_a_record" "aca" {
  count               = local.private ? 1 : 0
  name                = "*"
  private_dns_zone_id = azurerm_private_dns_zone.aca[0].id
  ttl                 = 300
  records             = [azurerm_container_app_environment.env.static_ip_address]
}

resource "azurerm_private_dns_zone_virtual_network_link" "aca" {
  count                = local.private ? 1 : 0
  name                 = "link-vnet"
  private_dns_zone_id  = azurerm_private_dns_zone.aca[0].id
  virtual_network_id   = azurerm_virtual_network.vnet[0].id
  registration_enabled = false
}

resource "azurerm_container_app" "api" {
  name                         = "ca-${local.name}-api"
  container_app_environment_id = azurerm_container_app_environment.env.id
  resource_group_name          = local.resource_group.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = merge(local.tags, { "azd-service-name" = "api" })

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.api.id]
  }

  registry {
    server   = azurerm_container_registry.acr.login_server
    identity = azurerm_user_assigned_identity.api.id
  }

  ingress {
    external_enabled = true
    target_port      = 80
    transport        = "auto"
    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    # One replica: the in-process dispatcher/sweeper are singletons.
    min_replicas = 1
    max_replicas = 1
    container {
      name   = "api"
      image  = var.api_image_name == "" ? "mcr.microsoft.com/k8se/quickstart:latest" : var.api_image_name
      cpu    = 0.5
      memory = "1Gi"

      dynamic "liveness_probe" {
        for_each = var.api_image_name == "" ? [] : [1]
        content {
          transport               = "HTTP"
          path                    = "/healthz"
          port                    = 80
          interval_seconds        = 30
          failure_count_threshold = 5
          initial_delay           = 10
        }
      }

      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.api.client_id
      }
      env {
        name  = "AZURE_TENANT_ID"
        value = data.azurerm_client_config.current.tenant_id
      }
      env {
        name  = "TABLE_ENDPOINT"
        value = azurerm_storage_account.st.primary_table_endpoint
      }
      env {
        name  = "EVIDENCE_BLOB_ENDPOINT"
        value = azurerm_storage_account.st.primary_blob_endpoint
      }
      env {
        name  = "EVIDENCE_BLOB_CONTAINER"
        value = azurerm_storage_container.evidence.name
      }
      env {
        name  = "EG_TOPIC_ENDPOINT"
        value = azurerm_eventgrid_topic.topic.endpoint
      }
      env {
        name  = "SB_NAMESPACE"
        value = "${azurerm_servicebus_namespace.sb.name}.servicebus.windows.net"
      }
      env {
        name  = "SB_QUEUE"
        value = azurerm_servicebus_queue.events.name
      }
      env {
        name  = "PROJECT_ENDPOINT"
        value = local.project_endpoint
      }
      env {
        name  = "ROUTINE_NAME"
        value = var.routine_name
      }
      env {
        name  = "MAX_INFLIGHT_AGENT_RUNS"
        value = tostring(var.max_inflight_agent_runs)
      }
      env {
        name  = "AGENT_RUN_TIMEOUT_SECONDS"
        value = tostring(var.agent_run_timeout_seconds)
      }
      env {
        name  = "AGENT_RUN_RETRY"
        value = var.agent_run_retry
      }
      env {
        name  = "AGENT_NAME"
        value = var.agent_name
      }
      env {
        name  = "ADMIN_PRINCIPAL_IDS"
        value = var.principal_id
      }
      env {
        name  = "AGENT_PRINCIPAL_IDS"
        value = var.agent_principal_id
      }
      env {
        name  = "SERVICE_PRINCIPAL_IDS"
        value = azurerm_user_assigned_identity.api.principal_id
      }
      env {
        name  = "PORT"
        value = "80"
      }
    }
  }

  depends_on = [azurerm_role_assignment.api]
}
