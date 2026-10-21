#!/usr/bin/env python3
"""
Work out which resources belong to an application, and why.

Starting points (seeds):
  - resources passing the app's tag levels: project, then application, then extra filters
    (application.select, see app_tags.py), or carrying an always-include tag; inherited tags
    from resource groups, parent resources and Databricks workspaces count
  - resources whose name or resource group contains an application keyword
  - resources referenced from the application's code repositories (repo_scan.py)

From every web or function app among the seeds, links are followed to:
  - its App Service plan
  - resources its app settings and connection strings point at
  - its managed identities, the resources they hold roles on and the Key Vaults
    whose access policies include them
  - its VNet, and the Log Analytics workspace its logs go to
  - private endpoints of anything linked
  - resources deployed in the same ARM deployment

Each linked resource gets a list of evidence lines explaining the link.

References that point outside the audited subscription (or at nothing in it) are kept as external
dependencies: from the app settings, diagnostic settings, the properties of every linked resource
(private endpoint targets, VNet peerings, log destinations), the code repositories and Confluence app pages.

Confluence pages (12-docs/confluence-scan.json) add 'docs' evidence: see _from_docs.
"""

import json
import re
from pathlib import Path

import app_tags
from azure_refs import ResourceIndex, find_refs
from resource_details import databricks_component_records, get_environment

# Strongest first; a resource is grouped under its strongest kind.
LINK_GROUPS = [
    ('tag', 'Tagged for the app'),
    ('code', 'Referenced in code'),
    ('config', 'Used by the app'),
    ('identity', 'Used by the app'),
    ('network', 'Used by the app'),
    ('deployment', 'Deployed with the app'),
    ('docs', 'Mentioned in app docs'),
    ('name', 'Name match only'),
]
MAX_DEPLOYMENT_SIZE = 60
# Reference kinds worth listing as external dependencies (plain names and App Insights keys are too vague).
EXTERNAL_KINDS = {'resourceId', 'host', 'keyvault', 'storageAccount', 'servingEndpoint'}


def _load(audit, rel):
    try:
        return json.loads((Path(audit) / rel).read_text())
    except (OSError, ValueError):
        return None


def audit_resources(audit_dir):
    """Resources of an audit, plus what sits inside them (with parentId): Databricks workspace contents and child
    resources such as model deployments, APIs, queues and databases."""
    resources = _load(audit_dir, '01-overview/all-resources.json') or []
    parents = {r['id'].lower(): {'id': r['id'], 'name': r['name'], 'rg': r.get('resourceGroup', ''),
                                 'location': r.get('location', ''), 'env': get_environment(r['name'], r.get('resourceGroup', ''))}
               for r in resources if r.get('type', '').lower() == 'microsoft.databricks/workspaces'}
    # 'aliases': other names a keyword can match, e.g. the Unity Catalog models a serving endpoint serves.
    return resources + [{'id': c['id'], 'name': c['name'], 'type': c['type'], 'resourceGroup': c['rg'], 'tags': c['tags'],
                         'parentId': c['id'].rsplit('/', 2)[0],
                         'aliases': [v for k, v, _ in c['config'] if k.startswith('Serves')]}
                        for c in databricks_component_records(audit_dir, parents)] + \
        [{'id': c['id'], 'name': c['name'], 'type': c['type'], 'resourceGroup': c.get('resourceGroup') or c['id'].split('/')[4],
          'tags': c.get('tags') or {}, 'parentId': c['parentId']}
         for c in _load(audit_dir, '01-overview/child-resources.json') or [] if c.get('id') and c.get('parentId')]


def tag_index(audit_dir, keys):
    """A TagIndex over an audit's resources and resource groups."""
    resources = audit_resources(audit_dir)
    return app_tags.TagIndex(resources, _load(audit_dir, '01-overview/resource-groups.json') or [], keys), resources


