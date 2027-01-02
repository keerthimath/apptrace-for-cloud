#!/usr/bin/env python3
"""
Resource details shared by every dashboard.

Reads an audit directory and returns one flat record per resource with its
environment, category, type-specific configuration, findings and role
assignment counts. The dashboards embed these records as JSON.
"""

import json
import re
import urllib.parse
from datetime import datetime
from collections import Counter
from pathlib import Path

CATEGORY_BY_PROVIDER = {
    'Microsoft.Storage': 'Storage & data',
    'Microsoft.Sql': 'Storage & data',
    'Microsoft.DocumentDB': 'Storage & data',
    'Microsoft.DBforPostgreSQL': 'Storage & data',
    'Microsoft.Web': 'Compute',
    'Microsoft.Compute': 'Compute',
    'Microsoft.ContainerInstance': 'Compute',
    'Microsoft.ContainerService': 'Compute',
    'Microsoft.App': 'Compute',
    'Microsoft.CognitiveServices': 'AI & ML',
    'Microsoft.MachineLearningServices': 'AI & ML',
    'Microsoft.Search': 'AI & ML',
    'Microsoft.KeyVault': 'Security & identity',
    'Microsoft.ManagedIdentity': 'Security & identity',
    'Microsoft.Authorization': 'Security & identity',
    'Microsoft.Insights': 'Monitoring',
    'microsoft.insights': 'Monitoring',
    'Microsoft.OperationalInsights': 'Monitoring',
    'Microsoft.AlertsManagement': 'Monitoring',
    'Microsoft.Network': 'Networking',
    'Microsoft.Databricks': 'Analytics',
    'Microsoft.DataFactory': 'Analytics',
    'Microsoft.Synapse': 'Analytics',
    'Microsoft.EventGrid': 'Messaging',
    'Microsoft.EventHub': 'Messaging',
    'Microsoft.ServiceBus': 'Messaging',
    'Microsoft.ApiManagement': 'Integration',
    'Microsoft.Logic': 'Integration',
}

# Detail files written by scripts/audit-resources.sh, joined to resources by ID.
DETAIL_FILES = [
    '02-compute/app-service-plans.json',
    '02-compute/function-apps.json',
    '02-compute/web-apps.json',
    '02-compute/container-instances.json',
    '03-ai-ml/cognitive-services.json',
    '04-storage/storage-accounts.json',
    '04-storage/sql-servers.json',
    '04-storage/cosmos-accounts.json',
    '05-messaging/event-hub-namespaces.json',
    '05-messaging/service-bus-namespaces.json',
    '06-security/key-vaults.json',
    '06-security/user-assigned-identities.json',
    '07-monitoring/log-analytics-workspaces.json',
    '08-networking/network-security-groups.json',
    '08-networking/vnets.json',
    '08-networking/private-endpoints.json',
    '08-networking/public-ips.json',
    '09-databricks/databricks-workspaces.json',
]


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# 'contosoordersqa', 'contosoordersqafunc', 'contosocoreqa-<guid>': qa at the end of a name or before a role suffix.
QA_SUFFIX = re.compile(r'[a-z0-9]qa(?:func|fn|api|app|web|auth|sa|kv|db)?(?=$|[-_])')


def get_environment(name, resource_group=''):
    """Infer the environment from the resource name, then its resource group."""
    for text in (name.lower(), resource_group.lower()):
        if 'prod' in text:
            return 'Production'
        if 'stag' in text:
            return 'Staging'
        if 'dev' in text:
            return 'Development'
        if 'test' in text or re.search(r'(^|[-_])qa([-_]|$)', text) or QA_SUFFIX.search(text):
            return 'Test'
    return 'Unclassified'


def get_category(resource_type):
    return CATEGORY_BY_PROVIDER.get(resource_type.split('/')[0], 'Other')


