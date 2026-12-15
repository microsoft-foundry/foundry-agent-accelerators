// Hosted-agent network egress policy (default deny). azure.yaml attaches it to the agent through EGRESS_POLICY_ID.
// https://learn.microsoft.com/azure/foundry/agents/how-to/add-hosted-agent-guardrails#network-egress-controls
// Foundry's required platform connectivity (identity, image pull, session plumbing) is allowed separately by the
// service; these rules cover the agent's own application traffic.
param name string
param accountName string
@allowed([ 'Enforced', 'Audit' ])
param mode string
@description('Hostnames the agent calls: the system-of-record API, optional search service.')
param allowedHosts array

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = { name: accountName }

var foundryHosts = [
  '${accountName}.services.ai.azure.com'
  '${accountName}.openai.azure.com'
  '${accountName}.cognitiveservices.azure.com'
]
var telemetryHosts = [ '*.applicationinsights.azure.com', '*.monitor.azure.com' ]
var hosts = concat(filter(allowedHosts, h => !empty(h)), foundryHosts, telemetryHosts)

resource policy 'Microsoft.CognitiveServices/accounts/raiPolicies@2026-09-01' = {
  parent: account
  name: 'egress-${name}'
  properties: {
    mode: 'Blocking'
    basePolicyName: 'Microsoft.DefaultV2'
    contentFilters: [for f in [
      { name: 'Hate', source: 'Prompt' }, { name: 'Sexual', source: 'Prompt' }
      { name: 'Violence', source: 'Prompt' }, { name: 'Selfharm', source: 'Prompt' }
      { name: 'Hate', source: 'Completion' }, { name: 'Sexual', source: 'Completion' }
      { name: 'Violence', source: 'Completion' }, { name: 'Selfharm', source: 'Completion' }
    ]: { name: f.name, source: f.source, severityThreshold: 'Medium', blocking: true, enabled: true }]
    egressPolicy: {
      mode: mode
      defaultAction: 'Deny'
      rules: [for (h, i) in hosts: {
        name: 'allow-${i}'
        ruleType: 'Fqdn'
        match: { host: h }
        action: { actionType: 'Allow' }
      }]
    }
  }
}

output policyId string = policy.id
output allowedHosts array = hosts
