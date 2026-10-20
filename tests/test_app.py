"""Which resources belong to the app, why, and what the dashboards and app map show for them (fictional data)."""

import json

import app_tags
from tests.conftest import load_script
from tests.fixtures import contoso


def test_selection_is_cleaned_and_compared_loosely():
    sel = app_tags.normalize_selection({'projects': ['Retail'], 'applications': ['ORDERS'], 'tags': []})
    assert sel['projects'] == ['Retail']
    assert app_tags.norm('Orders_API') == app_tags.norm('orders-api')


def test_app_has_its_resources_and_nothing_else(audit, config, app_gen):
    records, _, external, _ = app_gen.app_resources(audit, [], config['application']['select'], None)
    mine = {r['name'] for r in records if not r.get('external')}
    assert {'orders-api-dev', 'orders-api-prod', 'plan-orders-prod', 'stordersprod', 'kv-orders-prod', 'apim-orders-prod'} <= mine
    assert 'payments-db-prod' not in mine and 'legacy-report-tool' not in mine


def test_evidence_explains_each_link(audit, config, app_gen):
    records, *_ = app_gen.app_resources(audit, [], config['application']['select'], None)
    kv = next(r for r in records if r['name'] == 'kv-orders-prod')
    kinds = {e[0] for e in kv['evidence']}
    assert {'tag', 'config', 'identity'} <= kinds  # tagged, a Key Vault reference, and a role for the app's identity


def test_outside_dependencies_are_listed(audit, config, app_gen):
    _, _, external, _ = app_gen.app_resources(audit, [], config['application']['select'], None)
    targets = {e['target'] for e in external}
    assert 'catalog-search.search.windows.net' in targets  # from an app setting
    assert 'vnet-hub' in targets  # VNet peering into another subscription


def test_dashboards_and_map_render(audit, config, app_gen):
    all_gen = load_script('generate-dashboard-generic.py')
    page, resources = all_gen.generate_dashboard_html(audit, config)
    assert '<html' in page.lower() and len(resources) == len(contoso.resources())
    app_page, app_records, map_page = app_gen.generate_app_dashboard(audit, config)
    assert 'Orders' in app_page and 'id="map-data"' in map_page
    assert '<script src=' not in map_page  # Cytoscape is embedded: the map loads nothing from a third party


def test_cross_environment_link_is_flagged(audit, config, app_gen):
    _, records, map_page = app_gen.generate_app_dashboard(audit, config)
    data = json.loads(map_page.split('id="map-data">')[1].split('</script>')[0].replace('<\\/', '</'))
    pairs = {(data['nodes'][c['from']]['name'], data['nodes'][c['to']]['name']) for c in data['cross']}
    assert ('orders-api-dev', 'apim-orders-prod') in pairs  # the dev app calls the production API
    dev = next(r for r in records if r['name'] == 'orders-api-dev')
    assert any(f[1] == 'Cross-environment link with Production' for f in dev['findings'])


def test_changes_since_last_audit(tmp_path, config, app_gen):
    contoso.build(tmp_path, 'audit-20260101_100000')
    extra = contoso._res('rg-orders-prod', 'Microsoft.Storage/storageAccounts', 'stordersarchive', kind='StorageV2')
    later = contoso.build(tmp_path, 'audit-20260108_100000', extra_resources=[extra], weak_tls=True)
    app_gen.generate_app_dashboard(tmp_path / 'audit-20260101_100000', config)  # records the first audit's app
    _, records, _ = app_gen.generate_app_dashboard(later, config)
    archive = next(r for r in records if r['name'] == 'stordersarchive')
    assert archive.get('isNew')
    prod = next(r for r in records if r['name'] == 'stordersprod')
    assert prod.get('newFindings')  # the weaker TLS setting is new since the first audit
