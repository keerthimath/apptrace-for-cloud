#!/usr/bin/env python3
"""
App map: the application's resources as a graph, one environment at a time.

Nodes are the app dashboard's records (resources, Databricks contents, outside dependencies) plus
the Unity Catalog models its serving endpoints serve and its code repositories. Edges come from
app_links (settings, identities, network, logs, code) and from the audit data directly:
Databricks containment, endpoint -> model, role assignments of any linked identity, private
endpoint subnets, VNet peerings, and name-based guesses (drawn dashed).

Each environment is its own view: its resources plus everything one hop away, so shared
resources (a hub VNet, a Databricks workspace) and cross-environment links still show.
Positions are worked out here, in lanes from entry points to network, and drawn in the browser
with Cytoscape.js.
"""

import html
import json
import re
from collections import defaultdict
from pathlib import Path

from azure_refs import ResourceIndex, find_refs
from dashboard_ui import audit_meta, names, page

CYTOSCAPE_JS = (Path(__file__).with_name('vendor') / 'cytoscape.min.js').read_text(encoding='utf-8').replace('</script', '<\\/script')
ENV_ORDER = ['Production', 'Staging', 'Development', 'Test', 'Unclassified']
LANES = ['Entry & code', 'Compute', 'Databricks', 'AI, data & messaging', 'Platform', 'Network', 'Outside this subscription']
LANE_GAP, ROW_GAP, PER_COLUMN = 230, 58, 14
CODE_SUFFIXES = ('func', 'fn', 'api', 'app', 'web', 'auth', 'worker', 'jobs')
GUID_SUFFIX = re.compile(r'-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')  # e.g. an app's alert rules


def _load(audit, rel):
    try:
        return json.loads((Path(audit) / rel).read_text())
    except (OSError, ValueError):
        return None


def lane_of(node):
    t = node['type'].lower()
    if node.get('external'):
        return 'Outside this subscription'
    if t in ('repository', 'confluence page', 'microsoft.network/applicationgateways', 'microsoft.network/frontdoors') \
            or t.startswith(('microsoft.cdn/', 'microsoft.apimanagement/service')):
        return 'Entry & code'
    if t == 'unity catalog model':
        return 'AI, data & messaging'
    if t.startswith('microsoft.databricks/workspaces/'):
        return 'Databricks'
    if t in ('microsoft.web/serverfarms', 'microsoft.web/certificates'):
        return 'Platform'
    if t.startswith(('microsoft.web/', 'microsoft.app/', 'microsoft.containerservice/', 'microsoft.containerinstance/',
                     'microsoft.logic/', 'microsoft.compute/', 'microsoft.databricks/')):
        return 'Compute'
    if t.startswith('microsoft.network/'):
        return 'Network'
    if node['category'] in ('AI & ML', 'Storage & data', 'Messaging', 'Analytics'):
        return 'AI, data & messaging'
    return 'Platform'


def _node(r):
    bad = sum(1 for f in r.get('findings', []) if f[0] == 'bad')
    warn = sum(1 for f in r.get('findings', []) if f[0] == 'warn')
    node = {'id': r['id'].lower(), 'name': r['name'], 'type': r['type'], 'kind': r.get('kind') or r['type'].split('/')[-1],
            'category': r.get('category', ''), 'env': r.get('env') or 'Unclassified', 'rg': r.get('rg', ''),
            'bad': bad, 'warn': warn, 'external': bool(r.get('external')), 'fromBilling': bool(r.get('fromBilling')),
            'link': r.get('link', ''), 'evidence': r.get('evidence', []),
            'config': [c for c in r.get('config', []) if c[0] not in ('Tags',)][:14],
            'findings': [f for f in r.get('findings', []) if f[0] != 'info'][:8], 'openUrl': r.get('openUrl')}
    node['lane'] = lane_of(node)
    return node


MAX_CHILD_NODES = 8  # more children of one type in one resource are summed up on the parent instead of drawn


