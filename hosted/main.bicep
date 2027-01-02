// Hosted AppTrace: one container app, its managed identity and its Entra app registration.
// The managed identity can pull the image, prove that it is this app, and use this app's own storage and key vault. It gets
// no access to anything else in a subscription:
// audits run with the access of whoever is signed in.

extension microsoftGraphV1

@description('The container registry that holds the image.')
param registryName string

@description('The resource group of that registry.')
param registryResourceGroup string = resourceGroup().name

@description('The image in that registry, with its tag.')
param image string

@description('Who can sign in: object IDs of Entra users, or of groups (groups need Entra ID P1).')
@minLength(1)
param people string[]

@description('A Container Apps environment you already have: its resource ID. Empty: a new one is created.')
param environmentId string = ''

@description('Where to run it. Must be the region of environmentId, if you give one.')
param location string = resourceGroup().location

@description('true: always running, so sign-ins last. false: it stops after 30 minutes without use, which costs nothing but signs everyone out. Reports and settings stay either way.')
param alwaysOn bool = false

@description('Processor cores. Memory is twice as many GiB.')
@sys.allowed(['0.25', '0.5', '1.0'])
param cores string = '0.25'

@description('New environment only. Private address: the ID of an empty subnet, /27 or larger, delegated to Microsoft.App/environments. Leave it empty for a public address.')
param subnetId string = ''

@description('Public address: the only IP ranges that can reach it, such as 203.0.113.7/32.')
param allowedIps string[] = []

@description('Approve the permission to read Azure as the signed-in person for everyone who can sign in. Needs an Entra admin. Otherwise each person is asked, if your tenant lets them approve it.')
param approveForEveryone bool = false

@description('Read Azure DevOps repositories as the signed-in person. Your tenant must use Azure DevOps. Otherwise people save an access token.')
param azureDevOps bool = false

@description('Hosts on a private network that code repositories and Confluence may have, such as wiki.contoso.example. Public ones always work.')
param privateHosts string[] = []

@description('New environment only. Log Analytics workspace for the log: who signed in (by ID), and errors. Empty: only the live log stream.')
param logWorkspaceId string = ''

var shared = !empty(environmentId)
var private = !shared && !empty(subnetId)
var ips = private || !empty(allowedIps) ? allowedIps : fail('Give subnetId for a private address, or allowedIps for a public one.')
var suffix = uniqueString(resourceGroup().id)
var roleId = guid(resourceGroup().id, 'AppTrace.User')
var azureApiId = '797f4846-ba00-4fd7-ba43-dac1f8f63013' // Azure Service Management
var userImpersonation = '41094075-9dad-400e-a0bd-54e686782033'
var azureDevOpsId = '499b84ac-1321-427f-aa17-267ca6975798'
var readDevOpsAsUser = 'ee69721e-6c3a-468f-a9ec-302d16a4c599'
var memory = { '0.25': '0.5Gi', '0.5': '1Gi', '1.0': '2Gi' }

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-apptrace'
  location: location
}

module pull 'pull.bicep' = {
  name: 'apptrace-pull'
  scope: resourceGroup(registryResourceGroup)
  params: { registryName: registryName, principalId: identity.properties.principalId }
}

// ---- What outlives the running copy. Both only answer to Entra sign-ins: there are no keys or passwords.

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'stapptrace${suffix}'
  location: location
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

    resource files 'containers' = {
      name: 'apptrace'
    }
  }

  // The app deletes reports after 30 days. This does it too, for when nobody has used the app in the meantime.
  resource cleanUp 'managementPolicies' = {
    name: 'default'
    properties: {
      policy: {
        rules: [
          {
            name: 'old-reports'
            type: 'Lifecycle'
            definition: {
              filters: { blobTypes: ['blockBlob'], prefixMatch: ['apptrace/reports/'] }
              actions: { baseBlob: { delete: { daysAfterCreationGreaterThan: 30 } } }
            }
          }
        ]
      }
    }
  }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-at-${suffix}'
  location: location
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

resource useStorage 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage::blobs::files
  name: guid(storage.id, identity.id, 'blobs')
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe') // Storage Blob Data Contributor
  }
}

resource useVault 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, identity.id, 'secrets')
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7') // Key Vault Secrets Officer
  }
}

resource existing 'Microsoft.App/managedEnvironments@2025-01-01' existing = if (shared) {
  name: last(split(environmentId, '/'))
  scope: resourceGroup(shared ? split(environmentId, '/')[2] : subscription().subscriptionId, shared ? split(environmentId, '/')[4] : resourceGroup().name)
}

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = if (!shared) {
  name: 'cae-apptrace'
  location: location
  properties: {
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    vnetConfiguration: private ? { infrastructureSubnetId: subnetId, internal: true } : null
    appLogsConfiguration: empty(logWorkspaceId) ? null : { destination: 'azure-monitor' }
  }
}

