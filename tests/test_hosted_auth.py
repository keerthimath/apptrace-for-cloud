"""Hosted mode's sign-in, against a stand-in for Microsoft's library."""

import re
import threading
import time
import urllib.parse

import pytest
from flask.testing import FlaskClient

import hosted_auth
import hosted_server
from azure_client import ARM, AzureError
from hosted_auth import REQUIRED_ROLE, EntraAuth, Settings, UserTokens
from hosted_jobs import AuditQueue, Job, JobTokens, SignedOut, Stopped
from hosted_azure import FolderFiles, MemorySecrets
from hosted_store import PeopleSettings, ReportStore, Shares
from repo_scan import AZURE_DEVOPS_RESOURCE
from tests.fixtures.contoso import SUB
from tests.test_hosted import ALICE, BOB, TENANT, AzureByToken, Tokens, files

CLIENT = '33333333-3333-3333-3333-333333333333'
MI = '44444444-4444-4444-4444-444444444444'
URL = 'https://apptrace.contoso.example'
POST = {'X-AppTrace': '1'}
DATABRICKS = ['2ff814a6-3304-4ab8-85cb-cd0e6f879c1d/user_impersonation']


def claims(person, **other):
    return {'tid': person.tenant, 'oid': person.id, 'name': person.name, 'preferred_username': person.email, 'roles': [REQUIRED_ROLE], **other}


class Entra:
    """Stands in for MSAL. Each client is one sign-in, as in the real one."""

    def __init__(self):
        self.next, self.clients, self.silent, self.databricks = claims(ALICE), [], True, False

    def client(self, settings):
        entra = self

        class Client:
            def __init__(self):
                self.account, self.removed, self.asked, self.token, self.scopes = None, False, 0, None, None

            def initiate_auth_code_flow(self, scopes, redirect_uri, **kw):
                assert scopes in (['https://management.azure.com/user_impersonation'], DATABRICKS) and redirect_uri == URL + '/signin/callback'
                self.scopes = scopes
                self.state = f'state-{len(entra.clients)}'
                return {'auth_uri': f'https://login.microsoftonline.com/x?state={self.state}&redirect_uri={redirect_uri}', 'state': self.state}

            def acquire_token_by_auth_code_flow(self, flow, answer):
                if answer.get('state') != flow['state']:
                    raise ValueError('state mismatch')
                if 'error' in answer:
                    return answer
                c = entra.next
                self.account, self.token = {'home_account_id': c.get('oid')}, f"token-of-{c.get('oid')}-{c.get('tid')}"
                return {'access_token': self.token, 'id_token_claims': c, 'refresh_token': 'refresh-secret'}

            def get_accounts(self):
                return [self.account] if self.account else []

            def remove_account(self, account):
                self.account, self.removed = None, True

            def acquire_token_silent(self, scopes, account):
                self.asked += 1
                if scopes == DATABRICKS and not entra.databricks:
                    return None
                return {'access_token': self.token, 'expires_in': 3600} if entra.silent and self.account else None
        self.clients.append(Client())
        return self.clients[-1]


@pytest.fixture
def entra():
    return Entra()


@pytest.fixture
def site(entra, tmp_path, monkeypatch):
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('web app')
    monkeypatch.setattr(hosted_server, 'WEB_DIST', dist)
    monkeypatch.setattr(hosted_server.collect_details, 'QUIET', False)
    auth = EntraAuth(Settings(URL, TENANT, CLIENT, MI), entra.client)
    app = hosted_server.create_app(ReportStore(tmp_path / 'reports', FolderFiles(tmp_path / 'kept')), AuditQueue(), auth,
                                   PeopleSettings(FolderFiles(tmp_path / 'kept')), Shares(FolderFiles(tmp_path / 'kept')), MemorySecrets(), AzureByToken(), sweep=False, url=URL)
    app.auth, app.queue, app.root = auth, None, tmp_path / 'reports'
    return app


class Browser(FlaskClient):
    address = URL

    def open(self, *args, **kw):
        return super().open(*args, base_url=self.address, **kw)


def browser(site):
    site.test_client_class = Browser
    return site.test_client()


