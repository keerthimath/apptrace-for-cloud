#!/usr/bin/env python3
"""
Collect the per-resource details that list commands don't return.

Called by scripts/audit-resources.sh after the list commands have run:

    python3 src/collect_details.py <audit_dir>

Writes into the audit directory:
  02-compute/app-config.json          app settings and connection strings per web/function app
                                      (names and what they point at only; values are never saved)
  04-storage/sql-databases.json       databases on every SQL server
  06-security/key-vaults.json         full Key Vault properties (replaces the list output)
  09-databricks/databricks-workspaces.json  full workspace properties (replaces the list output)
  09-databricks/workspace-components.json   what is inside each workspace (serving endpoints, clusters,
                                            jobs, SQL warehouses, pipelines, apps, vector search,
                                            catalogs, instance pools, secret scopes), via the
                                            Databricks REST API; names and settings only, no secrets
  07-monitoring/app-insights.json     App Insights components (keys replaced by a hash)
  07-monitoring/diagnostic-settings.json  where app, data and AI resources send their logs
  01-overview/deployments.json        ARM deployment history per resource group
  01-overview/resource-graph.json     every resource with its full properties, from Azure Resource Graph
                                      (keys, passwords and connection strings removed)
  07-monitoring/defender.json         Defender for Cloud secure score and unhealthy recommendations
  07-monitoring/policy.json           Azure Policy non-compliant resources, with policy display names
  01-overview/subscriptions.json      ids and names of the subscriptions this account can see
  01-overview/child-resources.json    model deployments and Foundry projects in AI accounts, APIs and their routes
                                      in API Management
  02-compute/apim-backends.json       API Management backends and callers (URLs only, from backends,
                                      API service URLs and policies; policy text is not kept)
  09-databricks/billing-tags.json     Databricks cost for the last 30 days per workspace and per serving
                                      endpoint (with the models it served) and job, from the tags Databricks puts on Azure usage
                                      (works without access to the workspace itself)

Add --posture-only to refresh just Resource Graph, Defender and Policy for an existing audit.
"""

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from azure_client import AzureClient, AzureError, CliTokens, flatten, with_group
from azure_refs import NameMatcher, ikey_hash, sanitize_settings, scrub_secrets

WORKERS = 8

# Resource types whose diagnostic settings are collected (one call per resource).
DIAGNOSTIC_TYPES = {
    'microsoft.web/sites', 'microsoft.keyvault/vaults', 'microsoft.cognitiveservices/accounts',
    'microsoft.storage/storageaccounts', 'microsoft.sql/servers', 'microsoft.databricks/workspaces',
    'microsoft.servicebus/namespaces', 'microsoft.eventhub/namespaces', 'microsoft.documentdb/databaseaccounts',
    'microsoft.apimanagement/service', 'microsoft.datafactory/factories',
}


QUIET = False  # hosted mode: what an audit finds must not reach the server's log, which others can read


def say(*args, **kwargs):
    if not QUIET:
        print(*args, **kwargs)


def attempt(call, *args, what=None, **kwargs):
    """The result of a call to Azure, or None if it fails. what: names it in the message printed about a failure."""
    try:
        return call(*args, **kwargs)
    except AzureError as e:
        if what:
            say(f'   ! {what}: {e}', file=sys.stderr)
        return None


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as f:
        json.dump(data, f, indent=2)


def pmap(fn, items):
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(fn, items))


def collect_app_config(client, audit, resources):
    sites = [r for r in resources if r.get('type', '').lower() == 'microsoft.web/sites']
    matcher = NameMatcher(r['name'] for r in resources)
    say(f'Collecting app settings for {len(sites)} web and function apps (values are not saved)...')

    def config_list(site, kind, denied):
        """App settings or connection strings as {name: value}, or None if they can't be read."""
        if not client.app_settings:
            return None
        try:
            return (client.post(f"{site['id']}/config/{kind}/list", '2023-12-01') or {}).get('properties') or {}
        except AzureError as e:
            say(f"   ! {site['name']} {kind}: {e}", file=sys.stderr)
            if e.denied:
                denied.add(e.denied)
            return None

    def one(site):
        name, denied = site['name'], set()
        settings = config_list(site, 'appsettings', denied)
        if settings is not None:
            settings = [{'name': k, 'value': v} for k, v in settings.items()]
        conns = config_list(site, 'connectionstrings', denied)
        if conns is not None:
            conns = [{'name': k, 'value': (v or {}).get('value'), 'type': (v or {}).get('type')} for k, v in conns.items()]
        cfg = flatten(attempt(client.get, f"{site['id']}/config/web", '2023-12-01', what=f'{name} configuration') or {})
        return {
            'id': site['id'],
            'name': name,
            'settings': sanitize_settings(settings, matcher) if settings is not None else None,
            'connectionStrings': sanitize_settings(conns, matcher) if conns is not None else None,
            'siteConfig': {k: cfg.get(k) for k in (
                'linuxFxVersion', 'windowsFxVersion', 'netFrameworkVersion', 'alwaysOn', 'ftpsState',
                'minTlsVersion', 'http20Enabled', 'vnetName', 'vnetRouteAllEnabled', 'publicNetworkAccess',
                'healthCheckPath', 'numberOfWorkers', 'remoteDebuggingEnabled')},
            'allowedInbound': len(cfg.get('ipSecurityRestrictions') or []),
            'deniedActions': sorted(denied),
            **({} if client.app_settings else {'settingsOff': True}),
        }

    save(audit / '02-compute' / 'app-config.json', pmap(one, sites))


# ---------------------------------------------------------------- Resource Graph, Defender, Policy