def _get(d, *keys):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _fmt(value):
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def describe(resource_type, d, app_cfg=None):
    """Return (config rows, findings) for one resource's detail record.

    A config row is [label, value, flag] where flag is None, 'warn' or 'bad'.
    A finding is [level, text].
    """
    config, findings = [], []

    def add(label, value, flag=None, finding=None):
        if value in (None, '', [], {}):
            return
        config.append([label, _fmt(value), flag])
        if flag:
            findings.append([flag, finding or label])

    if not d:
        return config, findings
    t = resource_type
    p = d.get('properties') or {}

    if t == 'Microsoft.Storage/storageAccounts':
        add('Kind', d.get('kind'))
        add('SKU', _get(d, 'sku', 'name'))
        add('Access tier', d.get('accessTier'))
        https = d.get('enableHttpsTrafficOnly')
        add('HTTPS only', https, None if https else 'bad', 'HTTP traffic allowed')
        tls = d.get('minimumTlsVersion')
        add('Minimum TLS', tls, None if tls in (None, 'TLS1_2', 'TLS1_3') else 'warn', 'TLS below 1.2 allowed')
        blob = d.get('allowBlobPublicAccess')
        add('Public blob access', blob, 'bad' if blob else None, 'Anonymous blob access allowed')
        pna = d.get('publicNetworkAccess')
        add('Public network access', pna, 'warn' if pna == 'Enabled' else None, 'Public network access enabled')
        shared = d.get('allowSharedKeyAccess')
        add('Shared key access', 'Enabled' if shared is not False else 'Disabled',
            'warn' if shared is not False else None, 'Shared key access enabled')
        add('Data Lake (hierarchical namespace)', d.get('isHnsEnabled'))
        add('Encryption', _get(d, 'encryption', 'keySource'))
        add('Replication status', _get(d, 'statusOfPrimary'))
        add('Blob endpoint', _get(d, 'primaryEndpoints', 'blob'))
        add('Data Lake endpoint', _get(d, 'primaryEndpoints', 'dfs'))

    elif t == 'Microsoft.Web/sites':
        add('Kind', d.get('kind'))
        state = d.get('state')
        add('State', state, None if state in (None, 'Running') else 'warn', 'App is not running')
        add('Default host', d.get('defaultHostName'))
        https = d.get('httpsOnly')
        add('HTTPS only', https, None if https else 'bad', 'HTTP traffic allowed')
        pna = d.get('publicNetworkAccess')
        add('Public network access', pna or 'Enabled', 'warn' if pna in (None, 'Enabled') else None, 'Public network access enabled')
        add('Client certificates', d.get('clientCertEnabled'))
        add('App Service plan', (d.get('serverFarmId') or '').split('/')[-1])
        add('Managed identity', _get(d, 'identity', 'type'))
        add('Outbound IPs', d.get('outboundIpAddresses'))
        add('Last modified', (d.get('lastModifiedTimeUtc') or '')[:10])
        if app_cfg:
            sc = app_cfg.get('siteConfig') or {}
            add('Runtime', sc.get('linuxFxVersion') or sc.get('windowsFxVersion') or sc.get('netFrameworkVersion'))
            add('Always on', sc.get('alwaysOn'))
            ftps = sc.get('ftpsState')
            add('FTP', ftps, 'warn' if ftps == 'AllAllowed' else None, 'FTP allowed without TLS')
            tls = sc.get('minTlsVersion')
            add('Minimum TLS', tls, 'warn' if tls in ('1.0', '1.1') else None, 'TLS below 1.2 allowed')
            debug = sc.get('remoteDebuggingEnabled')
            add('Remote debugging', debug, 'warn' if debug else None, 'Remote debugging enabled')
            add('Inbound access rules', app_cfg.get('allowedInbound'))
            settings, conns = app_cfg.get('settings'), app_cfg.get('connectionStrings')
            items = (settings or []) + (conns or [])
            denied = ', '.join(app_cfg.get('deniedActions') or [])
            add('App settings', len(settings) if settings is not None
                else f'Could not read (needs {denied})' if denied else 'Could not read')
            add('Connection strings', len(conns) if conns is not None else None)
            add('Key Vault references', sum(1 for x in items if x.get('keyVaultReference')))
            plain = [x['name'] for x in items if x.get('plainSecret')]
            add('Secrets in plain text', ', '.join(plain) or 'None',
                'bad' if plain else None, 'Secrets stored in plain app settings')

    elif t.lower() == 'microsoft.web/serverfarms':  # Azure spells it both ways
        add('SKU', _get(d, 'sku', 'name'))
        add('Tier', _get(d, 'sku', 'tier'))
        add('Workers', d.get('numberOfWorkers'))
        add('Max workers', d.get('maximumNumberOfWorkers'))
        sites = d.get('numberOfSites')
        add('Apps hosted', sites, 'warn' if sites == 0 else None, 'Plan hosts no apps')
        add('Linux', d.get('reserved'))
        add('Zone redundant', d.get('zoneRedundant'))

    elif t == 'Microsoft.CognitiveServices/accounts':
        add('Kind', d.get('kind'))
        add('SKU', _get(d, 'sku', 'name'))
        add('Endpoint', p.get('endpoint'))
        add('Custom subdomain', p.get('customSubDomainName'))
        pna = p.get('publicNetworkAccess')
        add('Public network access', pna, 'warn' if pna == 'Enabled' else None, 'Public network access enabled')
        local = p.get('disableLocalAuth')
        add('API key auth', 'Disabled' if local else 'Enabled', None if local else 'warn', 'API key auth enabled')
        add('Managed identity', _get(d, 'identity', 'type'))
        add('Created', (_get(d, 'systemData', 'createdAt') or '')[:10])

    elif t == 'Microsoft.Sql/servers':
        add('Version', d.get('version'))
        add('FQDN', d.get('fullyQualifiedDomainName'))
        add('State', d.get('state'))
        tls = d.get('minimalTlsVersion')
        add('Minimum TLS', tls, None if tls in (None, '1.2', '1.3') else 'warn', 'TLS below 1.2 allowed')
        pna = d.get('publicNetworkAccess')
        add('Public network access', pna, 'warn' if pna == 'Enabled' else None, 'Public network access enabled')
        entra = _get(d, 'administrators', 'azureAdOnlyAuthentication')
        add('Entra ID only auth', bool(entra), None if entra else 'warn', 'SQL logins allowed')
        add('Entra admin', _get(d, 'administrators', 'login'))
        add('Private endpoints', len(d.get('privateEndpointConnections') or []))

    elif t == 'Microsoft.KeyVault/vaults':
        add('Vault URI', p.get('vaultUri'))
        add('SKU', _get(p, 'sku', 'name'))
        add('RBAC authorization', p.get('enableRbacAuthorization'))
        purge = p.get('enablePurgeProtection')
        if 'enablePurgeProtection' in p or p:
            add('Purge protection', bool(purge), None if purge else 'warn', 'Purge protection off')
        add('Soft delete retention', f"{p['softDeleteRetentionInDays']} days" if p.get('softDeleteRetentionInDays') else None)
        add('Created', (_get(d, 'systemData', 'createdAt') or '')[:10])

    elif t == 'Microsoft.ManagedIdentity/userAssignedIdentities':
        add('Client ID', d.get('clientId'))
        add('Principal ID', d.get('principalId'))
        add('Tenant ID', d.get('tenantId'))

    elif t == 'Microsoft.OperationalInsights/workspaces':
        add('SKU', _get(d, 'sku', 'name'))
        add('Retention', f"{d['retentionInDays']} days" if d.get('retentionInDays') else None)
        cap = _get(d, 'workspaceCapping', 'dailyQuotaGb')
        add('Daily cap', 'None' if cap in (None, -1, -1.0) else f'{cap} GB')
        add('Public ingestion', d.get('publicNetworkAccessForIngestion'))
        add('Public query', d.get('publicNetworkAccessForQuery'))
        add('Workspace ID', d.get('customerId'))

    elif t == 'Microsoft.Network/networkSecurityGroups':
        rules = d.get('securityRules') or []
        add('Custom rules', len(rules))
        subnets = d.get('subnets') or []
        nics = d.get('networkInterfaces') or []
        add('Attached subnets', ', '.join(s['id'].split('/')[-1] for s in subnets) or 'None')
        if not subnets and not nics:
            findings.append(['warn', 'Not attached to anything'])
        open_in = [r['name'] for r in rules
                   if r.get('direction') == 'Inbound' and r.get('access') == 'Allow'
                   and (r.get('sourceAddressPrefix') in ('*', 'Internet', '0.0.0.0/0'))]
        add('Inbound open to internet', ', '.join(open_in) or 'None',
            'bad' if open_in else None, 'Inbound rule open to the internet')

    elif t == 'Microsoft.Network/virtualNetworks':
        add('Address space', ', '.join(_get(d, 'addressSpace', 'addressPrefixes') or []))
        subnets = d.get('subnets') or []
        add('Subnets', ', '.join(f"{s['name']} ({s.get('addressPrefix') or ', '.join(s.get('addressPrefixes') or [])})" for s in subnets))
        add('Peerings', len(d.get('virtualNetworkPeerings') or []))
        add('DDoS protection', d.get('enableDdosProtection'))

    elif t == 'Microsoft.Network/privateEndpoints':
        conns = (d.get('privateLinkServiceConnections') or []) + (d.get('manualPrivateLinkServiceConnections') or [])
        add('Target', ', '.join((c.get('privateLinkServiceId') or '').split('/')[-1] for c in conns))
        add('Sub-resource', ', '.join(','.join(c.get('groupIds') or []) for c in conns))
        states = [_get(c, 'privateLinkServiceConnectionState', 'status') or '' for c in conns]
        add('Connection state', ', '.join(states),
            'warn' if any(s and s != 'Approved' for s in states) else None, 'Private endpoint not approved')
        add('Subnet', (_get(d, 'subnet', 'id') or '').split('/')[-1])

    elif t == 'Microsoft.Network/publicIPAddresses':
        add('IP address', d.get('ipAddress'))
        add('Allocation', d.get('publicIPAllocationMethod'))
        add('SKU', _get(d, 'sku', 'name'))
        add('Attached to', ((_get(d, 'ipConfiguration', 'id') or '').split('/')[-3:] or [''])[0] or 'Nothing',
            None if d.get('ipConfiguration') else 'warn', 'Public IP not attached')

    elif t == 'Microsoft.Databricks/workspaces':
        add('SKU', _get(d, 'sku', 'name'))
        add('Workspace URL', p.get('workspaceUrl'))
        npip = _get(p, 'parameters', 'enableNoPublicIp', 'value')
        add('Secure cluster connectivity', bool(npip), None if npip else 'warn', 'Clusters use public IPs')
        pna = p.get('publicNetworkAccess')
        add('Public network access', pna, 'warn' if pna == 'Enabled' else None, 'Public network access enabled')
        add('VNet', (_get(p, 'parameters', 'customVirtualNetworkId', 'value') or '').split('/')[-1])
        add('Managed resource group', (p.get('managedResourceGroupId') or '').split('/')[-1])

    return config, findings


