# Same names as infra/bicep/main.bicep outputs: azd stores them as env values for azure.yaml, hooks, console and evals.
locals {
  project_endpoint = "https://${local.account_name}.services.ai.azure.com/api/projects/${local.project_name}"
}

output "AZURE_LOCATION" { value = var.location }
output "AZURE_TENANT_ID" { value = data.azurerm_client_config.current.tenant_id }
output "AZURE_RESOURCE_GROUP" { value = local.resource_group.name }
output "AZURE_AI_ACCOUNT_NAME" { value = azapi_resource.account.name }
output "AZURE_AI_ACCOUNT_ID" { value = azapi_resource.account.id }
output "AZURE_AI_PROJECT_NAME" { value = azapi_resource.project.name }
output "AZURE_AI_PROJECT_ENDPOINT" { value = local.project_endpoint }
output "FOUNDRY_PROJECT_ENDPOINT" { value = local.project_endpoint } # read by the azd agents extension
output "AZURE_AI_PROJECT_ID" { value = azapi_resource.project.id }
output "AZURE_AI_MODEL_DEPLOYMENT_NAME" { value = azapi_resource.model.name }
output "AZURE_CONTAINER_REGISTRY_ENDPOINT" { value = azurerm_container_registry.acr.login_server }
output "AZURE_CONTAINER_REGISTRY_NAME" { value = azurerm_container_registry.acr.name }
output "AZURE_APPLICATION_INSIGHTS_RESOURCE_ID" { value = azurerm_application_insights.appi.id }
output "AZURE_APPLICATION_INSIGHTS_APP_ID" { value = azurerm_application_insights.appi.app_id }
output "AZURE_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID" { value = azurerm_log_analytics_workspace.law.id }
output "API_URL" { value = "https://${azurerm_container_app.api.ingress[0].fqdn}" }
output "API_CONTAINER_APP_NAME" { value = azurerm_container_app.api.name }
output "API_IDENTITY_PRINCIPAL_ID" { value = azurerm_user_assigned_identity.api.principal_id }
output "SERVICE_BUS_NAMESPACE" { value = azurerm_servicebus_namespace.sb.name }
output "EVENT_GRID_TOPIC_ID" { value = azurerm_eventgrid_topic.topic.id }
output "EVENT_GRID_DLQ_CONTAINER_ID" { value = "${azurerm_storage_account.eventgrid_dlq.id}/blobServices/default/containers/${azurerm_storage_container.eventgrid_dlq.name}" }
output "EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME" { value = azurerm_storage_account.eventgrid_dlq.name }
output "EVIDENCE_BLOB_ENDPOINT" { value = azurerm_storage_account.st.primary_blob_endpoint }
output "EVIDENCE_BLOB_CONTAINER" { value = azurerm_storage_container.evidence.name }
output "SERVICE_BUS_QUEUE_ID" { value = azurerm_servicebus_queue.events.id }
output "EVENT_GRID_SUBSCRIPTION_NAME" { value = azurerm_eventgrid_event_subscription.to_queue.name }
output "GROUNDING_MODE" { value = var.grounding_mode }
output "SEARCH_ENDPOINT" { value = local.foundry_iq ? "https://${local.search_name}.search.windows.net" : "" }
output "SEARCH_RESOURCE_ID" { value = local.foundry_iq ? azurerm_search_service.search[0].id : "" }
output "KNOWLEDGE_BASE_NAME" { value = local.foundry_iq ? local.knowledge_base_name : "" }
output "KB_MCP_URL" { value = local.foundry_iq ? local.kb_mcp_url : "" }
output "AGENT_NAME" { value = var.agent_name }
output "ROUTINE_NAME" { value = var.routine_name }
output "PRIVATE_NETWORKING" { value = var.enable_private_networking }
output "EGRESS_POLICY_ID" { value = azapi_resource.egress.id }
output "EGRESS_MODE" { value = var.egress_mode }
