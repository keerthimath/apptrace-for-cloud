#!/usr/bin/env python3
"""
List what is in a subscription: the first part of an audit (sections 1 to 10).

    python3 src/collect_inventory.py <audit_dir> [subscription name or ID]

Called by scripts/audit-resources.sh; src/collect_details.py then adds what the lists don't return. Writes the lists
in 01-overview/ to 09-databricks/ and the tag reports in 10-reports/.

A list the account isn't allowed to read is taken from Azure Resource Graph instead, which returns whatever the
account can see (for example with Reader on one resource group only).
"""

import json
import sys
from pathlib import Path

from azure_client import AzureClient, AzureError, CliTokens, flatten, with_group


def _storage(item):
    item = flatten(item)
    if 'supportsHttpsTrafficOnly' in item:  # az calls it enableHttpsTrafficOnly, and so do existing audits
        item['enableHttpsTrafficOnly'] = item.pop('supportsHttpsTrafficOnly')
    return item


def _sql_server(item):
    item = flatten(item)
    admins = item.get('administrators')
    if isinstance(admins, dict) and 'azureADOnlyAuthentication' in admins:
        item['administrators'] = {('azureAdOnlyAuthentication' if k == 'azureADOnlyAuthentication' else k): v
                                  for k, v in admins.items()}
    return item


def _container_group(item):
    """Without the values of environment variables, which can be secrets."""
    item = flatten(item)
    for container in (item.get('containers') or []) + (item.get('initContainers') or []):
        for var in container.get('environmentVariables') or []:
            var.pop('value', None)
            var.pop('secureValue', None)
    return item


def _same(item):
    return item


# (section heading, [(label, file, resource type, API version, extra parameters, shape)])
SECTIONS = [
    ('SECTION 2: COMPUTE RESOURCES', [
        ('App Service Plans', '02-compute/app-service-plans.json', 'Microsoft.Web/serverfarms', '2023-12-01', {'detailed': 'true'}, flatten),
        ('Web Apps', '02-compute/web-apps.json', 'Microsoft.Web/sites', '2023-12-01', {}, flatten),
        ('Container Instances', '02-compute/container-instances.json', 'Microsoft.ContainerInstance/containerGroups', '2023-05-01', {}, _container_group),
    ]),
    ('SECTION 3: AI & ML RESOURCES', [
        ('Azure AI services', '03-ai-ml/cognitive-services.json', 'Microsoft.CognitiveServices/accounts', '2023-05-01', {}, _same),
    ]),
    ('SECTION 4: STORAGE RESOURCES', [
        ('Storage Accounts', '04-storage/storage-accounts.json', 'Microsoft.Storage/storageAccounts', '2023-05-01', {}, _storage),
        ('SQL Servers', '04-storage/sql-servers.json', 'Microsoft.Sql/servers', '2021-11-01', {}, _sql_server),
        ('Cosmos DB Accounts', '04-storage/cosmos-accounts.json', 'Microsoft.DocumentDB/databaseAccounts', '2024-05-15', {}, flatten),
    ]),
    ('SECTION 5: MESSAGING SERVICES', [
        ('Service Bus Namespaces', '05-messaging/service-bus-namespaces.json', 'Microsoft.ServiceBus/namespaces', '2021-11-01', {}, flatten),
        ('Event Hub Namespaces', '05-messaging/event-hub-namespaces.json', 'Microsoft.EventHub/namespaces', '2024-01-01', {}, flatten),
    ]),
    ('SECTION 6: SECURITY RESOURCES', [
        ('Key Vaults', '06-security/key-vaults.json', 'Microsoft.KeyVault/vaults', '2023-07-01', {}, _same),
        ('User Assigned Managed Identities', '06-security/user-assigned-identities.json', 'Microsoft.ManagedIdentity/userAssignedIdentities', '2023-01-31', {}, flatten),
    ]),
    ('SECTION 7: MONITORING RESOURCES', [
        ('Log Analytics Workspaces', '07-monitoring/log-analytics-workspaces.json', 'Microsoft.OperationalInsights/workspaces', '2022-10-01', {}, flatten),
    ]),
    ('SECTION 8: NETWORKING RESOURCES', [
        ('Virtual Networks', '08-networking/vnets.json', 'Microsoft.Network/virtualNetworks', '2023-11-01', {}, flatten),
        ('Private Endpoints', '08-networking/private-endpoints.json', 'Microsoft.Network/privateEndpoints', '2023-11-01', {}, flatten),
        ('Network Security Groups', '08-networking/network-security-groups.json', 'Microsoft.Network/networkSecurityGroups', '2023-11-01', {}, flatten),
        ('Public IPs', '08-networking/public-ips.json', 'Microsoft.Network/publicIPAddresses', '2023-11-01', {}, flatten),
    ]),
]


class Log:
    """Progress on screen and in the audit's summary file."""

    def __init__(self, audit, echo=True):
        self.echo = echo
        self.path = audit / '10-reports' / 'AUDIT_SUMMARY.txt'
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, text=''):
        if self.echo:
            print(text, flush=True)
        with open(self.path, 'a') as f:
            f.write(text + '\n')


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data, indent=2))


def _failed(log, what, error):
    log(f'   ! {what}: {error}')


def list_resources(client):
    rows = client.list(f'/subscriptions/{client.subscription_id}/resources', '2021-04-01',
                       **{'$expand': 'createdTime,changedTime,provisioningState'})
    return [with_group(r) for r in rows]