# ---------------------------------------------------------------- benchmark, generic checks, posture

# Microsoft cloud security benchmark (MCSB, the successor to the Azure Security Benchmark) control for each
# built-in finding. Keys match the start of the finding text. Cost and hygiene findings have no control.
MCSB_DOMAINS = {
    'NS': 'network-security', 'IM': 'identity-management', 'PA': 'privileged-access', 'DP': 'data-protection',
    'AM': 'asset-management', 'LT': 'logging-threat-detection', 'PV': 'posture-vulnerability-management',
    'BR': 'backup-recovery', 'DS': 'devops-security', 'ES': 'endpoint-security', 'IR': 'incident-response',
}
BENCHMARK = {
    'Public network access enabled': 'NS-2',
    'Clusters use public IPs': 'NS-2',
    'Private endpoint not approved': 'NS-2',
    'Anonymous blob access allowed': 'NS-2',
    'Inbound rule open to the internet': 'NS-1',
    'Production catalog': 'NS-1',
    'HTTP traffic allowed': 'DP-3',
    'TLS below 1.2 allowed': 'DP-3',
    'FTP allowed without TLS': 'DP-3',
    'Secret in the resource definition': 'IM-8',
    'API accepts plain HTTP': 'DP-3',
    'API callable without a subscription key': 'IM-1',
    'Shared key access enabled': 'IM-1',
    'API key auth enabled': 'IM-1',
    'Local auth enabled': 'IM-1',
    'SQL logins allowed': 'IM-1',
    'Secrets stored in plain app settings': 'IM-8',
    'Purge protection off': 'DP-8',
    'Remote debugging enabled': 'PV-2',
    'Cluster uses a legacy access mode': 'PA-7',
}


def benchmark_for(text):
    for prefix, control in BENCHMARK.items():
        if text.startswith(prefix):
            return control
    return None


def benchmark_catalog():
    """{control: docs URL} for the dashboards."""
    base = 'https://learn.microsoft.com/security/benchmark/azure/mcsb-'
    return {c: base + MCSB_DOMAINS[c.split('-')[0]] for c in sorted(set(BENCHMARK.values()))}


# Azure writes TLS versions as 1.0, TLS1_0 or Tls11, and Cosmos DB's plain "Tls" means 1.0.
WEAK_TLS = {'', '1', '1.0', '10', '1.1', '11'}


def describe_generic(d):
    """Checks that apply to any resource type, from its Resource Graph properties or a list file's flat record."""
    config, findings = [], []
    p = {**d, **(d.get('properties') or {})}

    def add(label, value, flag=None, finding=None):
        if value in (None, '', [], {}):
            return
        config.append([label, _fmt(value), flag])
        if flag:
            findings.append([flag, finding or label])

    pna = p.get('publicNetworkAccess')
    add('Public network access', pna, 'warn' if pna == 'Enabled' else None, 'Public network access enabled')
    tls = p.get('minimumTlsVersion') or p.get('minimalTlsVersion')
    add('Minimum TLS', tls, 'warn' if tls and str(tls).lower().replace('tls', '').replace('_', '.') in WEAK_TLS else None,
        'TLS below 1.2 allowed')
    if 'disableLocalAuth' in p:
        add('Local (key) auth', 'Disabled' if p['disableLocalAuth'] else 'Enabled',
            None if p['disableLocalAuth'] else 'warn', 'Local auth enabled')
    https = p.get('httpsOnly', p.get('supportsHttpsTrafficOnly'))
    add('HTTPS only', https, 'bad' if https is False else None, 'HTTP traffic allowed')
    add('Private endpoints', len(p['privateEndpointConnections']) if p.get('privateEndpointConnections') else None)
    add('Provisioning', p.get('provisioningState'))
    return config, findings


DEFENDER_LEVEL = {'High': 'bad', 'Medium': 'warn', 'Low': 'warn'}


