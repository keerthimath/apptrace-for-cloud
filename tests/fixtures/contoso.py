"""
A small, fictional audit ("Contoso Prod") written in the same layout an audit (scripts/audit-resources.sh) produces.

The orders app has a dev and a prod environment. Its resource groups carry the app's tags, so resources inherit
them. The web apps' settings point at storage, a Key Vault and an outside search service; the dev app calls the
prod API (a cross-environment link); the prod VNet peers with a hub VNet in another subscription. Inside resources:
model deployments in an AI account, an API on the prod API Management with a dev route, and Data Factory pipelines
and a linked service pointing at storage. A payments database and a legacy tool sit in the same subscription but are
not part of the app.
"""

import json
from pathlib import Path

SUB = '00000000-0000-0000-0000-000000000000'
OTHER_SUB = '11111111-1111-1111-1111-111111111111'
CONFIG = {
    'organization': {'displayName': 'Contoso'},
    'subscription': {'name': 'Contoso Prod', 'displayName': ''},
    'application': {'name': 'orders', 'displayName': 'Orders', 'keywords': [],
                    'select': {'projects': ['retail'], 'applications': ['orders'], 'tags': []}},
}


def rid(rg, provider, name):
    return f'/subscriptions/{SUB}/resourceGroups/{rg}/providers/{provider}/{name}'


def _res(rg, provider, name, location='eastus2', tags=None, kind=None):
    return {'id': rid(rg, provider, name), 'name': name, 'type': provider, 'resourceGroup': rg, 'location': location,
            'tags': tags or {}, **({'kind': kind} if kind else {})}


def resources(extra=()):
    rs = [
        _res('rg-orders-dev', 'Microsoft.Web/sites', 'orders-api-dev', kind='app,linux'),
        _res('rg-orders-prod', 'Microsoft.Web/sites', 'orders-api-prod', kind='app,linux'),
        _res('rg-orders-dev', 'Microsoft.Web/serverfarms', 'plan-orders-dev'),
        _res('rg-orders-prod', 'Microsoft.Web/serverfarms', 'plan-orders-prod'),
        _res('rg-orders-dev', 'Microsoft.Storage/storageAccounts', 'stordersdev', kind='StorageV2'),
        _res('rg-orders-prod', 'Microsoft.Storage/storageAccounts', 'stordersprod', kind='StorageV2'),
        _res('rg-orders-prod', 'Microsoft.KeyVault/vaults', 'kv-orders-prod'),
        _res('rg-orders-prod', 'Microsoft.ApiManagement/service', 'apim-orders-prod'),
        _res('rg-orders-prod', 'Microsoft.Network/virtualNetworks', 'vnet-orders-prod'),
        _res('rg-orders-prod', 'Microsoft.CognitiveServices/accounts', 'ai-orders-prod', kind='OpenAI'),
        _res('rg-orders-prod', 'Microsoft.DataFactory/factories', 'adf-orders-prod'),
        _res('rg-shared', 'Microsoft.DocumentDB/databaseAccounts', 'payments-db-prod', tags={'application': 'payments'}),
        _res('rg-shared', 'Microsoft.Web/sites', 'legacy-report-tool', kind='app'),
    ]
    return rs + list(extra)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) if not isinstance(data, str) else data)


