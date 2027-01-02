// The app registration: who can sign in, and what AppTrace may do as them. Needs an Entra role, unlike everything else.
extension microsoftGraphV1

param uniqueName string
param displayName string
param roleId string
param url string
param principalId string
param people string[]
param approveForEveryone bool
param azureDevOps bool

var azureApiId = '797f4846-ba00-4fd7-ba43-dac1f8f63013' // Azure Service Management
var userImpersonation = '41094075-9dad-400e-a0bd-54e686782033'
var azureDevOpsId = '499b84ac-1321-427f-aa17-267ca6975798'
var readDevOpsAsUser = 'ee69721e-6c3a-468f-a9ec-302d16a4c599'

resource registration 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: uniqueName
  displayName: displayName
  signInAudience: 'AzureADMyOrg'
  web: { redirectUris: ['${url}/signin/callback'] }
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
    subject: principalId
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

output clientId string = registration.appId
