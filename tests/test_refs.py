"""Finding Azure references and secret-looking text, and resolving references to resources."""

from azure_refs import ResourceIndex, find_refs, sanitize_settings, secret_kinds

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
