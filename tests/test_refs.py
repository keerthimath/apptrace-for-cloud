"""Finding Azure references and secret-looking text, and resolving references to resources."""

import time

import confluence_scan
import repo_scan
from azure_refs import NameMatcher, ResourceIndex, find_refs, sanitize_settings, secret_kinds

SUB = '00000000-0000-0000-0000-000000000000'


def kinds(text):
    return {r['kind'] for r in find_refs(text)}


def test_finds_hostnames_keyvault_refs_ids_and_endpoints():
    text = ('https://stordersprod.blob.core.windows.net/x @Microsoft.KeyVault(SecretUri=https://kv-orders.vault.azure.net/secrets/db) '
            f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/orders-api '
            'https://adb-1.1.azuredatabricks.net/serving-endpoints/orders_model/invocations')
    assert {'host', 'keyvault', 'resourceId', 'servingEndpoint'} <= kinds(text)


def test_secret_kinds_flag_values_not_placeholders():
    assert secret_kinds('Server=x;Password=Sup3rS3cret;') == ['password in a connection string']
    assert secret_kinds('AccountKey=' + 'A' * 60 + '==') == ['storage account key']
    assert secret_kinds('Password={password}') == []
    assert secret_kinds('Password=$(DB_PASSWORD)') == []
    assert secret_kinds('just some text') == []


def test_sanitized_settings_keep_references_not_values():
    out = sanitize_settings([{'name': 'STORAGE', 'value': 'DefaultEndpointsProtocol=https;AccountName=stordersprod;AccountKey=abc'}])
    assert out[0]['name'] == 'STORAGE'
    assert 'value' not in out[0]
    assert out[0]['plainSecret'] is True
    assert any(r.get('name') == 'stordersprod' for r in out[0]['refs'])


def test_child_ids_resolve_to_their_parent_resource():
    vnet = f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet-a'
    index = ResourceIndex([{'id': vnet, 'name': 'vnet-a', 'type': 'Microsoft.Network/virtualNetworks'}])
    child = vnet.lower() + '/subnets/app/delegations/microsoft.web/serverfarms'  # an odd number of path segments
    assert index.resolve({'kind': 'resourceId', 'id': child})['name'] == 'vnet-a'


def test_secrets_in_resource_definitions_are_removed_and_reported():
    from azure_refs import scrub_secrets
    token = 'dapi' + '0123456789abcdef' * 2  # built at runtime so the test file holds no token-shaped text
    record = {'properties': {'definition': {'actions': {'Call_job': {'inputs': {
        'headers': {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        'body': {'note': f'token is {token}'}}}}},
        'parameters': {'apiKey': "@parameters('databricksKey')"}}}
    clean, found = scrub_secrets(record)
    flat = str(clean)
    assert token not in flat and "parameters('databricksKey')" not in flat
    assert {f['kind'] for f in found} == {'Databricks token'}
    assert {f['path'] for f in found} == {'properties.definition.actions.Call_job.inputs.headers.Authorization',
                                          'properties.definition.actions.Call_job.inputs.body.note'}
    assert clean['properties']['definition']['actions']['Call_job']['inputs']['headers'] == {'Content-Type': 'application/json'}


def test_parameter_references_are_not_reported_as_secrets():
    from azure_refs import scrub_secrets
    _, found = scrub_secrets({'headers': {'Authorization': "@{parameters('token')}"}, 'apiKey': "[parameters('key')]"})
    assert found == []


def test_named_values_that_hold_secrets_are_removed():
    from azure_refs import scrub_secrets
    clean, found = scrub_secrets({'env': [
        {'name': 'DB_PASSWORD', 'value': 'Tr0ub4dor&3xyz'}, {'name': 'TOKEN_URL', 'value': 'https://login.example/token'},
        {'name': 'API_KEY', 'value': "[parameters('key')]"}, {'name': 'LOG_LEVEL', 'value': 'information'}]})
    assert [e.get('value') for e in clean['env']] == [None, 'https://login.example/token', "[parameters('key')]", 'information']
    assert found == [{'path': 'env[0].DB_PASSWORD', 'kind': 'secret in a named value'}]


def test_unattached_public_ip_and_plan_spelling():
    from resource_details import describe
    _, findings = describe('Microsoft.Network/publicIPAddresses', {'ipAddress': '203.0.113.20'})
    assert findings == [['warn', 'Public IP not attached']]
    nic = '/subscriptions/0/resourceGroups/rg/providers/Microsoft.Network/networkInterfaces/nic-1/ipConfigurations/ip'
    config, findings = describe('Microsoft.Network/publicIPAddresses', {'ipConfiguration': {'id': nic}})
    assert ['Attached to', 'nic-1', None] in config and not findings
    for spelling in ('Microsoft.Web/serverFarms', 'Microsoft.Web/serverfarms'):
        assert ['warn', 'Plan hosts no apps'] in describe(spelling, {'numberOfSites': 0})[1]


def test_yes_no_settings_are_not_secrets():
    from azure_refs import scrub_secrets
    clean, found = scrub_secrets({'enableRbacAuthorization': False, 'authorization': 'Basic abcdefghijklmnopqrstuvwxyz', 'token': 12345})
    assert clean == {'enableRbacAuthorization': False} and len(found) == 1


def test_generic_checks_read_both_layouts_and_every_tls_spelling():
    from resource_details import describe_generic
    values = {'publicNetworkAccess': 'Enabled', 'disableLocalAuth': False}
    flat, nested = describe_generic({'id': 'x', **values}), describe_generic({'id': 'x', 'properties': values})
    assert flat == nested and [f[1] for f in flat[1]] == ['Public network access enabled', 'Local auth enabled']
    for tls, weak in (('Tls', True), ('Tls11', True), ('TLS1_0', True), ('1.0', True), ('1.1', True),
                      ('Tls12', False), ('TLS1_2', False), ('1.2', False), ('1.3', False)):
        assert bool(describe_generic({'minimumTlsVersion': tls})[1]) is weak, tls


def test_odd_text_is_read_quickly_and_completely():
    """None of these may take long: in hosted mode, one person's page or file would stop the server for everyone."""
    start = time.time()
    for text in ('a.' * 150_000, 'a-' * 150_000, '<' * 300_000, 'https://' * 40_000, 'adb-1.' * 50_000, '/subscriptions/' * 20_000, 'a' * 300_000,
                 '@Microsoft.KeyVault(' * 15_000, 'AccountName=' * 25_000, '\n' * 300_000, 'resource ' * 30_000, '"type"' + ' ' * 300_000, '-' * 300_000):
        find_refs(text)
        confluence_scan.analyse(text, NameMatcher([]), [])
        confluence_scan.page_text(text)
        for pattern in repo_scan.IAC_TYPE_RES:
            pattern.findall(text)
    assert time.time() - start < 15
    hosts = [f'storders{i}.blob.core.windows.net' for i in range(400)]
    for gap in (' ', ',', '","', ' ' * 37):
        assert {r['host'] for r in find_refs(gap.join(hosts)) if r['kind'] == 'host'} == set(hosts)
    rid = f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/orders-api'
    for before in range(1500, 2000, 7):  # wherever the text is cut
        assert [r['id'] for r in find_refs('x' * before + ' ' + rid + ' ' + 'y' * 900) if r['kind'] == 'resourceId'] == [rid.lower()]