class AppLinks:
    def __init__(self, audit_dir, keywords, selection=None, keys=None):
        self.audit = Path(audit_dir)
        self.tags_index, self.resources = tag_index(audit_dir, keys or app_tags.DEFAULT_KEYS)
        self.index = ResourceIndex(self.resources, _load(audit_dir, '09-databricks/databricks-workspaces.json'),
                                   _load(audit_dir, '07-monitoring/app-insights.json'))
        self.keywords = [k.strip().lower() for k in keywords if k and k.strip()]
        self.selection = selection if selection and app_tags.selection_configured(selection) else None
        self.evidence = {}
        self.external = {}
        self.edges = []  # {'from', 'to', 'kind', 'label'}: what connects to what, for the app map
        self.repo_scan = _load(audit_dir, '11-repos/repo-scan.json') or {}
        self.docs_scan = _load(audit_dir, '12-docs/confluence-scan.json') or {}
        subs = {r['id'].split('/')[2].lower() for r in self.resources if r['id'].lower().startswith('/subscriptions/')}
        self.subscription = subs.pop() if len(subs) == 1 else None
        self.sub_names = {s['id'].lower(): s['name'] for s in _load(audit_dir, '01-overview/subscriptions.json') or []}

    def edge(self, source, target, kind, label):
        """Record a connection between two resources (dicts or IDs)."""
        if not source or not target:
            return
        a = (source['id'] if isinstance(source, dict) else source).lower()
        b = (target['id'] if isinstance(target, dict) else target).lower()
        if a != b:
            self.edges.append({'from': a, 'to': b, 'kind': kind, 'label': label})

    def add_external(self, ref, where, source=None):
        """Remember a reference that doesn't resolve to anything in this audit."""
        kind = ref.get('kind')
        if kind not in EXTERNAL_KINDS:
            return
        if kind == 'resourceId':
            rid = ref['id']
            sub = rid.split('/')[2]
            if sub == self.subscription:
                where_label = 'This subscription, but not found (deleted since?)'
            elif sub in self.sub_names:
                where_label = self.sub_names[sub]
            elif '/privateendpoints/databricks-' in rid:
                where_label = 'Databricks serverless (Databricks-managed)'
            else:
                where_label = f'Subscription {sub} (no access)'
            m = re.search(r'/providers/([^/]+/[^/]+)/([^/]+)', rid)
            key, target, rtype = rid, m.group(2) if m else rid.rsplit('/', 1)[-1], m.group(1) if m else ''
        else:
            target = self.index.target_label(ref)
            key, where_label = target, 'Not in this subscription'
            rtype = {'keyvault': 'Microsoft.KeyVault/vaults', 'storageAccount': 'Microsoft.Storage/storageAccounts',
                     'servingEndpoint': 'Databricks serving endpoint'}.get(kind) or ref.get('type') or ''
        entry = self.external.setdefault(key, {'target': target, 'type': rtype, 'location': where_label,
                                               'id': ref.get('id'), 'sources': []})
        if where not in entry['sources']:
            entry['sources'].append(where)
        self.edge(source, entry['id'] or f'external:{target}', 'external', where.split(': ', 1)[-1])

    def add(self, resource, kind, text):
        if not resource:
            return
        lines = self.evidence.setdefault(resource['id'].lower(), [])
        if [kind, text] not in lines:
            lines.append([kind, text])

    def build(self):
        # Seeds: tags, keyword matches and code references.
        for r in self.resources:
            if self.selection:
                evidence = app_tags.match_selection(self.tags_index, r['id'], self.selection)
                if evidence:
                    self.add(r, 'tag', evidence)
            for k in self.keywords:
                if k in r['name'].lower():
                    self.add(r, 'name', f'Name contains "{k}"')
                    break
                if k in (r.get('resourceGroup') or '').lower():
                    self.add(r, 'name', f'Resource group contains "{k}"')
                    break
                alias = next((x for x in r.get('aliases') or [] if k in x.lower()), None)
                if alias:
                    self.add(r, 'name', f'Serves {alias}, which contains "{k}"')
                    break
        code_refs = {}
        for ref in self.repo_scan.get('references', []):
            code_refs.setdefault(ref['resourceId'].lower(), []).append(ref)
        for rid, refs in code_refs.items():
            first = refs[0]
            more = f' and {len(refs) - 1} more' if len(refs) > 1 else ''
            self.add(self.index.by_id.get(rid), 'code',
                     f"{first['repo'].rsplit('/', 1)[-1]}: {first['path']}:{first['line']} ({first['fileKind']}){more}")
            if rid in self.index.by_id:
                self.edge(f"repo:{first['repo']}", rid, 'code', f"{first['path']}:{first['line']}{more}")

        apps = [self.index.by_id[rid] for rid in list(self.evidence)
                if rid in self.index.by_id and self.index.by_id[rid]['type'].lower() == 'microsoft.web/sites']
        self._follow_apps(apps)
        self._follow_private_endpoints()
        self._follow_deployments(apps)
        self._external_from_properties()
        self._from_docs()
        self._follow_children()
        for u in self.repo_scan.get('unresolved', []):
            ref = u.get('ref') or _ref_from_label(u)
            if ref:
                self.add_external(ref, f"Code: {u['repo'].rsplit('/', 1)[-1]}/{u['path']}:{u['line']}", f"repo:{u['repo']}")
        return self.evidence

    def _from_docs(self):
        """Confluence pages. A mention adds evidence to resources already in the app; a resource mentioned only on an
        app page (one naming an app keyword) joins as 'Mentioned in app docs'. Docs go stale, so this is the weakest
        link after a name match. References on app pages that resolve to nothing here are outside dependencies."""
        linked = set(self.evidence)
        by_resource = {}
        for ref in self.docs_scan.get('references', []):
            rid = ref['resourceId'].lower()
            if rid in linked or ref.get('aboutApp'):
                by_resource.setdefault(rid, []).append(ref)
        for rid, refs in by_resource.items():
            first = refs[0]
            more = f' and {len(refs) - 1} more' if len(refs) > 1 else ''
            self.add(self.index.by_id.get(rid), 'docs', f"Confluence: {first['title']}{more}")
            for r in refs:
                self.edge(f"doc:{r['pageId']}", rid, 'docs', r['title'])
        for u in self.docs_scan.get('unresolved', []):
            if u.get('aboutApp') and u.get('ref'):
                self.add_external(u['ref'], f"Confluence: {u['title']}", f"doc:{u['pageId']}")

    def _follow_children(self):
        """Child resources (model deployments, APIs, pipelines, ...) of resources in the app join it, with evidence as
        strong as their parent's. What they point at joins too, connected to the parent: a Data Factory linked
        service naming a Databricks workspace, an API Management API's backend URL."""
        for c in _load(self.audit, '01-overview/child-resources.json') or []:
            parent = self.index.by_id.get(str(c.get('parentId') or '').lower())
            if not parent or parent['id'].lower() not in self.evidence:
                continue
            child = self.index.by_id.get(c['id'].lower())
            if child and c['id'].lower() not in self.evidence:
                self.add(child, self.evidence[parent['id'].lower()][0][0], f"Inside {parent['name']}")
            values = list((c.get('properties') or {}).values()) + [c.get('serviceUrl') or '']
            kind = c.get('childType') or c['type'].rsplit('/', 1)[-1]
            linked = set()
            for ref in find_refs(json.dumps(values)):
                for target in self.index.resolve_all(ref):
                    if target['id'].lower() in (parent['id'].lower(), c['id'].lower()) or target['id'] in linked:
                        continue
                    linked.add(target['id'])
                    self.add(target, 'config', f"{parent['name']}: {kind} {c['name']}")
                    self.edge(parent, target, 'config', f"{kind} {c['name']}")

    def _external_from_properties(self):
        """References in the Resource Graph properties of every linked resource that point outside this audit."""
        graph = {r['id'].lower(): r for r in _load(self.audit, '01-overview/resource-graph.json') or []}
        for rid in list(self.evidence):
            r = graph.get(rid)
            if not r:
                continue
            for key, value in (r.get('properties') or {}).items():
                for ref in find_refs(json.dumps(value)):
                    if ref['kind'] in ('resourceId', 'servingEndpoint') and not self.index.resolve(ref):
                        self.add_external(ref, f"{r['name']}: {PROPERTY_LABELS.get(key) or _words(key)}", rid)

    def _follow_apps(self, apps):
        sites = {s['id'].lower(): s for f in ('02-compute/web-apps.json', '02-compute/function-apps.json')
                 for s in _load(self.audit, f) or []}
        app_config = {a['id'].lower(): a for a in _load(self.audit, '02-compute/app-config.json') or []}
        identities = {i['id'].lower(): i for i in _load(self.audit, '06-security/user-assigned-identities.json') or []}
        roles = _load(self.audit, '06-security/rbac-assignments.json') or []
        diags = _load(self.audit, '07-monitoring/diagnostic-settings.json') or []
        vaults = _load(self.audit, '06-security/key-vaults.json') or []

        for app in apps:
            name = app['name']
            site = sites.get(app['id'].lower(), {})
            plan = self.index.resolve({'kind': 'resourceId', 'id': (site.get('serverFarmId') or '').lower()}) \
                if site.get('serverFarmId') else None
            self.add(plan, 'config', f'Hosts {name}')
            self.edge(app, plan, 'hosting', 'runs on')

            cfg = app_config.get(app['id'].lower(), {})
            for section, label in (('settings', 'app setting'), ('connectionStrings', 'connection string')):
                for item in cfg.get(section) or []:
                    linked = set()  # a Key Vault reference also contains the vault's hostname; link it once
                    for ref in sorted(item.get('refs', []), key=lambda r: r['kind'] != 'keyvault'):
                        if not self.index.resolve_all(ref) and not (ref['kind'] == 'host' and any(
                                r['kind'] == 'keyvault' for r in item['refs'])):
                            self.add_external(ref, f"{name}: {label} {item['name']}", app)
                        for target in self.index.resolve_all(ref):
                            if target['id'] == app['id'] or target['id'] in linked:
                                continue
                            linked.add(target['id'])
                            via = ' (Key Vault reference)' if ref['kind'] == 'keyvault' else ''
                            self.add(target, 'config', f"{name} {label} {item['name']}{via}")
                            self.edge(app, target, 'config', f"{label} {item['name']}{via}")

            principals = {}
            ident = site.get('identity') or {}
            if ident.get('principalId'):
                principals[ident['principalId']] = (f'{name} system identity', app['id'])
            for uai_id in (ident.get('userAssignedIdentities') or {}):
                uai = identities.get(uai_id.lower())
                self.add(self.index.by_id.get(uai_id.lower()), 'identity', f'Identity assigned to {name}')
                self.edge(app, uai_id, 'identity', 'uses identity')
                if uai and uai.get('principalId'):
                    principals[uai['principalId']] = (f"{name} identity {uai['name']}", uai_id)
            for ra in roles:
                who, source = principals.get(ra.get('principalId')) or (None, None)
                if not who:
                    continue
                target = self.index.resolve({'kind': 'resourceId', 'id': (ra.get('scope') or '').lower()})
                if target:
                    self.add(target, 'identity', f"{who} has {ra.get('roleDefinitionName')}")
                    self.edge(source, target, 'identity', ra.get('roleDefinitionName') or 'role')

            for vault in vaults:
                for policy in (vault.get('properties') or {}).get('accessPolicies') or []:
                    who, source = principals.get(policy.get('objectId')) or (None, None)
                    if who:
                        perms = ', '.join(f'{k} {"/".join(v)}' for k, v in (policy.get('permissions') or {}).items() if v)
                        self.add(self.index.by_id.get(vault['id'].lower()), 'identity',
                                 f'{who} has an access policy ({perms or "no permissions"})')
                        self.edge(source, vault['id'], 'identity', 'Key Vault access policy')

            subnet = site.get('virtualNetworkSubnetId')
            if subnet:
                vnet_id = subnet.lower().split('/subnets/')[0]
                self.add(self.index.by_id.get(vnet_id), 'network', f"{name} integrates with subnet {subnet.rsplit('/', 1)[-1]}")
                self.edge(app, self.index.by_id.get(vnet_id), 'network', f"subnet {subnet.rsplit('/', 1)[-1]}")
            for d in diags:
                if d.get('resourceId', '').lower() == app['id'].lower() and d.get('workspaceId'):
                    target = self.index.by_id.get(d['workspaceId'].lower())
                    self.add(target, 'network', f'Receives {name} logs')
                    self.edge(app, target, 'logs', 'sends logs')
                    if not target:
                        self.add_external({'kind': 'resourceId', 'id': d['workspaceId'].lower()}, f'{name}: logs sent to', app)

    def _follow_private_endpoints(self):
        for pe in _load(self.audit, '08-networking/private-endpoints.json') or []:
            conns = (pe.get('privateLinkServiceConnections') or []) + (pe.get('manualPrivateLinkServiceConnections') or [])
            for c in conns:
                target_id = (c.get('privateLinkServiceId') or '').lower()
                if target_id in self.evidence and target_id in self.index.by_id:
                    self.add(self.index.by_id.get(pe['id'].lower()), 'network',
                             f"Private endpoint for {self.index.by_id[target_id]['name']}")
                    self.edge(pe['id'], target_id, 'network', 'private endpoint')

    def _follow_deployments(self, apps):
        app_ids = {a['id'].lower(): a['name'] for a in apps}
        for dep in _load(self.audit, '01-overview/deployments.json') or []:
            ids = [i.lower() for i in dep.get('resources') or []]
            if not ids or len(ids) > MAX_DEPLOYMENT_SIZE:
                continue
            with_app = [app_ids[i] for i in ids if i in app_ids]
            if not with_app:
                continue
            when = (dep.get('timestamp') or '')[:10]
            for rid in ids:
                if rid not in app_ids:
                    self.add(self.index.resolve({'kind': 'resourceId', 'id': rid}), 'deployment',
                             f"Deployed with {with_app[0]} in {dep.get('name')} ({when})")