def build_graph(audit_dir, records, link_edges, get_environment):
    nodes = {r['id'].lower(): _node(r) for r in records}
    edges = {}
    groups = defaultdict(list)  # (parent id, child type) -> child node ids
    for r in records:
        if r.get('source') == 'children':
            groups[(r['id'].lower().rsplit('/', 2)[0], r['type'].lower())].append(r['id'].lower())
    for (pid, _), ids in groups.items():
        if pid in nodes and not nodes[pid]['external']:
            for cid in ids:  # children sit in their parent's lane (a Cosmos DB database next to its account)
                if lane_of(nodes[cid]) != 'Entry & code':
                    nodes[cid]['lane'] = nodes[pid]['lane']
        if len(ids) > MAX_CHILD_NODES and pid in nodes:
            kind = nodes[ids[0]]['kind']
            nodes[pid]['config'].append(['Contains', f'{len(ids)} {kind}s', None])
            for cid in ids:
                del nodes[cid]

    def edge(a, b, kind, label, guess=False):
        a, b = a.lower(), b.lower()
        if a == b or a not in nodes or b not in nodes:
            return
        key = (a, b, kind)
        if key in edges:
            if label and label not in edges[key]['labels']:
                edges[key]['labels'].append(label)
        else:
            edges[key] = {'from': a, 'to': b, 'kind': kind, 'labels': [label] if label else [], 'guess': guess}

    def virtual(nid, name, rtype, env, lane_hint=None):
        if nid not in nodes:
            nodes[nid] = {'id': nid, 'name': name, 'type': rtype, 'kind': rtype, 'category': '', 'env': env, 'rg': '',
                          'bad': 0, 'warn': 0, 'external': False, 'fromBilling': False, 'link': '', 'evidence': [],
                          'config': [], 'findings': [], 'openUrl': None, 'virtual': True}
            nodes[nid]['lane'] = lane_of(nodes[nid])

    # Code repositories and models are nodes of their own.
    doc_pages = {f"doc:{r['pageId']}": r for r in (_load(audit_dir, '12-docs/confluence-scan.json') or {}).get('references', [])}
    for e in link_edges:
        if e['from'].startswith('repo:'):
            virtual(e['from'], e['from'][5:].rstrip('/').rsplit('/', 1)[-1], 'Repository', 'Unclassified')
        elif e['from'].startswith('doc:'):
            page = doc_pages.get(e['from'], {})
            virtual(e['from'], page.get('title') or e['label'] or 'Confluence page', 'Confluence page', 'Unclassified')
            nodes[e['from']]['openUrl'] = page.get('url')
    for e in link_edges:
        if 'connecting in' in (e['label'] or ''):  # a private endpoint elsewhere connects into this resource
            edge(e['to'], e['from'], e['kind'], 'private endpoint')
        else:
            edge(e['from'], e['to'], e['kind'], e['label'])

    for n in list(nodes.values()):
        # Databricks contents and other child resources sit inside their parent.
        if n['type'].lower().startswith('microsoft.databricks/workspaces/') or n['type'].count('/') >= 2:
            edge(n['id'].rsplit('/', 2)[0], n['id'], 'contains', 'contains')
        # Serving endpoint -> the Unity Catalog models it serves.
        for key, value, _ in n['config']:
            if key.startswith('Serves') and value:
                model = value.split(' ')[0]
                if model.startswith('system.ai.'):
                    continue
                mid = f'model:{model.lower()}'
                virtual(mid, model, 'Unity Catalog model', get_environment(model.split('.')[0]))
                edge(n['id'], mid, 'serves', 'serves')

    graph = {r['id'].lower(): r for r in _load(audit_dir, '01-overview/resource-graph.json') or []}
    index = ResourceIndex([{'id': nid, 'name': n['name'], 'type': n['type']} for nid, n in nodes.items()
                           if nid.startswith('/subscriptions/')])

    def resolve(rid):
        hit = index.resolve({'kind': 'resourceId', 'id': (rid or '').lower()})
        return hit['id'] if hit else None

    # Role assignments of every linked resource's managed identity (Reader can see these).
    principals = {}
    for nid in nodes:
        ident = (graph.get(nid) or {}).get('identity') or {}
        if ident.get('principalId'):
            principals[ident['principalId']] = nid
        for uai_id, uai in (ident.get('userAssignedIdentities') or {}).items():
            if uai and uai.get('principalId'):
                principals[uai['principalId']] = uai_id.lower() if uai_id.lower() in nodes else nid
    for ra in _load(audit_dir, '06-security/rbac-assignments.json') or []:
        source = principals.get(ra.get('principalId'))
        target = resolve(ra.get('scope'))
        if source and target:
            edge(source, target, 'identity', ra.get('roleDefinitionName') or 'role')

    for nid, r in graph.items():
        if nid not in nodes:
            continue
        props = r.get('properties') or {}
        t = r.get('type', '').lower()
        if t == 'microsoft.network/privateendpoints':
            vnet = resolve(((props.get('subnet') or {}).get('id') or ''))
            if vnet:
                edge(nid, vnet, 'network', 'in subnet ' + (props.get('subnet') or {}).get('id', '').rsplit('/', 1)[-1])
            for c in (props.get('privateLinkServiceConnections') or []) + (props.get('manualPrivateLinkServiceConnections') or []):
                target = resolve(((c.get('properties') or {}).get('privateLinkServiceId')) or c.get('privateLinkServiceId'))
                if target:
                    edge(nid, target, 'network', 'private endpoint')
        if t == 'microsoft.network/virtualnetworks':
            for peer in props.get('virtualNetworkPeerings') or []:
                remote = ((peer.get('properties') or {}).get('remoteVirtualNetwork') or {}).get('id', '').lower()
                target = resolve(remote) or (remote if remote in nodes else None)
                if target:
                    edge(nid, target, 'network', 'VNet peering')
        if t == 'microsoft.web/sites' and props.get('serverFarmId'):
            plan = resolve(props['serverFarmId'])
            if plan:
                edge(nid, plan, 'hosting', 'runs on')
        for key in ('networkSecurityGroup', 'routeTable'):
            for sn in props.get('subnets') or []:
                target = resolve(((sn.get('properties') or {}).get(key) or {}).get('id'))
                if target:
                    edge(nid, target, 'network', f"subnet {sn.get('name', '')}")

    # Guesses from naming, in the same resource group: 'contosoordersdev' and 'contosoordersdevfunc', an App
    # Insights component named like its app, and the app's alert rules ('contosoordersdev-<guid>').
    compute = [n for n in nodes.values() if n['lane'] == 'Compute' and not n['external']]
    for a in compute:
        for b in nodes.values():
            if a is b or b['rg'] != a['rg'] or len(a['name']) < 6 or b['external']:
                continue
            rest = b['name'].lower()[len(a['name']):] if b['name'].lower().startswith(a['name'].lower()) else None
            same_name = rest == '' and b['type'].lower() != a['type'].lower() and b['lane'] != 'Compute'
            if rest is not None and (same_name or rest.strip('-_') in CODE_SUFFIXES or GUID_SUFFIX.fullmatch(rest)) and not any(
                    {e['from'], e['to']} == {a['id'], b['id']} for e in edges.values()):
                edge(a['id'], b['id'], 'guess', 'same name stem (guess)', guess=True)

    # Hostnames of the web apps in the map, custom domains included.
    hostnames = {}
    for nid, r in graph.items():
        if nid in nodes and r.get('type', '').lower() == 'microsoft.web/sites':
            props = r.get('properties') or {}
            for h in (props.get('hostNames') or []) + (props.get('enabledHostNames') or []) + [props.get('defaultHostName')]:
                if h and not h.endswith('.scm.azurewebsites.net'):
                    hostnames[h.lower()] = nid

    # API Management backends: the APIs it fronts (collected with Reader, see collect_details.collect_apim_backends).
    for b in _load(audit_dir, '02-compute/apim-backends.json') or []:
        source = b['serviceId'].lower()
        if source not in nodes:
            continue
        target = resolve(b.get('resourceId')) if b.get('resourceId') else None
        host = re.sub(r'^https?://', '', (b.get('url') or '').lower()).split('/')[0].split(':')[0]
        target = target or hostnames.get(host)
        if not target:
            for ref in find_refs(b.get('url') or ''):
                hit = index.resolve(ref)
                if hit:
                    target = hit['id']
                    break
        if target and b.get('protocol') == 'caller':
            edge(target, source, 'config', f"calls API {b['name']} (CORS origin)")
        elif target:
            edge(source, target, 'config', f"API backend {b['name']}")

    # An outside-the-subscription edge that duplicates one found directly (e.g. a VNet peering) adds nothing.
    pairs = {frozenset((e['from'], e['to'])) for e in edges.values() if e['kind'] != 'external'}
    for key in [k for k, e in edges.items() if e['kind'] == 'external' and frozenset((e['from'], e['to'])) in pairs]:
        del edges[key]

    edge_list = [{**e, 'label': '; '.join(e['labels'][:3]) + (f' (+{len(e["labels"]) - 3})' if len(e['labels']) > 3 else '')}
                 for e in edges.values()]
    for e in edge_list:
        del e['labels']
    return nodes, edge_list