def build(root, name='audit-20260101_100000', extra_resources=(), weak_tls=False):
    """Write one audit folder under root and return its path."""
    audit = Path(root) / name
    rs = resources(extra_resources)
    write(audit / '01-overview' / 'all-resources.json', rs)
    app_tags = {'project': 'retail', 'application': 'orders'}
    write(audit / '01-overview' / 'resource-groups.json',
          [{'name': 'rg-orders-dev', 'tags': app_tags}, {'name': 'rg-orders-prod', 'tags': app_tags},
           {'name': 'rg-shared', 'tags': {}}])
    write(audit / '10-reports' / 'AUDIT_SUMMARY.txt', 'Azure Resource Audit\nSubscription: Contoso Prod\n')

    site = lambda env: {'id': rid(f'rg-orders-{env}', 'Microsoft.Web/sites', f'orders-api-{env}'),
                        'name': f'orders-api-{env}', 'type': 'Microsoft.Web/sites', 'resourceGroup': f'rg-orders-{env}',
                        'serverFarmId': rid(f'rg-orders-{env}', 'Microsoft.Web/serverfarms', f'plan-orders-{env}'),
                        'httpsOnly': True, 'identity': {'type': 'SystemAssigned', 'principalId': f'principal-{env}'},
                        'hostNames': [f'orders-api-{env}.azurewebsites.net']}
    write(audit / '02-compute' / 'web-apps.json', [site('dev'), site('prod')])
    write(audit / '02-compute' / 'app-config.json', [
        {'id': site('dev')['id'], 'name': 'orders-api-dev', 'settings': [
            {'name': 'STORAGE_URL', 'refs': [{'kind': 'host', 'host': 'stordersdev.blob.core.windows.net',
                                              'type': 'Microsoft.Storage/storageAccounts'}]}], 'connectionStrings': []},
        {'id': site('prod')['id'], 'name': 'orders-api-prod', 'settings': [
            {'name': 'STORAGE_URL', 'refs': [{'kind': 'host', 'host': 'stordersprod.blob.core.windows.net',
                                              'type': 'Microsoft.Storage/storageAccounts'}]},
            {'name': 'DB_PASSWORD', 'refs': [{'kind': 'keyvault', 'vault': 'kv-orders-prod', 'secret': 'db'}],
             'keyVaultReference': True},
            {'name': 'SEARCH_ENDPOINT', 'refs': [{'kind': 'host', 'host': 'catalog-search.search.windows.net',
                                                  'type': 'Microsoft.Search/searchServices'}]}],
         'connectionStrings': []}])
    write(audit / '06-security' / 'rbac-assignments.json', [
        {'principalId': 'principal-prod', 'principalType': 'ServicePrincipal', 'roleDefinitionName': 'Key Vault Secrets User',
         'scope': rid('rg-orders-prod', 'Microsoft.KeyVault/vaults', 'kv-orders-prod')}])
    write(audit / '02-compute' / 'apim-backends.json', [
        {'serviceId': rid('rg-orders-prod', 'Microsoft.ApiManagement/service', 'apim-orders-prod'), 'name': 'orders',
         'url': 'https://orders-api-dev.azurewebsites.net', 'resourceId': None, 'protocol': 'caller'}])
    write(audit / '01-overview' / 'resource-graph.json', [
        {**r, 'properties': {**({'minimumTlsVersion': 'TLS1_0'} if weak_tls and r['name'] == 'stordersprod' else {})}}
        for r in rs if r['type'] != 'Microsoft.Network/virtualNetworks' and r['type'] != 'Microsoft.Web/sites'
    ] + [
        {**rs[0], 'identity': site('dev')['identity'], 'properties': {'serverFarmId': site('dev')['serverFarmId'],
                                                                     'hostNames': site('dev')['hostNames']}},
        {**rs[1], 'identity': site('prod')['identity'], 'properties': {'serverFarmId': site('prod')['serverFarmId'],
                                                                      'hostNames': site('prod')['hostNames']}},
        {**rs[8], 'properties': {'virtualNetworkPeerings': [{'name': 'to-hub', 'properties': {'remoteVirtualNetwork': {
            'id': f'/subscriptions/{OTHER_SUB}/resourceGroups/rg-hub/providers/Microsoft.Network/virtualNetworks/vnet-hub'}}}]}},
    ])
    write(audit / '01-overview' / 'child-resources.json', children())
    return audit


def children():
    """01-overview/child-resources.json, as collect_details.child_rows writes it."""
    ai = rid('rg-orders-prod', 'Microsoft.CognitiveServices/accounts', 'ai-orders-prod')
    apim = rid('rg-orders-prod', 'Microsoft.ApiManagement/service', 'apim-orders-prod')
    adf = rid('rg-orders-prod', 'Microsoft.DataFactory/factories', 'adf-orders-prod')

    def row(parent, child, name, **extra):
        return {'id': f'{parent}/{child}/{name}', 'name': name, 'type': f"{parent.split('/providers/')[1].rsplit('/', 1)[0]}/{child}",
                'parentId': parent, 'childType': child, 'state': 'Succeeded', 'created': '2026-01-01', 'tags': {},
                'properties': {}, **extra}
    deployment = lambda name, model, upgrade: row(
        ai, 'deployments', name, model=model, modelVersion='2026-01-01', modelFormat='OpenAI', sku='GlobalStandard',
        capacity=50, contentFilter='Microsoft.DefaultV2', versionUpgrade=upgrade)
    return [
        deployment('chat', 'gpt-chat', 'OnceNewDefaultVersionAvailable'),
        deployment('audio', 'gpt-audio-preview', 'NoAutoUpgrade'),
        row(apim, 'apis', 'orders', apiId='orders', path='orders', protocols=['https'],
            serviceUrl='https://orders-api-prod.azurewebsites.net', subscriptionRequired=False, operationCount=3,
            operations=[{'method': 'GET', 'route': '/orders/{id}', 'name': 'Get order'},
                        {'method': 'POST', 'route': '/orders', 'name': 'Create order'},
                        {'method': 'POST', 'route': '/orders-dev', 'name': 'Create order (dev)'}]),
        row(adf, 'linkedservices', 'ls-orders-storage',
            properties={'type': 'AzureBlobStorage', 'serviceEndpoint': 'https://stordersprod.blob.core.windows.net'}),
    ] + [row(adf, 'pipelines', f'copy-orders-{i}', properties={'activities': '2'}) for i in range(10)]