def start(c, path='/signin'):
    r = c.get(path)
    assert r.status_code == 302
    return urllib.parse.parse_qs(urllib.parse.urlsplit(r.headers['Location']).query)['state'][0]


def sign_in(site, entra, person=ALICE, c=None, path='/signin'):
    c, entra.next = c or browser(site), claims(person)
    r = c.get('/signin/callback', query_string={'code': 'the-code', 'state': start(c, path)})
    assert r.status_code == 302, r.get_data(as_text=True)
    return c


def wait(c):
    for _ in range(500):
        s = c.get('/api/audit/status').get_json()
        if s['state'] not in ('queued', 'running'):
            return s
        time.sleep(.01)
    raise AssertionError(s)


def test_two_people_sign_in_and_audit_as_themselves(site, entra):
    a, b = sign_in(site, entra, ALICE), sign_in(site, entra, BOB)
    for c in (a, b):
        assert c.post('/api/config', json={'subscription': {'name': SUB}}, headers=POST).status_code == 200
        assert wait(c)['state'] == 'finished'
    assert 'kv-orders-prod' in a.get('/api/data/all').get_data(as_text=True)
    assert 'kv-orders-prod' not in b.get('/api/data/all').get_data(as_text=True)
    assert b.get('/api/data/all').get_json()['access']['by'] == BOB.email


def test_the_cookie_holds_nothing_and_is_locked_down(site, entra):
    c = browser(site)
    entra.next = claims(ALICE)
    r = c.get('/signin/callback', query_string={'code': 'x', 'state': start(c)})
    cookie = next(h for h in r.headers.getlist('Set-Cookie') if h.startswith('__Host-apptrace='))
    for part in ('Secure', 'HttpOnly', 'SameSite=Lax', 'Path=/'):
        assert part in cookie
    assert 'Domain' not in cookie
    value = cookie.split('=', 1)[1].split(';')[0]
    assert len(value) >= 43 and not any(t in cookie for t in (ALICE.id, ALICE.email, 'token', 'eyJ'))
    assert value not in repr(site.auth._sessions)


@pytest.mark.parametrize('change', [{'roles': []}, {'roles': None}, {'roles': ['Other']}, {'tid': '22222222-2222-2222-2222-222222222222'},
                                    {'tid': None}, {'oid': None}, {'oid': '../x'}])
def test_people_without_the_role_or_from_elsewhere_are_refused(site, entra, change):
    c, entra.next = browser(site), claims(ALICE, **change)
    r = c.get('/signin/callback', query_string={'code': 'x', 'state': start(c)})
    assert r.status_code == 403
    assert c.get('/api/me').status_code == 401 and not site.auth._sessions
    assert entra.clients[-1].removed  # the tokens it did get are dropped


def test_an_answer_works_once_and_only_in_the_browser_that_asked(site, entra):
    victim, attacker = browser(site), browser(site)
    state = start(attacker)
    assert victim.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 400  # planted sign-in
    start(victim)
    assert victim.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 400
    assert victim.get('/api/me').status_code == 401
    c = browser(site)
    state = start(c)
    assert c.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 302
    assert c.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 400


def test_a_used_sign_in_is_forgotten_by_the_server_too(site, entra):
    """The browser's cookie is cleared as well, but a copy of it must not work either."""
    c, copy = browser(site), browser(site)
    entra.next = claims(ALICE)
    state = start(c)
    value = c.get_cookie('__Host-apptrace-signin', domain='apptrace.contoso.example').value
    copy.set_cookie('__Host-apptrace-signin', value, domain='apptrace.contoso.example')
    assert c.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 302
    assert copy.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 400


def test_a_sign_in_that_took_too_long_is_refused(site, entra, monkeypatch):
    c = browser(site)
    state, now = start(c), time.time()
    monkeypatch.setattr(hosted_auth.time, 'time', lambda: now + 601)
    assert c.get('/signin/callback', query_string={'code': 'x', 'state': state}).status_code == 400


def test_signing_in_always_makes_a_new_session(site, entra):
    c = browser(site)
    c.set_cookie('__Host-apptrace', 'planted', domain='apptrace.contoso.example')
    sign_in(site, entra, ALICE, c)
    planted = browser(site)
    planted.set_cookie('__Host-apptrace', 'planted', domain='apptrace.contoso.example')
    assert planted.get('/api/me').status_code == 401


