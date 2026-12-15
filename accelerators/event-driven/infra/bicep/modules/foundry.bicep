param name string
param token string
param location string
param tags object
param modelName string
param modelVersion string
param modelSkuName string
param modelCapacity int
param appInsightsName string
@secure()
param appInsightsConnectionString string
param principalId string
param principalType string
@description('Hosted agent identity; empty until the first `azd deploy` creates it (postdeploy then records AGENT_PRINCIPAL_ID).')
param agentPrincipalId string = ''
param enablePrivateNetworking bool
param allowedIpAddresses array
param agentSubnetId string
param peSubnetId string
param dnsZoneIds array

var accountName = 'ai-${name}-${token}'
var projectName = 'proj-${name}'
var azureAiUser = '53ca6127-db72-4b80-b1b0-d745d6d5456d'
var monitoringMetricsPublisher = '3913510d-42f4-4e42-8a64-420c390055eb'
var ipRules = [for ip in allowedIpAddresses: { value: ip }]

resource appi 'Microsoft.Insights/components@2020-02-02' existing = { name: appInsightsName }

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' = {
  name: accountName
  location: location
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: union({
    customSubDomainName: accountName
    allowProjectManagement: true
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }, enablePrivateNetworking ? {
    // Data plane reachable only from the VNet (private endpoint) and the listed operator / CI IPs.
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'AzureServices'
      ipRules: ipRules
      virtualNetworkRules: []
    }
    // Hosted-agent sandboxes join snet-agent. Immutable once the first hosted agent exists.
    networkInjections: [ { scenario: 'agent', subnetArmId: agentSubnetId, useMicrosoftManagedNetwork: false } ]
  } : {})
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2026-09-01' = {
  parent: account
  name: projectName
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: { displayName: 'Triage agent (${name})', description: 'Event-driven triage hosted agent' }
}

resource model 'Microsoft.CognitiveServices/accounts/deployments@2026-09-01' = {
  parent: account
  name: modelName
  sku: { name: modelSkuName, capacity: modelCapacity }
  properties: { model: { format: 'OpenAI', name: modelName, version: modelVersion } }
  dependsOn: [ project ]
}

// Project tracing: hosted agents export OpenTelemetry here (Foundry portal > Tracing). Entra-authenticated:
// Foundry ingests server-side traces as the project identity; the agent's own spans use the agent identity.
// https://learn.microsoft.com/azure/foundry/observability/how-to/trace-ingestion-entra-authentication
resource appiConn 'Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01' = {
  parent: project
  name: 'appinsights'
  properties: {
    category: 'AppInsights'
    target: appi.id
    #disable-next-line BCP036 // newer than the published type definitions
    authType: 'ProjectManagedIdentity'
    isSharedToAll: false // the service stores false for identity-auth connections
    metadata: { ApiType: 'Azure', ResourceId: appi.id, ApplicationInsightsConnectionString: appInsightsConnectionString }
  }
}

resource projectTelemetry 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appi.id, project.id, monitoringMetricsPublisher)
  scope: appi
  properties: {
    principalId: project.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', monitoringMetricsPublisher)
  }
}

// Hosted agent identity: model calls (Azure AI User) and trace export (Monitoring Metrics Publisher). The identity
// exists only after the first `azd deploy`; postdeploy grants these with the same deterministic names, then records
// AGENT_PRINCIPAL_ID so every later provision declares them here.
resource agentAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(agentPrincipalId)) {
  name: guid(account.id, agentPrincipalId, azureAiUser)
  scope: account
  properties: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiUser)
  }
}

resource agentTelemetry 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(agentPrincipalId)) {
  name: guid(appi.id, agentPrincipalId, monitoringMetricsPublisher)
  scope: appi
  properties: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', monitoringMetricsPublisher)
  }
}

// The deployer builds/deploys agents, creates routines and runs evals.
resource deployerAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(principalId)) {
  name: guid(account.id, principalId, azureAiUser)
  scope: account
  properties: {
    principalId: principalId
    principalType: principalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiUser)
  }
}

resource pe 'Microsoft.Network/privateEndpoints@2024-05-01' = if (enablePrivateNetworking) {
  name: 'pe-${accountName}'
  location: location
  tags: tags
  properties: {
    subnet: { id: peSubnetId }
    privateLinkServiceConnections: [ { name: 'foundry', properties: { privateLinkServiceId: account.id, groupIds: [ 'account' ] } } ]
  }
}

resource peDns 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = if (enablePrivateNetworking) {
  parent: pe
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [for (z, i) in dnsZoneIds: { name: 'zone${i}', properties: { privateDnsZoneId: z } }]
  }
}

output accountName string = account.name
output accountId string = account.id
output projectName string = project.name
output projectId string = project.id
output projectEndpoint string = 'https://${accountName}.services.ai.azure.com/api/projects/${projectName}'
output projectPrincipalId string = project.identity.principalId
output modelDeploymentName string = model.name
