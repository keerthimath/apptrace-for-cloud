"""Hosted mode's storage, vault and scans: what is sent where, against stand-ins."""

import io
import json
import socket
import subprocess
import urllib.error
import urllib.request

import pytest

import confluence
import hosted_azure
import hosted_scan
from azure_client import AzureError
from hosted_azure import BlobFiles, FolderFiles, VaultSecrets
from hosted_jobs import Job, Stopped
from hosted_scan import AZURE_DEVOPS, Repositories, check_address

ACCOUNT, VAULT = 'https://contosoapptrace.blob.core.windows.net/apptrace', 'https://kv-apptrace.vault.azure.net'
NAME = 'reports/11111111-1111-1111-1111-111111111111/aaaaaaaa-0000-0000-0000-000000000001/audit-20270101_000000.zip'


class Answer:
    def __init__(self, status=200, content=b'', data=None):
        self.status_code, self.content, self._data = status, content, data

    def json(self):
        return self._data


class Session:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def request(self, method, url, headers, **kw):
        self.calls.append((method, url, headers, kw))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(hosted_azure.time, 'sleep', lambda s: None)


token = lambda resource: f'token for {resource}'


def test_blobs_are_written_read_listed_and_deleted():
    page = lambda names, more: Answer(content=('<?xml version="1.0"?><EnumerationResults><Blobs>' + ''.join(f'<Blob><Name>{n}</Name></Blob>' for n in names)
                                               + f'</Blobs><NextMarker>{more}</NextMarker></EnumerationResults>').encode())
    s = Session(Answer(201), Answer(content=b'zip'), Answer(404), page(['a', 'b'], 'm1'), page(['c'], ''), Answer(202), Answer(404))
    files = BlobFiles(ACCOUNT, token, s)
    files.put(NAME, b'zip')
    assert files.get(NAME) == b'zip' and files.get(NAME) is None
    assert files.list('reports/') == ['a', 'b', 'c']
    files.delete(NAME)
    files.delete(NAME)
    assert all(h['Authorization'] == 'Bearer token for https://storage.azure.com' and kw['allow_redirects'] is False for _, _, h, kw in s.calls)
    assert s.calls[0][:2] == ('PUT', f'{ACCOUNT}/{NAME}') and 'marker=m1' in s.calls[4][1]


@pytest.mark.parametrize('make', [lambda tmp: BlobFiles(ACCOUNT, token, Session()), FolderFiles])
@pytest.mark.parametrize('name', ['', '/etc/passwd', '../x', 'reports/../x', 'reports/x?comp=acl', 'reports/a b', 'reports//x', 'reports/x.zip\n'])
def test_odd_file_names_are_refused(tmp_path, make, name):
    for call in (lambda f: f.get(name), lambda f: f.put(name, b''), lambda f: f.delete(name)):
        with pytest.raises(ValueError):
            call(make(tmp_path))


def test_a_busy_service_is_tried_again_and_a_refusal_is_not():
    s = Session(Answer(503), urllib.error.URLError('x'), Answer(201))
    BlobFiles(ACCOUNT, token, s).put(NAME, b'x')
    assert len(s.calls) == 3
    s = Session(Answer(403, b'<Error>secret detail</Error>'))
    with pytest.raises(AzureError, match='403') as e:
        BlobFiles(ACCOUNT, token, s).put(NAME, b'x')
    assert len(s.calls) == 1 and 'detail' not in str(e.value)


def test_a_secret_gets_a_new_name_each_time_and_only_our_names_are_read():
    s = Session(Answer(), Answer(), Answer(data={'value': 'v1'}), Answer(404), Answer())
    vault = VaultSecrets(VAULT, token, s)
    a, b = vault.put('v1'), vault.put('v2')
    assert a != b and vault.get(a) == 'v1' and vault.get(b) is None
    vault.delete(a)
    assert json.loads(s.calls[0][3]['data']) == {'value': 'v1'} and 'v1' not in s.calls[0][1]
    for name in ('other-secret', '../keys/x', a + '/versions', ''):
        with pytest.raises(ValueError):
            vault.get(name)


