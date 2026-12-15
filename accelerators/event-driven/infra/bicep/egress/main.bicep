// Egress layer (azure.yaml infra.layers): the hosted agent's default-deny egress policy.
// It is a separate layer because Azure's preflight check validates the allow-list before the main layer has created
// the API, so the API hostname must already be a literal value. azd runs this layer after `main` and passes the
// main layer's outputs in through main.parameters.json.
targetScope = 'subscription'

param environmentName string
param resourceGroupName string
param accountName string
param apiUrl string
param searchEndpoint string = ''

@allowed([ 'Enforced', 'Audit' ])
param egressMode string = 'Enforced'

var name = toLower(replace(environmentName, '_', '-'))

module egress '../modules/egress.bicep' = {
  scope: resourceGroup(resourceGroupName)
  name: '${name}-egress'
  params: {
    name: name
    accountName: accountName
    mode: egressMode
    allowedHosts: [
      replace(apiUrl, 'https://', '')
      replace(searchEndpoint, 'https://', '')
    ]
  }
}

output EGRESS_POLICY_ID string = egress.outputs.policyId