def posture(audit_dir):
    """Defender and Policy results by resource ID, plus subscription-level numbers."""
    audit_dir = Path(audit_dir)
    defender = load_json(audit_dir / '07-monitoring' / 'defender.json')
    policy = load_json(audit_dir / '07-monitoring' / 'policy.json')
    by_id = {}
    for a in (defender or {}).get('assessments') or []:
        by_id.setdefault(a.get('resourceId', ''), []).append(
            [DEFENDER_LEVEL.get(a.get('severity'), 'warn'), f"Defender: {a.get('name')}"])
    for x in (policy or {}).get('nonCompliant') or []:
        by_id.setdefault(x.get('resourceId', ''), []).append(['warn', f"Policy: {x.get('policy')}"])
    score = ((defender or {}).get('secureScore') or {})
    return by_id, {
        'secureScore': round(score['percentage'] * 100) if score.get('percentage') is not None else None,
        'defender': len((defender or {}).get('assessments') or []) if defender else None,
        'policyResources': len({x['resourceId'] for x in (policy or {}).get('nonCompliant') or []}) if policy else None,
    }


def load_resources(audit_dir):
    """Return a list of resource records for every resource in the audit."""
    audit_dir = Path(audit_dir)
    resources = load_json(audit_dir / '01-overview' / 'all-resources.json') or []

    details = {}
    for rel in DETAIL_FILES:
        for d in load_json(audit_dir / rel) or []:
            if isinstance(d, dict) and d.get('id'):
                details[d['id'].lower()] = d

    # Resource Graph has full properties for every resource; use it where no list command gave details.
    for g in load_json(audit_dir / '01-overview' / 'resource-graph.json') or []:
        if isinstance(g, dict) and g.get('id') and g['id'].lower() not in details:
            details[g['id'].lower()] = {**(g.get('properties') or {}), **g}
        elif isinstance(g, dict) and g.get('_secretsFound') and g.get('id'):
            details[g['id'].lower()].setdefault('_secretsFound', g['_secretsFound'])
    posture_by_id, _ = posture(audit_dir)

    app_config = {a['id'].lower(): a for a in load_json(audit_dir / '02-compute' / 'app-config.json') or []
                  if isinstance(a, dict) and a.get('id')}

    scopes = [a['scope'].lower().rstrip('/')
              for a in load_json(audit_dir / '06-security' / 'rbac-assignments.json') or []
              if isinstance(a, dict) and a.get('scope')]

    def role_counts(resource_id):
        rid = resource_id.lower()
        counts = Counter(resource=0, group=0, subscription=0)
        for scope in scopes:
            if rid == scope:
                counts['resource'] += 1
            elif rid.startswith(scope + '/'):
                counts['group' if '/resourcegroups/' in scope else 'subscription'] += 1
        return dict(counts)

    records = []
    for r in resources:
        rtype = r.get('type') or 'Unknown'
        rid = r.get('id') or ''
        name = r.get('name') or 'Unknown'
        rg = r.get('resourceGroup') or ''
        tags = r.get('tags') or {}
        detail = details.get(rid.lower())
        config, findings = describe(rtype, detail, app_config.get(rid.lower()))
        if detail and not config:
            config, findings = describe_generic(detail)
        secrets_found = (detail or {}).get('_secretsFound') or []
        if secrets_found:  # removed before saving; only where and what kind is known
            findings.append(['bad', 'Secret in the resource definition'])
            config.append(['Secret in definition', '; '.join(sorted({f"{x['kind']} at {x['path']}" for x in secrets_found}))[:400]
                           + ' (value not saved; move it to Key Vault and rotate it)', 'bad'])
        seen = {f[1] for f in findings}
        for f in posture_by_id.get(rid.lower(), []):
            if f[1] not in seen:
                findings.append(f)
                seen.add(f[1])
        if not tags:
            findings.append(['info', 'No tags'])
        records.append({
            'name': name,
            'type': rtype,
            'category': get_category(rtype),
            'env': get_environment(name, rg),
            'rg': rg,
            'location': r.get('location') or '',
            'kind': r.get('kind'),
            'sku': _get(r, 'sku', 'name'),
            'state': r.get('provisioningState'),
            'created': (r.get('createdTime') or '')[:10],
            'changed': (r.get('changedTime') or '')[:10],
            'tags': tags,
            'id': rid,
            'roles': role_counts(rid),
            'config': config,
            'findings': findings,
        })
    add_workspace_summaries(records, audit_dir)
    records += databricks_component_records(audit_dir, {r['id'].lower(): r for r in records
                                                        if r['type'].lower() == 'microsoft.databricks/workspaces'})
    records += child_resource_records(audit_dir, {r['id'].lower(): r for r in records if not r.get('parent')})
    return records


# ---------------------------------------------------------------- Databricks workspace contents

DATABRICKS_KINDS = {
    # section: (type, label, url path, id field)
    'servingEndpoints': ('Microsoft.Databricks/workspaces/servingEndpoints', 'serving endpoint', '/ml/endpoints/{name}', 'name'),
    'clusters': ('Microsoft.Databricks/workspaces/clusters', 'cluster', '/compute/clusters/{id}', 'id'),
    'jobs': ('Microsoft.Databricks/workspaces/jobs', 'job', '/jobs/{id}', 'id'),
    'sqlWarehouses': ('Microsoft.Databricks/workspaces/sqlWarehouses', 'SQL warehouse', '/sql/warehouses/{id}', 'id'),
    'pipelines': ('Microsoft.Databricks/workspaces/pipelines', 'pipeline', '/pipelines/{id}', 'id'),
    'apps': ('Microsoft.Databricks/workspaces/apps', 'app', '/apps/{name}', 'name'),
    'vectorSearchEndpoints': ('Microsoft.Databricks/workspaces/vectorSearchEndpoints', 'vector search endpoint',
                              '/compute/vector-search/{name}', 'name'),
    'catalogs': ('Microsoft.Databricks/workspaces/catalogs', 'catalog', '/explore/data/{name}', 'name'),
    'instancePools': ('Microsoft.Databricks/workspaces/instancePools', 'instance pool', '/compute/instance-pools/{id}', 'id'),
    'secretScopes': ('Microsoft.Databricks/workspaces/secretScopes', 'secret scope', None, 'name'),
}
TAGGABLE_KINDS = {'servingEndpoints', 'clusters', 'jobs', 'sqlWarehouses', 'instancePools'}