ENV_RANK = {'Development': 0, 'Test': 1, 'Staging': 2, 'Production': 3}
ENV_SHORT = {'Production': 'PROD', 'Staging': 'STAGE', 'Development': 'DEV', 'Test': 'QA'}


def cross_env_links(nodes, edges):
    """Links between resources of two different known environments (a QA app on a prod API, a prod endpoint
    serving a stage model). These are kept visible so they can be fixed. Naming guesses and containment are left out."""
    out = []
    for i, e in enumerate(edges):
        a, b = nodes[e['from']], nodes[e['to']]
        if e['kind'] in ('guess', 'contains', 'docs') or a['external'] or b['external']:  # outside: environment is only a guess
            continue
        if a['env'] not in ENV_RANK or b['env'] not in ENV_RANK or a['env'] == b['env']:
            continue
        out.append({'edge': i, 'from': e['from'], 'to': e['to'], 'fromEnv': a['env'], 'toEnv': b['env'], 'label': e['label'],
                    'severity': 'bad' if 'Production' in (a['env'], b['env']) else 'warn'})
    return sorted(out, key=lambda x: (x['severity'] != 'bad', nodes[x['from']]['name'].lower()))


def add_cross_env_findings(records, nodes, links):
    """A finding on each resource at either end of a cross-environment link, with the details in its settings."""
    by_id = {r['id'].lower(): r for r in records}
    for link in links:
        for me, other, verb in ((link['from'], link['to'], 'uses'), (link['to'], link['from'], 'is used by')):
            r = by_id.get(me)
            if not r:
                continue
            other_env = nodes[other]['env']
            text = f'Cross-environment link with {other_env}'
            if not any(f[1] == text for f in r['findings']):
                r['findings'].append([link['severity'], text])
            r['config'].append(['Cross-environment', f"{verb} {nodes[other]['name']} ({other_env}): {link['label']}", link['severity']])


