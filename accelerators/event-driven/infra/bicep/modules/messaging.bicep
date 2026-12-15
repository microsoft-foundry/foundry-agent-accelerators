// Business events: the API publishes CloudEvents to Event Grid -> Service Bus queue (buffer, retries,
// dead-lettering) -> API dispatcher -> routine :dispatch_async. All Entra auth, local auth disabled.
param name string
param token string
param location string
param tags object
param queueName string = 'triage-events'

var sbDataSender = '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'

resource topic 'Microsoft.EventGrid/topics@2025-02-15' = {
  name: 'egt-${name}-${token}'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: { inputSchema: 'CloudEventSchemaV1_0', disableLocalAuth: true }
}

resource sb 'Microsoft.ServiceBus/namespaces@2024-01-01' = {
  name: 'sb-${name}-${token}'
  location: location
  tags: tags
  sku: { name: 'Standard', tier: 'Standard' }
  properties: { disableLocalAuth: true, minimumTlsVersion: '1.2' }
}

resource queue 'Microsoft.ServiceBus/namespaces/queues@2024-01-01' = {
  parent: sb
  name: queueName
  properties: {
    maxDeliveryCount: 5
    lockDuration: 'PT2M'
    requiresDuplicateDetection: true
    duplicateDetectionHistoryTimeWindow: 'PT10M'
    deadLetteringOnMessageExpiration: true
  }
}

resource topicToQueue 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(queue.id, topic.id, sbDataSender)
  scope: queue
  properties: {
    principalId: topic.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', sbDataSender)
  }
}

// The Event Grid -> queue subscription lives in eventgrid-subscription.bicep, deployed after the slower modules so the
// role above has propagated (Event Grid validates delivery permission at create time).

output topicName string = topic.name
output topicId string = topic.id
output topicPrincipalId string = topic.identity.principalId
output queueId string = queue.id
output topicEndpoint string = topic.properties.endpoint
output namespaceName string = sb.name
output namespaceId string = sb.id
output queueName string = queue.name
