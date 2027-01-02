// People's Azure DevOps and Confluence tokens. Key Vault has no narrower access than the whole vault, so in a vault you
// already have the app can read and change every secret. A vault of its own has no monthly fee.
param create bool
param name string
param location string
param tags object
param identityId string
param principalId string

resource created 'Microsoft.KeyVault/vaults@2023-07-01' = if (create) {
  name: name
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: name
}

resource use 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, identityId, 'secrets')
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7') // Key Vault Secrets Officer
  }
  dependsOn: [created]
}

output id string = vault.id
output address string = 'https://${name}${az.environment().suffixes.keyvaultDns}'