def scrub(value):
    """A Resource Graph record without credentials (see azure_refs.scrub_secrets). Where a literal secret was found,
    the record keeps a note of where and what kind, so the dashboards can report it, never the value."""
    clean, found = scrub_secrets(value)
    if found and isinstance(clean, dict):
        clean['_secretsFound'] = found
    return clean


def collect_subscriptions(client, audit):
    """Names of the subscriptions this account can see, to label references to other subscriptions."""
    subs = attempt(client.list, '/subscriptions', '2022-12-01', what='subscriptions')
    if subs is not None:
        save(audit / '01-overview' / 'subscriptions.json',
             [{'id': s.get('subscriptionId'), 'name': s.get('displayName')} for s in subs])


def collect_resource_graph(client, audit):
    """Every resource with its properties, as {lowercase ID: record}, or None when Resource Graph isn't available."""
    say('Collecting all resources with their properties from Azure Resource Graph...')
    rows = attempt(client.graph, 'Resources | project id, name, type, kind, location, resourceGroup, sku, tags, identity, '
                                 'managedBy, properties', what='Resource Graph (falling back to one call per resource)')
    if rows is None:
        return None
    graph = {r['id'].lower(): scrub(r) for r in rows if r.get('id')}
    save(audit / '01-overview' / 'resource-graph.json', list(graph.values()))
    say(f'   {len(rows)} resources')
    return graph


def of_type(graph, rtype):
    """Resource Graph records of one type, or None when Resource Graph wasn't available."""
    if graph is None:
        return None
    return [r for r in graph.values() if r.get('type', '').lower() == rtype]


def collect_defender(client, audit):
    say('Collecting Defender for Cloud secure score and recommendations...')
    score = attempt(client.graph, "securityresources | where type == 'microsoft.security/securescores' "
                        "| project name, score = properties.score") or []
    assessments = attempt(
        client.graph,
        "securityresources | where type == 'microsoft.security/assessments' "
        "| where properties.status.code == 'Unhealthy' "
        "| project resourceId = tolower(tostring(properties.resourceDetails.Id)), "
        "name = tostring(properties.displayName), severity = tostring(properties.metadata.severity), "
        "category = tostring(properties.metadata.categories[0]), cause = tostring(properties.status.cause), "
        "link = tostring(properties.links.azurePortal)", what='Defender data')
    if assessments is None:
        return
    main = next((s['score'] for s in score if s.get('name') == 'ascScore'), score[0]['score'] if score else None)
    save(audit / '07-monitoring' / 'defender.json', {'secureScore': main, 'assessments': assessments})
    say(f"   secure score {round((main or {}).get('percentage', 0) * 100)}%, {len(assessments)} unhealthy recommendations")


def policy_states(client):
    """Non-compliant policy states (the newest 5,000)."""
    data = client.post(f'/subscriptions/{client.subscription_id}/providers/Microsoft.PolicyInsights/policyStates/latest/queryResults',
                       '2019-10-01', **{'$top': '5000', '$filter': "complianceState eq 'NonCompliant'"}) or {}
    return [{'resourceId': s.get('resourceId'), 'definitionId': s.get('policyDefinitionId'),
             'assignment': s.get('policyAssignmentName'), 'assignmentId': s.get('policyAssignmentId'),
             'setDefinitionId': s.get('policySetDefinitionId'), 'effect': s.get('policyDefinitionAction')}
            for s in data.get('value') or []]


def collect_policy(client, audit):
    say('Collecting Azure Policy non-compliant resources...')
    states = attempt(policy_states, client, what='Policy data')
    if states is None:
        return
    ids = sorted({s['definitionId'] for s in states if s.get('definitionId')} |
                 {s['assignmentId'] for s in states if s.get('assignmentId')})

    def display_name(rid):
        version = '2022-06-01' if '/policyassignments/' in rid.lower() else '2021-06-01'
        res = attempt(client.get, rid, version, what=f"policy {rid.rsplit('/', 1)[-1]}") or {}
        return rid, (res.get('properties') or {}).get('displayName')

    names = dict(pmap(display_name, ids))
    out = [{'resourceId': (s.get('resourceId') or '').lower(),
            'policy': names.get(s.get('definitionId')) or (s.get('definitionId') or '').rsplit('/', 1)[-1],
            'assignment': names.get(s.get('assignmentId')) or s.get('assignment'),
            'effect': s.get('effect')} for s in states]
    save(audit / '07-monitoring' / 'policy.json', {'nonCompliant': out})
    say(f"   {len(out)} non-compliant policy states on {len({o['resourceId'] for o in out})} resources")


def collect_key_vaults(client, audit, resources, graph):
    found = of_type(graph, 'microsoft.keyvault/vaults')
    if found is not None:
        save(audit / '06-security' / 'key-vaults.json', found)
        return
    vaults = [r for r in resources if r.get('type', '').lower() == 'microsoft.keyvault/vaults']
    say(f'Collecting details for {len(vaults)} Key Vaults...')
    details = pmap(lambda v: attempt(client.get, v['id'], '2023-07-01', what=v['name']), vaults)
    save(audit / '06-security' / 'key-vaults.json', [d or v for d, v in zip(details, vaults)])


def collect_databricks(client, audit, resources, graph):
    found = of_type(graph, 'microsoft.databricks/workspaces')
    if found is not None:
        save(audit / '09-databricks' / 'databricks-workspaces.json', found)
        return
    workspaces = [r for r in resources if r.get('type', '').lower() == 'microsoft.databricks/workspaces']
    say(f'Collecting details for {len(workspaces)} Databricks workspaces...')
    details = pmap(lambda w: attempt(client.get, w['id'], '2023-02-01', what=w['name']), workspaces)
    save(audit / '09-databricks' / 'databricks-workspaces.json', [d or w for d, w in zip(details, workspaces)])


