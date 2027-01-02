"""Hosted mode: two people sign in to the same server, and neither can reach what belongs to the other."""

import json
import threading
import time

import pytest

import hosted_server
import hosted_store
from azure_client import ARM, AzureClient, AzureError, NotReadOnly
from hosted_jobs import AuditQueue, Busy, Job, JobTokens, Stopped
from hosted_store import Person, ReportStore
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


class Site:
    def __init__(self, root):
        self.clock, self.azure, self.auth = Clock(), AzureByToken(), Auth(ALICE, BOB, OTHER_TENANT)
        self.store, self.queue = ReportStore(root, clock=self.clock), AuditQueue()
        self.app = hosted_server.create_app(self.store, self.queue, self.auth, self.azure, sweep=False)

    def call(self, person, method, path, **kw):
        headers = {**JSON, **kw.pop('headers', {}), **({'X-Test-Person': person.id + person.tenant} if person else {})}
        return self.app.test_client().open(path, method=method, headers=headers, **kw)

    def get(self, person, path, **kw):
        return self.call(person, 'GET', path, **kw)

    def post(self, person, path, body=None):
        return self.call(person, 'POST', path, json=body or {})

    def audit(self, person, **options):
        r = self.post(person, '/api/audit', {'subscriptionId': SUB, **options})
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
        assert site.audit(person)['state'] == 'finished'
        r = site.post(person, '/api/application', {'displayName': f'App of {person.name}', 'keywords': ['orders']})
        assert r.status_code == 200 and r.get_json()['hasApp']
    return site


def files(root):
    return [p for p in root.rglob('*') if p.is_file()]


# ---------------------------------------------------------------- each person sees their own

PAGES = ['/api/data/all', '/api/data/app', '/api/graph/app-graph.json', '/api/graph/app-graph.graphml',
         '/api/graph/app-graph.mmd', '/api/offline-copy', '/api/state', '/api/audits']


@pytest.mark.parametrize('path', PAGES)
def test_the_same_address_gives_each_person_their_own_report(both, path):
    alice, bob = (both.get(p, path) for p in (ALICE, BOB))
    assert alice.status_code == bob.status_code == 200
    text = bob.get_data(as_text=True)
    assert not [n for n in OUTSIDE_BOB if n in text], 'Bob was shown something outside his resource group'
    assert 'alice' not in text.lower()
    if path not in ('/api/audits', '/api/state'):
        assert 'kv-orders-prod' in alice.get_data(as_text=True)


def test_nothing_in_a_request_can_point_at_someone_else(both):
    folder = next(d for d in (both.store.root / TENANT / ALICE.id).iterdir())
    tries = {'person': ALICE.id, 'user': ALICE.id, 'oid': ALICE.id, 'tenant': TENANT, 'audit': folder.name, 'path': str(folder),
             'dir': f'../{ALICE.id}/{folder.name}', 'subscription': f'../{ALICE.id}'}
    for path in PAGES + ['/view']:
        r = both.get(BOB, path, query_string=tries, headers={'Cookie': f'apptrace-view=../{ALICE.id}/{folder.name}'})
        assert 'kv-orders-prod' not in r.get_data(as_text=True), path
    for name in (f'../../{ALICE.id}/{folder.name}/app-graph.json', f'..%2f..%2f{ALICE.id}%2f{folder.name}%2fapp-graph.json',
                 'report.json', 'dashboard-data.json', '../app-graph.json'):
        assert both.get(BOB, '/api/graph/' + name).status_code == 404
        assert both.get(BOB, '/ui/assets/' + name).status_code == 404
    assert both.get(BOB, '/api/data/' + f'../{ALICE.id}').status_code == 404


def test_deleting_and_stopping_only_touch_your_own(both):
    assert both.post(BOB, '/api/reports/delete').status_code == 200
    assert both.get(BOB, '/api/data/all').status_code == 404
    assert both.get(ALICE, '/api/data/all').status_code == 200
    both.azure.gate.clear()
    threading.Timer(.2, both.azure.gate.set).start()
    both.post(ALICE, '/api/audit', {'subscriptionId': SUB})
    both.post(BOB, '/api/audit/stop')
    assert both.get(BOB, '/api/state').get_json()['audit']['state'] == 'finished'  # Bob's own, not Alice's
    assert both.wait(ALICE)['state'] == 'finished'