def views(nodes, edges):
    """One view per environment: its resources plus everything one hop away."""
    neighbours = defaultdict(set)
    for i, e in enumerate(edges):
        neighbours[e['from']].add((e['to'], i))
        neighbours[e['to']].add((e['from'], i))
    out = {}
    for env in ENV_ORDER:
        own = {nid for nid, n in nodes.items() if n['env'] == env and not n['external'] and n['type'] not in ('Repository', 'Confluence page')}
        if not own:
            continue
        shown, edge_ids = set(own), set()
        for nid in own:
            for other, i in neighbours[nid]:
                shown.add(other)
                edge_ids.add(i)
        # Edges between the extra nodes too (a workspace and its endpoints, two shared VNets).
        edge_ids |= {i for i, e in enumerate(edges) if e['from'] in shown and e['to'] in shown}
        connected = {edges[i][k] for i in edge_ids for k in ('from', 'to')}
        tray = sorted((nid for nid in own if nid not in connected), key=lambda nid: nodes[nid]['name'].lower())
        placed = [nid for nid in shown if nid in connected]
        out[env] = {'own': len(own), 'nodes': placed, 'edges': sorted(edge_ids), 'tray': tray,
                    'positions': layout(placed, [edges[i] for i in edge_ids], nodes)}
    return out


def layout(node_ids, edges, nodes):
    """Lanes left to right; rows ordered to keep connected nodes level (barycentre sweeps)."""
    lanes = defaultdict(list)
    for nid in node_ids:
        lanes[nodes[nid]['lane']].append(nid)
    present = [l for l in LANES if lanes[l]]
    for l in present:
        lanes[l].sort(key=lambda nid: (nodes[nid]['category'], nodes[nid]['kind'], nodes[nid]['name'].lower()))
    adj = defaultdict(set)
    for e in edges:
        adj[e['from']].add(e['to'])
        adj[e['to']].add(e['from'])
    row = {nid: i for l in present for i, nid in enumerate(lanes[l])}
    for _ in range(6):
        for l in present:
            def centre(nid):
                ys = [row[o] for o in adj[nid] if o in row and nodes[o]['lane'] != l]
                return sum(ys) / len(ys) if ys else row[nid]
            lanes[l].sort(key=centre)
            row.update({nid: i for i, nid in enumerate(lanes[l])})
    positions, x = {}, 0
    for l in present:
        columns = (len(lanes[l]) - 1) // PER_COLUMN + 1
        for i, nid in enumerate(lanes[l]):
            col, r = divmod(i, PER_COLUMN)
            positions[nid] = [x + col * (LANE_GAP - 40), r * ROW_GAP]
        x += LANE_GAP + (columns - 1) * (LANE_GAP - 40)
    return positions


EDGE_KINDS = [
    ('config', 'App setting'), ('identity', 'Identity / role'), ('network', 'Network'), ('hosting', 'Hosting'),
    ('logs', 'Logs'), ('contains', 'Contains'), ('serves', 'Serves model'), ('code', 'Code'),
    ('external', 'Outside the subscription'), ('docs', 'Documented'), ('guess', 'Guess (naming)'),
]


def map_data(audit_dir, records, link_edges):
    """What the app map shows: nodes, edges, one view per environment with positions, cross-environment links."""
    from resource_details import get_environment
    nodes, edges = build_graph(audit_dir, records, link_edges, get_environment)
    env_views = views(nodes, edges)
    cross = cross_env_links(nodes, edges)
    for c in cross:
        edges[c['edge']]['cross'] = f"{ENV_SHORT[c['fromEnv']]} → {ENV_SHORT[c['toEnv']]}"
    used = {nid for v in env_views.values() for nid in v['nodes'] + v['tray']}
    return {'nodes': {nid: n for nid, n in nodes.items() if nid in used}, 'edges': edges, 'views': env_views,
            'lanes': LANES, 'edgeKinds': EDGE_KINDS, 'cross': cross, 'envShort': ENV_SHORT}


