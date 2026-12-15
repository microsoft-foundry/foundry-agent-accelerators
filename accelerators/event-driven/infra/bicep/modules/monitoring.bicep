param name string
param token string
param location string
param tags object

resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${name}-${token}'
  location: location
  tags: tags
  // Entra-only: no workspace shared keys (Container Apps logs arrive through diagnostic settings, app.bicep).
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: 30, features: { disableLocalAuth: true } }
}

// Entra-only ingestion: no instrumentation-key writes. The Foundry project and the hosted agent identity publish
// telemetry with Monitoring Metrics Publisher (foundry.bicep). The connection string below is an endpoint
// identifier, not a credential, once local auth is disabled.
resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${name}-${token}'
  location: location
  tags: tags
  kind: 'web'
  properties: { Application_Type: 'web', WorkspaceResourceId: law.id, DisableLocalAuth: true }
}

// Operations workbook: agent runs, latency, routes, rejections and errors (KQL mirrors src/console/health_queries.py).
resource workbook 'Microsoft.Insights/workbooks@2023-06-01' = {
  name: guid(appi.id, 'triage-workbook')
  location: location
  tags: tags
  kind: 'shared'
  properties: {
    displayName: 'Triage agent operations (${name})'
    category: 'workbook'
    sourceId: appi.id
    // Shared with Terraform (infra/terraform/monitoring.tf) so both IaC flavors deploy the same workbook.
    serializedData: string(loadJsonContent('../../shared/workbook.json'))
  }
}

output logAnalyticsId string = law.id
output logAnalyticsName string = law.name
output appInsightsId string = appi.id
output appInsightsName string = appi.name
output appInsightsAppId string = appi.properties.AppId
output appInsightsConnectionString string = appi.properties.ConnectionString
