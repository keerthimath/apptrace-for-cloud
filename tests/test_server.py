"""Sign-in, owner and viewer roles, viewer shares and the export lock."""

import copy

import pytest

from tests.conftest import load_script
from tests.fixtures import contoso


@pytest.fixture
def web(server_file, monkeypatch, tmp_path, audit):
    server_file.set_password('owner-pass-123')
    web = load_script('web_server.py')
    web.app.secret_key = server_file.session_secret()
    web.app.config['TESTING'] = True
    monkeypatch.setattr(web, 'audits_by_subscription', lambda: {'Contoso Prod': audit})
    monkeypatch.setattr(web, 'find_latest_audit', lambda: audit)
    # never the developer's own config/config.json: a fresh clone doesn't have one
    monkeypatch.setattr(web, 'load_config', lambda: copy.deepcopy(contoso.CONFIG))
    monkeypatch.setattr(web, 'CONFIG_FILE', tmp_path / 'config.json')
    load_script('generate-dashboard-generic.py').write_dashboard_data(audit, contoso.CONFIG)
    return web


def sign_in(web, password):
    client = web.app.test_client()
    client.post('/login', data={'password': password})
    return client


def test_everything_needs_sign_in(web):
    c = web.app.test_client()
    assert c.get('/').status_code == 302 and '/login' in c.get('/').headers['Location']
    assert c.get('/api/audits').status_code == 401
    assert c.get('/ui/all').status_code == 302


def test_wrong_password_is_refused_and_redirects_are_local(web):
    c = web.app.test_client()
    assert b'Wrong password' in c.post('/login', data={'password': 'nope'}).data
    r = c.post('/login', data={'password': 'owner-pass-123', 'next': '//evil.example'})  # gitleaks:allow (fake test password)
    assert r.headers['Location'] == '/'


def test_viewer_sees_only_the_shared_subscription(web, server_file):
    share, password = server_file.add_share('Contoso Prod')
    assert share['last4'] == password[-4:]
    v = sign_in(web, password)
    assert [a['subscription'] for a in v.get('/api/audits').get_json()['audits']] == ['Contoso Prod']
    assert v.get('/api/config').status_code == 403  # settings are owner-only
    assert v.get('/api/viewers').status_code == 403
    assert v.get('/api/data/all').get_json()['viewer']['exports'] is False  # the web app shows viewers no exports
    assert v.get('/api/offline-copy').status_code == 404


def test_revoking_a_share_signs_its_viewer_out(web, server_file):
    share, password = server_file.add_share('Contoso Prod')
    v = sign_in(web, password)
    assert v.get('/').status_code == 200
    server_file.revoke_share(share['id'])
    assert v.get('/').status_code == 302


def test_owner_manages_shares(web):
    o = sign_in(web, 'owner-pass-123')
    assert o.post('/api/viewers', json={'action': 'share', 'subscription': 'Contoso Prod', 'password': 'wrong'}).status_code == 403
    r = o.post('/api/viewers', json={'action': 'share', 'subscription': 'Contoso Prod', 'password': 'owner-pass-123'}).get_json()  # gitleaks:allow (fake test password)
    assert r['status'] == 'success' and len(r['password']) == 14
    listed = o.get('/api/viewers').get_json()['shares']
    assert listed[0]['last4'] == r['password'][-4:] and 'hash' not in listed[0]


def test_changing_the_owner_password_ends_sessions(web, server_file):
    o = sign_in(web, 'owner-pass-123')
    assert o.get('/').status_code == 200
    server_file.set_password('a-new-password-456')
    assert o.get('/').status_code == 302


def test_tags_of_a_subscription_are_read_live(web, monkeypatch):
    from tests.fixtures.contoso_arm import SUB, FakeOpener, FakeTokens
    access = {}
    monkeypatch.setattr(web, 'CliTokens', lambda sub: FakeTokens())
    monkeypatch.setattr(web, 'AzureClient', lambda tokens: web.collect_inventory.AzureClient(tokens, SUB, FakeOpener(**access)))
    owner = sign_in(web, 'owner-pass-123')
    ask = {'password': 'owner-pass-123', 'subscription': 'Contoso Prod'}
    assert owner.post('/api/tags', json={**ask, 'password': 'wrong'}).status_code == 403
    answer = owner.post('/api/tags', json=ask)
    assert answer.status_code == 200 and 'retail' in answer.get_data(as_text=True)
    access['denied'] = ['/resources']
    refused = owner.post('/api/tags', json={**ask, 'subscription': 'Another'})
    assert refused.status_code == 502 and 'permission denied' in refused.get_json()['message']