DATABRICKS_RESOURCE = '2ff814a6-3304-4ab8-85cb-cd0e6f879c1d'  # Azure Databricks' fixed app ID, for Entra ID tokens


def _ms_date(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d') if ms else None


def _tags(value):
    """Databricks tags come as dicts or [{key, value}] lists; return a dict."""
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    if isinstance(value, list):
        return {str(t.get('key')): str(t.get('value', '')) for t in value if isinstance(t, dict) and t.get('key')}
    return {}


def _serving(e):
    cfg = e.get('config') or e.get('pending_config') or {}
    entities = cfg.get('served_entities') or cfg.get('served_models') or []
    return {
        'name': e.get('name'), 'state': (e.get('state') or {}).get('ready'),
        'configUpdate': (e.get('state') or {}).get('config_update'), 'task': e.get('task'),
        'entities': [{
            'name': x.get('entity_name') or x.get('model_name') or (x.get('external_model') or {}).get('name') or x.get('name'),
            'version': x.get('entity_version') or x.get('model_version'),
            'size': x.get('workload_size'), 'workloadType': x.get('workload_type'),
            'scaleToZero': x.get('scale_to_zero_enabled'),
            'externalProvider': (x.get('external_model') or {}).get('provider'),
            'foundationModel': bool(x.get('foundation_model'))} for x in entities],
        'routeOptimized': e.get('route_optimized'), 'creator': e.get('creator'),
        'created': _ms_date(e.get('creation_timestamp')), 'updated': _ms_date(e.get('last_updated_timestamp')),
        'tags': _tags(e.get('tags')),
    }


def _cluster(c):
    scale = c.get('autoscale') or {}
    return {
        'id': c.get('cluster_id'), 'name': c.get('cluster_name'), 'state': c.get('state'),
        'runtime': c.get('spark_version'), 'nodeType': c.get('node_type_id'), 'driverNodeType': c.get('driver_node_type_id'),
        'workers': f"{scale.get('min_workers')}-{scale.get('max_workers')} (autoscale)" if scale else c.get('num_workers'),
        'autoTerminationMinutes': c.get('autotermination_minutes'), 'source': c.get('cluster_source'),
        'accessMode': c.get('data_security_mode'), 'creator': c.get('creator_user_name'),
        'policyId': c.get('policy_id'), 'tags': _tags(c.get('custom_tags')),
    }


def _cluster_spec(spec):
    scale = spec.get('autoscale') or {}
    return {'nodeType': spec.get('node_type_id'), 'driverNodeType': spec.get('driver_node_type_id') or spec.get('node_type_id'),
            'minWorkers': scale.get('min_workers', spec.get('num_workers')),
            'maxWorkers': scale.get('max_workers', spec.get('num_workers')),
            'instancePool': spec.get('instance_pool_id'), 'runtime': spec.get('spark_version')}


def _job(j):
    st = j.get('settings') or {}
    sched = st.get('schedule') or {}
    trigger = st.get('trigger') or {}
    tasks = st.get('tasks') or []
    compute = [{'source': 'job cluster', 'key': jc.get('job_cluster_key'), **_cluster_spec(jc.get('new_cluster') or {})}
               for jc in st.get('job_clusters') or []]
    compute += [{'source': 'task cluster', 'key': t.get('task_key'), **_cluster_spec(t['new_cluster'])}
                for t in tasks if t.get('new_cluster')]
    existing = sorted({t['existing_cluster_id'] for t in tasks if t.get('existing_cluster_id')})
    serverless = any(not (t.get('new_cluster') or t.get('existing_cluster_id') or t.get('job_cluster_key'))
                     and not t.get('sql_task') for t in tasks) or bool(st.get('environments'))
    return {
        'id': j.get('job_id'), 'name': st.get('name'), 'creator': j.get('creator_user_name'),
        'created': _ms_date(j.get('created_time')),
        'schedule': sched.get('quartz_cron_expression'), 'timezone': sched.get('timezone_id'),
        'paused': sched.get('pause_status') == 'PAUSED' if sched else None,
        'continuous': bool(st.get('continuous')), 'continuousPaused': (st.get('continuous') or {}).get('pause_status') == 'PAUSED',
        'trigger': bool(trigger), 'triggerPaused': trigger.get('pause_status') == 'PAUSED' if trigger else None,
        'periodic': trigger.get('periodic'), 'fileArrival': bool(trigger.get('file_arrival')),
        'performanceTarget': st.get('performance_target'),
        'tasks': len(tasks), 'compute': compute, 'existingClusters': existing, 'serverless': serverless,
        'maxConcurrentRuns': st.get('max_concurrent_runs'), 'tags': _tags(st.get('tags')),
    }


def _warehouse(w):
    return {
        'id': w.get('id'), 'name': w.get('name'), 'state': w.get('state'), 'size': w.get('cluster_size'),
        'type': w.get('warehouse_type'), 'serverless': w.get('enable_serverless_compute'),
        'autoStopMinutes': w.get('auto_stop_mins'), 'minClusters': w.get('min_num_clusters'),
        'maxClusters': w.get('max_num_clusters'), 'creator': w.get('creator_name'),
        'tags': _tags((w.get('tags') or {}).get('custom_tags')),
    }


def _pipeline(p):
    latest = (p.get('latest_updates') or [{}])[0]
    return {'id': p.get('pipeline_id'), 'name': p.get('name'), 'state': p.get('state'),
            'health': p.get('health'), 'lastUpdate': latest.get('state'), 'creator': p.get('creator_user_name')}


def _app(a):
    return {'name': a.get('name'), 'url': a.get('url'), 'state': (a.get('app_status') or {}).get('state'),
            'compute': (a.get('compute_status') or {}).get('state'), 'creator': a.get('creator'),
            'description': a.get('description'), 'created': (a.get('create_time') or '')[:10]}


DATABRICKS_SECTIONS = [
    # key, path, list field, paging, shaper
    ('servingEndpoints', '/api/2.0/serving-endpoints', 'endpoints', None, _serving),
    ('clusters', '/api/2.0/clusters/list', 'clusters', None, _cluster),
    ('jobs', '/api/2.1/jobs/list?limit=100&expand_tasks=true', 'jobs', 'page_token', _job),
    ('sqlWarehouses', '/api/2.0/sql/warehouses', 'warehouses', None, _warehouse),
    ('pipelines', '/api/2.0/pipelines?max_results=100', 'statuses', 'page_token', _pipeline),
    ('apps', '/api/2.0/apps', 'apps', 'page_token', _app),
    ('vectorSearchEndpoints', '/api/2.0/vector-search/endpoints', 'endpoints', 'page_token',
     lambda v: {'name': v.get('name'), 'state': (v.get('endpoint_status') or {}).get('state'),
                'type': v.get('endpoint_type'), 'creator': v.get('creator'), 'indexes': v.get('num_indexes')}),
    ('catalogs', '/api/2.1/unity-catalog/catalogs', 'catalogs', None,
     lambda c: {'name': c.get('name'), 'type': c.get('catalog_type'), 'owner': c.get('owner'), 'comment': c.get('comment'),
                'isolationMode': c.get('isolation_mode'), 'storageRoot': bool(c.get('storage_root'))}),
    ('instancePools', '/api/2.0/instance-pools/list', 'instance_pools', None,
     lambda p: {'id': p.get('instance_pool_id'), 'name': p.get('instance_pool_name'), 'nodeType': p.get('node_type_id'),
                'minIdle': p.get('min_idle_instances'), 'idleMinutes': p.get('idle_instance_autotermination_minutes'),
                'tags': _tags(p.get('custom_tags'))}),
    ('secretScopes', '/api/2.0/secrets/scopes/list', 'scopes', None,
     lambda s: {'name': s.get('name'), 'backend': s.get('backend_type'),
                'keyVaultId': (s.get('keyvault_metadata') or {}).get('resource_id'),
                'keyVaultDns': (s.get('keyvault_metadata') or {}).get('dns_name')}),
]


# The only hosts a Databricks token is sent to.
WORKSPACE_HOST = re.compile(r'[a-z0-9-]+(\.[0-9]+)?\.(azuredatabricks\.net|databricks\.azure\.(us|cn))')


def _databricks_get(base, path, token, paging, open=urllib.request.urlopen):
    """GET a Databricks list API, following page tokens. Returns (items_by_field, error)."""
    items, url, pages = {}, base + path, 0
    while url and pages < 50:
        req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token})
        try:
            with open(req, timeout=60) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                detail = json.load(e).get('message') or e.reason
            except (ValueError, AttributeError):
                detail = e.reason
            return items, f'{e.code}: {str(detail)[:160]}'
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            return items, f'unreachable: {str(getattr(e, "reason", e))[:160]}'
        for k, v in data.items():
            if isinstance(v, list):
                items.setdefault(k, []).extend(v)
        token_value = data.get('next_page_token') if paging else None
        url = (base + path + ('&' if '?' in path else '?') + 'page_token=' + urllib.parse.quote(token_value)) if token_value else None
        pages += 1
    return items, None


