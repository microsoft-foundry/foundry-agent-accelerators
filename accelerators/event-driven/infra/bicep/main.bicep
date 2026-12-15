// Foundry Event-Driven Agent Accelerator - Bicep entry point (azd: infra.provider = bicep, infra.path = infra/bicep).
// Terraform equivalent: infra/terraform. Every option below is documented in docs/options.md.
targetScope = 'subscription'

@minLength(1)
@maxLength(40)
@description('azd environment name; used in every resource name.')
param environmentName string

@description('Region for all resources. Must offer Foundry hosted agents and the chosen model (see docs/deployment.md).')
param location string

@description('Existing resource group in this subscription to deploy into without managing the group. Empty creates rg-<environmentName>.')
param existingResourceGroup string = ''

@description('Object id of the deployer (azd sets AZURE_PRINCIPAL_ID). Gets operator roles on the API and data-plane roles for setup.')
param principalId string = ''

@allowed([ 'User', 'ServicePrincipal' ])
param principalType string = 'User'

@description('Extra tags merged onto every resource as key=value pairs, e.g. Owner=me,CostCenter=123 (azd env RESOURCE_TAGS).')
param resourceTags string = ''

@description('Model deployment name/model/version/capacity (thousands of TPM).')
param modelName string = 'gpt-4.1-mini'
param modelVersion string = '2025-04-14'
param modelSkuName string = 'GlobalStandard'
param modelCapacity int = 50

@allowed([ 'bundled', 'foundry-iq', 'none' ])
@description('Grounding: bundled keyword search over src/agent/knowledge (no extra resources) or a Foundry IQ knowledge base on Azure AI Search.')
param groundingMode string = 'bundled'

@allowed([ 'basic', 'standard' ])
param searchSku string = 'basic'

@description('Region for Azure AI Search (foundry-iq only). Empty = same as location; set it when that region has no Search capacity.')
param searchLocation string = ''

@description('Deploy VNet, private endpoints, VNet-injected hosted agents and an internal API (docs/private-networking.md).')
param enablePrivateNetworking bool = false

@description('Comma-separated public IPs/CIDRs allowed to reach the Foundry account when private networking is on (your workstation / CI runner).')
param allowedIpAddresses string = ''

@allowed([ 'Enforced', 'Audit' ])
@description('Hosted-agent network egress policy mode (default deny either way): Enforced blocks unlisted hosts, Audit only logs them.')
param egressMode string = 'Enforced'

@description('Principal id of the deployed hosted agent identity (set automatically by the postdeploy hook).')
param agentPrincipalId string = ''

@description('API container image; azd sets SERVICE_API_IMAGE_NAME after the first deploy so re-provisioning keeps it.')
param apiImageName string = ''

@description('Email for operational alerts (dead letters, API 5xx). Empty = alerts without notifications.')
param alertEmail string = ''

param agentName string = 'claims-triage'
param routineName string = 'rt-triage'
@minValue(1)
@description('Maximum number of active hosted-agent runs admitted by the API dispatcher.')
param maxInflightAgentRuns int = 4
@minValue(1)
@description('Seconds before the API run watchdog fences an unfinished agent run.')
param agentRunTimeoutSeconds int = 300
@allowed([ '0', '1' ])
@description('Re-dispatch a watchdog-failed agent run once before escalation.')
param agentRunRetry string = '0'

var token = take(uniqueString(subscription().id, environmentName, location), 6)
var name = toLower(replace(environmentName, '_', '-'))
var rgName = empty(existingResourceGroup) ? 'rg-${environmentName}' : existingResourceGroup
var deploymentPrefix = empty(existingResourceGroup) ? '' : '${name}-'
var allTags = union({ 'azd-env-name': environmentName, solution: 'foundry-event-driven-agent-accelerator' }, extraTags)
var tagPairs = filter(map(split(resourceTags, ','), kv => trim(kv)), kv => contains(kv, '='))
var extraTags = toObject(tagPairs, kv => trim(split(kv, '=')[0]), kv => trim(substring(kv, indexOf(kv, '=') + 1)))
var allowedIps = filter(map(split(allowedIpAddresses, ','), ip => trim(ip)), ip => !empty(ip))

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = if (empty(existingResourceGroup)) {
  name: rgName
  location: location
  tags: allTags
}

