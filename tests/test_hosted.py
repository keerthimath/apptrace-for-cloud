"""Hosted mode: two people sign in to the same server, and neither can reach what belongs to the other."""

import io
import json
import re
import threading
import time
import zipfile

import pytest

import hosted_server
from azure_client import ARM, AzureClient, AzureError, NotReadOnly
from hosted_jobs import AuditQueue, Busy, Job, JobTokens, Stopped
from hosted_azure import FolderFiles, MemorySecrets
from hosted_store import DAYS, KEEP_PER_PERSON, PeopleSettings, Person, ReportStore, Shares
from tests.fixtures.contoso import SUB
from tests.fixtures.contoso_arm import SECRET, FakeOpener

TENANT = '11111111-1111-1111-1111-111111111111'
ALICE = Person(TENANT, 'aaaaaaaa-0000-0000-0000-000000000001', 'Alice Able', 'alice@contoso.example')  # Reader on all of it
BOB = Person(TENANT, 'bbbbbbbb-0000-0000-0000-000000000002', 'Bob Baker', 'bob@contoso.example')      # one resource group
OTHER_TENANT = Person('22222222-2222-2222-2222-222222222222', ALICE.id, 'Not Alice', 'alice@fabrikam.example')
OUTSIDE_BOB = ('kv-orders-prod', 'sql-orders-prod', 'payments-db-prod', 'legacy-report-tool', 'rg-shared', 'rg-orders-prod')
JSON = {'X-AppTrace': '1'}


class Tokens:
    def __init__(self, person):
        self.value, self.signed_out = f'token-of-{person.id}-{person.tenant}', False

    def token(self, resource=ARM):
        if self.signed_out:
            raise AzureError('Signed out.')
        return self.value


class Auth:
    """Stands in for the Entra sign-in: the test client says who it is in a header."""
    open_paths = ('/signin',)

    def __init__(self, *people):
        self.people = {p.id + p.tenant: (p, Tokens(p)) for p in people}

    def _me(self):
        from flask import request
        return self.people.get(request.headers.get('X-Test-Person'), (None, None))

    def person(self):
        return self._me()[0]

    def tokens(self):
        return self._me()[1]

    def register(self, app):
        app.add_url_rule('/signin', 'signin', lambda: 'sign in here')


class AzureByToken:
    """The fictional Azure, answering each token with what its owner may see."""

    def __init__(self):
        self.by_token = {Tokens(ALICE).value: FakeOpener(), Tokens(BOB).value: FakeOpener(group_only='rg-orders-dev'),
                         Tokens(OTHER_TENANT).value: FakeOpener(denied=['/subscriptions'])}
        self.gate = threading.Event()
        self.gate.set()

    def open(self, request, timeout=None):
        self.gate.wait(10)
        return self.by_token[request.headers['Authorization'].removeprefix('Bearer ')].open(request, timeout)

    def calls(self, person):
        return self.by_token[Tokens(person).value].calls


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


def settings(application=None, **other):
    """What the settings form sends."""
    return {'subscription': {'name': SUB}, 'application': application or {}, **other}


class Site:
    def __init__(self, root):
        self.clock, self.azure, self.auth = Clock(), AzureByToken(), Auth(ALICE, BOB, OTHER_TENANT)
        self.root, self.queue = root, AuditQueue()
        self.files, self.secrets = FolderFiles(root.parent / 'kept'), MemorySecrets()
        self.start()

    def start(self, **options):
        """Also a restart: nothing but the kept files and the secrets is left."""
        self.store = ReportStore(self.root, self.files, clock=self.clock)
        self.app = hosted_server.create_app(self.store, self.queue, self.auth, PeopleSettings(self.files, self.clock), Shares(self.files, self.clock),
                                            self.secrets, self.azure, sweep=False, **options)

    def call(self, person, method, path, **kw):
        headers = {**JSON, **kw.pop('headers', {}), **({'X-Test-Person': person.id + person.tenant} if person else {})}
        # The test client would replace a Cookie header with its own cookies.
        return self.app.test_client(use_cookies='Cookie' not in headers).open(path, method=method, headers=headers, **kw)

    def get(self, person, path, **kw):
        return self.call(person, 'GET', path, **kw)

    def post(self, person, path, body=None):
        return self.call(person, 'POST', path, json=body or {})

    def audit(self, person, **options):
        r = self.post(person, '/api/config', settings(**options))
        assert r.status_code == 200, r.get_json()
        return self.wait(person)

    def wait(self, person):
        for _ in range(500):
            status = self.queue.status(person)
            if status['state'] not in ('queued', 'running'):
                return status
            time.sleep(.01)
        raise AssertionError(status)