def test_the_same_user_id_in_another_tenant_is_someone_else(both):
    assert both.get(OTHER_TENANT, '/api/data/all').status_code == 404
    assert both.get(OTHER_TENANT, '/api/state').get_json() == {'audit': {'state': 'idle'}, 'report': None}


def test_a_report_moved_into_the_wrong_folder_is_not_shown(both):
    import shutil
    alice, bob = (both.store.root / TENANT / p.id for p in (ALICE, BOB))
    shutil.rmtree(bob)
    shutil.copytree(alice, bob)
    assert both.get(BOB, '/api/data/all').status_code == 404


def test_settings_belong_to_one_person(both):
    both.post(BOB, '/api/application', {'displayName': 'Changed by Bob', 'keywords': ['orders'], 'repositories': ['/etc'],
                                        'confluence': {'url': 'https://x'}})
    assert both.get(ALICE, '/api/data/app').get_json()['header']['application'] == 'App of Alice Able'
    assert set(both.get(BOB, '/api/state').get_json()['report']['application']) == {'displayName', 'select', 'keywords'}


def test_each_audit_uses_only_its_own_persons_token(both):
    assert both.azure.calls(ALICE) and both.azure.calls(BOB)
    text = '\n'.join(p.read_text(errors='replace') for p in files(both.store.root))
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
        path = rule.rule.replace('<path:path>', 'x').replace('<kind>', 'all').replace('<name>', 'app-graph.json')
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            status = site.call(None, method, path, **({'json': {}} if method == 'POST' else {})).status_code
            assert (status == 200) if path in open_to_all else status in (302, 401), (method, path, status)


def test_nothing_from_the_single_user_server_is_reachable(site):
    for path in ('/login', '/api/viewers', '/api/config', '/api/repos/test', '/api/confluence/test', '/api/tags', '/dashboards/app-map.html'):
        assert site.post(ALICE, path).status_code in (404, 405) and site.get(ALICE, path).status_code == 404


def test_another_website_cannot_act_for_someone_signed_in(site):
    who = {'X-Test-Person': ALICE.id + ALICE.tenant}
    c = site.app.test_client()
    assert c.post('/api/audit', json={'subscriptionId': SUB}, headers=who).status_code == 403
    assert c.post('/api/audit', data='{}', headers={**who, **JSON, 'Content-Type': 'text/plain'}).status_code == 403
    assert site.queue.status(ALICE)['state'] == 'idle'


def test_view_never_redirects_to_another_site(both):
    for target in ('//evil.example', 'https://evil.example', '/\\evil.example', '/ui/all/../../x'):
        assert both.get(ALICE, '/view', query_string={'next': target}).headers['Location'] == '/'


def test_only_your_own_subscriptions_can_be_audited(site):
    for sub in ('', 'Contoso Prod', '../x', '99999999-9999-9999-9999-999999999999'):
        assert site.post(ALICE, '/api/audit', {'subscriptionId': sub}).status_code in (400, 404)
    assert site.post(OTHER_TENANT, '/api/audit', {'subscriptionId': SUB}).status_code in (404, 502)


def test_people_must_have_real_ids():
    for bad in ('', '..', 'bob', '../' + ALICE.id, ALICE.id + '/..', ALICE.id + '\n'):
        with pytest.raises(ValueError):
            Person(TENANT, bad)
        with pytest.raises(ValueError):
            Person(bad, BOB.id)


# ---------------------------------------------------------------- app settings are off unless asked for

def test_app_settings_are_only_read_when_asked(site):
    asked = lambda: [u for _, u, _ in site.azure.calls(ALICE) if '/config/appsettings/list' in u or '/config/connectionstrings/list' in u]
    site.audit(ALICE)
    site.post(ALICE, '/api/application', {'keywords': ['orders']})
    assert not asked()
    assert 'turned off for this audit' in ' '.join(site.get(ALICE, '/api/data/app').get_json()['accessGaps'])
    site.clock.now += 5
    site.audit(ALICE, appSettings=True)
    assert asked() and site.get(ALICE, '/api/data/all').get_json()['access']['appSettings'] is True


