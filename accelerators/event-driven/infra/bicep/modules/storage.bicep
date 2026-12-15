param name string
param token string
param location string
param tags object
param eventGridTopicPrincipalId string
param enablePrivateNetworking bool
param peSubnetId string
param tableDnsZoneId string
param blobDnsZoneId string

var storageName = take('st${replace(name, '-', '')}${token}', 24)
var dlqStorageName = take('stdlq${replace(name, '-', '')}${token}', 24)

// Simulated system of record (Table Storage). Entra-only: shared keys disabled.
resource storage 'Microsoft.Storage/storageAccounts@2024-01-01' = {
  name: storageName
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: enablePrivateNetworking ? 'Disabled' : 'Enabled'
    networkAcls: { defaultAction: enablePrivateNetworking ? 'Deny' : 'Allow', bypass: 'AzureServices' }
  }
}

// Event Grid dead-letter delivery cannot use a storage private endpoint. Keep this account separate from
// the private Table account and allow only the trusted Azure services bypass, with identity-based writes.
resource dlqStorage 'Microsoft.Storage/storageAccounts@2024-01-01' = {
  name: dlqStorageName
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Enabled'
    networkAcls: { defaultAction: 'Deny', bypass: 'AzureServices' }
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2024-01-01' existing = {
  parent: dlqStorage
  name: 'default'
}

resource eventGridDlq 'Microsoft.Storage/storageAccounts/blobServices/containers@2024-01-01' = {
  parent: blobService
  name: 'eventgrid-deadletters'
  properties: { publicAccess: 'None' }
}

resource evidenceBlobService 'Microsoft.Storage/storageAccounts/blobServices@2024-01-01' existing = {
  parent: storage
  name: 'default'
}

resource evidenceContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2024-01-01' = {
  parent: evidenceBlobService
  name: 'evidence'
  properties: { publicAccess: 'None' }
}

// The topic identity writes dead letters here. Event Grid validates this role at the storage-account scope when the
// subscription is created (a container-scoped assignment is rejected), so the account holds nothing else.
resource eventGridDlqWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(dlqStorage.id, eventGridTopicPrincipalId, 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
  scope: dlqStorage
  properties: {
    principalId: eventGridTopicPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
  }
}

resource pe 'Microsoft.Network/privateEndpoints@2024-05-01' = if (enablePrivateNetworking) {
  name: 'pe-${storageName}-table'
  location: location
  tags: tags
  properties: {
    subnet: { id: peSubnetId }
    privateLinkServiceConnections: [ { name: 'table', properties: { privateLinkServiceId: storage.id, groupIds: [ 'table' ] } } ]
  }
}

resource peDns 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = if (enablePrivateNetworking) {
  parent: pe
  name: 'default'
  properties: { privateDnsZoneConfigs: [ { name: 'table', properties: { privateDnsZoneId: tableDnsZoneId } } ] }
}

resource blobPe 'Microsoft.Network/privateEndpoints@2024-05-01' = if (enablePrivateNetworking) {
  name: 'pe-${storageName}-blob'
  location: location
  tags: tags
  properties: {
    subnet: { id: peSubnetId }
    privateLinkServiceConnections: [ { name: 'blob', properties: { privateLinkServiceId: storage.id, groupIds: [ 'blob' ] } } ]
  }
}

resource blobPeDns 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = if (enablePrivateNetworking) {
  parent: blobPe
  name: 'default'
  properties: { privateDnsZoneConfigs: [ { name: 'blob', properties: { privateDnsZoneId: blobDnsZoneId } } ] }
}

output storageName string = storage.name
output eventGridDlqContainerId string = eventGridDlq.id
output eventGridDlqStorageName string = dlqStorage.name
output eventGridDlqStorageId string = dlqStorage.id
output eventGridDlqContainerName string = eventGridDlq.name
output tableEndpoint string = storage.properties.primaryEndpoints.table
output blobEndpoint string = storage.properties.primaryEndpoints.blob
output evidenceContainerName string = evidenceContainer.name