def test_only_https_addresses_are_used_for_storage_and_vault():
    for bad in ('http://x.example', 'https://x.example/a/b', 'https://x.example?y', 'https://u@x.example'):
        with pytest.raises(ValueError):
            VaultSecrets(bad, token, Session())


# ---------------------------------------------------------------- addresses people typed

def resolves_to(*ips):
    return lambda host, port, type: [(0, 0, 0, '', (ip, port)) for ip in ips]


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.4', '172.16.0.1', '192.168.1.1', '169.254.169.254', '100.64.0.1', '0.0.0.0', '::1', 'fe80::1%eth0', 'fd00::1', '::ffff:10.0.0.4'])
def test_private_addresses_are_refused_unless_the_admin_allows_the_host(ip):
    for found in ((ip,), ('140.82.112.3', ip)):  # one private answer among public ones is enough
        with pytest.raises(ValueError, match='private network'):
            check_address('https://wiki.contoso.example', (), resolves_to(*found))
    check_address('https://wiki.contoso.example', ('wiki.contoso.example',), resolves_to(ip))


def test_other_addresses():
    check_address('https://github.com/o/r', (), resolves_to('140.82.112.3'))
    for bad in ('http://github.com', 'file:///etc/passwd', 'https://a:b@github.com/x', 'https://'):
        with pytest.raises(ValueError):
            check_address(bad, (), resolves_to('140.82.112.3'))

    def unknown(*a, **k):
        raise socket.gaierror
    with pytest.raises(ValueError, match='not found'):
        check_address('https://nowhere.example', (), unknown)


class Tokens:
    def token(self, resource):
        assert resource == AZURE_DEVOPS
        return 'my-own-sign-in'


def header(way_in, url):
    env = way_in._env(url, '/home')
    return {env[f'GIT_CONFIG_KEY_{i}']: env[f'GIT_CONFIG_VALUE_{i}'] for i in range(int(env['GIT_CONFIG_COUNT']))}.get('http.extraHeader')


def test_only_azure_devops_gets_a_token():
    for url in ('https://dev.azure.com/o/p/_git/r', 'https://o@dev.azure.com/o/p/_git/r', 'https://o.visualstudio.com/p/_git/r'):
        assert header(Repositories(Tokens()), url) == 'Authorization: Bearer my-own-sign-in'
        assert header(Repositories(Tokens(), 'pat'), url).startswith('Authorization: Basic ')
    for url in ('https://github.com/o/r', 'https://dev.azure.com.evil.example/o', 'https://evil.example/dev.azure.com/', 'https://dev.azure.com@evil.example/x',
                'https://evil.example/@dev.azure.com/'):
        assert header(Repositories(Tokens(), 'pat'), url) is None, url


def test_git_knows_nothing_of_this_server(monkeypatch):
    for name in ('IDENTITY_HEADER', 'IDENTITY_ENDPOINT', 'APPTRACE_VAULT'):
        monkeypatch.setenv(name, 'x')
    env = Repositories(Tokens())._env('https://github.com/o/r', '/home')
    assert not [k for k in env if k.startswith(('IDENTITY', 'APPTRACE'))]
    assert env['GIT_ALLOW_PROTOCOL'] == 'https' and env['GIT_CONFIG_GLOBAL'] == '/dev/null' and env['GIT_TERMINAL_PROMPT'] == '0'


@pytest.fixture
def repository(tmp_path):
    """A repository with a link that points outside it."""
    (tmp_path / 'outside.txt').write_text('https://kv-orders-prod.vault.azure.net')
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'app.json').write_text('{"url": "https://storders.blob.core.windows.net"}')
    (repo / 'link.json').symlink_to(tmp_path / 'outside.txt')
    git = lambda *a: subprocess.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=x@example.com', *a], check=True, capture_output=True)
    git('init', '-b', 'main')
    git('add', '.')
    git('commit', '-m', 'x')
    return repo