def collect_databricks_components(client, audit, open=urllib.request.urlopen):
    workspaces = [w for w in json.loads((audit / '09-databricks' / 'databricks-workspaces.json').read_text())
                  if (w.get('properties') or {}).get('workspaceUrl')] \
        if (audit / '09-databricks' / 'databricks-workspaces.json').exists() else []
    say(f'Collecting components inside {len(workspaces)} Databricks workspaces...')
    if not workspaces:
        save(audit / '09-databricks' / 'workspace-components.json', [])
        return
    token, why = None, None
    try:
        token = client.tokens.token(DATABRICKS_RESOURCE)
    except AzureError as e:
        why = str(e)
        say(f'   ! could not get a Databricks token: {why}', file=sys.stderr)

    def one(w):
        base = 'https://' + w['properties']['workspaceUrl']
        entry = {'workspaceId': w['id'], 'workspaceName': w['name'], 'url': base, 'sections': {}}
        if not token or not WORKSPACE_HOST.fullmatch(w['properties']['workspaceUrl'].lower()):
            entry['error'] = why or 'Not read: its address is not one of Azure Databricks.'
            return entry
        for key, path, field, paging, shape in DATABRICKS_SECTIONS:
            raw, err = _databricks_get(base, path, token, paging, open)
            section = {'items': [shape(x) for x in raw.get(field, []) if isinstance(x, dict)]}
            if err:
                section['error'] = err
            entry['sections'][key] = section
        raw, err = _databricks_get(base, '/api/2.0/clusters/list-node-types', token, None, open)
        entry['nodeTypes'] = {n['node_type_id']: {'cores': n.get('num_cores'), 'memoryMb': n.get('memory_mb'),
                                                  'gpus': n.get('num_gpus') or 0}
                              for n in raw.get('node_types', []) if n.get('node_type_id')}
        errors = [f"{k} {v['error']}" for k, v in entry['sections'].items() if v.get('error')]
        if errors and all(v.get('error', '').startswith(('401', '403', 'unreachable')) for v in entry['sections'].values()):
            entry['error'] = errors[0]
        counts = ', '.join(f"{len(v['items'])} {k}" for k, v in entry['sections'].items() if v['items'])
        say(f"   {w['name']}: {counts or 'nothing readable'}" + (f" ({len(errors)} sections not readable)" if errors else ''))
        return entry

    save(audit / '09-databricks' / 'workspace-components.json', pmap(one, workspaces))