def is_builtin(kind, c):
    """True for items Databricks provides in every workspace, as opposed to ones your team created.

    - Pay-per-token foundation model endpoints (databricks-claude-..., databricks-gpt-oss-..., ...):
      no creator, and every served entity is a foundation model from system.ai.
    - System catalogs (system, samples).
    - Clusters started by a job run (the job itself is listed).
    """
    if kind == 'servingEndpoints':
        entities = c.get('entities') or []
        return not c.get('creator') and bool(entities) and all(
            e.get('foundationModel') or str(e.get('name') or '').startswith('system.ai.') for e in entities)
    if kind == 'catalogs':
        return c.get('type') == 'SYSTEM_CATALOG'
    if kind == 'clusters':
        return c.get('source') == 'JOB'
    return False


def prod_catalog_in_nonprod(catalog, workspace_env):
    """A production catalog reachable from a QA/dev/test/staging workspace. (QA catalogs in prod are fine.)"""
    return workspace_env in ('Development', 'Test', 'Staging') and get_environment(str(catalog.get('name') or '')) == 'Production'


BUILTIN_LABELS = {'servingEndpoints': 'foundation model endpoints', 'catalogs': 'system catalogs',
                  'clusters': 'job-run clusters'}


# A node or cluster this big is flagged as high-DBU compute. Databricks doesn't expose DBU rates through
# its API, so cores (from the workspace's node-type list) stand in for them.
LARGE_NODE_CORES = 32
LARGE_CLUSTER_CORES = 128


def quartz_runs_per_hour(expr):
    """How many times a Quartz cron expression fires within an hour it runs in (None if unreadable)."""
    fields = (expr or '').split()
    if len(fields) < 6:
        return None

    def count(field, size):
        if field in ('*', '?'):
            return size
        n = 0
        for part in field.split(','):
            if '/' in part:
                start, step = part.split('/', 1)
                first = 0 if start in ('*', '') else int(start.split('-')[0])
                n += len(range(first, size, int(step)))
            elif '-' in part:
                a, b = part.split('-', 1)
                n += int(b) - int(a) + 1
            else:
                n += 1
        return n

    try:
        return count(fields[0], 60) * count(fields[1], 60)
    except ValueError:
        return None


def compute_rows(entries, node_types):
    """Describe cluster specs; return (rows, is_large)."""
    rows, large = [], False
    for e in entries:
        node = node_types.get(e.get('nodeType') or '', {})
        driver = node_types.get(e.get('driverNodeType') or '', node)
        cores, gpus = node.get('cores'), node.get('gpus') or 0
        lo, hi = e.get('minWorkers'), e.get('maxWorkers')
        workers = f'{lo}-{hi} workers' if lo != hi else f"{hi} worker{'' if hi == 1 else 's'}" if hi is not None else 'workers from pool'
        total = (driver.get('cores') or 0) + (hi or 0) * (cores or 0) if cores else None
        big = bool(gpus) or (cores or 0) >= LARGE_NODE_CORES or (total or 0) >= LARGE_CLUSTER_CORES
        large = large or big
        spec = f"{e.get('nodeType') or 'pool node'}" + (f' ({cores:g} cores' + (f', {gpus} GPU' if gpus else '') + ')' if cores else '')
        rows.append([f"Compute: {e.get('source')} {e.get('key') or ''}".strip(),
                     f'{spec} × {workers}' + (f', up to {total:g} cores' if total else ''), 'warn' if big else None])
    return rows, large


