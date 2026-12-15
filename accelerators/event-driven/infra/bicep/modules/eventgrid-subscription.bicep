// Event Grid topic -> Service Bus queue, delivered and dead-lettered with the topic's managed identity (no keys/SAS).
// Event Grid checks the identity's Service Bus Data Sender role when the subscription is created, so main.bicep
// deploys this module last (after the Foundry and Container Apps modules) to give the role time to propagate.
param topicName string
param queueId string
param deadLetterStorageId string
param deadLetterContainerName string
param subscriptionName string = 'to-triage-events'

resource topic 'Microsoft.EventGrid/topics@2025-02-15' existing = { name: topicName }

resource toQueue 'Microsoft.EventGrid/topics/eventSubscriptions@2025-02-15' = {
  parent: topic
  name: subscriptionName
  properties: {
    eventDeliverySchema: 'CloudEventSchemaV1_0'
    deliveryWithResourceIdentity: {
      identity: { type: 'SystemAssigned' }
      destination: { endpointType: 'ServiceBusQueue', properties: { resourceId: queueId } }
    }
    deadLetterWithResourceIdentity: {
      identity: { type: 'SystemAssigned' }
      deadLetterDestination: {
        endpointType: 'StorageBlob'
        properties: { resourceId: deadLetterStorageId, blobContainerName: deadLetterContainerName }
      }
    }
    retryPolicy: { maxDeliveryAttempts: 30, eventTimeToLiveInMinutes: 1440 }
  }
}

output subscriptionId string = toQueue.id
output subscriptionName string = toQueue.name
