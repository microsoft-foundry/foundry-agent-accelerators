// Optional Foundry IQ grounding (groundingMode = 'foundry-iq'): Azure AI Search hosts the knowledge base that
// scripts/hooks/postprovision.py builds from src/agent/knowledge. The hosted agent calls the knowledge base's
// MCP endpoint with its own agent identity (Search Index Data Reader: declared here once AGENT_PRINCIPAL_ID is known,
// and bootstrapped with the same role-assignment name by the postdeploy hook on the first deploy).
param name string
param token string
param location string
param tags object
param sku string
param accountName string
param projectName string
param projectPrincipalId string
param principalId string
param principalType string
param agentPrincipalId string
param knowledgeBaseName string = 'triage-knowledge'

var searchName = 'srch-${name}-${token}'
var indexReader = '1407120a-92aa-4202-b7e9-c0e197c71c8f'
var indexContributor = '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
var serviceContributor = '7ca78c08-252a-4471-8644-bb5ff32d4ba0'

resource search 'Microsoft.Search/searchServices@2025-05-01' = {
  name: searchName
  location: location
  tags: tags
  sku: { name: sku }
  identity: { type: 'SystemAssigned' }
  properties: {
    disableLocalAuth: true
    semanticSearch: 'free'
    publicNetworkAccess: 'enabled'
  }
}

var grants = concat(
  empty(principalId) ? [] : [
    { id: principalId, type: principalType, role: indexContributor }
    { id: principalId, type: principalType, role: serviceContributor }
  ],
  [ { id: projectPrincipalId, type: 'ServicePrincipal', role: indexReader } ],
  empty(agentPrincipalId) ? [] : [ { id: agentPrincipalId, type: 'ServicePrincipal', role: indexReader } ]
)

resource roles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for g in grants: {
  name: guid(search.id, g.id, g.role)
  scope: search
  properties: {
    principalId: g.id
    principalType: g.type
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', g.role)
  }
}]

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = {
  name: accountName
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2026-09-01' existing = {
  parent: account
  name: projectName
}

var kbMcpUrl = 'https://${searchName}.search.windows.net/knowledgebases/${knowledgeBaseName}/mcp?api-version=2026-11-01-preview'

// MCP connection to the knowledge base, authenticated as the calling agent (for a Foundry Toolbox; docs/options.md).
resource kbConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01' = {
  parent: project
  name: 'kb-${knowledgeBaseName}'
  properties: {
    category: 'RemoteTool'
    target: kbMcpUrl
    #disable-next-line BCP036 // newer than the published type definitions
    authType: 'AgenticIdentityToken'
    isSharedToAll: true
    audience: 'https://search.azure.com/'
    metadata: { type: 'knowledgeBase_MCP' }
  }
}

output endpoint string = 'https://${searchName}.search.windows.net'
output searchName string = search.name
output searchId string = search.id
output knowledgeBaseName string = knowledgeBaseName
output kbMcpUrl string = kbMcpUrl
output connectionName string = kbConnection.name