def describe_component(kind, c, node_types=None):
    node_types = node_types or {}
    config, findings = [], []

    def add(label, value, flag=None, finding=None):
        if value in (None, '', [], {}):
            return
        config.append([label, _fmt(value), flag])
        if flag:
            findings.append([flag, finding or label])

    if kind == 'servingEndpoints':
        add('State', c.get('state'), None if c.get('state') == 'READY' else 'warn', 'Serving endpoint not ready')
        add('Config update', c.get('configUpdate') if c.get('configUpdate') not in (None, 'NOT_UPDATING') else None)
        add('Task', c.get('task'))
        for i, e in enumerate(c.get('entities') or [], 1):
            label = 'Serves' if len(c['entities']) == 1 else f'Serves ({i})'
            what = e.get('name') or '?'
            if e.get('version'):
                what += f" v{e['version']}"
            if e.get('externalProvider'):
                what += f" (external: {e['externalProvider']})"
            elif e.get('foundationModel'):
                what += ' (foundation model)'
            add(label, what)
            add('Workload size' if len(c['entities']) == 1 else f'Workload size ({i})',
                ' '.join(x for x in (e.get('size'), e.get('workloadType')) if x))
            if e.get('scaleToZero') is False and not e.get('externalProvider') and not e.get('foundationModel'):
                add('Scale to zero', False, 'warn', 'Serving endpoint never scales to zero')
            elif e.get('scaleToZero') is not None:
                add('Scale to zero', e['scaleToZero'])
        add('Route optimized', c.get('routeOptimized'))
        add('Created by', c.get('creator'))
        add('Last updated', c.get('updated'))
    elif kind == 'clusters':
        add('State', c.get('state'))
        add('Runtime', c.get('runtime'))
        workers = str(c.get('workers') or '')
        lo, _, hi = workers.split(' ')[0].partition('-')
        rows, large = compute_rows([{'source': 'cluster', 'nodeType': c.get('nodeType'), 'driverNodeType': c.get('driverNodeType'),
                                     'minWorkers': int(lo) if lo.isdigit() else None,
                                     'maxWorkers': int(hi or lo) if (hi or lo).isdigit() else None}], node_types)
        config.append(['Size', rows[0][1], rows[0][2]])
        if large:
            findings.append(['warn', 'Large compute (high DBU)'])
        mins = c.get('autoTerminationMinutes')
        add('Auto-termination', 'Off' if mins == 0 else f'{mins} min' if mins else None,
            'warn' if mins == 0 else None, 'Cluster never shuts down on its own')
        mode = c.get('accessMode')
        add('Access mode', mode, 'warn' if mode in ('NONE', 'LEGACY_PASSTHROUGH', 'LEGACY_TABLE_ACL') else None,
            'Cluster uses a legacy access mode (no Unity Catalog isolation)')
        add('Created from', c.get('source'))
        add('Created by', c.get('creator'))
        add('Policy', c.get('policyId'))
    elif kind == 'jobs':
        sched = c.get('schedule')
        add('Schedule', f"{sched}{' (paused)' if c.get('paused') else ''}" if sched else
            f"Continuous{' (paused)' if c.get('continuousPaused') else ''}" if c.get('continuous') else
            'File arrival' if c.get('fileArrival') else 'Periodic trigger' if c.get('periodic') else
            'Table update trigger' if c.get('trigger') else 'Manual or API')
        runs = quartz_runs_per_hour(sched) if sched and not c.get('paused') else None
        if runs and runs > 1:
            add('Frequency', f'About every {max(1, round(60 / runs))} min ({runs} runs an hour)', 'warn',
                'Scheduled more often than hourly')
        if c.get('continuous') and not c.get('continuousPaused'):
            add('Frequency', 'Continuous', 'warn', 'Scheduled more often than hourly')
        target = c.get('performanceTarget')
        if target == 'PERFORMANCE_OPTIMIZED':
            add('Serverless mode', 'Performance optimized', 'warn', 'Performance optimized (higher serverless cost)')
        elif target:
            add('Serverless mode', target.replace('_', ' ').capitalize())
        add('Tasks', c.get('tasks'))
        rows, large = compute_rows(c.get('compute') or [], node_types)
        for label, value, flag in rows:
            config.append([label, value, flag])
        if large:
            findings.append(['warn', 'Large compute (high DBU)'])
        if c.get('existingClusters'):
            add('Uses existing clusters', ', '.join(c['existingClusters']))
        if c.get('serverless') and not rows:
            add('Compute', 'Serverless')
        add('Max concurrent runs', c.get('maxConcurrentRuns') if (c.get('maxConcurrentRuns') or 1) > 1 else None)
        add('Created by', c.get('creator'))
        add('Created', c.get('created'))
    elif kind == 'sqlWarehouses':
        add('State', c.get('state'))
        add('Size', c.get('size'))
        add('Type', 'Serverless' if c.get('serverless') else c.get('type'))
        add('Clusters', f"{c.get('minClusters')}-{c.get('maxClusters')}" if c.get('maxClusters') else None)
        mins = c.get('autoStopMinutes')
        add('Auto stop', 'Off' if mins == 0 else f'{mins} min' if mins else None,
            'warn' if mins == 0 else None, 'SQL warehouse never stops on its own')
        add('Created by', c.get('creator'))
    elif kind == 'pipelines':
        add('State', c.get('state'))
        add('Health', c.get('health'), 'warn' if c.get('health') == 'UNHEALTHY' else None, 'Pipeline unhealthy')
        add('Last update', c.get('lastUpdate'), 'warn' if c.get('lastUpdate') == 'FAILED' else None, 'Last pipeline update failed')
        add('Created by', c.get('creator'))
    elif kind == 'apps':
        add('App state', c.get('state'), 'warn' if c.get('state') in ('CRASHED', 'UNAVAILABLE') else None, 'App not running')
        add('Compute', c.get('compute'))
        add('URL', c.get('url'))
        add('Description', c.get('description'))
        add('Created by', c.get('creator'))
        add('Created', c.get('created'))
    elif kind == 'vectorSearchEndpoints':
        add('State', c.get('state'), None if c.get('state') in (None, 'ONLINE') else 'warn', 'Vector search endpoint not online')
        add('Type', c.get('type'))
        add('Indexes', c.get('indexes'))
        add('Created by', c.get('creator'))
    elif kind == 'catalogs':
        mode = c.get('isolationMode')
        add('Access', 'Open to every workspace on the metastore' if mode == 'OPEN'
            else 'Bound to specific workspaces, including this one' if mode == 'ISOLATED' else mode)
        add('Type', c.get('type'))
        add('Owner', c.get('owner'))
        add('Comment', c.get('comment'))
    elif kind == 'instancePools':
        add('Node type', c.get('nodeType'))
        add('Idle instances kept', c.get('minIdle'))
        add('Idle shutdown', f"{c['idleMinutes']} min" if c.get('idleMinutes') is not None else None)
    elif kind == 'secretScopes':
        add('Backend', 'Azure Key Vault' if c.get('backend') == 'AZURE_KEYVAULT' else c.get('backend'))
        add('Key Vault', (c.get('keyVaultId') or '').split('/')[-1] or None)
        add('Key Vault URL', c.get('keyVaultDns'))
    return config, findings


def workspace_error(err):
    """A Databricks workspace error in plain words."""
    if 'Unauthorized access to Org' in err or ' 403' in f' {err.split(":", 1)[0]}':
        return ("No access: your account isn't a user of the workspace (403). Ask a workspace admin to add it, "
                "or get Contributor on the workspace resource, then run the audit again.")
    if ' 401' in f' {err.split(":", 1)[0]}':
        return 'Sign-in rejected (401): Databricks refused the access token. Sign in again (local app: az login), then run the audit again.'
    return err


def databricks_component_records(audit_dir, workspaces_by_id):
    """One record per component inside each Databricks workspace (from workspace-components.json)."""
    records = []
    for ws in load_json(Path(audit_dir) / '09-databricks' / 'workspace-components.json') or []:
        parent = workspaces_by_id.get(ws.get('workspaceId', '').lower())
        if not parent:
            continue
        for kind, section in (ws.get('sections') or {}).items():
            if kind not in DATABRICKS_KINDS:
                continue
            rtype, label, path, id_field = DATABRICKS_KINDS[kind]
            for c in section.get('items') or []:
                if is_builtin(kind, c):
                    continue  # provided by Databricks, not created by your team
                if kind == 'catalogs' and not prod_catalog_in_nonprod(c, parent['env']):
                    continue  # catalogs are only listed when they are a problem
                key = str(c.get(id_field) or c.get('name') or '')
                if not key:
                    continue
                config, findings = describe_component(kind, c, ws.get('nodeTypes'))
                if kind == 'catalogs':
                    findings.append(['bad', f"Production catalog reachable from a {parent['env']} workspace"])
                tags = c.get('tags') or {}
                if kind in TAGGABLE_KINDS and not tags:
                    findings.append(['info', 'No tags'])
                url = ws['url'] + path.format(id=urllib.parse.quote(key, safe=''), name=urllib.parse.quote(key, safe='')) if path else None
                if kind == 'apps' and c.get('url'):
                    url = c['url']
                records.append({
                    'name': str(c.get('name') or key), 'type': rtype,
                    'category': 'Databricks jobs' if kind == 'jobs' else 'Databricks workspace contents',
                    'env': get_environment(str(c.get('name') or key), parent['rg']) if get_environment(str(c.get('name') or key)) != 'Unclassified' else parent['env'],
                    'rg': parent['rg'], 'location': parent['location'], 'kind': label, 'sku': None,
                    'state': c.get('state'), 'created': c.get('created') or '', 'changed': c.get('updated') or '',
                    'tags': tags, 'id': f"{parent['id']}/{kind}/{key}", 'roles': None,
                    'config': config, 'findings': findings,
                    'parent': parent['name'], 'openUrl': url, 'openLabel': 'Open in Databricks',
                })
    return records + billing_component_records(audit_dir, workspaces_by_id, records)


