"""The Azure client: read-only by construction, careful with tokens. And an audit collected through it, on a fictional
Azure (fixtures/contoso_arm.py), for accounts with full and with partial access."""

import io
import json
import time
import urllib.error
import urllib.request
from email.message import Message

import pytest

import azure_client
import collect_details
import collect_inventory
from azure_client import AzureClient, AzureError, CliTokens, NotReadOnly, flatten
from azure_refs import scrub_secrets
from tests.conftest import load_script
from tests.fixtures.contoso import CONFIG, SUB
from tests.fixtures.contoso_arm import SECRET, FakeOpener, FakeTokens

SITE = f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/app'


def client(opener=None, tokens=None, sleep=None):
    return AzureClient(tokens or FakeTokens(), SUB, opener or FakeOpener(), sleep=sleep or (lambda s: None))


class Scripted:
    """An opener that answers with the given (status, headers, body) in turn."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def open(self, request, timeout=None):
        self.requests.append(request)
        status, headers, body = self.answers.pop(0)
        message = Message()
        for k, v in headers.items():
            message[k] = v
        if status >= 300:
            raise urllib.error.HTTPError(request.full_url, status, 'x', message, io.BytesIO(body.encode()))
        return io.BytesIO(body.encode())


def collect(tmp_path, **access):
    audit = tmp_path / 'audit-20260101_100000'
    opener = FakeOpener(**access)
    c = client(opener)
    log = collect_inventory.Log(audit)
    log('Subscription: Contoso Prod')
    resources = collect_inventory.collect(c, audit, log)
    collect_details.collect_all(c, audit, resources)
    return audit, opener


def read(audit, rel):
    return json.loads((audit / rel).read_text())


def everything_written(audit):
    return '\n'.join(p.read_text() for p in audit.rglob('*') if p.is_file())


# ---------------------------------------------------------------- read-only

@pytest.mark.parametrize('method,path', [
    ('PUT', SITE), ('PATCH', SITE), ('DELETE', SITE),
    ('POST', f'{SITE}/restart'), ('POST', f'{SITE}/config/publishingcredentials/list'),
    ('POST', f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/st/listKeys'),
    ('POST', f'{SITE}/config/appsettings/list/../../../restart'),
    ('POST', f'{SITE}/restart?x=/config/appsettings/list'),
    ('POST', f'{SITE}/restart%2Fconfig/appsettings/list'),
])
def test_calls_that_could_change_something_are_never_sent(method, path):
    opener, tokens = FakeOpener(), FakeTokens()
    tokens.token = lambda resource=None: pytest.fail('a token was fetched for a refused call')
    with pytest.raises(NotReadOnly):
        c = client(opener, tokens)
        c._send(method, c._url(path, '2023-12-01'), {})
    assert not opener.calls


@pytest.mark.parametrize('url', [
    'https://evil.example/subscriptions', 'http://management.azure.com/subscriptions',
    'https://management.azure.com.evil.example/', 'https://management.azure.com@evil.example/',
    f'{SITE}/%2e%2e/other', 'https://management.azure.com:8443/subscriptions',
])
def test_the_token_only_goes_to_the_management_api(url):
    opener = FakeOpener()
    with pytest.raises(NotReadOnly):
        client(opener).get(url)
    assert not opener.calls


def test_a_next_link_to_another_host_is_refused():
    opener = Scripted((200, {}, json.dumps({'value': [1], 'nextLink': 'https://evil.example/page2'})))
    with pytest.raises(NotReadOnly):
        client(opener).list('/subscriptions', '2022-12-01')
    assert len(opener.requests) == 1


def test_redirects_are_not_followed():
    assert azure_client._NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://evil.example') is None
    with pytest.raises(AzureError):
        client(Scripted((302, {'Location': 'https://evil.example'}, ''))).get('/subscriptions', '2022-12-01')


# ---------------------------------------------------------------- behaviour

def test_pages_are_followed_and_throttling_is_waited_out():
    waits = []
    opener = Scripted((429, {'Retry-After': '7'}, ''),
                      (200, {}, json.dumps({'value': [1], 'nextLink': 'https://management.azure.com/subscriptions?page=2'})),
                      (503, {}, ''), (200, {}, json.dumps({'value': [2]})))
    assert client(opener, sleep=waits.append).list('/subscriptions', '2022-12-01') == [1, 2]
    assert waits == [7, 2]


def test_child_lists_stop_early_and_do_not_retry_a_stopped_service():
    page = (200, {}, json.dumps({'value': [], 'nextLink': 'https://management.azure.com/subscriptions?more'}))
    opener = Scripted(*[page] * 5)
    assert len(list(client(opener).pages('/subscriptions', '2022-12-01', max_pages=3))) == 3 == len(opener.requests)
    opener = Scripted((504, {}, ''), page)
    with pytest.raises(AzureError):
        list(client(opener).pages('/subscriptions', '2022-12-01', retry=(429,)))
    assert len(opener.requests) == 1


def test_cost_management_names_its_own_wait():
    headers = {'x-ms-ratelimit-microsoft.costmanagement-entity-retry-after': '30'}
    assert AzureClient._wait(headers, 0) == 30 and AzureClient._wait({'Retry-After': '9999'}, 0) == 120


def test_errors_name_the_missing_permission_and_never_the_token():
    body = json.dumps({'error': {'code': 'AuthorizationFailed', 'message':
                                 "The client 'x' does not have authorization to perform action 'Microsoft.Web/sites/read' over scope"}})
    with pytest.raises(AzureError) as e:
        client(Scripted((403, {}, body)), FakeTokens('SECRET-TOKEN')).get('/subscriptions', '2022-12-01')
    assert e.value.denied == 'Microsoft.Web/sites/read' and e.value.status == 403
    assert 'SECRET-TOKEN' not in str(e.value) + repr(e.value)


def test_cli_tokens_are_cached_renewed_and_tied_to_one_subscription(monkeypatch):
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        life = 3600 if len(commands) == 1 else 7200

        class Out:
            returncode, stderr = 0, ''
            stdout = json.dumps({'accessToken': f'token-{len(commands)}', 'expires_on': time.time() + life, 'subscription': SUB})
        return Out
    monkeypatch.setattr(azure_client.subprocess, 'run', run)
    tokens = CliTokens('Contoso Prod')
    assert tokens.token() == tokens.token() == 'token-1' and tokens.subscription_id == SUB
    assert commands[0][-2:] == ['--subscription', 'Contoso Prod']
    now = time.time()
    monkeypatch.setattr(azure_client.time, 'time', lambda: now + 3400)  # under five minutes left
    assert tokens.token() == 'token-2'


def test_flatten_moves_properties_up_at_every_depth():
    assert flatten({'name': 'n', 'properties': {'name': 'other', 'a': 1, 'rules': [{'id': 'r', 'properties': {'b': 2}}]}}) == \
        {'name': 'n', 'a': 1, 'rules': [{'id': 'r', 'b': 2}]}


# ---------------------------------------------------------------- an audit through the client

def findings(audit):
    data, _ = load_script('generate-dashboard-generic.py').dashboard_data(audit, CONFIG)
    return {r['name']: {f[1] for f in r['findings']} for r in data['list']['resources']}


def test_every_built_in_check_gets_its_field(tmp_path):
    """Each check reads a field the API nests or names differently; a missed one would be a wrong or missing finding."""
    audit, _ = collect(tmp_path)
    found = findings(audit)
    assert {'HTTP traffic allowed', 'TLS below 1.2 allowed', 'Anonymous blob access allowed', 'Shared key access enabled',
            'Public network access enabled'} <= found['stordersdev']
    assert not {'HTTP traffic allowed', 'TLS below 1.2 allowed', 'Anonymous blob access allowed',
                'Shared key access enabled'} & found['stordersprod']
    assert 'SQL logins allowed' not in found['sql-orders-prod']
    assert 'Plan hosts no apps' in found['plan-orders-dev'] and 'Plan hosts no apps' not in found['plan-orders-prod']
    assert 'App is not running' in found['orders-func-prod'] and 'App is not running' not in found['orders-api-prod']
    assert {'FTP allowed without TLS', 'Secrets stored in plain app settings'} <= found['orders-api-prod']
    assert {'HTTP traffic allowed', 'TLS below 1.2 allowed', 'Remote debugging enabled'} <= found['orders-api-dev']
    assert 'Inbound rule open to the internet' in found['nsg-orders'] and 'Not attached to anything' not in found['nsg-orders']
    assert 'Private endpoint not approved' in found['pe-kv-orders'] and 'Purge protection off' in found['kv-orders-prod']
    assert 'API key auth enabled' in found['ai-orders-prod']
    assert 'Public IP not attached' in found['pip-orders']  # an unattached IP used to stop the audit
    assert 'Clusters use public IPs' not in found['dbw-orders-prod']
    assert {'Public network access enabled', 'Local auth enabled', 'TLS below 1.2 allowed'} <= found['payments-db-prod']
    assert {'TLS below 1.2 allowed', 'Local auth enabled'} <= found['sb-orders-prod'] and not found['eh-orders-prod'] - {'No tags'}
    assert 'Policy: Use TLS 1.2' in found['stordersprod'] and 'Defender: Enable purge protection' in found['kv-orders-prod']


def test_the_app_is_traced_from_collected_data(tmp_path, app_gen):
    audit, _ = collect(tmp_path)
    data, *_ = app_gen.app_dashboard_data(audit, CONFIG)
    why = {r['name']: ' | '.join(e[1] for e in r['evidence']) for r in data['list']['resources']}
    assert 'app setting DB_PASSWORD (Key Vault reference)' in why['kv-orders-prod']
    assert 'system identity has Key Vault Secrets User' in why['kv-orders-prod'] and 'access policy (secrets get)' in why['kv-orders-prod']
    assert 'has Storage Blob Data Reader' in why['stordersprod'] and 'connection string Main' in why['sql-orders-prod']
    assert 'Receives orders-api-prod logs' in why['log-orders-prod'] and 'Private endpoint for kv-orders-prod' in why['pe-kv-orders']
    assert 'integrates with subnet apps' in why['vnet-orders-prod'] and 'orders-1 (2026-01-02)' in why['stordersprod']
    assert 'payments-db-prod' not in why


def test_only_reads_are_sent_and_nothing_secret_is_written(tmp_path):
    audit, opener = collect(tmp_path)
    assert {m for m, _, _ in opener.calls} == {'GET', 'POST'}
    assert all(u.startswith('https://management.azure.com/') for _, u, _ in opener.calls)
    text = everything_written(audit)
    assert SECRET not in text and 'test-token' not in text and '12345678-1234-1234-1234-123456789012' not in text
    assert 'Secret in the resource definition' in findings(audit)['aci-orders-job']


def test_named_values_that_hold_secrets_are_removed():
    clean, found = scrub_secrets({'env': [
        {'name': 'DB_PASSWORD', 'value': 'Tr0ub4dor&3xyz'}, {'name': 'TOKEN_URL', 'value': 'https://login.example/token'},
        {'name': 'API_KEY', 'value': "[parameters('key')]"}, {'name': 'LOG_LEVEL', 'value': 'information'}]})
    assert [e.get('value') for e in clean['env']] == [None, 'https://login.example/token', "[parameters('key')]", 'information']
    assert found == [{'path': 'env[0].DB_PASSWORD', 'kind': 'secret in a named value'}]


def test_reader_on_one_resource_group_sees_only_that_group(tmp_path, app_gen):
    audit, _ = collect(tmp_path, group_only='rg-orders-dev')
    assert {r['resourceGroup'] for r in read(audit, '01-overview/all-resources.json')} == {'rg-orders-dev'}
    assert [g['name'] for g in read(audit, '01-overview/resource-groups.json')] == ['rg-orders-dev']
    # Lists over the whole subscription are refused, so their details come from Resource Graph.
    assert 'HTTP traffic allowed' in findings(audit)['stordersdev']
    data, *_ = app_gen.app_dashboard_data(audit, CONFIG)
    assert {r['name'] for r in data['list']['resources']} == {'orders-api-dev', 'plan-orders-dev', 'stordersdev'}
    text = everything_written(audit)
    for name in ('kv-orders-prod', 'sql-orders-prod', 'payments-db-prod', 'legacy-report-tool', 'rg-shared'):
        assert name not in text, name


def test_missing_access_is_reported_not_fatal(tmp_path, app_gen):
    audit, _ = collect(tmp_path, denied=['config/appsettings/list', 'roleAssignments',
                                         'PolicyInsights', 'CostManagement'])
    prod = next(a for a in read(audit, '02-compute/app-config.json') if a['name'] == 'orders-api-prod')
    assert prod['settings'] is None and prod['deniedActions'] and prod['connectionStrings']
    assert read(audit, '06-security/rbac-assignments.json') == [] and not (audit / '07-monitoring/policy.json').exists()
    assert 'role assignments' in (audit / '10-reports' / 'AUDIT_SUMMARY.txt').read_text()
    data, *_ = app_gen.app_dashboard_data(audit, CONFIG)
    assert data['accessGaps']


def test_no_access_at_all_stops_the_audit(tmp_path):
    with pytest.raises(AzureError):
        collect(tmp_path, denied=['/resources'])
