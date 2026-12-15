// Optional private networking (enablePrivateNetworking=true). Topology proven in the original spike; see
// docs/private-networking.md.
param name string
param location string
param tags object
param addressPrefix string = '10.40.0.0/16'

resource natIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: 'pip-${name}-nat'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

// Egress for hosted agents and the API (model endpoint, Event Grid, Service Bus, registry).
resource nat 'Microsoft.Network/natGateways@2024-05-01' = {
  name: 'nat-${name}'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { publicIpAddresses: [ { id: natIp.id } ], idleTimeoutInMinutes: 10 }
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'vnet-${name}'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: [ addressPrefix ] }
    subnets: [
      {
        // Foundry hosted-agent sandboxes (account networkInjections, scenario 'agent'). Immutable after the first agent.
        name: 'snet-agent'
        properties: {
          addressPrefix: cidrSubnet(addressPrefix, 24, 0)
          natGateway: { id: nat.id }
          delegations: [ { name: 'aca', properties: { serviceName: 'Microsoft.App/environments' } } ]
        }
      }
      {
        name: 'snet-pe'
        properties: { addressPrefix: cidrSubnet(addressPrefix, 24, 1) }
      }
      {
        name: 'snet-aca'
        properties: {
          addressPrefix: cidrSubnet(addressPrefix, 23, 1)
          natGateway: { id: nat.id }
          delegations: [ { name: 'aca', properties: { serviceName: 'Microsoft.App/environments' } } ]
        }
      }
    ]
  }
}

var zoneNames = [
  'privatelink.cognitiveservices.azure.com'
  'privatelink.openai.azure.com'
  'privatelink.services.ai.azure.com'
  'privatelink.table.${environment().suffixes.storage}'
  'privatelink.blob.${environment().suffixes.storage}'
]

resource zones 'Microsoft.Network/privateDnsZones@2024-06-01' = [for z in zoneNames: {
  name: z
  location: 'global'
  tags: tags
}]

resource links 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [for (z, i) in zoneNames: {
  parent: zones[i]
  name: 'link-${vnet.name}'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}]

output vnetId string = vnet.id
output agentSubnetId string = '${vnet.id}/subnets/snet-agent'
output peSubnetId string = '${vnet.id}/subnets/snet-pe'
output acaSubnetId string = '${vnet.id}/subnets/snet-aca'
output foundryDnsZoneIds array = [ zones[0].id, zones[1].id, zones[2].id ]
output tableDnsZoneId string = zones[3].id
output blobDnsZoneId string = zones[4].id
output natPublicIp string = natIp.properties.ipAddress