def list_type(client, rtype, api_version, params, shape, log):
    """All resources of one type, from its own list or, if that is refused, from Resource Graph."""
    try:
        rows = client.list_in_subscription(rtype, api_version, **params)
    except AzureError as error:
        try:
            rows = client.graph(f"Resources | where type =~ '{rtype}' "
                                '| project id, name, type, kind, location, sku, tags, identity, properties')
        except AzureError:
            _failed(log, rtype, error)
            return []
    return [shape(with_group(r)) for r in rows]


def list_role_assignments(client):
    """Role assignments at every level, with role names. Principals are kept as IDs: their names would need access to
    the directory (Microsoft Graph)."""
    base = f'/subscriptions/{client.subscription_id}/providers/Microsoft.Authorization'
    roles = {}
    try:
        for d in client.list(f'{base}/roleDefinitions', '2022-04-01'):
            roles[d['id'].rsplit('/', 1)[-1].lower()] = (d.get('properties') or {}).get('roleName')
    except AzureError:
        pass  # keep the assignments; the role's ID stands in for its name
    out = []
    for a in client.list(f'{base}/roleAssignments', '2022-04-01'):
        a = with_group(flatten(a))
        role = (a.get('roleDefinitionId') or '').rsplit('/', 1)[-1]
        a['roleDefinitionName'] = roles.get(role.lower()) or role
        out.append(a)
    return out


def tag_reports(resources):
    """The files in 10-reports/ about tags."""
    untagged = [r for r in resources if not r.get('tags')]
    groups = {}
    for r in resources:
        groups.setdefault(tuple(sorted(r.get('tags') or {})), []).append(r)
    return {
        'all-resources-with-tags.json': [{k: r.get(k) for k in ('name', 'type', 'tags')} for r in resources],
        'untagged-resources.txt': ''.join(f"{r['name']} ({r['type']})\n" for r in untagged),
        'untagged-resources.json': [{k: r.get(k) for k in ('name', 'type', 'resourceGroup')} for r in untagged],
        'tag-analysis.json': [{'tags': rs[0].get('tags'), 'count': len(rs), 'resources': [r['name'] for r in rs]}
                              for _, rs in sorted(groups.items())],
    }


def collect(client, audit, log):
    """Write the inventory. Raises AzureError if the subscription's resources can't be listed at all."""
    def section(title):
        log()
        log(f'--- {title} ---')

    section('SECTION 1: OVERVIEW')
    log('Collecting all resources...')
    resources = list_resources(client)
    save(audit / '01-overview' / 'all-resources.json', resources)
    save(audit / '01-overview' / 'all-resources.txt', ''.join(
        f"{r['name']}\t{r.get('resourceGroup', '')}\t{r.get('location', '')}\t{r['type']}\n" for r in resources))
    by_type = {}
    for r in resources:
        by_type.setdefault(r['type'], []).append(r['name'])
    save(audit / '01-overview' / 'resources-by-type.json',
         [{'type': t, 'count': len(names), 'resources': names} for t, names in sorted(by_type.items())])
    log('Collecting resource groups...')
    try:
        save(audit / '01-overview' / 'resource-groups.json',
             client.list(f'/subscriptions/{client.subscription_id}/resourcegroups', '2021-04-01'))
    except AzureError as e:
        save(audit / '01-overview' / 'resource-groups.json', [])
        _failed(log, 'resource groups', e)

    for title, lists in SECTIONS:
        section(title)
        for label, rel, rtype, api_version, params, shape in lists:
            log(f'Collecting {label}...')
            rows = list_type(client, rtype, api_version, params, shape, log)
            if rel == '02-compute/web-apps.json':  # function apps are sites of kind "functionapp"
                functions = [r for r in rows if 'functionapp' in (r.get('kind') or '').lower()]
                save(audit / '02-compute' / 'function-apps.json', functions)
                rows = [r for r in rows if r not in functions]
            save(audit / rel, rows)
        if title.startswith('SECTION 6'):
            log('Collecting RBAC Role Assignments...')
            try:
                roles = list_role_assignments(client)
            except AzureError as e:
                roles = []
                _failed(log, 'role assignments', e)
            save(audit / '06-security' / 'rbac-assignments.json', roles)
            save(audit / '06-security' / 'rbac-assignments.txt', ''.join(
                f"{a.get('principalId')}\t{a.get('roleDefinitionName')}\t{a.get('scope')}\n" for a in roles))

    section('SECTION 9: DATABRICKS RESOURCES')
    save(audit / '09-databricks' / 'databricks-workspaces.json',
         [r for r in resources if r['type'].lower() == 'microsoft.databricks/workspaces'])

    section('SECTION 10: TAGGING & COMPLIANCE AUDIT')
    log('Collecting tag reports...')
    for name, data in tag_reports(resources).items():
        save(audit / '10-reports' / name, data)
    return resources


def main():
    if len(sys.argv) not in (2, 3):
        print(__doc__)
        return 1
    audit = Path(sys.argv[1])
    log = Log(audit)
    try:
        client = AzureClient(CliTokens(sys.argv[2] if len(sys.argv) == 3 and sys.argv[2] else None))
        collect(client, audit, log)
    except AzureError as e:
        log(f'Could not list the subscription: {e}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
