param name string
param location string
param tags object
param alertEmail string
param serviceBusId string
param eventGridTopicId string
param appInsightsId string
param logAnalyticsId string

resource group 'Microsoft.Insights/actionGroups@2023-01-01' = if (!empty(alertEmail)) {
  name: 'ag-${name}'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: take('triage${uniqueString(name)}', 12)
    enabled: true
    emailReceivers: [ { name: 'operator', emailAddress: alertEmail, useCommonAlertSchema: true } ]
  }
}

var actions = empty(alertEmail) ? [] : [ { actionGroupId: group.id } ]

// Any dead-lettered event means a business event was not triaged by the agent: investigate and replay.
resource deadLetters 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-${name}-dead-letters'
  location: 'global'
  tags: tags
  properties: {
    description: 'Events dead-lettered on the triage queue (runbook: docs/operations.md#dead-letters).'
    severity: 2
    enabled: true
    scopes: [ serviceBusId ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [ { name: 'dlq', metricName: 'DeadletteredMessages', operator: 'GreaterThan', threshold: 0, timeAggregation: 'Maximum', criterionType: 'StaticThresholdCriterion' } ]
    }
    actions: actions
  }
}

resource eventGridDeadLetters 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-${name}-eventgrid-dead-letters'
  location: 'global'
  tags: tags
  properties: {
    description: 'Events dead-lettered by Event Grid before reaching Service Bus (runbook: docs/operations.md#dead-letters).'
    severity: 2
    enabled: true
    scopes: [ eventGridTopicId ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [ { name: 'eventgrid-dlq', metricName: 'DeadLetteredCount', operator: 'GreaterThan', threshold: 0, timeAggregation: 'Total', criterionType: 'StaticThresholdCriterion' } ]
    }
    actions: actions
  }
}

// Agent run failures (the agent fails safe to a human queue, but a burst means something is wrong).
resource agentFailures 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: 'alert-${name}-agent-failures'
  location: location
  tags: tags
  properties: {
    description: 'Hosted agent runs failing (runbook: docs/operations.md#agent-failures).'
    severity: 2
    enabled: true
    scopes: [ appInsightsId ]
    evaluationFrequency: 'PT15M'
    skipQueryValidation: true // tables like ContainerAppConsoleLogs appear only after the first logs arrive
    windowSize: 'PT15M'
    criteria: {
      allOf: [
        {
          query: 'dependencies | where name startswith "invoke_agent" and success == false'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 2
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    actions: { actionGroups: empty(alertEmail) ? [] : [ group.id ] }
  }
}

// API 5xx from Container Apps console logs.
resource apiErrors 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: 'alert-${name}-api-errors'
  location: location
  tags: tags
  properties: {
    description: 'System-of-record API logging errors (runbook: docs/operations.md#api-errors).'
    severity: 3
    enabled: true
    scopes: [ logAnalyticsId ]
    evaluationFrequency: 'PT15M'
    skipQueryValidation: true // tables like ContainerAppConsoleLogs appear only after the first logs arrive
    windowSize: 'PT15M'
    criteria: {
      allOf: [
        {
          query: 'ContainerAppConsoleLogs | where Log has " ERROR "'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 5
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    actions: { actionGroups: empty(alertEmail) ? [] : [ group.id ] }
  }
}
