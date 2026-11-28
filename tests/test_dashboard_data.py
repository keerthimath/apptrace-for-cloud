"""Dashboard data for the web app: complete, JSON-ready and free of HTML (fictional data)."""

import json

import dashboard_data as dd
from tests.conftest import load_script
from tests.fixtures import contoso
from tests.test_server import sign_in, web  # noqa: F401  (fixture)


def _all(audit, config):
    data, resources = load_script('generate-dashboard-generic.py').dashboard_data(audit, config)
    return json.loads(dd.dumps(data)), resources


def test_all_resources_data(audit, config):
    data, resources = _all(audit, config)
    assert data['kind'] == 'all' and data['version'] == dd.DATA_VERSION
    assert len(data['list']['resources']) == len(contoso.resources()) + len(contoso.children())
    assert data['header']['subscription'] and data['audit']['folder'] == audit.name
    assert {'category', 'env', 'rg'} == {g['key'] for g in data['list']['groupOptions']}
    assert data['changes'] is None  # first audit: nothing to compare with


def test_app_data_has_list_map_and_why(audit, config, app_gen):
    data, resources, graph = app_gen.app_dashboard_data(audit, config)
    data = json.loads(dd.dumps(data))
    names = {r['name'] for r in data['list']['resources']}
    assert {'orders-api-dev', 'kv-orders-prod'} <= names and 'payments-db-prod' not in names
    assert data['selection']['chain']  # how resources are chosen
    pairs = {(data['map']['nodes'][c['from']]['name'], data['map']['nodes'][c['to']]['name']) for c in data['map']['cross']}
    assert ('orders-api-dev', 'apim-orders-prod') in pairs
    assert data['repos']['state'] in ('none', 'notScanned', 'scanned')
    assert graph['format'] == 'apptrace-app-graph'


def test_changes_are_grouped(tmp_path, config, app_gen):
    contoso.build(tmp_path, 'audit-20260101_100000')
    extra = contoso._res('rg-orders-prod', 'Microsoft.Storage/storageAccounts', 'stordersarchive', kind='StorageV2')
    later = contoso.build(tmp_path, 'audit-20260108_100000', extra_resources=[extra], weak_tls=True)
    app_gen.app_dashboard_data(tmp_path / 'audit-20260101_100000', config)
    data, *_ = app_gen.app_dashboard_data(later, config)
    groups = {g['label']: g['items'] for g in data['changes']['groups']}
    assert any('stordersarchive' in x for x in groups['new resources'])


def test_no_html_in_text(audit, config, app_gen):
    data, *_ = app_gen.app_dashboard_data(audit, config)
    text = dd.dumps({k: v for k, v in data.items() if k not in ('list', 'map')})
    assert '<div' not in text and '<code' not in text and '<a ' not in text


def test_jsonable_handles_python_types():
    from datetime import datetime
    out = dd.jsonable({'t': (1, 2), 's': {'b', 'a'}, 'd': datetime(2026, 1, 2, 3, 4, 5)})
    assert out == {'t': [1, 2], 's': ['a', 'b'], 'd': '2026-01-02T03:04:05'}


def test_data_api_needs_sign_in_and_tells_the_role(web, server_file, audit, config):  # noqa: F811
    load_script('generate-dashboard-generic.py').write_dashboard_data(audit, config)
    assert web.app.test_client().get('/api/data/all').status_code == 401
    owner = sign_in(web, 'owner-pass-123')
    data = owner.get('/api/data/all').get_json()
    assert data['kind'] == 'all' and data['viewer'] == {'role': 'owner', 'exports': True}
    assert owner.get('/api/data/app').get_json()['kind'] == 'app'  # built on first request
    assert owner.get('/api/data/nope').status_code == 404
    _, password = server_file.add_share('Contoso Prod')
    assert sign_in(web, password).get('/api/data/all').get_json()['viewer'] == {'role': 'viewer', 'exports': False}


def test_web_app_is_served_to_signed_in_users(web, tmp_path, monkeypatch):  # noqa: F811
    dist = tmp_path / 'dist'
    (dist / 'assets').mkdir(parents=True)
    (dist / 'index.html').write_text('<div id="root"></div>')
    (dist / 'assets' / 'app.js').write_text('console.log(1)')
    monkeypatch.setattr(web, 'WEB_DIST', dist)
    assert web.app.test_client().get('/ui/all').status_code == 302  # sign-in first
    owner = sign_in(web, 'owner-pass-123')
    for path in ('/ui/', '/ui/all', '/ui/map'):
        assert b'id="root"' in owner.get(path).data  # every page route gets the app
    assert owner.get('/ui/assets/app.js').data == b'console.log(1)'
    assert owner.get('/ui/assets/../../server.json').status_code == 404


def test_web_app_not_built_says_how(web, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web, 'WEB_DIST', tmp_path / 'missing')
    r = sign_in(web, 'owner-pass-123').get('/ui/all')
    assert r.status_code == 503 and b'npm run build' in r.data


def test_graph_api_is_owner_only(web, server_file, audit, config, app_gen):  # noqa: F811
    app_gen.write_app_files(audit, config)
    assert sign_in(web, 'owner-pass-123').get('/api/graph/app-graph.mmd').status_code == 200
    _, password = server_file.add_share('Contoso Prod')
    assert sign_in(web, password).get('/api/graph/app-graph.mmd').status_code == 404
    assert sign_in(web, 'owner-pass-123').get('/api/graph/settings-used.json').status_code == 404


def test_old_page_urls_redirect(web):  # noqa: F811
    owner = sign_in(web, 'owner-pass-123')
    for old, new in (('dashboard.html', '/ui/all'), ('app-dashboard.html', '/ui/app'), ('app-map.html', '/ui/map')):
        r = owner.get(f'/dashboards/{old}')
        assert r.status_code == 301 and r.headers['Location'].endswith(new)
    assert owner.get('/dashboards/settings-used.json').status_code == 404


def test_audit_from_an_older_version_gets_its_data_built(web, audit):  # noqa: F811
    (audit / 'dashboard-data.json').unlink()  # as left by 0.1: HTML pages only
    (audit / 'dashboard.html').write_text('old page')
    data = sign_in(web, 'owner-pass-123').get('/api/data/all').get_json()
    assert data['kind'] == 'all' and (audit / 'dashboard-data.json').exists()