def collect_sql_databases(client, audit, resources):
    servers = [r for r in resources if r.get('type', '').lower() == 'microsoft.sql/servers']
    say(f'Collecting databases on {len(servers)} SQL servers...')
    dbs = pmap(lambda s: attempt(client.list, f"{s['id']}/databases", '2021-11-01', what=s['name']) or [], servers)
    save(audit / '04-storage' / 'sql-databases.json', [with_group(flatten(d)) for group in dbs for d in group])


def collect_app_insights(client, audit, resources, graph):
    found = of_type(graph, 'microsoft.insights/components')
    if found is not None:  # already scrubbed: keys replaced by ikeyHash
        save(audit / '07-monitoring' / 'app-insights.json', found)
        return
    comps = [r for r in resources if r.get('type', '').lower() == 'microsoft.insights/components']
    say(f'Collecting {len(comps)} App Insights components...')
    out = []
    for c in pmap(lambda r: attempt(client.get, r['id'], '2020-02-02', what=r['name']), comps):
        if not c:
            continue
        props = c.get('properties') or {}
        ikey = props.pop('InstrumentationKey', None)
        props.pop('ConnectionString', None)
        if ikey:
            props['ikeyHash'] = ikey_hash(ikey)
        out.append(c)
    save(audit / '07-monitoring' / 'app-insights.json', out)


def collect_diagnostic_settings(client, audit, resources):
    targets = [r for r in resources if r.get('type', '').lower() in DIAGNOSTIC_TYPES]
    say(f'Collecting diagnostic settings for {len(targets)} resources...')

    def one(r):
        items = flatten(attempt(client.list, f"{r['id']}/providers/Microsoft.Insights/diagnosticSettings",
                                '2021-05-01-preview', what=f"{r['name']} diagnostic settings") or [])
        return [{'resourceId': r['id'], 'name': s.get('name'), 'workspaceId': s.get('workspaceId'),
                 'storageAccountId': s.get('storageAccountId'),
                 'eventHubAuthorizationRuleId': s.get('eventHubAuthorizationRuleId')} for s in items]

    save(audit / '07-monitoring' / 'diagnostic-settings.json', [s for group in pmap(one, targets) for s in group])


def collect_deployments(client, audit):
    groups = load(audit / '01-overview' / 'resource-groups.json') or []
    say(f'Collecting deployment history for {len(groups)} resource groups...')

    def one(g):
        path = f"/subscriptions/{client.subscription_id}/resourcegroups/{g['name']}/providers/Microsoft.Resources/deployments"
        out = []
        for d in attempt(client.list, path, '2021-04-01', what=f"{g['name']} deployments") or []:
            p = d.get('properties') or {}
            out.append({'name': d.get('name'), 'timestamp': p.get('timestamp'), 'state': p.get('provisioningState'),
                        'template': (p.get('templateLink') or {}).get('uri'),
                        'resources': [x['id'] for x in p['outputResources'] if x.get('id')] if p.get('outputResources') else None,
                        'resourceGroup': g['name']})
        return out

    save(audit / '01-overview' / 'deployments.json', [d for group in pmap(one, groups) for d in group])


APIM_API = '2022-08-01'


def collect_apim_backends(client, audit, resources):
    """What each API Management instance fronts: named backends and API service URLs (no credentials)."""
    services = [r for r in resources if r.get('type', '').lower() == 'microsoft.apimanagement/service']
    if not services:
        return
    say(f'Collecting API Management backends ({len(services)} instances)...')

    def one(svc):
        res = attempt(client.list, f"{svc['id']}/backends", APIM_API, what=f"{svc['name']} backends")
        return [{'serviceId': svc['id'], 'name': b.get('name'), 'url': (b.get('properties') or {}).get('url'),
                 'resourceId': (b.get('properties') or {}).get('resourceId', '').replace('https://management.azure.com', '') or None,
                 'protocol': (b.get('properties') or {}).get('protocol')} for b in res or []] + apis(svc)

    def apis(svc):
        """Each API's service URL, plus URLs from its policy: set-backend-service base URLs (backends) and
        CORS allowed origins (front ends that call it). Only those URLs are kept, never the policy text."""
        base = svc['id']
        res = attempt(client.list, f'{base}/apis', APIM_API, what=f"{svc['name']} APIs") or []
        out = []
        for a in res:
            name = (a.get('properties') or {}).get('displayName') or a.get('name')
            if (a.get('properties') or {}).get('serviceUrl'):
                out.append({'serviceId': svc['id'], 'name': name, 'url': a['properties']['serviceUrl'], 'resourceId': None, 'protocol': 'api'})
            out += policy_urls(svc, f"{base}/apis/{a.get('name')}/policies/policy", name)
        return out + policy_urls(svc, f'{base}/policies/policy', 'all APIs')

    def policy_urls(svc, url, name):
        try:  # the policy endpoint answers with bare XML, not JSON; most APIs have no policy (404)
            root = ET.fromstring(client.get_text(url, APIM_API, format='rawxml').strip())
        except (AzureError, ET.ParseError):
            root = None
        if root is None:
            return []
        found = [{'serviceId': svc['id'], 'name': name, 'url': e.get('base-url'), 'resourceId': None, 'protocol': 'backend'}
                 for e in root.iter('set-backend-service') if (e.get('base-url') or '').startswith('http')]
        found += [{'serviceId': svc['id'], 'name': name, 'url': (e.text or '').strip(), 'resourceId': None, 'protocol': 'caller'}
                  for e in root.iter('origin') if (e.text or '').strip().startswith('http')]
        return found

    save(audit / '02-compute' / 'apim-backends.json', [b for group in pmap(one, services) for b in group])