def test_the_client_itself_refuses_app_settings():
    c = AzureClient(Tokens(ALICE), SUB, FakeOpener(), app_settings=False)
    with pytest.raises(NotReadOnly):
        c.post(f'/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/app/config/appsettings/list', '2023-12-01')


# ---------------------------------------------------------------- 24 hours

def test_reports_are_gone_after_24_hours_even_before_the_sweep(both):
    both.clock.now += 24 * 3600 - 1
    assert both.get(ALICE, '/api/data/all').status_code == 200
    both.clock.now += 1
    for path in PAGES[:-2]:
        assert both.get(ALICE, path).status_code == 404, path
    assert both.get(ALICE, '/api/state').get_json()['report'] is None
    assert files(both.store.root)
    assert both.store.sweep() == 2
    assert not list(both.store.root.iterdir())  # no folder that shows who used it, either


def test_picking_an_application_does_not_extend_the_24_hours(both):
    both.clock.now += 23 * 3600
    both.post(ALICE, '/api/application', {'keywords': ['orders']})
    both.clock.now += 3601
    assert both.get(ALICE, '/api/data/all').status_code == 404


def test_old_reports_of_a_subscription_are_replaced(site):
    for _ in range(4):
        site.audit(ALICE)
        site.clock.now += 60
    assert len(list((site.store.root / TENANT / ALICE.id).iterdir())) == hosted_store.KEEP_PER_SUBSCRIPTION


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
    site.post(ALICE, '/api/audit', {'subscriptionId': SUB})
    assert reached.wait(5) and files(site.store.root)
    assert site.get(ALICE, '/api/data/all').status_code == 404  # a half-made report is never shown
    calls = len(site.azure.calls(ALICE))
    site.post(ALICE, '/api/audit/stop')
    go_on.set()
    status = site.wait(ALICE)
    assert status['state'] == 'failed' and 'stopped' in status['message']
    assert len(site.azure.calls(ALICE)) == calls and not files(site.store.root)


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
    assert not files(site.store.root)


def test_the_server_log_names_no_resources(site, capfd):
    site.audit(ALICE, appSettings=True)  # some apps refuse their settings, which a local audit prints with their names
    out = capfd.readouterr()
    assert 'orders' not in out.out + out.err


def test_two_audits_at_once_do_not_mix(site, monkeypatch):
    together = threading.Barrier(2, timeout=5)  # both audits are past their start before either goes on
    real = hosted_server.collect_details.collect_all
    monkeypatch.setattr(hosted_server.collect_details, 'collect_all', lambda *a, **k: (together.wait(), real(*a, **k))[1])
    for p in (ALICE, BOB):
        assert site.post(p, '/api/audit', {'subscriptionId': SUB}).status_code == 200
    assert site.wait(ALICE)['state'] == site.wait(BOB)['state'] == 'finished'
    text = site.get(BOB, '/api/data/all').get_data(as_text=True)
    assert not [n for n in OUTSIDE_BOB if n in text]
    assert 'kv-orders-prod' in site.get(ALICE, '/api/data/all').get_data(as_text=True)


def test_folders_are_closed_to_other_accounts_of_the_computer(both):
    for d in (both.store.root / TENANT, both.store.root / TENANT / ALICE.id):
        assert d.stat().st_mode & 0o077 == 0


def test_home_page_escapes_the_name(site):
    evil = Person(TENANT, 'dddddddd-0000-0000-0000-000000000004', 'x', '<script>alert(1)</script>')
    site.auth.people[evil.id + evil.tenant] = (evil, Tokens(evil))
    assert '<script>alert(1)' not in site.get(evil, '/').get_data(as_text=True)


def test_state_is_plain_json(both):
    assert json.loads(both.get(ALICE, '/api/state').get_data())['report']['resources'] > 10


def test_people_are_told_when_the_service_stops_by_itself(site):
    assert '30 minutes without use' not in site.get(ALICE, '/').get_data(as_text=True)
    app = hosted_server.create_app(site.store, site.queue, site.auth, site.azure, sweep=False, sleeps=True)
    for path in ('/', '/readme'):
        page = app.test_client().get(path, headers={'X-Test-Person': ALICE.id + ALICE.tenant}).get_data(as_text=True)
        assert '30 minutes without use' in page and 'offline copy' in page