module monitoring 'modules/monitoring.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}monitoring'
  params: { name: name, token: token, location: location, tags: allTags }
  dependsOn: [ rg ]
}

module network 'modules/network.bicep' = if (enablePrivateNetworking) {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}network'
  params: { name: name, location: location, tags: allTags }
  dependsOn: [ rg ]
}

module foundry 'modules/foundry.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}foundry'
  params: {
    name: name
    token: token
    location: location
    tags: allTags
    modelName: modelName
    modelVersion: modelVersion
    modelSkuName: modelSkuName
    modelCapacity: modelCapacity
    appInsightsName: monitoring.outputs.appInsightsName
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    principalId: principalId
    principalType: principalType
    agentPrincipalId: agentPrincipalId
    enablePrivateNetworking: enablePrivateNetworking
    allowedIpAddresses: allowedIps
    agentSubnetId: enablePrivateNetworking ? network!.outputs.agentSubnetId : ''
    peSubnetId: enablePrivateNetworking ? network!.outputs.peSubnetId : ''
    dnsZoneIds: enablePrivateNetworking ? network!.outputs.foundryDnsZoneIds : []
  }
}

module storage 'modules/storage.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}storage'
  params: {
    name: name
    token: token
    location: location
    tags: allTags
    eventGridTopicPrincipalId: messaging.outputs.topicPrincipalId
    enablePrivateNetworking: enablePrivateNetworking
    peSubnetId: enablePrivateNetworking ? network!.outputs.peSubnetId : ''
    tableDnsZoneId: enablePrivateNetworking ? network!.outputs.tableDnsZoneId : ''
    blobDnsZoneId: enablePrivateNetworking ? network!.outputs.blobDnsZoneId : ''
  }
}

module messaging 'modules/messaging.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}messaging'
  params: { name: name, token: token, location: location, tags: allTags }
  dependsOn: [ rg ]
}

module search 'modules/search.bicep' = if (groundingMode == 'foundry-iq') {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}search'
  params: {
    name: name
    token: token
    location: empty(searchLocation) ? location : searchLocation
    tags: allTags
    sku: searchSku
    accountName: foundry.outputs.accountName
    projectName: foundry.outputs.projectName
    projectPrincipalId: foundry.outputs.projectPrincipalId
    principalId: principalId
    principalType: principalType
    agentPrincipalId: agentPrincipalId
  }
}

module api 'modules/app.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}api'
  params: {
    name: name
    token: token
    location: location
    tags: allTags
    imageName: apiImageName
    logAnalyticsId: monitoring.outputs.logAnalyticsId
    storageName: storage.outputs.storageName
    tableEndpoint: storage.outputs.tableEndpoint
    evidenceBlobEndpoint: storage.outputs.blobEndpoint
    evidenceContainerName: storage.outputs.evidenceContainerName
    eventGridTopicName: messaging.outputs.topicName
    eventGridEndpoint: messaging.outputs.topicEndpoint
    serviceBusName: messaging.outputs.namespaceName
    queueName: messaging.outputs.queueName
    accountName: foundry.outputs.accountName
    projectName: foundry.outputs.projectName
    projectEndpoint: foundry.outputs.projectEndpoint
    routineName: routineName
    agentName: agentName
    maxInflightAgentRuns: maxInflightAgentRuns
    agentRunTimeoutSeconds: agentRunTimeoutSeconds
    agentRunRetry: agentRunRetry
    adminPrincipalIds: principalId
    agentPrincipalId: agentPrincipalId
    enablePrivateNetworking: enablePrivateNetworking
    acaSubnetId: enablePrivateNetworking ? network!.outputs.acaSubnetId : ''
    vnetId: enablePrivateNetworking ? network!.outputs.vnetId : ''
  }
}