def generate_app_map(audit_dir, config, records, link_edges, notices='', served=False):
    data = map_data(audit_dir, records, link_edges)
    n = names(config)
    payload = json.dumps(data, separators=(',', ':'), default=str).replace('</', '<\\/')
    body = f'''<main class="wrap map-page">
  <div class="pagehead"><div>
    <div class="eyebrow">App map &middot; {html.escape(n['subscription'])}</div>
    <h1>{html.escape(n['application'])}</h1>
    <div class="meta">{audit_meta(audit_dir)} &middot; one environment at a time, with shared resources and cross-environment links one hop away</div>
  </div></div>
  {notices}
  <div class="map-tools">
    <div class="chips" id="envChips" role="group" aria-label="Environment"></div>
    <div class="map-actions">
      <input type="search" id="mapSearch" placeholder="Find a resource" aria-label="Find a resource">
      <button type="button" class="btn" id="fitBtn">Fit</button>
      <button type="button" class="btn" id="pngBtn">Save as PNG</button>
      <span class="map-export" id="graphExport">Graph:
        <a class="btn" href="app-graph.json" download>JSON</a>
        <a class="btn" href="app-graph.graphml" download>GraphML</a>
        <a class="btn" href="app-graph.mmd" download>Mermaid</a></span>
    </div>
  </div>
  <div class="map-legend" id="legend"></div>
  <div class="map-grid">
    <div class="map-canvas panelbox" id="cy" aria-label="Diagram of the app's resources and how they connect"></div>
    <p class="map-hint">Click a resource to see what it connects to and why it's in the app. Scroll or pinch to zoom, drag to pan.</p>
    <aside class="map-panel panelbox" id="panel" hidden><button type="button" class="map-close" id="panelClose" aria-label="Close">×</button><div id="panelBody"></div></aside>
  </div>
  <section class="panelbox map-tray" id="cross"></section>
  <section class="panelbox map-tray" id="tray"></section>
</main>
<script type="application/json" id="map-data">{payload}</script>'''
    # Cytoscape.js ships with the project (src/vendor, MIT) and is embedded, so the map works offline, straight
    # from disk, and without loading anything from a third party.
    scripts = f'<script>{CYTOSCAPE_JS}</script><script>{MAP_JS}</script>'
    return page(f"App map · {n['application']}", f'<style>{MAP_CSS}</style>' + body, 'map', config, served, scripts), data


MAP_CSS = '''
.map-tools { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; margin: 14px 0 8px; }
.map-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.map-export { display: inline-flex; gap: 6px; align-items: center; font-size: 12.5px; color: var(--faint); }
.map-export a.btn { text-decoration: none; }
.map-actions input { padding: 7px 10px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: var(--ink); font: inherit; font-size: 13px; width: 200px; }
.map-legend { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: var(--muted); margin-bottom: 10px; }
.map-legend i { display: inline-block; width: 22px; height: 0; border-top: 2px solid; vertical-align: middle; margin-right: 6px; }
.map-legend i.dash { border-top-style: dashed; }
.map-grid { position: relative; }
.map-hint { position: absolute; left: 14px; bottom: 8px; margin: 0; font-size: 12px; color: var(--faint); pointer-events: none; }
.map-close { position: absolute; right: 8px; top: 6px; border: 0; background: none; font-size: 20px; line-height: 1; color: var(--muted); cursor: pointer; }
.map-canvas { height: 480px; padding: 0 !important; overflow: hidden; }
.map-panel { position: absolute; top: 10px; right: 10px; width: 320px; box-shadow: 0 6px 24px rgba(0,0,0,.14); overflow: auto; padding: 14px 16px !important; font-size: 13px; }
.map-panel h2 { font-size: 16px; margin: 0 0 2px; overflow-wrap: anywhere; }
.map-panel .sub { color: var(--muted); margin: 0 0 10px; }
.map-panel h3 { font-size: 11.5px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); margin: 14px 0 6px; }
.map-panel dl { display: grid; grid-template-columns: max-content minmax(0,1fr); gap: 4px 10px; margin: 0; }
.map-panel dt { color: var(--muted); } .map-panel dd { margin: 0; overflow-wrap: anywhere; }
.map-panel ul { margin: 0; padding-left: 16px; } .map-panel li { margin: 2px 0; overflow-wrap: anywhere; }
.map-panel a.node-link { color: var(--accent); cursor: pointer; text-decoration: none; }
.xlist { display: grid; gap: 4px; margin-top: 8px; }
.xrow { display: flex; gap: 8px; align-items: baseline; text-align: left; font: inherit; font-size: 13px; padding: 6px 8px; border: 1px solid transparent; border-radius: 6px; background: none; color: var(--ink); cursor: pointer; }
.xrow:hover { border-color: var(--line); background: var(--surface-2); }
.xrow .env { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; } .xrow .why { color: var(--muted); margin-left: 6px; }
.map-tray { margin-top: 14px; padding: 14px 16px !important; }
.map-tray h2 { margin: 0 0 4px; font-size: 11.5px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
.map-tray .items { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.map-tray button { font: inherit; font-size: 12.5px; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--line); background: var(--surface-2); color: var(--ink); cursor: pointer; }
@media (max-width: 900px) { .map-panel { position: static; width: auto; margin-top: 10px; box-shadow: none; } .map-hint { display: none; }  .map-panel { max-height: none; } .map-actions input { width: 140px; } }
'''

