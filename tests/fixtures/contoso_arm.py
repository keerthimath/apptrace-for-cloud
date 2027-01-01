"""
A fictional Azure: answers management API calls for the Contoso subscription in the API's own (nested) shapes.

answer(method, url, body) -> (status, headers, text). Only what is listed in LISTS, ITEMS and answer() exists; the rest
is a 404. `denied` and `group_only` play accounts with less access. Nothing here touches the network.
"""

import json
import re
import urllib.parse

from tests.fixtures.contoso import OTHER_SUB, SUB, rid, resources

SECRET = 'Zm9vYmFyZm9vYmFyZm9vYmFyZm9vYmFyZm9vYmFyZm9vYmFy'  # must never reach an audit file
UAI = rid('rg-orders-prod', 'Microsoft.ManagedIdentity/userAssignedIdentities', 'id-orders-prod')
KV_USER = '4633458b-17de-408a-b874-0445c86b69e6'  # Azure's built-in role IDs are the same everywhere
BLOB_READER = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'


def _props(rg, rtype, name, properties, **extra):
    return {'id': rid(rg, rtype, name), 'name': name, 'type': rtype, 'location': 'eastus2', 'tags': {}, **extra,
            'properties': {'provisioningState': 'Succeeded', **properties}}


def _site(env):
    identity = {'type': 'SystemAssigned', 'principalId': f'principal-{env}', 'tenantId': 'tenant'}
    if env == 'prod':
        identity = {**identity, 'type': 'SystemAssigned, UserAssigned',
                    'userAssignedIdentities': {UAI: {'principalId': 'principal-uai', 'clientId': 'client-uai'}}}
    rg = f'rg-orders-{env}'
    return _props(rg, 'Microsoft.Web/sites', f'orders-api-{env}', {
        'state': 'Running', 'sku': 'PremiumV3', 'defaultHostName': f'orders-api-{env}.azurewebsites.net',
        'hostNames': [f'orders-api-{env}.azurewebsites.net'], 'httpsOnly': env == 'prod', 'clientCertEnabled': False,
        'publicNetworkAccess': 'Enabled', 'serverFarmId': rid(rg, 'Microsoft.Web/serverfarms', f'plan-orders-{env}'),
        'outboundIpAddresses': '203.0.113.10', 'lastModifiedTimeUtc': '2026-01-02T03:04:05', 'resourceGroup': rg,
        'virtualNetworkSubnetId': rid('rg-orders-prod', 'Microsoft.Network/virtualNetworks', 'vnet-orders-prod') + '/subnets/apps'
        if env == 'prod' else None}, kind='app,linux', identity=identity)


def _function():
    return _props('rg-orders-prod', 'Microsoft.Web/sites', 'orders-func-prod', {
        'state': 'Stopped', 'sku': 'PremiumV3', 'defaultHostName': 'orders-func-prod.azurewebsites.net', 'httpsOnly': True,
        'hostNames': ['orders-func-prod.azurewebsites.net'], 'resourceGroup': 'rg-orders-prod',
        'serverFarmId': rid('rg-orders-prod', 'Microsoft.Web/serverfarms', 'plan-orders-prod')}, kind='functionapp,linux')


def _plan(env, sites):
    return _props(f'rg-orders-{env}', 'Microsoft.Web/serverfarms', f'plan-orders-{env}', {
        'numberOfSites': sites, 'numberOfWorkers': 1, 'maximumNumberOfWorkers': 10, 'reserved': True,
        'zoneRedundant': False}, kind='linux', sku={'name': 'P1v3', 'tier': 'PremiumV3', 'capacity': 1})


def _storage(env, https, tls):
    name = f'storders{env}'
    return _props(f'rg-orders-{env}', 'Microsoft.Storage/storageAccounts', name, {
        'supportsHttpsTrafficOnly': https, 'minimumTlsVersion': tls, 'allowBlobPublicAccess': not https,
        'allowSharedKeyAccess': False if https else True, 'publicNetworkAccess': 'Disabled' if https else 'Enabled',
        'accessTier': 'Hot', 'isHnsEnabled': True, 'statusOfPrimary': 'available',
        'encryption': {'keySource': 'Microsoft.Storage'},
        'primaryEndpoints': {'blob': f'https://{name}.blob.core.windows.net/', 'dfs': f'https://{name}.dfs.core.windows.net/'},
    }, kind='StorageV2', sku={'name': 'Standard_LRS', 'tier': 'Standard'})