CHILD_TYPES_FILE = Path(__file__).resolve().parent.parent / 'config' / 'child-types.json'
# Child types never listed: actions, settings, diagnostics and infrastructure plumbing (noise: VM extensions, DNS
# records, encryption and backup settings), and anything that holds or names secrets or people (keys, secrets, tokens,
# credentials, certificates, users, subscriptions, named values, ...). Whole types can be skipped in the catalog.
CHILD_SKIP_RE = re.compile(
    r'^(auditrecords|list|test|generate|move|validate|check|import|purge|query|metadata|metrics|events|usages?|operations?|providers|'
    r'diagnosticsettings|eventgridfilters|privatelinkresources|privateendpointconnections?|reports|advisors|aggregated|'
    r'recommended|restorabledropped|recoverable|serviceobjectives|automatictuning|networkconfig|networkrulesets|'
    r'managedtrafficconfig|lastknowngood|premieraddons|silos|hoboconfigurations|capabilityhosts|managednetworks|'
    r'encryptionscopes|advancedplatformmetrics|communicationlinks|dnsaliases|syncagents|jobaccounts|'
    r'secrets?|keys?|tokens?|credential|certificates?|tdecertificates|encryptionprotector|accesspolicies|'
    r'authorization|administrators|users?|localusers|subscriptions|namedvalues|properties|identityproviders|portal|'
    r'tenant|delegationsettings|contacts|signin|signup|notifications|templates)'
    r'|^(extensions|runcommands|hostnamebindings|taggedtrafficconsumers|virtualnetworklinks|privatednszonelinks|'
    r'transparentdataencryption|ledgerdigestuploads|vulnerabilityassessments?|vulnerabilityassessmentscans|backup\w*|'
    r'geobackuppolicies|replicationlinks|maintenancewindows?|advisors|auditingsettings|extendedauditingsettings|scopemaps)$'
    r'|^(blob|table|queue|file)?services$'
    r'|^(a|aaaa|caa|cname|mx|ns|ptr|soa|srv|txt|all|recordsets)$'  # DNS records
    r'|(policies|policy|settings|setting|configuration|configurations|config|proxies|proxy|operationresults|'
    r'estimates|assessments|sas|rules|rulesets|results|credentials?|secrets?|keys|tokens|passwords?)$', re.I)
CHILD_CALL_BUDGET = 4000
MAX_CHILDREN = 200  # per parent and child type; more are counted, not listed


def stable_api(versions):
    versions = sorted(versions or [], reverse=True)
    return next((v for v in versions if 'preview' not in v), versions[0] if versions else None)


def collect_child_resources(client, audit, resources):
    """What sits inside resources that Azure lists as one item: model deployments and projects in AI accounts, APIs
    and their routes in API Management, queues and topics, databases, slots, endpoints, pipelines, ...

    Child types come from each provider's published metadata plus config/child-types.json (services that don't
    publish theirs); CHILD_SKIP_RE leaves out actions, settings, secrets and people. Each type is tried on one
    resource first and dropped if the service refuses it. Read-only; properties are scrubbed of secrets."""
    try:
        raw = json.loads(CHILD_TYPES_FILE.read_text())
    except (OSError, ValueError):
        raw = {}
    catalog = {k.lower(): v for k, v in raw.items() if '/' in k}
    skip_types = {t.lower() for t in raw.get('skip') or []}
    parents = [r for r in resources if r.get('id') and r.get('type')]
    namespaces = sorted({r['type'].split('/')[0].lower() for r in parents})

    def provider(ns):
        res = attempt(client.get, f'/subscriptions/{client.subscription_id}/providers/{ns}', '2021-04-01', what=ns) or {}
        return ns, {x['resourceType'].lower(): (x['resourceType'], stable_api(x.get('apiVersions')))
                    for x in res.get('resourceTypes') or [] if x.get('resourceType')}
    meta = dict(pmap(provider, namespaces))

    plan = {}  # (parent type, child name) -> api version
    for ptype in sorted({r['type'].lower() for r in parents}):
        ns, rest = ptype.split('/', 1)
        types = meta.get(ns, {})
        parent_api = (types.get(rest) or (None, None))[1]
        children = {}  # child name (as Azure spells it) -> API version
        for t, (orig, api) in types.items():  # published by the provider: one level below this type
            if t.startswith(rest + '/') and t.count('/') == rest.count('/') + 1:
                children[orig.split('/')[-1]] = api
        for c in catalog.get(ptype, []):  # not published; use the parent type's API version
            if c.lower() not in {k.lower() for k in children}:
                children[c] = parent_api
        for c, api in children.items():
            if api and not CHILD_SKIP_RE.search(c) and f'{ptype}/{c.lower()}' not in skip_types:
                plan[(ptype, c)] = api
    if not plan:
        return
    by_type = {}
    for r in parents:
        by_type.setdefault(r['type'].lower(), []).append(r)
    say(f'Collecting child resources: {len(plan)} child types across {len({p for p, _ in plan})} resource types...')

    calls = {'n': 0}

    def arm_list(path, api):
        """Items of a child list (up to MAX_CHILDREN), or None if the service refuses it or it isn't a list."""
        out = []
        try:
            # Only throttling is retried: a stopped service answers with a gateway timeout every time.
            for page in client.pages(path, api, max_pages=20, retry=(429,)):
                calls['n'] += 1
                out += page
                if len(out) >= MAX_CHILDREN:
                    break
        except AzureError:  # a refusal is an expected answer here
            calls['n'] += 1
            return out or None
        return out

    def list_children(job):
        parent, child, api = job
        items = arm_list(f"{parent['id']}/{child}", api)
        return job, items

    # Probe each child type on one resource; keep the types the service answers with a list.
    probes = [(by_type[pt][0], c, api) for (pt, c), api in plan.items()]
    rows, working = [], set()
    for (parent, child, api), items in pmap(list_children, probes):
        if items is not None:
            working.add((parent['type'].lower(), child))
            rows += child_rows(parent, child, api, items)
    rest_jobs = [(r, c, plan[(pt, c)]) for (pt, c) in working for r in by_type[pt][1:]]
    if len(rest_jobs) + calls['n'] > CHILD_CALL_BUDGET:
        say(f'   ! {len(rest_jobs)} more calls needed; listing the first {CHILD_CALL_BUDGET - calls["n"]}', file=sys.stderr)
        rest_jobs = rest_jobs[:max(0, CHILD_CALL_BUDGET - calls['n'])]
    for (parent, child, api), items in pmap(list_children, rest_jobs):
        if items:
            rows += child_rows(parent, child, api, items)
    # API Management APIs: their operations are the routes, one level further down.
    apis = [r for r in rows if r['type'].lower() == 'microsoft.apimanagement/service/apis']

    def routes(row):
        ops = arm_list(f"{row['id']}/operations", row['_api']) or []
        return row, ops
    for row, ops in pmap(routes, apis):
        row['operations'] = [{'method': (o.get('properties') or {}).get('method'), 'route': (o.get('properties') or {}).get('urlTemplate'),
                              'name': (o.get('properties') or {}).get('displayName')} for o in ops[:300]]
        row['operationCount'] = len(ops)
    known = {r['id'].lower() for r in parents}  # some children (SQL databases) are listed as resources already
    rows = [r for r in rows if r['id'].lower() not in known]
    for r in rows:
        r.pop('_api', None)
    save(audit / '01-overview' / 'child-resources.json', rows)
    kinds = {}
    for r in rows:
        kinds[r['type'].split('/')[-1]] = kinds.get(r['type'].split('/')[-1], 0) + 1
    say(f"   {calls['n']} calls, {len(working)} child types answered: "
          + (', '.join(f'{n} {k}' for k, n in sorted(kinds.items(), key=lambda kv: -kv[1])) or 'none found'))


