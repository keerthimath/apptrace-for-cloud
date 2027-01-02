// Hosted AppTrace: one container app, its managed identity and its Entra app registration.
// The managed identity can pull the image and prove that it is this app. It gets no access to any subscription:
// audits run with the access of whoever is signed in.

extension microsoftGraphV1

@description('Where to run it.')
param location string = resourceGroup().location

@description('The container registry in this resource group that holds the image.')
param registryName string

@description('The image in that registry, with its tag.')
param image string

@description('Who can sign in: object IDs of Entra users, or of groups (groups need Entra ID P1).')
@minLength(1)
param people string[]

@description('Private address: the ID of an empty subnet, /27 or larger, delegated to Microsoft.App/environments. Leave it empty for a public address.')
param subnetId string = ''

@description('Public address: the only IP ranges that can reach it, such as 203.0.113.7/32.')
param allowedIps string[] = []

@description('Approve the permission to read Azure as the signed-in person for everyone who can sign in. Needs an Entra admin. Otherwise each person is asked, if your tenant lets them approve it.')
param approveForEveryone bool = false

@description('Log Analytics workspace for the log: who signed in (by ID), and errors. Empty: only the live log stream.')
param logWorkspaceId string = ''

var private = !empty(subnetId)
var ips = private || !empty(allowedIps) ? allowedIps : fail('Give subnetId for a private address, or allowedIps for a public one.')
var suffix = uniqueString(resourceGroup().id)
var roleId = guid(resourceGroup().id, 'AppTrace.User')
var azureApiId = '797f4846-ba00-4fd7-ba43-dac1f8f63013' // Azure Service Management
var userImpersonation = '41094075-9dad-400e-a0bd-54e686782033'
var acrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-apptrace'
  location: location
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}

resource pull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, acrPull)
  scope: registry
  properties: { principalId: identity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: acrPull }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-apptrace'
  location: location
  properties: {
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    vnetConfiguration: private ? { infrastructureSubnetId: subnetId, internal: true } : null
    appLogsConfiguration: empty(logWorkspaceId) ? null : { destination: 'azure-monitor' }
  }
}

resource logs 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!empty(logWorkspaceId)) {
  name: 'apptrace'
  scope: environment
  properties: { workspaceId: logWorkspaceId, logs: [{ category: 'ContainerAppConsoleLogs', enabled: true }] }
}

module dns 'dns.bicep' = if (private) {
  name: 'apptrace-dns'
  params: {
    zone: environment.properties.defaultDomain
    ip: environment.properties.staticIp
    networkId: split(subnetId, '/subnets/')[0]
  }
}

// ---- Entra

resource registration 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: 'apptrace-${suffix}'
  displayName: 'AppTrace'
  signInAudience: 'AzureADMyOrg'
  web: { redirectUris: ['https://apptrace.${environment.properties.defaultDomain}/signin/callback'] }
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
  requiredResourceAccess: [{ resourceAppId: azureApiId, resourceAccess: [{ id: userImpersonation, type: 'Scope' }] }]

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

resource approveSignIn 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (approveForEveryone) {
  clientId: service.id
  consentType: 'AllPrincipals'
  resourceId: graph.id
  scope: 'openid profile offline_access'
}

// ---- The app

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'apptrace'
  location: location
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identity.id}': {} } }
  dependsOn: [pull]
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      registries: [{ server: registry.properties.loginServer, identity: identity.id }]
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
      // Exactly one copy: sign-ins, tokens and running audits are in its memory, reports on its own disk.
      scale: { minReplicas: 1, maxReplicas: 1 }
      containers: [
        {
          name: 'apptrace'
          image: '${registry.properties.loginServer}/${image}'
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'APPTRACE_URL', value: 'https://apptrace.${environment.properties.defaultDomain}' }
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

output url string = 'https://apptrace.${environment.properties.defaultDomain}'
output registrationId string = registration.id
