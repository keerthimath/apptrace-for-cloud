// Hosted AppTrace: one container app, its managed identity and its Entra app registration.
// The managed identity can pull the image, prove that it is this app, and use this app's own storage and key vault. It gets
// no access to anything else in a subscription: audits run with the access of whoever is signed in.
// Everything can be new, or something you already have: give its resource ID. scripts/deploy.sh fills all of this in.

@description('Name of the app, and the start of the names of what is created.')
@minLength(3)
@maxLength(20)
param name string = 'apptrace'

@description('Tags for everything that is created.')
param tags object = {}

@description('The container registry that holds the image: its resource ID. It can be in another resource group or subscription.')
param registryId string

@description('The image in that registry, with its tag.')
param image string

@description('A storage account you already have: its resource ID. Empty: a new one is created.')
param storageAccountId string = ''

@description('A key vault you already have: its resource ID. It must use Azure RBAC, and the app can then read every secret in it. Empty: a new one is created.')
param keyVaultId string = ''

@description('An app registration you already have: its application (client) ID. Empty: one is created, which needs an Entra role.')
param registrationClientId string = ''

@description('New registration only. Who can sign in: object IDs of Entra users, or of groups (groups need Entra ID P1).')
param people string[] = []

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

@description('New registration only. Approve the permission to read Azure as the signed-in person for everyone who can sign in. Needs an Entra admin. Otherwise each person is asked, if your tenant lets them approve it.')
param approveForEveryone bool = false

@description('New registration only. Read Azure DevOps repositories as the signed-in person. Your tenant must use Azure DevOps. Otherwise people save an access token.')
param azureDevOps bool = false

@description('Hosts on a private network that code repositories and Confluence may have, such as wiki.contoso.example. Public ones always work.')
param privateHosts string[] = []

@description('New environment only. Log Analytics workspace for the log: who signed in (by ID), and errors. Empty: only the live log stream.')
param logWorkspaceId string = ''

var shared = !empty(environmentId)
var private = !shared && !empty(subnetId)
var ips = private || !empty(allowedIps) ? allowedIps : fail('Give subnetId for a private address, or allowedIps for a public one.')
var suffix = name == 'apptrace' ? uniqueString(resourceGroup().id) : uniqueString(resourceGroup().id, name)
var newStorage = empty(storageAccountId)
var newVault = empty(keyVaultId)
var newRegistration = empty(registrationClientId)
var guests = newRegistration && empty(people) ? fail('Give people: who can sign in.') : people
var memory = { '0.25': '0.5Gi', '0.5': '1Gi', '1.0': '2Gi' }

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${name}'
  location: location
  tags: tags
}

module registry 'modules/registry.bicep' = {
  name: '${name}-pull'
  scope: resourceGroup(split(registryId, '/')[2], split(registryId, '/')[4])
  params: { registryName: last(split(registryId, '/')), principalId: identity.properties.principalId }
}

resource existing 'Microsoft.App/managedEnvironments@2025-01-01' existing = if (shared) {
  name: last(split(environmentId, '/'))
  scope: resourceGroup(shared ? split(environmentId, '/')[2] : subscription().subscriptionId, shared ? split(environmentId, '/')[4] : resourceGroup().name)
}

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = if (!shared) {
  name: 'cae-${name}'
  location: location
  tags: tags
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

module dns 'modules/dns.bicep' = if (private) {
  name: '${name}-dns'
  params: {
    zone: environment!.properties.defaultDomain
    ip: environment!.properties.staticIp
    networkId: split(subnetId, '/subnets/')[0]
  }
}

var domain = shared ? existing!.properties.defaultDomain : environment!.properties.defaultDomain
var url = 'https://${name}.${domain}'

module storage 'modules/storage.bicep' = {
  name: '${name}-storage'
  scope: resourceGroup(newStorage ? subscription().subscriptionId : split(storageAccountId, '/')[2], newStorage ? resourceGroup().name : split(storageAccountId, '/')[4])
  params: {
    create: newStorage
    name: newStorage ? 'st${take(replace(name, '-', ''), 9)}${suffix}' : last(split(storageAccountId, '/'))
    container: name
    location: location
    tags: tags
    identityId: identity.id
    principalId: identity.properties.principalId
  }
}

module vault 'modules/vault.bicep' = {
  name: '${name}-vault'
  scope: resourceGroup(newVault ? subscription().subscriptionId : split(keyVaultId, '/')[2], newVault ? resourceGroup().name : split(keyVaultId, '/')[4])
  params: {
    create: newVault
    name: newVault ? 'kv-at-${suffix}' : last(split(keyVaultId, '/'))
    location: location
    tags: tags
    identityId: identity.id
    principalId: identity.properties.principalId
  }
}

module entra 'modules/entra.bicep' = if (newRegistration) {
  name: '${name}-entra'
  params: {
    uniqueName: '${name}-${suffix}'
    displayName: name == 'apptrace' ? 'AppTrace' : 'AppTrace (${name})'
    roleId: guid(resourceGroup().id, 'AppTrace.User')
    url: url
    principalId: identity.properties.principalId
    people: guests
    approveForEveryone: approveForEveryone
    azureDevOps: azureDevOps
  }
}

// ---- The app

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: name
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identity.id}': {} } }
  properties: {
    environmentId: shared ? environmentId : environment.id
    workloadProfileName: shared ? null : 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      registries: [{ server: registry.outputs.server, identity: identity.id }]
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
          image: '${registry.outputs.server}/${image}'
          resources: { cpu: json(cores), memory: memory[cores] }
          env: [
            { name: 'APPTRACE_URL', value: url }
            { name: 'APPTRACE_SLEEPS', value: alwaysOn ? '' : 'yes' }
            { name: 'APPTRACE_STORAGE', value: storage.outputs.container }
            { name: 'APPTRACE_VAULT', value: vault.outputs.address }
            { name: 'APPTRACE_HOSTS', value: join(privateHosts, ',') }
            { name: 'APPTRACE_TENANT_ID', value: tenant().tenantId }
            { name: 'APPTRACE_CLIENT_ID', value: newRegistration ? entra!.outputs.clientId : registrationClientId }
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

output url string = url
output clientId string = newRegistration ? entra!.outputs.clientId : registrationClientId
output storageId string = storage.outputs.id
output vaultId string = vault.outputs.id
output environmentId string = shared ? environmentId : environment.id
output identityId string = identity.id
output principalId string = identity.properties.principalId
