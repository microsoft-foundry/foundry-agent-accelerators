# Operational alerts. Mirrors infra/bicep/modules/alerts.bicep (runbooks in docs/operations.md).
resource "azurerm_monitor_action_group" "ops" {
  count               = var.alert_email == "" ? 0 : 1
  name                = "ag-${local.name}"
  resource_group_name = local.resource_group.name
  short_name          = substr("triage${local.token}", 0, 12)
  tags                = local.tags
  email_receiver {
    name                    = "operator"
    email_address           = var.alert_email
    use_common_alert_schema = true
  }
}

resource "azurerm_monitor_metric_alert" "dead_letters" {
  name                = "alert-${local.name}-dead-letters"
  resource_group_name = local.resource_group.name
  scopes              = [azurerm_servicebus_namespace.sb.id]
  description         = "Events dead-lettered on the triage queue (runbook: docs/operations.md#dead-letters)."
  severity            = 2
  frequency           = "PT5M"
  window_size         = "PT15M"
  tags                = local.tags
  criteria {
    metric_namespace = "Microsoft.ServiceBus/namespaces"
    metric_name      = "DeadletteredMessages"
    aggregation      = "Maximum"
    operator         = "GreaterThan"
    threshold        = 0
  }
  dynamic "action" {
    for_each = azurerm_monitor_action_group.ops
    content {
      action_group_id = action.value.id
    }
  }
}

resource "azurerm_monitor_metric_alert" "eventgrid_dead_letters" {
  name                = "alert-${local.name}-eventgrid-dead-letters"
  resource_group_name = local.resource_group.name
  scopes              = [azurerm_eventgrid_topic.topic.id]
  description         = "Events dead-lettered by Event Grid before reaching Service Bus (runbook: docs/operations.md#dead-letters)."
  severity            = 2
  frequency           = "PT5M"
  window_size         = "PT15M"
  tags                = local.tags
  criteria {
    metric_namespace = "Microsoft.EventGrid/topics"
    metric_name      = "DeadLetteredCount"
    aggregation      = "Total"
    operator         = "GreaterThan"
    threshold        = 0
  }
  dynamic "action" {
    for_each = azurerm_monitor_action_group.ops
    content {
      action_group_id = action.value.id
    }
  }
}

resource "azurerm_monitor_scheduled_query_rules_alert_v2" "agent_failures" {
  name                  = "alert-${local.name}-agent-failures"
  resource_group_name   = local.resource_group.name
  location              = var.location
  scopes                = [azurerm_application_insights.appi.id]
  description           = "Hosted agent runs failing (runbook: docs/operations.md#agent-failures)."
  severity              = 2
  evaluation_frequency  = "PT15M"
  skip_query_validation = true # tables like ContainerAppConsoleLogs appear only after the first logs arrive
  window_duration       = "PT15M"
  tags                  = local.tags
  criteria {
    query                   = "dependencies | where name startswith \"invoke_agent\" and success == false"
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 2
    failing_periods {
      number_of_evaluation_periods             = 1
      minimum_failing_periods_to_trigger_alert = 1
    }
  }
  dynamic "action" {
    for_each = length(azurerm_monitor_action_group.ops) > 0 ? [1] : [] # an empty block reads back absent and drifts
    content {
      action_groups = [for g in azurerm_monitor_action_group.ops : g.id]
    }
  }
}

resource "azurerm_monitor_scheduled_query_rules_alert_v2" "api_errors" {
  name                  = "alert-${local.name}-api-errors"
  resource_group_name   = local.resource_group.name
  location              = var.location
  scopes                = [azurerm_log_analytics_workspace.law.id]
  description           = "System-of-record API logging errors (runbook: docs/operations.md#api-errors)."
  severity              = 3
  evaluation_frequency  = "PT15M"
  skip_query_validation = true # tables like ContainerAppConsoleLogs appear only after the first logs arrive
  window_duration       = "PT15M"
  tags                  = local.tags
  criteria {
    query                   = "ContainerAppConsoleLogs | where Log has \" ERROR \""
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 5
    failing_periods {
      number_of_evaluation_periods             = 1
      minimum_failing_periods_to_trigger_alert = 1
    }
  }
  dynamic "action" {
    for_each = length(azurerm_monitor_action_group.ops) > 0 ? [1] : [] # an empty block reads back absent and drifts
    content {
      action_groups = [for g in azurerm_monitor_action_group.ops : g.id]
    }
  }
}