NET = 'Microsoft.Network/'
VNET = rid('rg-orders-prod', NET + 'virtualNetworks', 'vnet-orders-prod')
KV = rid('rg-orders-prod', 'Microsoft.KeyVault/vaults', 'kv-orders-prod')
APIM = rid('rg-orders-prod', 'Microsoft.ApiManagement/service', 'apim-orders-prod')
AI = rid('rg-orders-prod', 'Microsoft.CognitiveServices/accounts', 'ai-orders-prod')
SQL = rid('rg-orders-prod', 'Microsoft.Sql/servers', 'sql-orders-prod')
LAW = rid('rg-orders-prod', 'Microsoft.OperationalInsights/workspaces', 'log-orders-prod')

FULL = [
    _site('dev'), _site('prod'), _function(), _plan('dev', 0), _plan('prod', 2),
    _storage('dev', False, 'TLS1_0'), _storage('prod', True, 'TLS1_2'),
    _props('rg-orders-prod', 'Microsoft.KeyVault/vaults', 'kv-orders-prod', {
        'vaultUri': 'https://kv-orders-prod.vault.azure.net/', 'sku': {'family': 'A', 'name': 'standard'},
        'enablePurgeProtection': None, 'softDeleteRetentionInDays': 90, 'accessPolicies': [
            {'tenantId': 'tenant', 'objectId': 'principal-prod', 'permissions': {'secrets': ['get']}}]},
           systemData={'createdAt': '2025-05-06T00:00:00Z'}),
    _props('rg-orders-prod', 'Microsoft.ApiManagement/service', 'apim-orders-prod', {'publicNetworkAccess': 'Enabled'}),
    _props('rg-orders-prod', 'Microsoft.CognitiveServices/accounts', 'ai-orders-prod', {
        'endpoint': 'https://ai-orders-prod.openai.azure.com/', 'customSubDomainName': 'ai-orders-prod',
        'publicNetworkAccess': 'Enabled', 'disableLocalAuth': False}, kind='OpenAI', sku={'name': 'S0'},
           systemData={'createdAt': '2025-05-06T00:00:00Z'}),
    _props('rg-orders-prod', 'Microsoft.Sql/servers', 'sql-orders-prod', {
        'version': '12.0', 'state': 'Ready', 'fullyQualifiedDomainName': 'sql-orders-prod.database.windows.net',
        'minimalTlsVersion': '1.2', 'publicNetworkAccess': 'Disabled', 'privateEndpointConnections': [],
        'administrators': {'administratorType': 'ActiveDirectory', 'login': 'sql-admins', 'azureADOnlyAuthentication': True}}),
    _props('rg-orders-prod', 'Microsoft.ManagedIdentity/userAssignedIdentities', 'id-orders-prod', {
        'clientId': 'client-uai', 'principalId': 'principal-uai', 'tenantId': 'tenant'}),
    _props('rg-orders-prod', 'Microsoft.OperationalInsights/workspaces', 'log-orders-prod', {
        'sku': {'name': 'PerGB2018'}, 'retentionInDays': 30, 'workspaceCapping': {'dailyQuotaGb': 5.0},
        'publicNetworkAccessForIngestion': 'Enabled', 'publicNetworkAccessForQuery': 'Enabled', 'customerId': 'workspace-guid'}),
    _props('rg-orders-prod', NET + 'virtualNetworks', 'vnet-orders-prod', {
        'addressSpace': {'addressPrefixes': ['10.0.0.0/16']}, 'enableDdosProtection': False,
        'subnets': [{'id': VNET + '/subnets/apps', 'name': 'apps', 'properties': {'addressPrefix': '10.0.1.0/24'}}],
        'virtualNetworkPeerings': [{'id': VNET + '/virtualNetworkPeerings/to-hub', 'name': 'to-hub', 'properties': {
            'remoteVirtualNetwork': {'id': f'/subscriptions/{OTHER_SUB}/resourceGroups/rg-hub/providers/{NET}virtualNetworks/vnet-hub'}}}]}),
    _props('rg-orders-prod', NET + 'privateEndpoints', 'pe-kv-orders', {
        'subnet': {'id': VNET + '/subnets/apps'}, 'manualPrivateLinkServiceConnections': [],
        'privateLinkServiceConnections': [{'id': 'conn', 'name': 'conn', 'properties': {
            'privateLinkServiceId': KV, 'groupIds': ['vault'],
            'privateLinkServiceConnectionState': {'status': 'Pending', 'description': ''}}}]}),
    _props('rg-orders-prod', NET + 'networkSecurityGroups', 'nsg-orders', {
        'securityRules': [{'id': 'rule', 'name': 'allow-ssh', 'properties': {
            'direction': 'Inbound', 'access': 'Allow', 'sourceAddressPrefix': '*', 'protocol': 'Tcp', 'priority': 100,
            'destinationPortRange': '22', 'sourcePortRange': '*', 'destinationAddressPrefix': '*'}}],
        'subnets': [{'id': VNET + '/subnets/apps'}]}),
    _props('rg-orders-prod', NET + 'publicIPAddresses', 'pip-orders', {
        'ipAddress': '203.0.113.20', 'publicIPAllocationMethod': 'Static'}, sku={'name': 'Standard'}),
    _props('rg-orders-prod', 'Microsoft.ServiceBus/namespaces', 'sb-orders-prod', {
        'minimumTlsVersion': '1.0', 'disableLocalAuth': False}, sku={'name': 'Standard'}),
    _props('rg-orders-prod', 'Microsoft.EventHub/namespaces', 'eh-orders-prod', {
        'minimumTlsVersion': '1.2', 'disableLocalAuth': True}, sku={'name': 'Standard'}),
    _props('rg-shared', 'Microsoft.DocumentDB/databaseAccounts', 'payments-db-prod', {
        'publicNetworkAccess': 'Enabled', 'disableLocalAuth': False, 'minimalTlsVersion': 'Tls11'}, kind='GlobalDocumentDB', tags={'application': 'payments'}),
    _props('rg-orders-prod', 'Microsoft.Databricks/workspaces', 'dbw-orders-prod', {
        'workspaceUrl': '', 'publicNetworkAccess': 'Enabled', 'parameters': {'enableNoPublicIp': {'value': True}},
        'managedResourceGroupId': f'/subscriptions/{SUB}/resourceGroups/rg-dbw-managed'}, sku={'name': 'premium'}),
    _props('rg-orders-prod', 'Microsoft.Insights/components', 'appi-orders-prod', {
        'InstrumentationKey': '12345678-1234-1234-1234-123456789012', 'WorkspaceResourceId': LAW}, kind='web'),
    _props('rg-orders-prod', 'Microsoft.ContainerInstance/containerGroups', 'aci-orders-job', {
        'osType': 'Linux', 'containers': [{'name': 'job', 'properties': {
            'image': 'contoso.azurecr.io/job:1', 'environmentVariables': [{'name': 'DB_PASSWORD', 'value': SECRET}],
            'resources': {'requests': {'cpu': 1, 'memoryInGB': 1}}}}]}),
]
_listed = {r['id'].lower() for r in FULL}
FULL += [{**{k: v for k, v in r.items() if k != 'resourceGroup'}, 'properties': {}} for r in resources() if r['id'].lower() not in _listed]
GROUPS = [{'id': f'/subscriptions/{SUB}/resourceGroups/{g}', 'name': g, 'location': 'eastus2', 'tags': tags,
           'properties': {'provisioningState': 'Succeeded'}}
          for g, tags in (('rg-orders-dev', {'project': 'retail', 'application': 'orders'}),
                          ('rg-orders-prod', {'project': 'retail', 'application': 'orders'}), ('rg-shared', None))]