# Billing tag -> (section, how a billing-only record is described)
BILLING_KINDS = {'EndpointName': 'servingEndpoints', 'RunName': 'jobs'}


def billing_component_records(audit_dir, workspaces_by_id, records):
    """Serving endpoints and jobs named by Azure billing tags (09-databricks/billing-tags.json).

    Adds the last 30 days' cost to components read from the workspace, and a record for each billed one the
    workspace didn't list (it couldn't be read, or the component is hidden from this account or gone), so they can
    still be found and matched to an app.
    """
    billing = load_json(Path(audit_dir) / '09-databricks' / 'billing-tags.json') or {}
    if not billing.get('workspaces'):
        return []
    symbol = '$' if billing.get('currency') in (None, 'USD') else billing['currency'] + ' '
    period = f"last {(_date(billing['to']) - _date(billing['from'])).days} days" if billing.get('from') else 'recent'
    readable = {}
    for ws in load_json(Path(audit_dir) / '09-databricks' / 'workspace-components.json') or []:
        readable[ws.get('workspaceId', '').lower()] = (ws.get('url'), {k for k, v in (ws.get('sections') or {}).items()
                                                                       if not ws.get('error') and not v.get('error')})
    known = {}
    for r in records:
        known.setdefault((r['id'].rsplit('/', 2)[0].lower(), r['type'], r['name'].lower()), r)
    extra = []
    for ws_id, costs in billing['workspaces'].items():
        parent = workspaces_by_id.get(ws_id)
        if not parent:
            continue
        url, sections = readable.get(ws_id, (None, set()))
        for tag, kind in BILLING_KINDS.items():
            rtype, label, path, _ = DATABRICKS_KINDS[kind]
            for name, cost in (costs.get(tag) or {}).items():
                line = ['Cost, ' + period, f'{symbol}{cost:,.2f} (from Azure billing)', None]
                models = (costs.get('models') or {}).get(name, []) if kind == 'servingEndpoints' else []
                serves = [['Serves' if len(models) == 1 else f'Serves ({i})', m, None] for i, m in enumerate(models, 1)]
                match = known.get((parent['id'].lower(), rtype, name.lower()))
                if match:
                    match['config'].append(line)
                    continue
                source = ("Azure billing tags only: billed recently but not listed by the workspace (deleted since, a one-time "
                          "run, or not visible to your account)." if kind in sections else
                          "Azure billing tags only: the workspace couldn't be read, so settings aren't available.")
                extra.append({
                    'name': name, 'type': rtype,
                    'category': 'Databricks jobs' if kind == 'jobs' else 'Databricks workspace contents',
                    'env': get_environment(name, parent['rg']) if get_environment(name) != 'Unclassified' else parent['env'],
                    'rg': parent['rg'], 'location': parent['location'], 'kind': label, 'sku': None, 'state': None,
                    'created': '', 'changed': '', 'tags': {}, 'id': f"{parent['id']}/{kind}/{name}", 'roles': None,
                    'config': [line, *serves, ['Source', source + ' Azure billing lower-cases names.', None]],
                    'findings': [], 'fromBilling': True, 'parent': parent['name'],
                    'openUrl': url + path.format(id='', name=urllib.parse.quote(name, safe='')) if url and kind != 'jobs' else url,
                    'openLabel': 'Open in Databricks',
                })
    return extra


# ---------------------------------------------------------------- contents of AI accounts and API Management

UPGRADE = {'OnceNewDefaultVersionAvailable': 'when a new default version is available',
           'OnceCurrentVersionExpired': 'only when the current version retires',
           'NoAutoUpgrade': 'never automatically'}
NONPROD_ROUTE = re.compile(r'(?:^|[-_/.])(dev|develop|test|testing|qa|uat|stag|staging|sandbox)(?:$|[-_/.{])', re.I)


def _words(key):
    """'provisioningState' -> 'Provisioning state'."""
    w = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', str(key)).replace('_', ' ').strip().lower()
    return w[:1].upper() + w[1:]


CHILD_WORDS = {'linkedservices': 'linked service', 'integrationruntimes': 'integration runtime', 'eventhubs': 'event hub',
               'eventsubscriptions': 'event subscription', 'consumergroups': 'consumer group', 'dataflows': 'data flow',
               'datasets': 'dataset', 'bigdatapools': 'big data pool', 'sqlpools': 'SQL pool'}


def _singular(child):
    """'deployments' -> 'deployment', 'sqlDatabases' -> 'SQL database', 'agentPools' -> 'agent pool'."""
    if str(child).lower() in CHILD_WORDS:
        return CHILD_WORDS[str(child).lower()]
    w = _words(child).lower().replace('sql ', 'SQL ').replace('api', 'API') if child.lower() != 'apis' else 'APIs'
    if w.endswith('ss'):
        return w
    for plural, single in (('ies', 'y'), ('sses', 'ss'), ('xes', 'x'), ('s', '')):
        if w.endswith(plural):
            return w[: -len(plural)] + single
    return w