@pytest.fixture
def site(tmp_path, monkeypatch):
    # Settings of the computer it runs on must play no part: reading them would fail the test.
    import dashboard_ui
    monkeypatch.setattr(dashboard_ui, 'load_config', lambda: pytest.fail('config.json was read'))
    monkeypatch.setattr('subprocess.run', lambda *a, **k: pytest.fail(f'a program was started: {a}'))
    monkeypatch.setattr(hosted_server.collect_details, 'QUIET', False)  # create_app turns it on; put it back after
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('web app')
    monkeypatch.setattr(hosted_server, 'WEB_DIST', dist)
    template = tmp_path / 'offline.html'
    template.write_text('<html><head></head><body><div id="root"></div></body></html>')
    monkeypatch.setattr(hosted_server.offline_copy, 'TEMPLATE', template)
    return Site(tmp_path / 'reports')


@pytest.fixture
def both(site):
    """Alice and Bob have each run an audit of the same subscription and picked the same application."""
    for person in (ALICE, BOB):
        assert site.audit(person, application={'displayName': f'App of {person.name}', 'keywords': ['orders']})['state'] == 'finished'
    return site


def report_ids(site, person):
    return [a['id'] for a in site.get(person, '/api/audits').get_json()['audits']]


def share(site, owner=ALICE, viewer=BOB):
    token = site.post(owner, '/api/shares', {'subscriptionId': SUB}).get_json()['token']
    assert site.post(viewer, '/api/shares/accept', {'token': token}).status_code == 200
    return token


def everything_kept(site):
    text = ''
    for name in site.files.list(''):
        data = site.files.get(name)
        if name.endswith('.zip'):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                text += ''.join(z.read(n).decode(errors='replace') for n in z.namelist())
        else:
            text += data.decode()
    return text


def files(root):
    return [p for p in root.rglob('*') if p.is_file()]


# ---------------------------------------------------------------- each person sees their own

PAGES = ['/api/data/all', '/api/data/app', '/api/graph/app-graph.json', '/api/graph/app-graph.graphml',
         '/api/graph/app-graph.mmd', '/api/offline-copy', '/', '/audit', '/share', '/api/audits', '/api/audit/status']


@pytest.mark.parametrize('path', PAGES)
def test_the_same_address_gives_each_person_their_own_report(both, path):
    alice, bob = (both.get(p, path) for p in (ALICE, BOB))
    assert alice.status_code == bob.status_code == 200
    text = bob.get_data(as_text=True)
    assert not [n for n in OUTSIDE_BOB if n in text], 'Bob was shown something outside his resource group'
    assert 'alice' not in text.lower()
    if path.startswith(('/api/data', '/api/graph', '/api/offline')):
        assert 'kv-orders-prod' in alice.get_data(as_text=True)


def test_nothing_in_a_request_can_point_at_someone_else(both):
    folder = next(d for d in (both.root / TENANT / ALICE.id).iterdir())
    tries = {'person': ALICE.id, 'user': ALICE.id, 'oid': ALICE.id, 'tenant': TENANT, 'audit': folder.name, 'path': str(folder),
             'dir': f'../{ALICE.id}/{folder.name}', 'subscription': f'../{ALICE.id}', 'report': f'../{ALICE.id}/{folder.name}',
             'from': f'../{ALICE.id}/{folder.name}'}
    for path in PAGES + ['/view']:
        r = both.get(BOB, path, query_string=tries, headers={'Cookie': f'apptrace-view=../{ALICE.id}/{folder.name}'})
        assert 'kv-orders-prod' not in r.get_data(as_text=True), path
    for name in (f'../../{ALICE.id}/{folder.name}/app-graph.json', f'..%2f..%2f{ALICE.id}%2f{folder.name}%2fapp-graph.json',
                 'report.json', 'dashboard-data.json', '../app-graph.json'):
        assert both.get(BOB, '/api/graph/' + name).status_code == 404
        assert both.get(BOB, '/ui/assets/' + name).status_code == 404
    assert both.get(BOB, '/api/data/' + f'../{ALICE.id}').status_code == 404


def test_a_dashboard_link_without_reports_leads_to_the_first_page(both):
    assert both.get(ALICE, '/ui/all').status_code == 200
    both.post(ALICE, '/api/reports/delete', {'all': True})
    for path in ('/ui/', '/ui/all', '/ui/app', '/ui/map'):
        r = both.get(ALICE, path)
        assert (r.status_code, r.headers['Location']) == (302, '/')


def test_deleting_and_stopping_only_touch_your_own(both):
    alices = report_ids(both, ALICE)
    both.post(BOB, '/api/reports/delete', {'report': f'../{ALICE.id}/{alices[0]}'})
    assert both.get(BOB, '/api/data/all').status_code == 200
    both.post(BOB, '/api/reports/delete', {'all': True})
    assert both.get(BOB, '/api/data/all').status_code == 404
    assert both.get(ALICE, '/api/data/all').status_code == 200
    both.azure.gate.clear()
    threading.Timer(.2, both.azure.gate.set).start()
    both.post(ALICE, '/api/config', settings())
    both.post(BOB, '/api/audit/stop')
    assert both.get(BOB, '/api/audit/status').get_json()['state'] == 'finished'  # Bob's own, not Alice's
    assert both.wait(ALICE)['state'] == 'finished'