def _role(name, principal, role, scope):
    return {'id': f'{scope}/providers/Microsoft.Authorization/roleAssignments/{name}', 'name': name,
            'type': 'Microsoft.Authorization/roleAssignments', 'properties': {
                'roleDefinitionId': f'/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/{role}',
                'principalId': principal, 'principalType': 'ServicePrincipal', 'scope': scope}}


def _definition(role, name):
    return {'id': f'/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/{role}', 'name': role,
            'type': 'Microsoft.Authorization/roleDefinitions', 'properties': {
                'roleName': name, 'type': 'BuiltInRole', 'description': '', 'assignableScopes': ['/'],
                'permissions': [{'actions': [], 'notActions': [], 'dataActions': [], 'notDataActions': []}]}}


STORAGE_PROD = rid('rg-orders-prod', 'Microsoft.Storage/storageAccounts', 'stordersprod')
_S = f'/subscriptions/{SUB}'
SITE_PROD, SITE_DEV = _site('prod')['id'], _site('dev')['id']

LISTS = {  # path -> items of a list
    '/subscriptions': [{'id': _S, 'subscriptionId': SUB, 'displayName': 'Contoso Prod', 'state': 'Enabled', 'tenantId': 'tenant'},
                       {'id': f'/subscriptions/{OTHER_SUB}', 'subscriptionId': OTHER_SUB, 'displayName': 'Contoso Hub',
                        'state': 'Enabled', 'tenantId': 'tenant'}],
    f'{_S}/resourcegroups': GROUPS,
    f'{_S}/providers/Microsoft.Authorization/permissions': [{'actions': ['*/read'], 'notActions': []}],
    f'{_S}/providers/Microsoft.Authorization/roleAssignments': [
        _role('ra1', 'principal-prod', KV_USER, KV), _role('ra2', 'principal-uai', BLOB_READER, STORAGE_PROD),
        _role('ra3', 'someone', BLOB_READER, _S)],
    f'{_S}/providers/Microsoft.Authorization/roleDefinitions': [
        _definition(KV_USER, 'Key Vault Secrets User'), _definition(BLOB_READER, 'Storage Blob Data Reader')],
    f'{SQL}/databases': [{'id': f'{SQL}/databases/orders', 'name': 'orders', 'type': 'Microsoft.Sql/servers/databases',
                          'location': 'eastus2', 'sku': {'name': 'S0'}, 'properties': {'status': 'Online'}}],
    f'{APIM}/backends': [{'id': f'{APIM}/backends/orders', 'name': 'orders', 'type': 'Microsoft.ApiManagement/service/backends',
                          'properties': {'url': 'https://orders-api-prod.azurewebsites.net', 'protocol': 'http',
                                         'resourceId': 'https://management.azure.com' + SITE_PROD}}],
    f'{APIM}/apis': [{'id': f'{APIM}/apis/orders', 'name': 'orders', 'type': 'Microsoft.ApiManagement/service/apis',
                      'properties': {'displayName': 'Orders', 'path': 'orders', 'protocols': ['https'], 'isCurrent': True,
                                     'serviceUrl': 'https://orders-api-prod.azurewebsites.net', 'subscriptionRequired': False}}],
    f'{APIM}/apis/orders/operations': [{'id': f'{APIM}/apis/orders/operations/get', 'name': 'get', 'properties': {
        'method': 'GET', 'urlTemplate': '/orders/{id}', 'displayName': 'Get order'}}],
    f'{AI}/deployments': [{'id': f'{AI}/deployments/chat', 'name': 'chat', 'type': 'Microsoft.CognitiveServices/accounts/deployments',
                           'sku': {'name': 'GlobalStandard', 'capacity': 50}, 'properties': {
                               'model': {'name': 'gpt-chat', 'version': '1', 'format': 'OpenAI'}, 'provisioningState': 'Succeeded'}}],
    f'{SITE_PROD}/providers/Microsoft.Insights/diagnosticSettings': [
        {'id': f'{SITE_PROD}/providers/microsoft.insights/diagnosticSettings/logs', 'name': 'logs', 'properties': {'workspaceId': LAW}}],
    f'{_S}/resourcegroups/rg-orders-prod/providers/Microsoft.Resources/deployments': [
        {'id': f'{_S}/resourceGroups/rg-orders-prod/providers/Microsoft.Resources/deployments/orders-1', 'name': 'orders-1',
         'type': 'Microsoft.Resources/deployments', 'properties': {
             'timestamp': '2026-01-02T03:04:05.0000000Z', 'provisioningState': 'Succeeded',
             'outputResources': [{'id': SITE_PROD}, {'id': STORAGE_PROD}]}},
        {'id': f'{_S}/resourceGroups/rg-orders-prod/providers/Microsoft.Resources/deployments/failed-1', 'name': 'failed-1',
         'type': 'Microsoft.Resources/deployments', 'properties': {
             'timestamp': '2026-01-01T00:00:00.0000000Z', 'provisioningState': 'Failed'}}],
}
POLICY = f'{_S}/providers/Microsoft.Authorization/'
ITEMS = {  # path -> one object
    **{f'{s}/config/slotConfigNames': {'name': 'slotConfigNames', 'properties': {}} for s in (SITE_PROD, SITE_DEV)},
    f'{SITE_PROD}/config/web': {'id': f'{SITE_PROD}/config/web', 'name': 'web', 'properties': {
        'linuxFxVersion': 'PYTHON|3.12', 'alwaysOn': True, 'ftpsState': 'AllAllowed', 'minTlsVersion': '1.2',
        'http20Enabled': True, 'vnetRouteAllEnabled': True, 'numberOfWorkers': 1, 'remoteDebuggingEnabled': False,
        'ipSecurityRestrictions': [{'ipAddress': 'Any', 'action': 'Allow'}]}},
    f'{SITE_DEV}/config/web': {'id': f'{SITE_DEV}/config/web', 'name': 'web', 'properties': {
        'linuxFxVersion': 'PYTHON|3.12', 'minTlsVersion': '1.0', 'remoteDebuggingEnabled': True}},
    f'{POLICY}policyDefinitions/tls': {'id': f'{POLICY}policyDefinitions/tls', 'name': 'tls', 'properties': {'displayName': 'Use TLS 1.2'}},
    f'{POLICY}policyAssignments/base': {'id': f'{POLICY}policyAssignments/base', 'name': 'base', 'properties': {'displayName': 'Baseline'}},
    f'{_S}/providers/Microsoft.CognitiveServices': {'namespace': 'Microsoft.CognitiveServices', 'resourceTypes': [
        {'resourceType': 'accounts', 'apiVersions': ['2023-05-01']},
        {'resourceType': 'accounts/deployments', 'apiVersions': ['2024-10-01', '2025-01-01-preview']}]},
    f'{_S}/providers/Microsoft.ApiManagement': {'namespace': 'Microsoft.ApiManagement', 'resourceTypes': [
        {'resourceType': 'service', 'apiVersions': ['2022-08-01']}, {'resourceType': 'service/apis', 'apiVersions': ['2022-08-01']}]},
}
POSTS = {
    f'{SITE_PROD}/config/appsettings/list': {'name': 'appsettings', 'properties': {
        'STORAGE_URL': 'https://stordersprod.blob.core.windows.net',
        'DB_PASSWORD': '@Microsoft.KeyVault(SecretUri=https://kv-orders-prod.vault.azure.net/secrets/db)', 'API_KEY': SECRET}},
    f'{SITE_PROD}/config/connectionstrings/list': {'name': 'connectionstrings', 'properties': {
        'Main': {'value': f'Server=sql-orders-prod.database.windows.net;Password={SECRET}', 'type': 'SQLAzure'}}},
    f'{SITE_DEV}/config/appsettings/list': {'name': 'appsettings', 'properties': {
        'STORAGE_URL': 'https://stordersdev.blob.core.windows.net'}},
    f'{SITE_DEV}/config/connectionstrings/list': {'name': 'connectionstrings', 'properties': {}},
    f'{_S}/providers/Microsoft.PolicyInsights/policyStates/latest/queryResults': {'value': [
        {'resourceId': STORAGE_PROD, 'policyDefinitionId': f'{POLICY}policyDefinitions/tls', 'policyAssignmentName': 'base',
         'policyAssignmentId': f'{POLICY}policyAssignments/base', 'policyDefinitionAction': 'audit', 'complianceState': 'NonCompliant'}]},
}
XML = {f'{APIM}/apis/orders/policies/policy':
       '<policies><inbound><cors><allowed-origins><origin>https://orders-api-dev.azurewebsites.net</origin>'
       '</allowed-origins></cors></inbound></policies>'}