def child_resource_records(audit_dir, parents_by_id):
    """Child resources found inside other resources (01-overview/child-resources.json): model deployments, APIs and
    their routes, queues, databases, slots, endpoints, pipelines, ... Each sits under its parent: same resource
    group, region and environment. Known types get a tailored view; any other type shows its main properties."""
    records = []
    for c in load_json(Path(audit_dir) / '01-overview' / 'child-resources.json') or []:
        parent = parents_by_id.get(str(c.get('parentId') or '').lower())
        if not parent or not c.get('id'):
            continue
        t = c['type'].lower()
        kind = _singular(c.get('childType') or c['type'].split('/')[-1])
        config, findings, search = [], [], []
        if t == 'microsoft.cognitiveservices/accounts/deployments':
            kind = 'model deployment'
            config.append(['Model', ' '.join(x for x in (c.get('model'), c.get('modelVersion')) if x)
                           + (f" ({c['modelFormat']})" if c.get('modelFormat') else ''), None])
            if c.get('sku'):
                provisioned = 'provisioned' in c['sku'].lower()
                amount = f"{c['capacity']} PTU" if provisioned else f"{c['capacity']}K tokens per minute"
                config.append(['Throughput', f"{c['sku']}, {amount}" if c.get('capacity') is not None else c['sku'], None])
            config.append(['Content filter', ('default (' + c['contentFilter'] + ')') if str(c.get('contentFilter') or '').startswith('Microsoft.')
                           else (c.get('contentFilter') or 'none set'), None])
            if c.get('versionUpgrade'):
                config.append(['Model upgrades', UPGRADE.get(c['versionUpgrade'], c['versionUpgrade']),
                               'warn' if c['versionUpgrade'] == 'NoAutoUpgrade' else None])
            if 'preview' in str(c.get('model') or '').lower():
                findings.append(['warn', 'Preview model in use'])
            if c.get('versionUpgrade') == 'NoAutoUpgrade':
                findings.append(['warn', 'Model version never upgrades automatically'])
            search = [str(c.get('model') or '')]
        elif t == 'microsoft.apimanagement/service/apis':
            kind = 'API'
            ops = c.get('operations') or []
            config.append(['Path', '/' + str(c.get('path') or '').lstrip('/'), None])
            config.append(['Protocols', ', '.join(c.get('protocols') or []) or '?',
                           'warn' if 'http' in [p.lower() for p in c.get('protocols') or []] else None])
            config.append(['Backend', c.get('serviceUrl') or 'set by a backend or policy', None])
            config.append(['Subscription key', 'required' if c.get('subscriptionRequired') else 'not required',
                           None if c.get('subscriptionRequired') else 'warn'])
            routes = [f"{o.get('method') or '?'} {o.get('route') or ''}" for o in ops]
            for r in routes[:40]:
                config.append(['Route', r, None])
            if c.get('operationCount', len(ops)) > 40:
                config.append(['Route', f"and {c.get('operationCount', len(ops)) - 40} more", None])
            if c.get('subscriptionRequired') is False:
                findings.append(['warn', 'API callable without a subscription key'])
            if 'http' in [p.lower() for p in c.get('protocols') or []]:
                findings.append(['warn', 'API accepts plain HTTP'])
            other_env = sorted({o.get('route') for o in ops if NONPROD_ROUTE.search(str(o.get('route') or ''))})
            if parent['env'] == 'Production' and other_env:
                findings.append(['warn', 'Non-production routes on a production API'])
                config.append(['Non-production routes', ', '.join(other_env[:10]), 'warn'])
            search = routes + [c.get('apiId') or '', c.get('serviceUrl') or '']
        else:  # any other child type: its main properties
            for k, v in (c.get('properties') or {}).items():
                if k.lower() in ('provisioningstate', 'displayname', 'etag', 'id', 'resourceguid', 'uniqueidentifier'):
                    continue
                config.append([_words(k), str(v), None])
        secrets_found = c.get('_secretsFound') or []
        if secrets_found:
            findings.append(['bad', 'Secret in the resource definition'])
            config.append(['Secret in definition', '; '.join(sorted({f"{x['kind']} at {x['path']}" for x in secrets_found}))[:400]
                           + ' (value not saved; move it to Key Vault and rotate it)', 'bad'])
        if c.get('state') and str(c['state']).lower() not in ('succeeded', 'active', 'running', 'enabled', 'ready', 'online'):
            findings.append(['info', f"{kind[0].upper()}{kind[1:]} state: {c['state']}"])
        records.append({
            'name': c.get('name') or c['id'].rsplit('/', 1)[-1], 'type': c['type'], 'category': parent['category'],
            'env': parent['env'] if get_environment(c.get('name') or '') == 'Unclassified' else get_environment(c['name']),
            'rg': parent['rg'], 'location': parent['location'], 'kind': kind, 'sku': c.get('sku'), 'state': c.get('state'),
            'created': c.get('created') or '', 'changed': '', 'tags': c.get('tags') or {}, 'id': c['id'], 'roles': None,
            'config': config, 'findings': findings, 'parent': parent['name'], 'source': 'children',
            'search': ' '.join(search),
        })
    return records


def _date(text):
    return datetime.strptime(text, '%Y-%m-%d')


def add_workspace_summaries(records, audit_dir):
    """Add 'what's inside' rows and reachability findings to each workspace record."""
    by_id = {r['id'].lower(): r for r in records}
    for ws in load_json(Path(audit_dir) / '09-databricks' / 'workspace-components.json') or []:
        rec = by_id.get(ws.get('workspaceId', '').lower())
        if not rec:
            continue
        hidden = []
        for kind, section in (ws.get('sections') or {}).items():
            all_items = section.get('items') or []
            items = [c for c in all_items if not is_builtin(kind, c)]
            if len(all_items) > len(items):
                hidden.append(f"{len(all_items) - len(items)} {BUILTIN_LABELS.get(kind, kind)}")
            if kind == 'catalogs':
                prod = [c['name'] for c in items if prod_catalog_in_nonprod(c, rec['env'])]
                if items:
                    rec['config'].append(['Catalogs', f'{len(items)} (listed only when a production catalog is reachable '
                                                      f'from a non-production workspace)', None])
                if prod:
                    rec['config'].append(['Production catalogs reachable', ', '.join(prod), 'bad'])
                    rec['findings'].append(['bad', f"Production catalogs reachable from a {rec['env']} workspace"])
                continue
            if items:
                label = DATABRICKS_KINDS.get(kind, (None, kind))[1]
                rec['config'].append([label[0].upper() + label[1:] + 's', str(len(items)), None])
        if hidden:
            rec['config'].append(['Built-in items not listed', ', '.join(hidden), None])
        kv_scopes = [s['name'] for s in (ws.get('sections', {}).get('secretScopes', {}).get('items') or [])
                     if s.get('backend') == 'AZURE_KEYVAULT']
        if kv_scopes:
            rec['config'].append(['Key Vault secret scopes', ', '.join(kv_scopes), None])
        if ws.get('error'):
            rec['findings'].append(['info', "Couldn't read workspace contents"])
            rec['config'].append(['Workspace contents', workspace_error(ws['error']), 'warn'])
        rec['openUrl'] = ws.get('url')
        rec['openLabel'] = 'Open workspace'