def test_the_same_user_id_in_another_tenant_is_someone_else(both):
    assert both.get(OTHER_TENANT, '/api/data/all').status_code == 404
    assert both.get(OTHER_TENANT, '/api/audits').get_json() == {'audits': [], 'current': None}
    assert both.get(OTHER_TENANT, '/api/audit/status').get_json() == {'state': 'idle'}


def test_a_report_moved_into_the_wrong_folder_is_not_shown(both):
    import shutil
    alice, bob = (both.root / TENANT / p.id for p in (ALICE, BOB))
    shutil.rmtree(bob)
    shutil.copytree(alice, bob)
    assert both.get(BOB, '/api/data/all').status_code == 404


def test_settings_belong_to_one_person_and_are_there_next_time(both):
    page = lambda p, **q: both.get(p, '/audit', query_string=q).get_data(as_text=True)
    both.start()
    assert 'App of Alice Able' in page(ALICE) and 'App of Bob' not in page(ALICE)
    assert both.get(ALICE, '/api/data/app').get_json()['header']['application'] == 'App of Alice Able'
    both.clock.now += 60
    both.audit(ALICE, application={'displayName': 'Payments', 'keywords': ['payments']})
    assert 'value="Payments"' in page(ALICE)
    old = report_ids(both, ALICE)[1]
    assert 'value="App of Alice Able"' in page(ALICE, **{'from': old})  # "Reuse settings"
    assert 'value="App of Alice Able"' not in page(BOB, **{'from': old})
    both.post(ALICE, '/api/config/reset')
    assert 'value="Payments"' not in page(ALICE) and SUB in page(ALICE)  # the subscription is kept, as in the local app
    assert 'App of Bob Baker' in page(BOB)


def test_each_audit_uses_only_its_own_persons_token(both):
    assert both.azure.calls(ALICE) and both.azure.calls(BOB)
    text = '\n'.join(p.read_text(errors='replace') for p in files(both.root)) + everything_kept(both)
    assert 'token-of-' not in text and SECRET not in text


def test_the_report_says_whose_access_it_was_made_with(both):
    alice, bob = (both.get(p, '/api/data/all').get_json()['access'] for p in (ALICE, BOB))
    assert alice['by'] == 'alice@contoso.example' and bob['by'] == 'bob@contoso.example'
    assert (alice['wholeSubscription'], bob['wholeSubscription']) == (True, False)
    assert alice['made'] < alice['expires']
    assert both.get(ALICE, '/api/data/all').get_json()['audit']['auditedAt'].endswith('+00:00')


# ---------------------------------------------------------------- signing in, and requests from elsewhere

def test_every_route_needs_a_sign_in(site):
    open_to_all = {'/signin', '/healthz'}
    for rule in site.app.url_map.iter_rules():
        if rule.endpoint == 'static':
            continue
        path = rule.rule.replace('<token>', 'x' * 43).replace('<path:path>', 'x').replace('<kind>', 'all').replace('<name>', 'app-graph.json')
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            status = site.call(None, method, path, **({'json': {}} if method == 'POST' else {})).status_code
            assert (status == 200) if path in open_to_all else status in (302, 401), (method, path, status)


def test_nothing_from_the_single_user_server_is_reachable(site):
    for path in ('/login', '/api/viewers', '/dashboards/app-map.html'):
        assert site.post(ALICE, path).status_code in (404, 405) and site.get(ALICE, path).status_code == 404


def test_another_website_cannot_act_for_someone_signed_in(site):
    who = {'X-Test-Person': ALICE.id + ALICE.tenant}
    c = site.app.test_client()
    assert c.post('/api/config', json=settings(), headers=who).status_code == 403
    assert c.post('/api/config', data='{}', headers={**who, **JSON, 'Content-Type': 'text/plain'}).status_code == 403
    assert site.queue.status(ALICE)['state'] == 'idle'


def test_view_never_redirects_to_another_site(both):
    for target in ('//evil.example', 'https://evil.example', '/\\evil.example', '/ui/all/../../x'):
        assert both.get(ALICE, '/view', query_string={'next': target}).headers['Location'] == '/'


def test_only_your_own_subscriptions_can_be_audited_or_read_for_tags(site):
    for sub in ('', 'Contoso Prod', '../x', '99999999-9999-9999-9999-999999999999', None, {}):
        assert site.post(ALICE, '/api/config', settings(subscription={'name': sub})).status_code == 400
        assert site.post(ALICE, '/api/tags', {'subscription': sub}).status_code == 400
    for path, data in (('/api/config', settings()), ('/api/tags', {'subscription': SUB})):
        assert site.post(OTHER_TENANT, path, data).status_code in (400, 502)
    assert site.queue.status(ALICE)['state'] == 'idle'


def test_tags_are_read_with_your_own_access(site):
    alice, bob = (site.post(p, '/api/tags', {'subscription': SUB}).get_json() for p in (ALICE, BOB))
    assert alice['resources'] > bob['resources'] > 0 and alice['subscription'] == SUB