// Event Grid validates the topic identity's roles when the subscription is created. Deploying it after the
// Foundry and Container Apps modules gives freshly granted roles minutes to propagate on a first deploy.
module eventSubscription 'modules/eventgrid-subscription.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}eventgrid-subscription'
  params: {
    topicName: messaging.outputs.topicName
    queueId: messaging.outputs.queueId
    deadLetterStorageId: storage.outputs.eventGridDlqStorageId
    deadLetterContainerName: storage.outputs.eventGridDlqContainerName
  }
  dependsOn: [ api, foundry ]
}

module alerts 'modules/alerts.bicep' = {
  scope: resourceGroup(rgName)
  name: '${deploymentPrefix}alerts'
  params: {
    name: name
    tags: allTags
    alertEmail: alertEmail
    serviceBusId: messaging.outputs.namespaceId
    eventGridTopicId: messaging.outputs.topicId
    appInsightsId: monitoring.outputs.appInsightsId
    logAnalyticsId: monitoring.outputs.logAnalyticsId
    location: location
  }
}

// ---- outputs: become azd env values (consumed by azure.yaml, hooks, the console and the evals)
output AZURE_LOCATION string = location
output AZURE_TENANT_ID string = tenant().tenantId
output AZURE_RESOURCE_GROUP string = rgName
output AZURE_AI_ACCOUNT_NAME string = foundry.outputs.accountName
output AZURE_AI_ACCOUNT_ID string = foundry.outputs.accountId
output AZURE_AI_PROJECT_NAME string = foundry.outputs.projectName
output AZURE_AI_PROJECT_ENDPOINT string = foundry.outputs.projectEndpoint
output FOUNDRY_PROJECT_ENDPOINT string = foundry.outputs.projectEndpoint // read by the azd agents extension
output AZURE_AI_PROJECT_ID string = foundry.outputs.projectId
output AZURE_AI_MODEL_DEPLOYMENT_NAME string = foundry.outputs.modelDeploymentName
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = api.outputs.registryLoginServer
output AZURE_CONTAINER_REGISTRY_NAME string = api.outputs.registryName
output AZURE_APPLICATION_INSIGHTS_RESOURCE_ID string = monitoring.outputs.appInsightsId
output AZURE_APPLICATION_INSIGHTS_APP_ID string = monitoring.outputs.appInsightsAppId
output AZURE_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID string = monitoring.outputs.logAnalyticsId
output API_URL string = api.outputs.url
output API_CONTAINER_APP_NAME string = api.outputs.containerAppName
output API_IDENTITY_PRINCIPAL_ID string = api.outputs.identityPrincipalId
output SERVICE_BUS_NAMESPACE string = messaging.outputs.namespaceName
output EVENT_GRID_TOPIC_ID string = messaging.outputs.topicId
output EVENT_GRID_DLQ_CONTAINER_ID string = storage.outputs.eventGridDlqContainerId
output EVIDENCE_BLOB_ENDPOINT string = storage.outputs.blobEndpoint
output EVIDENCE_BLOB_CONTAINER string = storage.outputs.evidenceContainerName
output EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME string = storage.outputs.eventGridDlqStorageName
output SERVICE_BUS_QUEUE_ID string = messaging.outputs.queueId
output EVENT_GRID_SUBSCRIPTION_NAME string = eventSubscription.outputs.subscriptionName
output GROUNDING_MODE string = groundingMode
output SEARCH_ENDPOINT string = groundingMode == 'foundry-iq' ? search!.outputs.endpoint : ''
output SEARCH_RESOURCE_ID string = groundingMode == 'foundry-iq' ? search!.outputs.searchId : ''
output KNOWLEDGE_BASE_NAME string = groundingMode == 'foundry-iq' ? search!.outputs.knowledgeBaseName : ''
output KB_MCP_URL string = groundingMode == 'foundry-iq' ? search!.outputs.kbMcpUrl : ''
output AGENT_NAME string = agentName
output ROUTINE_NAME string = routineName
output PRIVATE_NETWORKING bool = enablePrivateNetworking
// EGRESS_POLICY_ID comes from the egress layer (egress/main.bicep), which needs the API hostname output above.
output EGRESS_MODE string = egressMode
