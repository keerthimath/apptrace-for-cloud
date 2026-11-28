"""The app graph as files other tools can read: JSON, GraphML (Gephi, yEd, Neo4j, NetworkX) and Mermaid.

The files are written next to app-map.html and hold what the map shows: resources, how they connect and why each
one is in the app. Like the map, they hold references and evidence, never secret values.
"""

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime

FORMAT_VERSION = 1
EXPORT_FILES = {  # file name -> media type
    'app-graph.json': 'application/json',
    'app-graph.graphml': 'application/graphml+xml',
    'app-graph.mmd': 'text/plain',
}
NODE_FIELDS = [  # (field, GraphML type)
    ('name', 'string'), ('type', 'string'), ('kind', 'string'), ('category', 'string'), ('env', 'string'),
    ('rg', 'string'), ('lane', 'string'), ('external', 'boolean'), ('fromBilling', 'boolean'), ('virtual', 'boolean'),
    ('bad', 'int'), ('warn', 'int'),
]
EDGE_FIELDS = [('kind', 'string'), ('label', 'string'), ('guess', 'boolean'), ('cross', 'string')]
OUTSIDE = 'Outside this subscription'


def build(data, subscription='', application=''):
    """A plain graph from the app map's data (see app_map.generate_app_map)."""
    nodes = data['nodes']
    out_nodes = []
    for nid in sorted(nodes, key=lambda n: (nodes[n].get('env', ''), nodes[n].get('name', '').lower(), n)):
        n = nodes[nid]
        node = {'id': nid}
        for field, kind in NODE_FIELDS:
            value = n.get(field)
            node[field] = bool(value) if kind == 'boolean' else int(value or 0) if kind == 'int' else str(value or '')
        node['evidence'] = [[str(x) for x in e] if isinstance(e, (list, tuple)) else str(e) for e in n.get('evidence', [])]
        out_nodes.append(node)
    edges = [{'from': e['from'], 'to': e['to'], 'kind': e.get('kind', ''), 'label': e.get('label', ''),
              'guess': bool(e.get('guess')), 'cross': e.get('cross', '')}
             for e in data['edges'] if e['from'] in nodes and e['to'] in nodes]
    return {
        'format': 'apptrace-app-graph', 'version': FORMAT_VERSION, 'generated': datetime.now().isoformat(timespec='seconds'),
        'subscription': subscription, 'application': application,
        'nodes': out_nodes, 'edges': edges,
        'crossEnvironment': [{k: c[k] for k in ('from', 'to', 'fromEnv', 'toEnv', 'label', 'severity')}
                             for c in data.get('cross', []) if c['from'] in nodes and c['to'] in nodes],
    }


def to_json(graph):
    return json.dumps(graph, indent=2, ensure_ascii=False) + '\n'


def to_graphml(graph):
    root = ET.Element('graphml', xmlns='http://graphml.graphdrawing.org/xmlns')
    for scope, fields in (('node', NODE_FIELDS + [('evidence', 'string')]), ('edge', EDGE_FIELDS)):
        for field, kind in fields:
            ET.SubElement(root, 'key', {'id': f'{scope[0]}_{field}', 'for': scope, 'attr.name': field, 'attr.type': kind})
    g = ET.SubElement(root, 'graph', id='app', edgedefault='directed')
    for n in graph['nodes']:
        node = ET.SubElement(g, 'node', id=n['id'])
        for field, kind in NODE_FIELDS:
            ET.SubElement(node, 'data', key=f'n_{field}').text = _graphml_value(n[field], kind)
        evidence = '; '.join(' '.join(e) if isinstance(e, list) else e for e in n['evidence'])
        ET.SubElement(node, 'data', key='n_evidence').text = evidence
    for i, e in enumerate(graph['edges']):
        edge = ET.SubElement(g, 'edge', id=f'e{i}', source=e['from'], target=e['to'])
        for field, kind in EDGE_FIELDS:
            ET.SubElement(edge, 'data', key=f'e_{field}').text = _graphml_value(e[field], kind)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding='unicode') + '\n'


def _graphml_value(value, kind):
    return ('true' if value else 'false') if kind == 'boolean' else str(value)


def to_mermaid(graph, max_label=60):
    """A flowchart with one box per environment; guessed links dotted, cross-environment links red."""
    ids = {n['id']: f'n{i}' for i, n in enumerate(graph['nodes'])}
    groups = {}
    for n in graph['nodes']:
        group = OUTSIDE if n['external'] else n['env'] or 'Unclassified'
        groups.setdefault(group, []).append(n)
    lines = ['flowchart LR']
    if graph.get('application'):
        lines.insert(0, f'%% {_one_line(graph["application"])} ({_one_line(graph.get("subscription", ""))})')
    for gi, (group, members) in enumerate(groups.items()):
        lines.append(f'  subgraph g{gi}["{_mermaid_text(group, max_label)}"]')
        for n in members:
            label = _mermaid_text(n['name'], max_label) + '<br/><small>' + _mermaid_text(n['kind'], max_label) + '</small>'
            lines.append(f'    {ids[n["id"]]}["{label}"]')
        lines.append('  end')
    red = []
    for i, e in enumerate(graph['edges']):
        arrow = '-.->' if e['guess'] or e['kind'] == 'guess' else '-->'
        label = e['cross'] + (': ' if e['cross'] and e['label'] else '') + e['label']
        text = f'|"{_mermaid_text(label, max_label)}"|' if label else ''
        lines.append(f'  {ids[e["from"]]} {arrow}{text} {ids[e["to"]]}')
        if e['cross']:
            red.append(str(i))
    if red:
        lines.append(f'  linkStyle {",".join(red)} stroke:#d32f2f,stroke-width:2px')
    return '\n'.join(lines) + '\n'


def _one_line(text):
    return re.sub(r'\s+', ' ', str(text)).strip()


def _mermaid_text(text, max_len):
    text = _one_line(text)
    if len(text) > max_len:
        text = text[:max_len - 1] + '…'
    return (text.replace('&', '#amp;').replace('"', '#quot;').replace('<', '#lt;').replace('>', '#gt;')
            .replace('|', '#124;'))


def render_all(graph):
    """File name -> text, for every export format."""
    return {'app-graph.json': to_json(graph), 'app-graph.graphml': to_graphml(graph), 'app-graph.mmd': to_mermaid(graph)}