PROPERTY_LABELS = {
    'virtualNetworkPeerings': 'VNet peering',
    'privateEndpointConnections': 'private endpoint connecting in',
    'privateLinkServiceConnections': 'private endpoint target',
    'manualPrivateLinkServiceConnections': 'private endpoint target',
    'keyVaultId': 'Key Vault', 'workspaceId': 'logs sent to', 'subnets': 'subnet',
}


def _words(key):
    """'serverFarmId' -> 'server farm id'."""
    return re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', key).lower()


def _ref_from_label(hit):
    """Rebuild a reference from a code scan hit recorded before scans kept the full reference."""
    kind, target = hit.get('kind'), hit.get('target', '')
    return {'host': {'kind': 'host', 'host': target, 'type': None}, 'keyvault': {'kind': 'keyvault', 'vault': target},
            'storageAccount': {'kind': 'storageAccount', 'name': target}}.get(kind)


def link_group(evidence_lines):
    kinds = {k for k, _ in evidence_lines}
    for kind, label in LINK_GROUPS:
        if kind in kinds:
            return label
    return 'Name match only'


def build(audit_dir, keywords, selection=None, keys=None):
    """Returns (evidence by resource id, repo scan, external dependencies, edges)."""
    links = AppLinks(audit_dir, keywords, selection, keys)
    evidence = links.build()
    external = sorted(links.external.values(), key=lambda e: (e['location'], e['type'], e['target']))
    return evidence, links.repo_scan, external, links.edges