def test_signing_in_as_someone_else_ends_the_first_session(site, entra):
    c = sign_in(site, entra, ALICE)
    sign_in(site, entra, BOB, c)
    assert c.get('/api/me').get_json()['name'] == BOB.name
    assert len(site.auth._sessions) == 1 and entra.clients[0].removed


def test_sign_out_drops_the_tokens_and_old_cookies_stop_working(site, entra):
    c = sign_in(site, entra)
    old = c.get_cookie('__Host-apptrace', domain='apptrace.contoso.example').value
    tokens = next(iter(site.auth._sessions.values())).tokens
    assert c.get('/logout').headers['Location'] == '/signed-out'
    assert c.get('/signed-out').status_code == 200 and c.get('/api/me').status_code == 401
    other = browser(site)
    other.set_cookie('__Host-apptrace', old, domain='apptrace.contoso.example')
    assert other.get('/api/me').status_code == 401
    assert entra.clients[-1].removed
    with pytest.raises(SignedOut):
        tokens.token()


def test_another_website_cannot_sign_people_out(site, entra):
    c = sign_in(site, entra)
    c.get('/logout', headers={'Sec-Fetch-Site': 'cross-site'})
    assert c.get('/api/me').status_code == 200


@pytest.mark.parametrize('end', ['sign out', 'Entra refuses'])
def test_an_audit_stops_when_its_sign_in_ends(site, entra, monkeypatch, end):
    reached, go_on = threading.Event(), threading.Event()
    real = hosted_server.collect_inventory.collect

    def halfway(*a):
        out = real(*a)
        reached.set()
        go_on.wait(5)
        return out
    monkeypatch.setattr(hosted_server.collect_inventory, 'collect', halfway)
    c = sign_in(site, entra)
    c.post('/api/config', json={'subscription': {'name': SUB}}, headers=POST)
    assert reached.wait(5)
    if end == 'sign out':
        c.get('/logout')
        sign_in(site, entra, ALICE, c)
    else:  # disabled, or access withdrawn: the next renewal fails
        entra.silent = False
        next(iter(site.auth._sessions.values())).tokens._tokens.clear()
    go_on.set()
    status = wait(c)
    assert status['state'] == 'failed' and 'stopped' in status['message'].lower()
    assert not files(site.root)


@pytest.mark.parametrize('seconds', [hosted_auth.IDLE_HOURS * 3600 + 1, hosted_auth.SESSION_HOURS * 3600 + 1])
def test_sessions_end_by_themselves(site, entra, monkeypatch, seconds):
    c, now = sign_in(site, entra), time.time()
    if seconds > hosted_auth.IDLE_HOURS * 3600 + 1:  # in use all along
        next(iter(site.auth._sessions.values())).seen = now + seconds
    monkeypatch.setattr(hosted_auth.time, 'time', lambda: now + seconds)
    assert c.get('/api/me').status_code == 401
    assert entra.clients[-1].removed and not site.auth._sessions


def test_tokens_are_renewed_shortly_before_they_end():
    class Client:
        n = 0

        def acquire_token_silent(self, scopes, account):
            self.n += 1
            return {'access_token': f't{self.n}', 'expires_in': 3600}
    c = Client()
    tokens = UserTokens(c, {})
    assert tokens.token() == tokens.token() == 't1'
    tokens._tokens[ARM] = 't1', time.time() + 200
    assert tokens.token() == 't2'
    with pytest.raises(AzureError):
        tokens.token('https://graph.microsoft.com')


def test_a_lost_sign_in_stops_the_job_for_good():
    tokens, job = Tokens(ALICE), Job(30)
    tokens.token = lambda resource: (_ for _ in ()).throw(SignedOut('You signed out.'))
    with pytest.raises(Stopped):
        JobTokens(tokens, job).token()
    with pytest.raises(Stopped):
        job.check()