def scan(tmp_path, monkeypatch, repository, job=None):
    audit = tmp_path / 'audit'
    (audit / '01-overview').mkdir(parents=True)
    rid = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.{}'
    (audit / '01-overview' / 'all-resources.json').write_text(json.dumps([
        {'id': rid.format('Storage/storageAccounts/storders'), 'name': 'storders', 'type': 'Microsoft.Storage/storageAccounts'},
        {'id': rid.format('KeyVault/vaults/kv-orders-prod'), 'name': 'kv-orders-prod', 'type': 'Microsoft.KeyVault/vaults'}]))
    way_in = Repositories(Tokens(), job=job, resolve=resolves_to('140.82.112.3'))
    real = way_in._env

    def env(url, home):  # the address leads to the local repository instead
        e = real(url, home)
        n = int(e['GIT_CONFIG_COUNT'])
        return {**e, 'GIT_ALLOW_PROTOCOL': 'https:file', 'GIT_CONFIG_COUNT': str(n + 1), f'GIT_CONFIG_KEY_{n}': f'url.file://{repository}.insteadOf',
                f'GIT_CONFIG_VALUE_{n}': 'https://github.com/contoso/orders'}
    monkeypatch.setattr(way_in, '_env', env)
    way_in.scan(audit, {'application': {'repositories': [{'url': 'https://github.com/contoso/orders'}]}})
    return json.loads((audit / '11-repos' / 'repo-scan.json').read_text())


def test_a_repository_is_scanned_and_links_out_of_it_are_not_followed(tmp_path, monkeypatch, repository, capsys):
    made = []
    real = hosted_scan.tempfile.TemporaryDirectory
    monkeypatch.setattr(hosted_scan.tempfile, 'TemporaryDirectory', lambda *a, **k: made.append(real(*a, dir=tmp_path, **k)) or made[-1])
    found = scan(tmp_path, monkeypatch, repository)
    assert {r['resourceId'].rsplit('/', 1)[1] for r in found['references']} == {'storders'}
    assert found['repositories'][0]['commit'] and made and not hosted_scan.Path(made[0].name).exists()  # the copy is gone
    assert not capsys.readouterr().out


def test_stopping_the_audit_stops_git(tmp_path, monkeypatch, repository):
    job = Job(30)
    job.stop()
    with pytest.raises(Stopped):
        Repositories(Tokens(), job=job)._git(['sleep', '30'], {'PATH': '/bin:/usr/bin'}, 60)
    with pytest.raises(Stopped):
        scan(tmp_path, monkeypatch, repository, job)


def test_a_repository_that_is_too_large_is_given_up(tmp_path, monkeypatch):
    (tmp_path / 'big').write_bytes(b'x' * 2_000_000)
    monkeypatch.setattr(hosted_scan, 'MAX_REPOSITORY_MB', 1)
    with pytest.raises(ValueError, match='larger'):
        Repositories(Tokens())._git(['sleep', '30'], {'PATH': '/bin:/usr/bin'}, 60, tmp_path)


def test_a_wiki_cannot_pass_the_token_on(monkeypatch):
    """A redirect is an error, so the token never reaches another host."""
    sent = []

    class Redirecting(urllib.request.HTTPSHandler):
        def https_open(self, request):
            sent.append(request.full_url)
            from email.message import Message
            headers = Message()
            headers['Location'] = 'https://evil.example/'
            answer = urllib.request.addinfourl(io.BytesIO(b''), headers, request.full_url, 302)
            answer.msg = 'Found'
            return answer
    real = urllib.request.build_opener
    monkeypatch.setattr(hosted_scan.urllib.request, 'build_opener', lambda *h: real(*h, Redirecting))
    client = hosted_scan.wiki('https://wiki.contoso.example', 'wiki-secret', resolve=resolves_to('140.82.112.3'))
    with pytest.raises(confluence.ConfluenceError, match='302'):
        client.check()
    assert sent == ['https://wiki.contoso.example/rest/api/user/current']
    with pytest.raises(confluence.ConfluenceError, match='private'):
        hosted_scan.wiki('https://wiki.contoso.example', 'wiki-secret', resolve=resolves_to('10.0.0.4'))
