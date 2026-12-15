// System-of-record API + dispatcher on Azure Container Apps, with a user-assigned identity holding only the
// roles it needs. azd deploys the image to the container app tagged azd-service-name=api.
param name string
param token string
param location string
param tags object
param imageName string
param logAnalyticsId string
param storageName string
param tableEndpoint string
param evidenceBlobEndpoint string
param evidenceContainerName string
param eventGridTopicName string
param eventGridEndpoint string
param serviceBusName string
param queueName string
param accountName string
param projectName string
param projectEndpoint string
param routineName string
param agentName string
param maxInflightAgentRuns int = 4
param agentRunTimeoutSeconds int = 300
param agentRunRetry string = '0'
param adminPrincipalIds string
param agentPrincipalId string
param enablePrivateNetworking bool
param acaSubnetId string
param vnetId string

var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  tableContributor: '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
  eventGridSender: 'd5a91429-5739-47e2-a06b-3470a27159e7'
  serviceBusReceiver: '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0'
  azureAiUser: '53ca6127-db72-4b80-b1b0-d745d6d5456d'
  blobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
}

resource storage 'Microsoft.Storage/storageAccounts@2024-01-01' existing = { name: storageName }
resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2024-01-01' existing = {
  parent: storage
  name: 'default'
}
resource evidenceContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2024-01-01' existing = {
  parent: blobService
  name: evidenceContainerName
}
resource topic 'Microsoft.EventGrid/topics@2025-02-15' existing = { name: eventGridTopicName }
resource sb 'Microsoft.ServiceBus/namespaces@2024-01-01' existing = { name: serviceBusName }
resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = { name: accountName }
resource project 'Microsoft.CognitiveServices/accounts/projects@2026-09-01' existing = {
  parent: account
  name: projectName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-${name}-api'
  location: location
  tags: tags
  properties: { isolationScope: 'Regional' }
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: take('cr${replace(name, '-', '')}${token}', 50)
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, identity.id, roles.acrPull)
  scope: acr
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull) }
}

resource tableRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, identity.id, roles.tableContributor)
  scope: storage
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.tableContributor) }
}

resource evidenceBlobRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(evidenceContainer.id, identity.id, roles.blobDataContributor)
  scope: evidenceContainer
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDataContributor) }
}

resource egRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(topic.id, identity.id, roles.eventGridSender)
  scope: topic
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.eventGridSender) }
}

// Receiver covers receive, complete/abandon and peeking the dead-letter queue (/admin/dlq).
resource sbRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(sb.id, identity.id, roles.serviceBusReceiver)
  scope: sb
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.serviceBusReceiver) }
}

// The dispatcher calls routines/{name}:dispatch_async on the project.
resource aiRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(project.id, identity.id, roles.azureAiUser)
  scope: project
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.azureAiUser) }
}

resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${name}-${token}'
  location: location
  tags: tags
  properties: union({
    workloadProfiles: [ { name: 'Consumption', workloadProfileType: 'Consumption' } ]
    // Logs flow through Azure Monitor diagnostic settings (below), so no workspace shared key is handed to the platform.
    appLogsConfiguration: { destination: 'azure-monitor' }
  }, enablePrivateNetworking ? {
    // Internal: the API is reachable only inside the VNet (the agent sandboxes and your operators via VPN/Bastion).
    vnetConfiguration: { infrastructureSubnetId: acaSubnetId, internal: true }
  } : {})
}

resource envLogs 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: env
  properties: {
    workspaceId: logAnalyticsId
    logAnalyticsDestinationType: 'Dedicated' // ContainerAppConsoleLogs / ContainerAppSystemLogs tables
    logs: [ { categoryGroup: 'allLogs', enabled: true } ]
  }
}

// Internal environments need a private DNS zone so the agent subnet resolves the API's FQDN.
module envDns 'aca-dns.bicep' = if (enablePrivateNetworking) {
  name: 'aca-private-dns'
  params: { defaultDomain: env.properties.defaultDomain, staticIp: env.properties.staticIp, vnetId: vnetId, tags: tags }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${name}-api'
  location: location
  tags: union(tags, { 'azd-service-name': 'api' })
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identity.id}': {} } }
  properties: {
    environmentId: env.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 80, transport: 'auto', allowInsecure: false }
      registries: [ { server: acr.properties.loginServer, identity: identity.id } ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: empty(imageName) ? 'mcr.microsoft.com/k8se/quickstart:latest' : imageName
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
            { name: 'TABLE_ENDPOINT', value: tableEndpoint }
            { name: 'EVIDENCE_BLOB_ENDPOINT', value: evidenceBlobEndpoint }
            { name: 'EVIDENCE_BLOB_CONTAINER', value: evidenceContainerName }
            { name: 'EG_TOPIC_ENDPOINT', value: eventGridEndpoint }
            { name: 'SB_NAMESPACE', value: '${serviceBusName}.servicebus.windows.net' }
            { name: 'SB_QUEUE', value: queueName }
            { name: 'PROJECT_ENDPOINT', value: projectEndpoint }
            { name: 'ROUTINE_NAME', value: routineName }
            { name: 'AGENT_NAME', value: agentName }
            { name: 'MAX_INFLIGHT_AGENT_RUNS', value: string(maxInflightAgentRuns) }
            { name: 'AGENT_RUN_TIMEOUT_SECONDS', value: string(agentRunTimeoutSeconds) }
            { name: 'AGENT_RUN_RETRY', value: agentRunRetry }
            { name: 'ADMIN_PRINCIPAL_IDS', value: adminPrincipalIds }
            { name: 'AGENT_PRINCIPAL_IDS', value: agentPrincipalId }
            { name: 'SERVICE_PRINCIPAL_IDS', value: identity.properties.principalId }
            { name: 'PORT', value: '80' }
          ]
          // The placeholder image (first provision) has no /healthz, so probe only the real API image.
          probes: empty(imageName) ? [] : [
            { type: 'Liveness', httpGet: { path: '/healthz', port: 80 }, periodSeconds: 30, failureThreshold: 5, initialDelaySeconds: 10 }
          ]
        }
      ]
      // One replica: the in-process dispatcher/sweeper are singletons in this reference implementation
      // (split them out before scaling the API horizontally).
      scale: { minReplicas: 1, maxReplicas: 1 }
    }
  }
  dependsOn: [ acrPull ]
}

output url string = 'https://${app.properties.configuration.ingress.fqdn}'
output containerAppName string = app.name
output identityPrincipalId string = identity.properties.principalId
output registryLoginServer string = acr.properties.loginServer
output registryName string = acr.name