def test_errors_from_microsoft_are_explained_without_echoing_them(site, entra, capfd):
    for code, text in (('AADSTS50105', 'list of people'), ('AADSTS65001', 'approved'), ('AADSTS99999', 'AADSTS99999')):
        c = browser(site)
        r = c.get('/signin/callback', query_string={'state': start(c), 'error': 'x', 'error_description': f'{code}: <script>alert(1)</script> alice@contoso.example'})
        page = r.get_data(as_text=True)
        assert r.status_code == 403 and text in page and 'alert(1)' not in page and 'alice@' not in page
    assert 'alice@' not in capfd.readouterr().err


def test_codes_tokens_and_names_stay_out_of_the_log_and_the_disk(site, entra, capfd):
    c = sign_in(site, entra)
    c.post('/api/config', json={'subscription': {'name': SUB}}, headers=POST)
    wait(c)
    c.get('/logout')
    out = ''.join(capfd.readouterr())
    assert f'signed in user={ALICE.id}' in out
    for secret in ('the-code', 'token-of', 'refresh-secret', ALICE.email, ALICE.name):
        assert secret not in out
        assert not [f for f in files(site.root) if secret in f.read_text(errors='replace') and secret not in (ALICE.email, ALICE.name)]


def test_after_signing_in_you_land_where_you_were_going_but_never_elsewhere(site, entra):
    for target, lands in (('/ui/map', '/ui/map'), ('/readme', '/readme'), ('//evil.example', '/'), ('https://evil.example', '/'), ('/logout', '/')):
        c = browser(site)
        entra.next = claims(ALICE)
        state = start(c, '/signin?next=' + urllib.parse.quote(target, safe=''))
        assert c.get('/signin/callback', query_string={'code': 'x', 'state': state}).headers['Location'] == lands


def test_started_sign_ins_cannot_fill_the_memory(site, entra, monkeypatch):
    monkeypatch.setattr(hosted_auth, 'MAX_FLOWS', 5)
    for _ in range(12):
        start(browser(site))
    assert len(site.auth._flows) == 5


def test_only_its_own_address_is_answered(site, entra):
    c = browser(site)
    c.address = 'https://evil.example'
    assert c.get('/signin').status_code == 400 and c.get('/healthz').status_code == 200


def test_pages_only_run_their_own_scripts(site, entra):
    import base64
    import hashlib
    c = sign_in(site, entra)
    for path in ('/', '/readme', '/signed-out'):
        r = c.get(path)
        policy = r.headers['Content-Security-Policy']
        assert "'unsafe-inline'" not in policy.split('script-src')[1].split(';')[0] and "frame-ancestors 'none'" in policy
        for script in re.findall(r'<script>(.*?)</script>', r.get_data(as_text=True), re.S):
            assert base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() in policy, path
        assert r.headers['Strict-Transport-Security']
    theme = re.search(r'<script>(.*?)</script>', (hosted_server.ROOT / 'web' / 'index.html').read_text(), re.S).group(1)
    assert base64.b64encode(hashlib.sha256(theme.encode()).digest()).decode() in policy  # the web app's own inline script


@pytest.mark.parametrize('args', [
    ('http://apptrace.contoso.example', TENANT, CLIENT, MI), ('https://x.example/path', TENANT, CLIENT, MI), ('', TENANT, CLIENT, MI),
    ('http://localhost.evil.example', TENANT, CLIENT, MI), ('https://u@x.example', TENANT, CLIENT, MI),
    (URL, 'common', CLIENT, MI), (URL, 'organizations', CLIENT, MI), (URL, TENANT, '', MI), (URL, TENANT, CLIENT, None)])
def test_unsafe_settings_are_refused(args):
    with pytest.raises(ValueError):
        Settings(*args)


def test_real_msal_clients_are_set_up_without_a_secret(monkeypatch):
    msal = pytest.importorskip('msal')
    made = []
    monkeypatch.setattr(msal, 'PublicClientApplication', lambda *a, **k: made.append(('public', a, k)))
    monkeypatch.setattr(msal, 'ConfidentialClientApplication', lambda *a, **k: made.append(('confidential', a, k)))
    hosted_auth.msal_client(Settings('http://localhost:8000', TENANT, CLIENT))
    hosted_auth.msal_client(Settings(URL, TENANT, CLIENT, MI))
    assert [m[0] for m in made] == ['public', 'confidential']
    assert all(m[2]['authority'].endswith('/' + TENANT) for m in made)
    assert callable(made[1][2]['client_credential']['client_assertion'])