def test_people_must_have_real_ids():
    for bad in ('', '..', 'bob', '../' + ALICE.id, ALICE.id + '/..', ALICE.id + '\n'):
        with pytest.raises(ValueError):
            Person(TENANT, bad)
        with pytest.raises(ValueError):
            Person(bad, BOB.id)


# ---------------------------------------------------------------- app settings are off unless asked for

def test_app_settings_are_only_read_when_asked(site):
    asked = lambda: [u for _, u, _ in site.azure.calls(ALICE) if '/config/appsettings/list' in u or '/config/connectionstrings/list' in u]
    site.audit(ALICE, application={'keywords': ['orders']})
    assert not asked()
    assert 'turned off for this audit' in ' '.join(site.get(ALICE, '/api/data/app').get_json()['accessGaps'])
    site.clock.now += 5
    site.audit(ALICE, appSettings=True)
    assert asked() and site.get(ALICE, '/api/data/all').get_json()['access']['appSettings'] is True


def test_the_client_itself_refuses_app_settings():
    c = AzureClient(Tokens(ALICE), SUB, FakeOpener(), app_settings=False)
    with pytest.raises(NotReadOnly):
        c.post(f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/app/config/appsettings/list', '2023-12-01')


# ---------------------------------------------------------------- 30 days, and while the app is stopped

def test_reports_are_gone_after_30_days_even_before_the_sweep(both):
    both.clock.now += DAYS * 86400 - 1
    assert both.get(ALICE, '/api/data/all').status_code == 200
    both.clock.now += 1
    for path in PAGES[:6]:
        assert both.get(ALICE, path).status_code == 404, path
    assert not report_ids(both, ALICE)
    assert files(both.root) and both.files.list('reports/')
    assert both.store.sweep() == 2
    assert not list(both.root.iterdir()) and not both.files.list('reports/')


def test_reports_come_back_after_a_stop_for_their_owner_only(both):
    import shutil
    before = {p: both.get(p, '/api/data/all').get_data() for p in (ALICE, BOB)}
    shutil.rmtree(both.root)
    both.start()
    assert {p: both.get(p, '/api/data/all').get_data() for p in (ALICE, BOB)} == before
    assert both.get(OTHER_TENANT, '/api/data/all').status_code == 404
    both.post(ALICE, '/api/reports/delete', {'report': report_ids(both, ALICE)[0]})
    shutil.rmtree(both.root)
    both.start()
    assert not report_ids(both, ALICE) and report_ids(both, BOB)  # deleted means deleted


def test_a_report_kept_under_the_wrong_name_is_not_shown(both):
    alices = both.files.list(f'reports/{TENANT}/{ALICE.id}/')[0]
    both.files.put(alices.replace(ALICE.id, BOB.id).replace('audit-2027', 'audit-2026'), both.files.get(alices))
    both.start()
    assert len(report_ids(both, BOB)) == 1


def test_a_report_that_cannot_be_kept_fails_and_says_so(site, monkeypatch):
    def full(*a):
        raise AzureError('The storage for reports could not be used (403).')
    monkeypatch.setattr(site.files, 'put', lambda n, d, real=site.files.put: full() if n.startswith('reports/') else real(n, d))
    status = site.audit(ALICE)
    assert status['state'] == 'failed' and 'storage' in status['message']
    assert not report_ids(site, ALICE) and not files(site.root)


def test_each_audit_is_listed_and_can_be_opened(site):
    for app in ('orders', 'payments', ''):
        site.audit(ALICE, application={'displayName': app.title(), 'keywords': [app] if app else []})
        site.clock.now += 60
    ids = report_ids(site, ALICE)
    assert len(ids) == 3
    c = site.app.test_client()
    who = {'X-Test-Person': ALICE.id + ALICE.tenant}
    name = lambda: c.get('/api/data/app', headers=who).get_json().get('header', {}).get('application')
    assert name() is None  # the newest has no application
    for i, expected in ((1, 'Payments'), (2, 'Orders')):
        c.get('/view', query_string={'report': ids[i]}, headers=who)
        assert name() == expected
    page = c.get('/', headers=who).get_data(as_text=True)
    assert page.count('class="rep"') == 3 and 'Application inventory' in page and 'Dependency map' in page


def test_very_many_reports_are_limited(site, monkeypatch):
    monkeypatch.setattr('hosted_store.KEEP_PER_PERSON', 2)
    for _ in range(3):
        site.audit(ALICE)
        site.clock.now += 60
    assert len(report_ids(site, ALICE)) == 2 == len(site.files.list('reports/')) and KEEP_PER_PERSON >= 30


def test_the_second_audit_shows_what_changed_with_a_time_zone(site):
    site.audit(ALICE)
    site.clock.now += 60
    site.audit(ALICE)
    assert site.get(ALICE, '/api/data/all').get_json()['changes']['previousTime'].endswith('+00:00')


def test_a_restart_removes_audits_that_never_finished(both):
    r = both.store.create(ALICE, SUB, 'Contoso Prod')
    assert both.store.sweep() == 0 and r.path.exists()
    both.store.sweep(starting=True)
    assert not r.path.exists() and both.get(ALICE, '/api/data/all').status_code == 200


# ---------------------------------------------------------------- the queue

def test_stopping_mid_audit_leaves_nothing(site, monkeypatch):
    """Signing out stops the job. Collectors carry on after a refused call, but not after this."""
    reached, go_on = threading.Event(), threading.Event()
    real = hosted_server.collect_inventory.collect

    def halfway(*a):
        resources = real(*a)
        reached.set()
        go_on.wait(5)
        return resources
    monkeypatch.setattr(hosted_server.collect_inventory, 'collect', halfway)
    site.post(ALICE, '/api/config', settings())
    assert reached.wait(5) and files(site.root)
    assert site.get(ALICE, '/api/data/all').status_code == 404  # a half-made report is never shown
    calls = len(site.azure.calls(ALICE))
    site.post(ALICE, '/api/audit/stop')
    go_on.set()
    status = site.wait(ALICE)
    assert status['state'] == 'failed' and 'stopped' in status['message']
    assert len(site.azure.calls(ALICE)) == calls and not files(site.root)


def test_a_stopped_job_makes_no_more_calls():
    job, tokens = Job(30), Tokens(ALICE)
    job.stop()
    for call in (lambda: JobTokens(tokens, job).token(), lambda: job.sleep(60), lambda: job.progress('x')):
        with pytest.raises(Stopped):
            call()
    slow = Job(30)
    slow.started = time.time() - 31 * 60
    with pytest.raises(Stopped):
        JobTokens(tokens, slow).token()


def test_tokens_are_never_given_to_anything_but_azure():
    with pytest.raises(AzureError):
        JobTokens(Tokens(ALICE), Job(30)).token('2ff814a6-3304-4ab8-85cb-cd0e6f879c1d')


def test_one_audit_per_person_and_a_limit_for_all():
    queue, hold = AuditQueue(running=1, waiting=1), threading.Event()
    carol = Person(TENANT, 'cccccccc-0000-0000-0000-000000000003')
    queue.submit(ALICE, lambda job: hold.wait(5))
    with pytest.raises(Busy, match='already'):
        queue.submit(ALICE, lambda job: None)
    queue.submit(BOB, lambda job: None)
    with pytest.raises(Busy, match='Many'):
        queue.submit(carol, lambda job: None)
    assert queue.status(BOB)['state'] == 'queued' and queue.status(carol) == {'state': 'idle'}
    hold.set()


def test_a_crash_tells_the_person_and_the_log_no_details(site, monkeypatch, capfd):
    def boom(*a, **k):
        raise KeyError('kv-orders-prod')
    monkeypatch.setattr(hosted_server.collect_details, 'collect_all', boom)
    status = site.audit(ALICE)
    assert status['state'] == 'failed' and 'kv-orders' not in status['message']
    out = capfd.readouterr()
    assert 'KeyError at' in out.err and 'kv-orders' not in out.out + out.err
    assert not files(site.root)


def test_the_server_log_names_no_resources(site, capfd):
    site.audit(ALICE, appSettings=True)  # some apps refuse their settings, which a local audit prints with their names
    out = capfd.readouterr()
    assert 'orders' not in out.out + out.err


def test_two_audits_at_once_do_not_mix(site, monkeypatch):
    together = threading.Barrier(2, timeout=5)  # both audits are past their start before either goes on
    real = hosted_server.collect_details.collect_all
    monkeypatch.setattr(hosted_server.collect_details, 'collect_all', lambda *a, **k: (together.wait(), real(*a, **k))[1])
    for p in (ALICE, BOB):
        assert site.post(p, '/api/config', settings()).status_code == 200
    assert site.wait(ALICE)['state'] == site.wait(BOB)['state'] == 'finished'
    text = site.get(BOB, '/api/data/all').get_data(as_text=True)
    assert not [n for n in OUTSIDE_BOB if n in text]
    assert 'kv-orders-prod' in site.get(ALICE, '/api/data/all').get_data(as_text=True)


def test_folders_are_closed_to_other_accounts_of_the_computer(both):
    for d in (both.root / TENANT, both.root / TENANT / ALICE.id):
        assert d.stat().st_mode & 0o077 == 0


def test_home_page_escapes_the_name(site):
    evil = Person(TENANT, 'dddddddd-0000-0000-0000-000000000004', 'x', '<script>alert(1)</script>')
    site.auth.people[evil.id + evil.tenant] = (evil, Tokens(evil))
    assert '<script>alert(1)' not in site.get(evil, '/').get_data(as_text=True)


def test_people_are_told_that_the_service_sleeps(site):
    site.audit(ALICE)
    assert '30 minutes without use' not in site.get(ALICE, '/').get_data(as_text=True)
    site.start(sleeps=True)
    for path in ('/', '/readme'):
        assert '30 minutes without use' in site.get(ALICE, path).get_data(as_text=True)


# ---------------------------------------------------------------- the settings form

def test_the_form_has_every_field_of_the_local_app(site):
    """Both apps show the same form. Only what makes no sense on a server for many people may be missing."""
    import settings_form
    ids = lambda page: set(re.findall(r'id="([A-Za-z_]+)"', page))
    catalog = {'projects': [], 'applications': [], 'otherTags': []}
    local, hosted = ids(settings_form.form({}, catalog, None)), ids(site.get(ALICE, '/audit').get_data(as_text=True))
    assert len(local) > 40
    assert local - hosted == {'pwDialog', 'pwForm', 'pwTitle', 'pwWhy', 'pwInput', 'pwError', 'pwOk', 'pwCancel'}


def test_the_whole_form_is_used(site):
    application = {'displayName': ' Orders  app ', 'select': {'projects': ['retail'], 'applications': [], 'tags': [{'key': 'team', 'value': 'x', 'role': 'include'}]},
                   'tagKeys': {'application': ['svc'], 'project': ['prj'], 'parent': []}, 'keywords': ['orders', 'orders', ''], 'evil': 'x'}
    site.audit(ALICE, application=application, organization={'displayName': 'Contoso'}, subscription={'name': SUB, 'displayName': 'Shop prod', 'evil': 1}, evil=1)
    kept = json.loads(site.files.get(f'people/{TENANT}/{ALICE.id}.json'))['config']
    assert 'evil' not in json.dumps(kept)
    assert kept['application']['displayName'] == 'Orders app' and kept['application']['keywords'] == ['orders']
    assert kept['application']['tagKeys']['application'] == ['svc'] and kept['application']['select']['tags'][0]['role'] == 'include'
    header = site.get(ALICE, '/api/data/app').get_json()['header']
    assert (header['organization'], header['subscription'], header['application']) == ('Contoso', 'Shop prod', 'Orders app')


@pytest.mark.parametrize('application', [
    {'repositories': [{'path': '/etc'}]}, {'repositories': ['git@localhost:org/repo']}, {'repositories': [{'url': 'ssh://root@github.com/o/r'}]}, {'repositories': [{'url': 'http://github.com/o/r'}]},
    {'repositories': [{'url': 'https://localhost/x'}]}, {'repositories': [{'url': 'https://a:b@github.com/o/r'}]},
    {'repositories': [{'url': 'https://github.com/o/r', 'branch': '--upload-pack=x'}]}, {'repositories': [{'url': 'https://github.com/o/r', 'paths': ['../x']}]},
    {'repositories': [{'url': 'https://github.com/o/r'}] * 21}, {'repositories': 7}, {'confluence': {'url': 'http://wiki.contoso.example'}},
    {'confluence': {'url': 'file:///etc/passwd'}}, {'keywords': ['x'], 'select': {'projects': 5}, 'repositories': [5]}])
def test_settings_the_server_will_not_use_are_refused(site, application):
    assert site.post(ALICE, '/api/config', settings(application)).status_code == 400
    assert site.queue.status(ALICE)['state'] == 'idle' and not site.files.list('people/')


# ---------------------------------------------------------------- access tokens

WIKI = {'url': 'https://wiki.contoso.example', 'spaces': 'ORD'}


@pytest.fixture
def scans(monkeypatch):
    """Records which tokens the scans were given."""
    seen = []
    monkeypatch.setattr('hosted_scan.scan_wiki', lambda audit, config, token, hosts, job: seen.append(('wiki', config['application']['confluence']['url'], token)))
    monkeypatch.setattr('hosted_scan.Repositories.scan', lambda self, audit, config: seen.append(('repositories', self._saved)))
    return seen


def test_tokens_go_to_the_vault_and_nowhere_else(site, scans):
    app = {'repositories': [{'url': 'https://github.com/contoso/orders'}], 'confluence': WIKI}
    site.audit(ALICE, application=app, repoTokens={'github.com': 'git-secret-1', '': 'ado-secret-1', 'evil.example': 'other-secret-1'}, confluenceToken='wiki-secret-1')
    assert scans == [('repositories', {'github.com': 'git-secret-1'}), ('wiki', WIKI['url'], 'wiki-secret-1')]
    assert 'secret-1' not in everything_kept(site) + ''.join(p.read_text(errors='replace') for p in files(site.root))
    page = site.get(ALICE, '/audit').get_data(as_text=True)
    assert 'secret-1' not in page and '"hasToken": true' in page and '"tokens": ["github.com"]' in page
    assert sorted(site.secrets._values.values()) == ['git-secret-1', 'wiki-secret-1']  # only for hosts that are used
    scans.clear()
    site.clock.now += 60
    site.audit(ALICE, application=app)  # saved ones are used again
    assert scans == [('repositories', {'github.com': 'git-secret-1'}), ('wiki', WIKI['url'], 'wiki-secret-1')]


def test_a_saved_token_is_never_used_for_someone_else_or_another_wiki(site, scans):
    site.audit(ALICE, application={'confluence': WIKI}, confluenceToken='wiki-secret-1')
    site.audit(BOB, application={'confluence': WIKI})
    site.clock.now += 60
    site.audit(ALICE, application={'confluence': {'url': 'https://wiki.evil.example'}})
    assert [s[2] for s in scans] == ['wiki-secret-1', None, None]


def test_a_replaced_or_removed_token_is_deleted(site, scans):
    for value in ('one', 'two'):
        site.audit(ALICE, application={'repositories': [{'url': 'https://github.com/contoso/orders'}]}, repoTokens={'github.com': value})
        site.clock.now += 60
    assert list(site.secrets._values.values()) == ['two']
    site.post(BOB, '/api/tokens/delete', {'kind': 'repositories'})
    assert site.secrets._values
    site.post(ALICE, '/api/tokens/delete', {'kind': 'repositories'})
    assert not site.secrets._values


def test_each_git_host_has_its_own_token_and_ssh_addresses_become_https(site, scans):
    repos = ['git@github.com:contoso/orders.git', 'ssh://git@gitlab.com/contoso/shop/pay', 'git@ssh.dev.azure.com:v3/contoso/Shop/orders']
    site.audit(ALICE, application={'repositories': [{'url': u} for u in repos]}, repoTokens={'github.com': 'one', 'gitlab.com': 'two', '': 'three'})
    assert scans == [('repositories', {'github.com': 'one', 'gitlab.com': 'two', '': 'three'})]
    kept = json.loads(site.files.get(f'people/{TENANT}/{ALICE.id}.json'))['config']['application']['repositories']
    assert [r['url'] for r in kept] == ['https://github.com/contoso/orders.git', 'https://gitlab.com/contoso/shop/pay', 'https://dev.azure.com/contoso/Shop/_git/orders']
    scans.clear()
    site.clock.now += 60
    site.audit(ALICE, application={'repositories': [{'url': 'https://gitlab.com.evil.example/x/y'}, {'url': 'https://gitlab.com:8443/x/y'}]})
    assert scans == [('repositories', {})]


def test_tokens_of_people_who_stopped_using_it_are_deleted(site, scans):
    site.audit(ALICE, application={'repositories': [{'url': 'https://github.com/contoso/orders'}]}, repoTokens={'github.com': 'one'})
    people = PeopleSettings(site.files, site.clock)
    site.clock.now += 179 * 86400
    people.forget_unused(site.secrets)
    assert site.secrets._values
    site.clock.now += 2 * 86400
    people.forget_unused(site.secrets)
    assert not site.secrets._values
    page = site.get(ALICE, '/audit').get_data(as_text=True)
    assert 'contoso/orders' in page and '"tokens": []' in page  # the other settings stay


def test_one_connection_test_at_a_time(site, monkeypatch):
    started, go_on = threading.Event(), threading.Event()
    monkeypatch.setattr('hosted_scan.Repositories.check', lambda self, entry: (started.set(), go_on.wait(5)) and (True, 'ok'))
    body = {'repos': [{'url': 'https://github.com/contoso/orders'}]}
    first = threading.Thread(target=site.post, args=(ALICE, '/api/repos/test', body))
    first.start()
    started.wait(5)
    try:
        assert 'already running' in site.post(ALICE, '/api/repos/test', body).get_json()['message']
        assert 'already running' in site.post(ALICE, '/api/confluence/test', {**WIKI, 'token': 'x'}).get_json()['message']
    finally:
        go_on.set()
        first.join()
    assert site.post(ALICE, '/api/repos/test', body).get_json()['status'] == 'success'


def test_saved_text_cannot_change_the_page_it_is_put_in(site):
    site.audit(ALICE, application={'displayName': 'x', 'select': {'projects': ['<!--<script>']}})
    page = site.get(ALICE, '/audit').get_data(as_text=True)
    assert '<!--<script>' not in page and '\\u003c!--\\u003cscript>' in page


def test_a_failed_request_is_logged_without_what_it_was_about(site, monkeypatch, capfd):
    def boom(*a, **k):
        raise KeyError('kv-orders-prod')
    site.app.config['PROPAGATE_EXCEPTIONS'] = False
    monkeypatch.setattr(site.store, 'reports', boom)
    assert site.get(ALICE, '/audit').status_code == 500
    err = capfd.readouterr().err
    assert 'KeyError at test_hosted.py' in err and 'kv-orders' not in err


# ---------------------------------------------------------------- sharing

def test_a_viewer_sees_that_subscription_and_can_only_look(both):
    share(both)
    shared = next(i for i in report_ids(both, BOB) if '.' in i)
    as_viewer = {'Cookie': f'apptrace-view={shared}'}
    data = both.get(BOB, '/api/data/all', headers=as_viewer).get_json()
    assert 'kv-orders-prod' in json.dumps(data) and data['viewer'] == {'role': 'viewer', 'exports': False, 'hosted': True}
    assert both.get(BOB, '/api/data/all').get_json()['access']['by'] == BOB.email  # his own stays the one that opens first
    for path in ('/api/offline-copy', '/api/graph/app-graph.json'):
        assert both.get(BOB, path, headers=as_viewer).status_code == 404
    both.post(BOB, '/api/reports/delete', {'report': shared})
    both.post(BOB, '/api/reports/delete', {'all': True})
    assert report_ids(both, ALICE)
    assert 'App of Alice Able' not in both.get(BOB, '/audit', query_string={'from': shared}).get_data(as_text=True)
    assert both.post(BOB, '/api/shares', {'subscriptionId': SUB}).status_code == 400  # what was shared can't be passed on
    assert len(report_ids(both, ALICE)) == 1  # and Alice sees nothing of Bob's


def test_an_invitation_works_once_for_7_days_and_not_for_yourself(both):
    token = both.post(ALICE, '/api/shares', {'subscriptionId': SUB}).get_json()['token']
    assert token not in everything_kept(both)
    assert both.post(ALICE, '/api/shares/accept', {'token': token}).status_code == 404
    assert 'Alice Able' in both.get(BOB, f'/invite/{token}').get_data(as_text=True)
    assert len(report_ids(both, BOB)) == 1  # opening the link isn't accepting it
    assert both.post(BOB, '/api/shares/accept', {'token': token}).status_code == 200
    assert both.post(OTHER_TENANT, '/api/shares/accept', {'token': token}).status_code == 404
    late = both.post(ALICE, '/api/shares', {'subscriptionId': SUB}).get_json()['token']
    both.clock.now += 7 * 86400
    for bad in (late, '', 'x' * 43):
        assert both.post(OTHER_TENANT, '/api/shares/accept', {'token': bad}).status_code == 404


def test_revoking_works_right_away_and_lasts(both):
    share(both)
    both.start()
    assert len(report_ids(both, BOB)) == 2
    shared = next(i for i in report_ids(both, BOB) if '.' in i)
    share_id = shared.split('.')[0]
    assert both.post(OTHER_TENANT, '/api/shares/end', {'id': share_id}).status_code == 404
    assert both.post(ALICE, '/api/shares/end', {'id': share_id}).status_code == 200
    for _ in range(2):
        assert len(report_ids(both, BOB)) == 1
        assert 'kv-orders-prod' not in both.get(BOB, '/api/data/all', headers={'Cookie': f'apptrace-view={shared}'}).get_data(as_text=True)
        both.start()


def test_names_in_shares_are_escaped(both):
    evil = Person(TENANT, 'dddddddd-0000-0000-0000-000000000004', '<script>alert(1)</script>', 'e@contoso.example')
    both.auth.people[evil.id + evil.tenant] = (evil, Tokens(evil))
    share(both, viewer=evil)
    assert '<script>alert(1)' not in both.get(ALICE, '/share').get_data(as_text=True)


# ---------------------------------------------------------------- Databricks

def test_databricks_workspaces_are_only_looked_into_after_connecting(site, monkeypatch):
    asked = []

    class Answer:
        def __init__(self, data):
            self.read = lambda *a: json.dumps(data).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def opened(hosts=(), job=None, **kw):
        def go(request, timeout):
            asked.append((request.full_url, request.headers['Authorization']))
            return Answer({'jobs': [{'job_id': 7, 'settings': {'name': 'orders-nightly'}}]} if '/jobs/list' in request.full_url else {})
        return go
    monkeypatch.setattr('hosted_scan.checked_open', opened)
    monkeypatch.setattr(Tokens, 'token', lambda self, resource=ARM: self.value if resource == ARM else f'databricks-{self.value}')
    real = hosted_server.collect_details.collect_databricks

    def with_workspaces(client, audit, resources, graph):
        real(client, audit, resources, graph)
        path = audit / '09-databricks' / 'databricks-workspaces.json'
        found = json.loads(path.read_text())
        found[0]['properties']['workspaceUrl'] = 'adb-1234567890123456.7.azuredatabricks.net'
        odd = {**found[0], 'name': 'odd', 'id': found[0]['id'] + 'x', 'properties': {'workspaceUrl': 'adb-1.7.azuredatabricks.net.evil.example'}}
        path.write_text(json.dumps(found + [odd]))
    monkeypatch.setattr(hosted_server.collect_details, 'collect_databricks', with_workspaces)
    everything = lambda: site.get(ALICE, '/api/data/all').get_data(as_text=True)
    site.audit(ALICE)
    assert not asked and 'orders-nightly' not in everything() and 'Connect Databricks' in everything()
    site.auth.on_connected(ALICE)  # what the approval at Microsoft ends with
    site.clock.now += 60
    assert site.audit(ALICE)['state'] == 'finished'
    assert 'orders-nightly' in everything()
    assert {u.split('/')[2] for u, _ in asked} == {'adb-1234567890123456.7.azuredatabricks.net'}
    assert {a for _, a in asked} == {f'Bearer databricks-{Tokens(ALICE).value}'}
    assert 'databricks-token' not in everything_kept(site)
    asked.clear()
    site.audit(BOB)
    assert not asked
    site.clock.now += 60
    site.post(ALICE, '/api/databricks/disconnect')
    site.audit(ALICE)
    assert not asked