resource logs 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!shared && !empty(logWorkspaceId)) {
  name: 'apptrace'
  scope: environment
  properties: { workspaceId: logWorkspaceId, logs: [{ category: 'ContainerAppConsoleLogs', enabled: true }] }
}

module dns 'dns.bicep' = if (private) {
  name: 'apptrace-dns'
  params: {
    zone: environment!.properties.defaultDomain
    ip: environment!.properties.staticIp
    networkId: split(subnetId, '/subnets/')[0]
  }
}

var domain = shared ? existing!.properties.defaultDomain : environment!.properties.defaultDomain

// ---- Entra

resource registration 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: 'apptrace-${suffix}'
  displayName: 'AppTrace'
  signInAudience: 'AzureADMyOrg'
  web: { redirectUris: ['https://apptrace.${domain}/signin/callback'] }
  appRoles: [
    {
      id: roleId
      value: 'AppTrace.User'
      displayName: 'AppTrace user'
      description: 'Can sign in to AppTrace'
      allowedMemberTypes: ['User']
      isEnabled: true
    }
  ]
  requiredResourceAccess: concat(
    [{ resourceAppId: azureApiId, resourceAccess: [{ id: userImpersonation, type: 'Scope' }] }],
    azureDevOps ? [{ resourceAppId: azureDevOpsId, resourceAccess: [{ id: readDevOpsAsUser, type: 'Scope' }] }] : []
  )

  // Instead of a client secret: Entra accepts this managed identity as the app.
  resource trust 'federatedIdentityCredentials' = {
    name: '${registration.uniqueName}/managed-identity'
    issuer: '${az.environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
    subject: identity.properties.principalId
    audiences: ['api://AzureADTokenExchange']
  }
}

resource service 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: registration.appId
  appRoleAssignmentRequired: true
}

resource allowed 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for person in people: { principalId: person, resourceId: service.id, appRoleId: roleId }
]

resource azureApi 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: azureApiId
}

resource graph 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: '00000003-0000-0000-c000-000000000000'
}

resource approveAzure 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (approveForEveryone) {
  clientId: service.id
  consentType: 'AllPrincipals'
  resourceId: azureApi.id
  scope: 'user_impersonation'
}

resource devOps 'Microsoft.Graph/servicePrincipals@v1.0' existing = if (azureDevOps) {
  appId: azureDevOpsId
}

// Always for everyone: AppTrace asks for this only when a repository needs it, in the middle of an audit.
resource approveDevOps 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (azureDevOps) {
  clientId: service.id
  consentType: 'AllPrincipals'
  resourceId: devOps!.id
  scope: 'user_impersonation'
}

resource approveSignIn 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (approveForEveryone) {
  clientId: service.id
  consentType: 'AllPrincipals'
  resourceId: graph.id
  scope: 'openid profile offline_access'
}

// ---- The app

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'apptrace'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identity.id}': {} } }
  properties: {
    environmentId: shared ? environmentId : environment.id
    workloadProfileName: shared ? null : 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      registries: [{ server: pull.outputs.server, identity: identity.id }]
      ingress: {
        external: true // in a private environment this means: reachable from its network
        targetPort: 8000
        transport: 'http'
        allowInsecure: false
        ipSecurityRestrictions: [
          for (range, i) in ips: { name: 'allowed-${i}', ipAddressRange: range, action: 'Allow' }
        ]
      }
    }
    template: {
      // Never more than one copy: sign-ins, tokens and running audits are in its memory.
      scale: { minReplicas: alwaysOn ? 1 : 0, maxReplicas: 1, cooldownPeriod: 1800 }
      containers: [
        {
          name: 'apptrace'
          image: '${pull.outputs.server}/${image}'
          resources: { cpu: json(cores), memory: memory[cores] }
          env: [
            { name: 'APPTRACE_URL', value: 'https://apptrace.${domain}' }
            { name: 'APPTRACE_SLEEPS', value: alwaysOn ? '' : 'yes' }
            { name: 'APPTRACE_STORAGE', value: '${storage.properties.primaryEndpoints.blob}apptrace' }
            { name: 'APPTRACE_VAULT', value: 'https://${vault.name}${az.environment().suffixes.keyvaultDns}' }
            { name: 'APPTRACE_HOSTS', value: join(privateHosts, ',') }
            { name: 'APPTRACE_TENANT_ID', value: tenant().tenantId }
            { name: 'APPTRACE_CLIENT_ID', value: registration.appId }
            { name: 'APPTRACE_MANAGED_IDENTITY_CLIENT_ID', value: identity.properties.clientId }
          ]
          probes: [
            { type: 'Startup', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 3, failureThreshold: 20 }
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 30, timeoutSeconds: 5 }
          ]
        }
      ]
    }
  }
}

output url string = 'https://apptrace.${domain}'
output registrationId string = registration.id