def child_rows(parent, child, api, items):
    """Child items as rows: name, type, a few scalar properties (scrubbed), plus richer fields for known types."""
    rows = []
    for item in items[:MAX_CHILDREN]:
        if not isinstance(item, dict) or not item.get('id'):
            continue
        clean, found = scrub_secrets(item)
        props = clean.get('properties') if isinstance(clean.get('properties'), dict) else {}
        if props.get('isCurrent') is False:  # an older revision (API Management)
            continue
        # Scalar properties, how many items each list holds (a pipeline's activities), and the scalar settings in
        # typeProperties (what a linked service or dataset points at).
        summary = {k: v for k, v in props.items() if isinstance(v, (str, int, float, bool)) and v != '' and len(str(v)) <= 200}
        summary.update({k: f'{len(v)}' for k, v in props.items() if isinstance(v, list) and v})
        tp = props.get('typeProperties') if isinstance(props.get('typeProperties'), dict) else {}
        summary.update({k: v for k, v in tp.items() if isinstance(v, (str, int, float, bool)) and v != '' and len(str(v)) <= 200})
        row = {'id': clean['id'], 'name': (props.get('displayName') or clean.get('name') or '').split('/')[-1],
               'type': clean.get('type') or f"{parent['type']}/{child}", 'parentId': parent['id'], 'childType': child,
               'state': props.get('provisioningState') or props.get('state') or props.get('status'),
               'created': ((clean.get('systemData') or {}).get('createdAt') or '')[:10], 'tags': clean.get('tags') or {},
               'properties': dict(list(summary.items())[:14]), '_api': api}
        if found:
            row['_secretsFound'] = found
        t = row['type'].lower()
        if t == 'microsoft.cognitiveservices/accounts/deployments':
            model, sku = props.get('model') or {}, clean.get('sku') or {}
            row.update(model=model.get('name'), modelVersion=model.get('version'), modelFormat=model.get('format'),
                       sku=sku.get('name'), capacity=sku.get('capacity'), contentFilter=props.get('raiPolicyName'),
                       versionUpgrade=props.get('versionUpgradeOption'))
        elif t == 'microsoft.apimanagement/service/apis':
            row.update(apiId=clean.get('name'), path=props.get('path'), protocols=props.get('protocols') or [],
                       serviceUrl=props.get('serviceUrl'), subscriptionRequired=props.get('subscriptionRequired'))
        rows.append(row)
    return rows