def test_azure_devops_is_a_token_of_its_own_and_optional(site, entra):
    """Someone without Azure DevOps, or where it wasn't approved, stays signed in and can still read Azure."""
    asked = []

    class Client:
        def acquire_token_silent(self, scopes, account):
            asked.append(scopes)
            return {'access_token': 'azure', 'expires_in': 3600} if 'management' in scopes[0] else None
    tokens = UserTokens(Client(), {})
    with pytest.raises(AzureError, match='access token') as e:
        tokens.token(AZURE_DEVOPS_RESOURCE)
    assert not isinstance(e.value, SignedOut) and tokens.token() == 'azure'
    assert asked == [[AZURE_DEVOPS_RESOURCE + '/user_impersonation'], ['https://management.azure.com/user_impersonation']]
    with pytest.raises(AzureError):
        tokens.token('https://vault.azure.net')


def test_an_invitation_survives_signing_in(site, entra):
    c, link = browser(site), '/invite/' + 'x' * 43
    assert c.get(link).headers['Location'] == '/signin?next=' + link
    entra.next = claims(ALICE)
    r = c.get('/signin/callback', query_string={'code': 'x', 'state': start(c, '/signin?next=' + link)})
    assert r.headers['Location'] == link


def answer(c, state, **other):
    r = c.get('/signin/callback', query_string={'code': 'x', 'state': state, **other})
    return r.status_code, r.get_data(as_text=True)


def test_connecting_databricks_keeps_the_sign_in_and_is_remembered(site, entra):
    c = sign_in(site, entra)
    assert c.get('/api/databricks').get_json() == {'connected': False}
    state = start(c, '/connect/databricks')
    assert entra.clients[-1].scopes == DATABRICKS
    entra.databricks = True  # approved
    status, page = answer(c, state)
    assert status == 200 and 'Databricks connected' in page
    assert c.get('/api/databricks').get_json() == {'connected': True} and len(site.auth._sessions) == 1
    assert entra.clients[-1].removed and not entra.clients[0].removed  # only the sign-in's own tokens are kept
    assert answer(c, state)[0] == 400  # works once
    bob = sign_in(site, entra, BOB)
    assert bob.get('/api/databricks').get_json() == {'connected': False}
    assert c.post('/api/databricks/disconnect', json={}, headers=POST).status_code == 200
    assert c.get('/api/databricks').get_json() == {'connected': False}


def test_databricks_is_not_connected_by_anything_else(site, entra):
    c = sign_in(site, entra)
    assert browser(site).get('/connect/databricks').status_code == 302 and len(site.auth._flows) == 0  # not signed in
    assert c.get('/connect/databricks', headers={'Sec-Fetch-Site': 'cross-site'}).headers['Location'] == '/audit'
    state = start(c, '/connect/databricks')
    status, page = answer(c, state, error='x', error_description='AADSTS65004: <b>alice@contoso.example</b>')
    assert status == 403 and 'did not approve' in page and 'alice@' not in page
    state = start(c, '/connect/databricks')
    status, page = answer(c, state, error='x', error_description='AADSTS90094: x')
    assert status == 403 and 'admin' in page
    entra.databricks, entra.next = True, claims(BOB)  # another account was picked at Microsoft
    status, page = answer(c, start(c, '/connect/databricks'))
    assert status == 403 and 'another account' in page and c.get('/api/me').get_json()['name'] == ALICE.name
    entra.next = claims(ALICE)
    state = start(c, '/connect/databricks')
    assert answer(c, 'state-wrong')[0] == 400
    state = start(c, '/connect/databricks')
    sign_in(site, entra, BOB, c)  # someone else signs in, in the same browser, in the meantime
    entra.next = claims(ALICE)
    assert answer(c, state)[0] == 400
    c = sign_in(site, entra)
    state = start(c, '/connect/databricks')
    c.get('/logout')
    assert 'sign-in ended' in answer(c, state)[1]
    entra.databricks = False
    c = sign_in(site, entra)
    assert answer(c, start(c, '/connect/databricks'))[0] == 502  # approved, but no token comes of it
    for who in (c, sign_in(site, entra, BOB)):
        assert who.get('/api/databricks').get_json() == {'connected': False}
