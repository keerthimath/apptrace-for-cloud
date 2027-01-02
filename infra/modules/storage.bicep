// Reports, settings and shares. A new account only answers to Entra sign-ins: it has no usable keys.
// In an account you already have, only a container of its own is added and nothing else is changed.
param create bool
param name string
param container string
param location string
param tags object
param identityId string
param principalId string

resource created 'Microsoft.Storage/storageAccounts@2023-05-01' = if (create) {
  name: name
  location: location
  tags: tags
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    allowCrossTenantReplication: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }

  resource blobs 'blobServices' = {
    name: 'default'
    properties: { deleteRetentionPolicy: { enabled: false } } // a deleted report is really gone
  }

  // The app deletes reports after 30 days. This does it too, for when nobody has used the app in the meantime.
  // Not in an account you already have: an account has one policy, and this would replace yours.
  resource cleanUp 'managementPolicies' = {
    name: 'default'
    properties: {
      policy: {
        rules: [
          {
            name: 'old-reports'
            type: 'Lifecycle'
            definition: {
              filters: { blobTypes: ['blockBlob'], prefixMatch: ['${container}/reports/'] }
              actions: { baseBlob: { delete: { daysAfterCreationGreaterThan: 30 } } }
            }
          }
        ]
      }
    }
  }
}

resource account 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: name

  resource blobs 'blobServices' existing = {
    name: 'default'
  }
}

resource files 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: account::blobs
  name: container
  dependsOn: [created::blobs]
}

resource use 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: files
  name: guid(account.id, identityId, 'blobs')
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe') // Storage Blob Data Contributor
  }
}

output id string = account.id
output container string = 'https://${name}.blob.${az.environment().suffixes.storage}/${container}'