# Tags Databricks puts on every Azure usage line, so Cost Management names what ran inside a workspace.
BILLING_TAGS = ('EndpointName', 'RunName')
BILLING_DAYS = 30
GENERATED_RUN = re.compile(r'^predictive optimization|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I)


def cost_query(client, body):
    """Run a Cost Management query. Returns rows as dicts, or None."""
    res = attempt(client.post, f'/subscriptions/{client.subscription_id}/providers/Microsoft.CostManagement/query',
                  '2023-11-01', body, what='cost query')
    if res is None:
        return None
    cols = [c['name'] for c in res['properties']['columns']]
    return [dict(zip(cols, row)) for row in res['properties']['rows']]


def collect_databricks_billing(client, audit):
    say('Collecting Databricks cost by serving endpoint and job (Azure billing tags)...')
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=BILLING_DAYS)
    out = {'from': start.isoformat(), 'to': end.isoformat(), 'currency': None, 'workspaces': {}}
    for tag in BILLING_TAGS:
        rows = cost_query(client, {
            'type': 'ActualCost', 'timeframe': 'Custom',
            'timePeriod': {'from': f'{start}T00:00:00Z', 'to': f'{end}T23:59:59Z'},
            'dataset': {'granularity': 'None', 'aggregation': {'totalCost': {'name': 'Cost', 'function': 'Sum'}},
                        'grouping': [{'type': 'Dimension', 'name': 'ResourceId'}, {'type': 'TagKey', 'name': tag}],
                        'filter': {'dimensions': {'name': 'ResourceType', 'operator': 'In',
                                                  'values': ['microsoft.databricks/workspaces']}}}})
        if rows is None:
            say('   ! Databricks billing data not available (needs Cost Management Reader)', file=sys.stderr)
            return
        for r in rows:
            ws = str(r.get('ResourceId') or '').lower()
            if '/microsoft.databricks/workspaces/' not in ws:
                continue
            out['currency'] = out['currency'] or r.get('Currency')
            entry = out['workspaces'].setdefault(ws, {'total': 0.0})
            if r.get('TagValue') and not GENERATED_RUN.search(r['TagValue']):
                entry.setdefault(tag, {})[r['TagValue']] = round(r['Cost'], 2)
            elif r.get('TagValue'):
                continue  # Databricks' own runs (predictive optimization etc.), named with a GUID
            elif tag == BILLING_TAGS[0]:
                entry['total'] = round(entry['total'] + r['Cost'], 2)
    for entry in out['workspaces'].values():  # 'total' above only has the untagged part; add the tagged costs back
        entry['total'] = round(entry['total'] + sum((entry.get(BILLING_TAGS[0]) or {}).values()), 2)
    # Which Unity Catalog models each endpoint served. Cost Management groups by one tag at a time, so this is
    # one query per endpoint name (filtered on EndpointName, grouped by ModelName).
    for name in sorted({n for w in out['workspaces'].values() for n in (w.get('EndpointName') or {})}):
        rows = cost_query(client, {
            'type': 'ActualCost', 'timeframe': 'Custom',
            'timePeriod': {'from': f'{start}T00:00:00Z', 'to': f'{end}T23:59:59Z'},
            'dataset': {'granularity': 'None', 'aggregation': {'totalCost': {'name': 'Cost', 'function': 'Sum'}},
                        'grouping': [{'type': 'Dimension', 'name': 'ResourceId'}, {'type': 'TagKey', 'name': 'ModelName'}],
                        'filter': {'and': [
                            {'dimensions': {'name': 'ResourceType', 'operator': 'In', 'values': ['microsoft.databricks/workspaces']}},
                            {'tags': {'name': 'EndpointName', 'operator': 'In', 'values': [name]}}]}}})
        for r in rows or []:
            ws = out['workspaces'].get(str(r.get('ResourceId') or '').lower())
            if ws is not None and r.get('TagValue'):
                ws.setdefault('models', {}).setdefault(name, []).append(r['TagValue'])
    save(audit / '09-databricks' / 'billing-tags.json', out)
    counts = {t: sum(len(w.get(t) or {}) for w in out['workspaces'].values()) for t in BILLING_TAGS}
    models = {m for w in out['workspaces'].values() for ms in (w.get('models') or {}).values() for m in ms}
    say(f"   {len(out['workspaces'])} workspaces, {counts['EndpointName']} serving endpoints serving {len(models)} models, "
          f"{counts['RunName']} jobs")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(args) != 1:
        say(__doc__)
        say('Add --databricks-only, --posture-only or --contents-only to refresh just that part of an existing audit.')
        sys.exit(1)
    audit = Path(args[0])
    resources = load(audit / '01-overview' / 'all-resources.json')
    if not resources:
        say(f'No resources in {audit}/01-overview/all-resources.json; run the list commands first.')
        sys.exit(1)
    ids = {r['id'].split('/')[2].lower() for r in resources if r.get('id', '').lower().startswith('/subscriptions/')}
    if len(ids) != 1:
        say(f'{audit} should hold one subscription, found {len(ids)}.')
        sys.exit(1)
    subscription = ids.pop()  # the audit's own, whatever az is currently set to
    client = AzureClient(CliTokens(subscription), subscription)
    try:
        client.tokens.token()
    except AzureError as e:
        say(f'Could not sign in to Azure: {e}', file=sys.stderr)
        sys.exit(1)
    if '--contents-only' in sys.argv:  # model deployments and API routes of an existing audit
        collect_child_resources(client, audit, resources)
        return
    if '--databricks-only' in sys.argv:
        collect_databricks_components(client, audit)
        collect_databricks_billing(client, audit)
        return
    collect_all(client, audit, resources, posture_only='--posture-only' in sys.argv)


def collect_all(client, audit, resources, posture_only=False, progress=lambda step: None, open=urllib.request.urlopen):
    """progress(step) is called before each part, and may raise to stop. open: how Databricks workspaces are reached."""
    progress('Resource details')
    collect_subscriptions(client, audit)
    graph = collect_resource_graph(client, audit)
    progress('Defender for Cloud and Policy')
    collect_defender(client, audit)
    collect_policy(client, audit)
    if posture_only:
        return
    progress('Web and function apps')
    collect_app_config(client, audit, resources)
    progress('Key Vault and API Management')
    collect_key_vaults(client, audit, resources, graph)
    collect_apim_backends(client, audit, resources)
    progress('Child resources')
    collect_child_resources(client, audit, resources)
    progress('Databricks')
    collect_databricks(client, audit, resources, graph)
    collect_databricks_components(client, audit, open)
    collect_databricks_billing(client, audit)
    progress('Databases, monitoring and deployments')
    collect_sql_databases(client, audit, resources)
    collect_app_insights(client, audit, resources, graph)
    collect_diagnostic_settings(client, audit, resources)
    collect_deployments(client, audit)


if __name__ == '__main__':
    main()
