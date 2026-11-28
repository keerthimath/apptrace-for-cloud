"""The app graph exported for other tools: JSON, GraphML and Mermaid (fictional data)."""

import json
import xml.etree.ElementTree as ET

import graph_export
from tests.test_server import sign_in, web  # noqa: F401  (fixture)

NS = {'g': 'http://graphml.graphdrawing.org/xmlns'}


def _graph(audit, config, app_gen):
    *_, graph = app_gen.generate_app_dashboard(audit, config)
    return graph


def test_json_holds_resources_links_and_why(audit, config, app_gen):
    graph = json.loads(graph_export.to_json(_graph(audit, config, app_gen)))
    assert graph['format'] == 'apptrace-app-graph' and graph['version'] == 1
    by_name = {n['name']: n for n in graph['nodes']}
    assert 'kv-orders-prod' in by_name and by_name['kv-orders-prod']['evidence']  # why it's in the app
    ids = {n['id'] for n in graph['nodes']}
    assert all(e['from'] in ids and e['to'] in ids for e in graph['edges'])
    cross = {(by_id['name'], to['name']) for c in graph['crossEnvironment']
             for by_id, to in [(next(n for n in graph['nodes'] if n['id'] == c['from']),
                                next(n for n in graph['nodes'] if n['id'] == c['to']))]}
    assert ('orders-api-dev', 'apim-orders-prod') in cross
    assert any(e['cross'] for e in graph['edges'])  # the cross-environment edge is marked on the edge too


def test_graphml_is_valid_and_complete(audit, config, app_gen):
    graph = _graph(audit, config, app_gen)
    root = ET.fromstring(graph_export.to_graphml(graph))
    assert len(root.findall('g:graph/g:node', NS)) == len(graph['nodes'])
    assert len(root.findall('g:graph/g:edge', NS)) == len(graph['edges'])
    keys = {k.get('attr.name') for k in root.findall('g:key', NS)}
    assert {'name', 'env', 'evidence', 'kind', 'cross'} <= keys


def test_mermaid_groups_by_environment_and_escapes_labels():
    graph = {'application': 'Orders', 'subscription': 'Contoso', 'edges': [
        {'from': 'a', 'to': 'b', 'kind': 'config', 'label': 'calls "orders" | v2', 'guess': False, 'cross': 'DEV → PROD'},
        {'from': 'b', 'to': 'c', 'kind': 'guess', 'label': '', 'guess': True, 'cross': ''}], 'nodes': [
        {'id': 'a', 'name': 'app <dev>', 'kind': 'sites', 'env': 'Development', 'external': False},
        {'id': 'b', 'name': 'apim', 'kind': 'service', 'env': 'Production', 'external': False},
        {'id': 'c', 'name': 'partner.example', 'kind': 'host', 'env': 'Unclassified', 'external': True}]}
    text = graph_export.to_mermaid(graph)
    assert text.splitlines()[1] == 'flowchart LR'
    assert 'subgraph g0["Development"]' in text and '"Outside this subscription"' in text
    assert '#quot;orders#quot; #124; v2' in text and 'app #lt;dev#gt;' in text  # nothing breaks Mermaid's syntax
    assert 'n1 -.-> n2' in text  # a naming guess is dotted
    assert 'linkStyle 0 stroke:#d32f2f' in text  # the cross-environment link is red


def test_files_are_written_and_removed(audit, config, app_gen):
    app_html, _, map_html, graph = app_gen.generate_app_dashboard(audit, config)
    app_gen.write_app_files(audit, app_html, map_html, graph)
    assert all((audit / name).exists() for name in graph_export.EXPORT_FILES)
    assert 'href="app-graph.json"' in map_html
    app_gen.remove_app_files(audit)
    assert not any((audit / name).exists() for name in app_gen.APP_FILES)


def test_only_the_owner_downloads_the_graph(web, server_file, audit, config, app_gen):  # noqa: F811
    app_html, _, map_html, graph = app_gen.generate_app_dashboard(audit, config)
    app_gen.write_app_files(audit, app_html, map_html, graph)
    owner = sign_in(web, 'owner-pass-123')
    r = owner.get('/dashboards/app-graph.json')
    assert r.status_code == 200 and 'attachment' in r.headers['Content-Disposition']
    assert json.loads(r.get_data(as_text=True))['format'] == 'apptrace-app-graph'
    _, password = server_file.add_share('Contoso Prod')
    viewer = sign_in(web, password)
    assert viewer.get('/dashboards/app-graph.json').status_code == 404  # viewers get no exports
    assert '#graphExport' in viewer.get('/dashboards/app-map.html').get_data(as_text=True)  # and no links to them