MAP_JS = r'''
(() => {
const DATA = JSON.parse(document.getElementById('map-data').textContent);
const N = DATA.nodes, E = DATA.edges;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const envs = Object.keys(DATA.views);
let env = envs.includes('Production') ? 'Production' : envs[0];
try { const saved = localStorage.getItem('ara-map-env'); if (saved && envs.includes(saved)) env = saved; } catch (e) {}
const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const KIND_COLOR = () => ({ config: css('--accent'), identity: '#8b6fd6', network: css('--muted'), hosting: css('--ink'),
  logs: css('--faint'), contains: css('--faint'), serves: '#2f9e8f', code: '#3a8d4f', external: css('--muted'), guess: css('--faint'),
  docs: '#b06fb0' });

function style() {
  const K = KIND_COLOR();
  return [
    { selector: 'node.res', style: { 'shape': 'round-rectangle', 'width': 176, 'height': 40, 'background-color': css('--surface'),
      'border-width': 1.5, 'border-color': css('--line'), 'label': 'data(label)', 'font-size': 11, 'color': css('--ink'),
      'text-wrap': 'wrap', 'text-max-width': 164, 'font-size': 11.5, 'text-valign': 'center', 'text-halign': 'center', 'font-family': css('--sans') } },
    { selector: 'node.res.warn', style: { 'border-color': css('--warn'), 'border-width': 2.5 } },
    { selector: 'node.res.bad', style: { 'border-color': css('--bad'), 'border-width': 2.5 } },
    { selector: 'node.res.external', style: { 'border-style': 'dashed', 'background-color': css('--surface-2') } },
    { selector: 'node.res.virtual', style: { 'shape': 'tag', 'background-color': css('--surface-2') } },
    { selector: 'node.res.other-env', style: { 'background-color': css('--bad-soft') } },
    { selector: 'node.lane', style: { 'shape': 'round-rectangle', 'background-color': css('--surface-2'), 'background-opacity': .55,
      'border-width': 0, 'label': 'data(label)', 'text-valign': 'top', 'text-halign': 'center', 'font-size': 12, 'font-weight': 600,
      'color': css('--muted'), 'padding': 18, 'text-margin-y': -6, 'events': 'no' } },
    { selector: 'edge', style: { 'width': 1.6, 'curve-style': 'bezier', 'target-arrow-shape': 'triangle', 'arrow-scale': .8,
      'line-color': e => K[e.data('kind')] || css('--muted'), 'target-arrow-color': e => K[e.data('kind')] || css('--muted'),
      'opacity': .8, 'font-size': 10, 'color': css('--muted'), 'text-background-color': css('--surface'), 'text-background-opacity': .9,
      'text-background-padding': 2, 'text-rotation': 'autorotate' } },
    { selector: 'edge[kind = "guess"], edge[kind = "external"], edge[kind = "docs"]', style: { 'line-style': 'dashed' } },
    { selector: 'edge[kind = "contains"]', style: { 'target-arrow-shape': 'none', 'width': 1 } },
    { selector: 'edge.cross', style: { 'line-color': css('--bad'), 'target-arrow-color': css('--bad'), 'width': 2.6, 'opacity': 1,
      'line-style': 'solid', 'label': 'data(cross)', 'color': css('--bad'), 'font-weight': 600 } },
    { selector: 'edge.show', style: { 'label': 'data(label)', 'width': 2.4, 'opacity': 1 } },
    { selector: '.faded', style: { 'opacity': .12 } },
    { selector: 'node.res:selected, node.res.hit', style: { 'border-color': css('--accent'), 'border-width': 3 } },
  ];
}

const cy = cytoscape({ container: document.getElementById('cy'), style: style(), wheelSensitivity: .25, minZoom: .15, maxZoom: 2.5,
                       boxSelectionEnabled: false, autoungrabify: false });

function label(n, other) {
  const name = n.name.length > 27 ? n.name.slice(0, 26) + '…' : n.name;
  const kind = (n.kind || '').replace(/^./, c => c.toUpperCase());
  return name + '\n' + (other ? `${DATA.envShort[n.env]} · ${kind}` : kind);
}

function draw() {
  const v = DATA.views[env];
  cy.elements().remove();
  const lanes = [...new Set(v.nodes.map(id => N[id].lane))];
  const els = lanes.map(l => ({ group: 'nodes', data: { id: 'lane:' + l, label: l }, classes: 'lane' }));
  v.nodes.forEach(id => {
    const n = N[id], [x, y] = v.positions[id];
    const other = !n.external && !['Repository', 'Confluence page'].includes(n.type) && n.env !== env && n.env in DATA.envShort;
    const cls = ['res', n.bad ? 'bad' : n.warn ? 'warn' : '', n.external ? 'external' : '', n.virtual ? 'virtual' : '', other ? 'other-env' : ''];
    els.push({ group: 'nodes', data: { id, label: label(n, other), parent: 'lane:' + n.lane }, position: { x, y }, classes: cls.join(' ') });
  });
  v.edges.forEach(i => { const e = E[i]; els.push({ group: 'edges', data: { id: 'e' + i, source: e.from, target: e.to, kind: e.kind, label: e.label, cross: e.cross || '' }, classes: e.cross ? 'cross' : '' }); });
  cy.add(els);
  sizeToGraph();
  renderChips(); renderTray(); renderCross(); clearFocus();
}

// The canvas takes the graph's shape (between a minimum and most of the screen), so a wide, short map isn't
// drawn tiny in a tall box.
function sizeToGraph() {
  const box = document.getElementById('cy'), bb = cy.elements().boundingBox();
  const width = box.clientWidth, scale = Math.min(1, (width - 60) / Math.max(bb.w, 1));
  const height = Math.round(Math.min(window.innerHeight * .78, Math.max(380, bb.h * scale + 70)));
  box.style.height = height + 'px';
  document.getElementById('panel').style.maxHeight = Math.max(height - 20, 360) + 'px';
  cy.resize(); cy.fit(undefined, 30);
}

function renderChips() {
  document.getElementById('envChips').innerHTML = envs.map(e =>
    `<button type="button" class="chip" data-env="${e}" aria-pressed="${e === env}">${e} · ${DATA.views[e].own}</button>`).join('');
}

function renderCross() {
  const all = DATA.cross, here = new Set(DATA.views[env].edges);
  const row = c => `<button type="button" class="xrow" data-cross="${c.edge}"><i class="sev ${c.severity}"></i>
    <span><b>${esc(N[c.from].name)}</b> <span class="env">${esc(c.fromEnv)}</span> → <b>${esc(N[c.to].name)}</b> <span class="env">${esc(c.toEnv)}</span>
    <span class="why">${esc(c.label)}</span></span></button>`;
  document.getElementById('cross').innerHTML = `<h2>Cross-environment links · ${all.length}</h2>`
    + (all.length ? `<p class="hint" style="margin:0;color:var(--faint);font-size:12.5px">Resources of one environment using another's. Drawn in red on the map; click one to find it. ${all.filter(c => here.has(c.edge)).length} in this view.</p>
       <div class="xlist">${all.map(row).join('')}</div>` : '<p class="empty">None: every link stays within its environment.</p>');
}

function renderTray() {
  const t = DATA.views[env].tray;
  document.getElementById('tray').innerHTML = `<h2>Not connected to anything in this view · ${t.length}</h2>`
    + (t.length ? `<p class="hint" style="margin:0;color:var(--faint);font-size:12.5px">In the app by tag or name, but no settings, identity, network or code link was found.</p>
       <div class="items">${t.map(id => `<button type="button" data-node="${esc(id)}">${esc(N[id].name)}</button>`).join('')}</div>`
       : '<p class="empty">Every resource in this environment is connected.</p>');
}

function legend() {
  const K = KIND_COLOR();
  const used = new Set(E.map(e => e.kind));
  document.getElementById('legend').innerHTML = DATA.edgeKinds.filter(([k]) => used.has(k)).map(([k, l]) =>
    `<span><i class="${['guess', 'external', 'docs'].includes(k) ? 'dash' : ''}" style="border-color:${K[k]}"></i>${l}</span>`).join('')
    + `<span><i style="border-color:${css('--bad')};border-top-width:3px"></i>Cross-environment link (to fix)</span>`
    + '<span>Red / amber border: critical / to-review findings</span><span>Pink fill + env badge: another environment</span>';
}

function clearFocus() { cy.elements().removeClass('faded show hit'); document.getElementById('panel').hidden = true; }

function focus(id) {
  const node = cy.getElementById(id);
  clearFocus();
  if (node.nonempty()) {
    const hood = node.closedNeighborhood();
    cy.elements('node.res, edge').not(hood).addClass('faded');
    node.connectedEdges().addClass('show');
  }
  showPanel(id);
}

function showPanel(id) {
  const n = N[id];
  const conns = E.map((e, i) => [e, i]).filter(([e]) => e.from === id || e.to === id);
  const link = oid => `<a class="node-link" data-node="${esc(oid)}">${esc(N[oid] ? N[oid].name : oid)}</a>`;
  const out = conns.filter(([e]) => e.from === id).map(([e]) => `<li>→ ${link(e.to)} <span style="color:var(--muted)">${esc(e.label)}</span></li>`);
  const inn = conns.filter(([e]) => e.to === id).map(([e]) => `<li>← ${link(e.from)} <span style="color:var(--muted)">${esc(e.label)}</span></li>`);
  const rows = [['Type', n.type], ['Environment', n.env], [n.external ? 'Where' : 'Resource group', n.rg]].filter(r => r[1])
    .concat(n.config.filter(c => !['Where'].includes(c[0])).slice(0, 10).map(c => [c[0], c[1]]));
  document.getElementById('panel').hidden = false;
  document.getElementById('panelBody').innerHTML = `<h2>${esc(n.name)}</h2><p class="sub">${esc(n.kind)}${n.lane ? ' · ' + esc(n.lane) : ''}</p>
    ${n.findings.length ? `<h3>Findings</h3><ul>${n.findings.map(f => `<li><i class="sev ${f[0]}"></i> ${esc(f[1])}</li>`).join('')}</ul>` : ''}
    <h3>Connections · ${conns.length}</h3>${conns.length ? `<ul>${out.concat(inn).join('')}</ul>` : '<p class="empty">None found.</p>'}
    ${n.evidence.length ? `<h3>Why it's in the app</h3><ul>${n.evidence.slice(0, 6).map(e => `<li>${esc(e[1])}</li>`).join('')}</ul>` : ''}
    <h3>Details</h3><dl>${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>
    ${n.openUrl ? `<p style="margin-top:12px"><a href="${esc(n.openUrl)}" target="_blank" rel="noopener">Open ↗</a></p>` : ''}`;
}

document.addEventListener('click', ev => {
  const b = ev.target.closest('[data-env]');
  if (b) { env = b.dataset.env; try { localStorage.setItem('ara-map-env', env); } catch (e) {} draw(); return; }
  const x = ev.target.closest('[data-cross]');
  if (x) {
    const c = DATA.cross.find(c => String(c.edge) === x.dataset.cross);
    const target = [c.fromEnv, c.toEnv].find(e => DATA.views[e] && DATA.views[e].edges.includes(c.edge));
    if (target && target !== env) { env = target; draw(); }
    const edge = cy.getElementById('e' + c.edge);
    focus(c.from);
    if (edge.nonempty()) cy.animate({ fit: { eles: edge.connectedNodes(), padding: 120 } }, { duration: 250 });
    return;
  }
  const t = ev.target.closest('[data-node]');
  if (t) { const id = t.dataset.node; const node = cy.getElementById(id);
    if (node.nonempty()) cy.animate({ center: { eles: node }, zoom: Math.max(cy.zoom(), .9) }, { duration: 250 });
    focus(id); }
});
cy.on('tap', 'node.res', ev => focus(ev.target.id()));
cy.on('tap', ev => { if (ev.target === cy) { clearFocus(); } });
cy.on('mouseover', 'edge', ev => ev.target.addClass('show'));
cy.on('mouseout', 'edge', ev => { if (!ev.target.connectedNodes().some(n => n.selected())) ev.target.removeClass('show'); });
document.getElementById('panelClose').onclick = () => { clearFocus(); cy.$(':selected').unselect(); };
document.getElementById('fitBtn').onclick = () => sizeToGraph();
window.addEventListener('resize', () => { clearTimeout(window.__mapResize); window.__mapResize = setTimeout(sizeToGraph, 150); });
document.getElementById('pngBtn').onclick = () => {
  const a = document.createElement('a');
  a.href = cy.png({ full: true, scale: 2, bg: css('--bg') });
  a.download = `app-map-${env.toLowerCase()}.png`; a.click();
};
document.getElementById('mapSearch').addEventListener('input', ev => {
  const q = ev.target.value.trim().toLowerCase();
  cy.nodes('.res').removeClass('hit');
  if (!q) return;
  const hits = cy.nodes('.res').filter(n => N[n.id()].name.toLowerCase().includes(q));
  hits.addClass('hit');
  if (hits.nonempty()) cy.animate({ fit: { eles: hits, padding: 80 } }, { duration: 250 });
});
new MutationObserver(() => { cy.style(style()); legend(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { cy.style(style()); legend(); });
legend(); draw();
})();
'''