_lower = {k.lower(): v for k, v in LISTS.items()}, {k.lower(): v for k, v in ITEMS.items()}, \
    {k.lower(): v for k, v in POSTS.items()}, {k.lower(): v for k, v in XML.items()}


def _group(r):
    return r['id'].split('/')[4]


def _json(data, status=200, headers=None):
    return status, {'Content-Type': 'application/json', **(headers or {})}, json.dumps(data)


def _error(status, code, message):
    return _json({'error': {'code': code, 'message': message}}, status)


def _graph(query, rows):
    if query.lower().startswith('securityresources'):
        if 'securescores' in query:
            return [{'name': 'ascScore', 'score': {'percentage': 0.75}}]
        return [{'resourceId': KV.lower(), 'name': 'Enable purge protection', 'severity': 'High', 'category': 'Data', 'cause': '', 'link': ''}
                ] if any(r['id'] == KV for r in rows) else []
    m = re.search(r"type =~ '([^']+)'", query)
    if m:
        rows = [r for r in rows if r['type'].lower() == m.group(1).lower()]
    return [{**r, 'type': r['type'].lower(), 'resourceGroup': _group(r).lower()} for r in rows]


def answer(method, url, body=None, denied=(), group_only=None):
    """denied: parts of paths this account may not read. group_only: the one resource group it has Reader on; lists
    over the whole subscription are then refused, except the ones Azure filters."""
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parts.path).rstrip('/')
    low = path.lower()
    lists, items, posts, xml = _lower
    visible = [r for r in FULL if not group_only or _group(r) == group_only]
    if parts.netloc != 'management.azure.com':
        return _error(403, 'Forbidden', 'Not part of this fake')
    for d in denied:
        if d.lower() in low:
            return _error(403, 'AuthorizationFailed', f"The client does not have authorization to perform action '{d}' over scope")
    if low == '/providers/microsoft.resourcegraph/resources':
        rows = _graph(json.loads(body)['query'], visible)
        return _json({'totalRecords': len(rows), 'count': len(rows), 'data': rows, 'facets': [], 'resultTruncated': 'false'})
    if group_only and low.startswith(f'{_S}/providers/') and method == 'POST':
        return _error(403, 'AuthorizationFailed', f"The client does not have authorization to perform action '{path.split('/providers/')[1]}' over scope")
    if low.endswith('microsoft.costmanagement/query'):
        return _json({'properties': {'columns': [{'name': 'Cost'}, {'name': 'ResourceId'}, {'name': 'TagValue'}, {'name': 'Currency'}],
                                     'rows': []}})
    if method == 'POST':
        return _json(posts[low]) if low in posts else _error(404, 'NotFound', 'Not found')
    if low == f'{_S}/resources':
        rows = [{k: v for k, v in r.items() if k not in ('properties', 'systemData')} for r in visible]
        flt = urllib.parse.parse_qs(parts.query).get('$filter', [''])[0]
        m = re.search(r"resourceType eq '([^']+)'", flt)
        rows = [{**r, 'provisioningState': 'Succeeded', 'createdTime': '2025-05-06T00:00:00Z', 'changedTime': '2025-05-07T00:00:00Z'}
                for r in rows if not m or r['type'].lower() == m.group(1).lower()]
        return _json({'value': rows})
    if low == f'{_S}/resourcegroups':
        return _json({'value': [g for g in GROUPS if not group_only or g['name'] == group_only]})
    if low == _S:
        return _json(LISTS['/subscriptions'][0])
    m = re.fullmatch(re.escape(_S) + r'/providers/([^/]+/[^/]+)', path, re.I)
    if low in xml:
        return 200, {'Content-Type': 'application/xml'}, '\ufeff' + xml[low]
    if low in lists:
        if m and group_only:
            return _error(403, 'AuthorizationFailed', f"The client does not have authorization to perform action '{m.group(1)}/read' over scope")
        return _json({'value': lists[low]})
    if low in items:
        return _json(items[low])
    if m:
        if group_only:
            return _error(403, 'AuthorizationFailed', f"The client does not have authorization to perform action '{m.group(1)}/read' over scope")
        return _json({'value': [r for r in FULL if r['type'].lower() == m.group(1).lower()]})
    if re.fullmatch(re.escape(_S) + r'/providers/[^/]+', path, re.I):
        return _json({'namespace': path.rsplit('/', 1)[-1], 'resourceTypes': []})
    one = next((r for r in visible if r['id'].lower() == low), None)
    if one:
        return _json(one)
    if low.endswith(('/deployments', '/diagnosticsettings', '/databases')):
        return _json({'value': []})
    return _error(404, 'NotFound', 'Not found')


class FakeOpener:
    """Stands in for urllib's opener in AzureClient. calls: every (method, URL, headers) sent."""

    def __init__(self, **access):
        self.access, self.calls = access, []

    def open(self, request, timeout=None):
        import io
        import urllib.error
        from email.message import Message
        self.calls.append((request.get_method(), request.full_url, dict(request.header_items())))
        status, headers, text = answer(request.get_method(), request.full_url, request.data, **self.access)
        message = Message()
        for k, v in headers.items():
            message[k] = v
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, 'error', message, io.BytesIO(text.encode()))
        return io.BytesIO(text.encode())


class FakeTokens:
    def __init__(self, value='test-token'):
        self.value, self.subscription_id = value, SUB

    def token(self, resource=None):
        return self.value
