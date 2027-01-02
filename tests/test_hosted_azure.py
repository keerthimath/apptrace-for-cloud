"""Hosted mode's storage, vault and scans: what is sent where, against stand-ins."""

import base64
import contextlib
import http.server
import io
import json
import os
import socket
import ssl
import subprocess
import threading
import time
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


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.4', '172.16.0.1', '192.168.1.1', '169.254.169.254', '100.64.0.1', '0.0.0.0', '::1', 'fe80::1%eth0', 'fd00::1', '::ffff:10.0.0.4',
                                '64:ff9b::a00:4', '2002:a00:4::1', '224.0.0.1', '168.63.129.16'])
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
    found = {env[f'GIT_CONFIG_KEY_{i}']: env[f'GIT_CONFIG_VALUE_{i}'] for i in range(int(env['GIT_CONFIG_COUNT']))}
    assert 'http.extraHeader' not in found  # one for every host
    headers = {k: v for k, v in found.items() if 'extraHeader' in k}
    host = url.split('/')[2].rpartition('@')[2]
    assert set(headers) <= {f'http.https://{host}/.extraHeader'}
    return next(iter(headers.values()), None)


def basic(user, token):
    return 'Authorization: Basic ' + base64.b64encode(f'{user}:{token}'.encode()).decode()


def test_a_token_only_goes_to_its_own_host():
    for url in ('https://dev.azure.com/o/p/_git/r', 'https://o@dev.azure.com/o/p/_git/r', 'https://o.visualstudio.com/p/_git/r'):
        assert header(Repositories(Tokens()), url) == 'Authorization: Bearer my-own-sign-in'
        assert header(Repositories(Tokens(), {'': 'pat', 'github.com': 'other'}), url) == basic('', 'pat')
    for url in ('https://github.com/o/r', 'https://dev.azure.com.evil.example/o', 'https://evil.example/dev.azure.com/', 'https://dev.azure.com@evil.example/x',
                'https://evil.example/@dev.azure.com/'):
        assert header(Repositories(Tokens(), {'': 'pat', 'gitlab.com': 'other'}), url) is None, url
    saved = Repositories(Tokens(), {'github.com': 'a', 'gitlab.com': 'b', 'bitbucket.org': 'c', 'git.contoso.example:8443': 'd'})
    for url, expected in (('https://github.com/o/r', basic('x-access-token', 'a')), ('https://me@GitHub.com/o/r', basic('x-access-token', 'a')),
                          ('https://gitlab.com/g/s/r', basic('x-access-token', 'b')), ('https://bitbucket.org/w/r', basic('x-token-auth', 'c')),
                          ('https://git.contoso.example:8443/r', basic('x-access-token', 'd')), ('https://git.contoso.example/r', None),
                          ('https://github.com.evil.example/o', None), ('https://github.com@evil.example/o', None), ('https://evil.example/@github.com/', None)):
        assert header(saved, url) == expected, url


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

    def env(url, home, addresses=()):  # the address leads to the local repository instead
        e = real(url, home, addresses)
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
    monkeypatch.setattr(hosted_scan.urllib.request, 'build_opener', lambda *h: real(*h[:-1], Redirecting))
    client = hosted_scan.wiki('https://wiki.contoso.example', 'wiki-secret', resolve=resolves_to('140.82.112.3'))
    with pytest.raises(confluence.ConfluenceError, match='302'):
        client.check()
    assert sent == ['https://wiki.contoso.example/rest/api/user/current']
    with pytest.raises(confluence.ConfluenceError, match='private'):
        hosted_scan.wiki('https://wiki.contoso.example', 'wiki-secret', resolve=resolves_to('10.0.0.4'))


def test_a_link_in_a_wikis_answer_cannot_lead_elsewhere():
    client = confluence.Confluence('https://wiki.contoso.example', 'wiki-secret', open=lambda *a, **k: pytest.fail('it was followed'))
    for link in ('http://169.254.169.254/metadata', 'https://internal.contoso.example/x', '@internal.contoso.example/x', '.evil.example/x',
                 'http://wiki.contoso.example/x', 'https://wiki.contoso.example:8443/x', ':8443/x', 'https://wiki.contoso.example@evil.example/'):
        with pytest.raises(confluence.ConfluenceError, match='another server'):
            client.get(link, raw=True)


@pytest.fixture
def contoso_https(tmp_path, monkeypatch):
    """Starts https servers that are git.contoso.example. Gives (start, address of the certificate)."""
    key, cert = tmp_path / 'key.pem', tmp_path / 'cert.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-keyout', str(key), '-out', str(cert),
                    '-subj', '/CN=git.contoso.example', '-addext', 'subjectAltName=DNS:git.contoso.example'], check=True, capture_output=True)
    monkeypatch.setattr(hosted_scan, 'public', lambda a: True)  # the stand-in runs on this computer
    monkeypatch.delenv('HTTPS_PROXY', raising=False)
    monkeypatch.delenv('https_proxy', raising=False)
    servers = []

    def start(handler):
        handler.log_message = lambda *a: None
        s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        s.socket = context.wrap_socket(s.socket, server_side=True)
        close = s.shutdown_request

        def say_goodbye(connection):  # end TLS properly: git on Linux (GnuTLS) takes anything else for a cut-off answer
            with contextlib.suppress(OSError, ValueError):
                connection.settimeout(2)
                connection.unwrap()
            close(connection)
        s.shutdown_request = say_goodbye
        threading.Thread(target=s.serve_forever, daemon=True).start()
        servers.append(s)
        return f'https://git.contoso.example:{s.server_port}'
    yield start, cert
    for s in servers:
        s.shutdown()
        s.server_close()


def test_a_private_repository_is_read_with_its_token(tmp_path, monkeypatch, repository, contoso_https):
    """A real git server with a sign-in. The name leads nowhere: only the address that was checked is used."""
    start, cert = contoso_https
    subprocess.run(['git', 'clone', '--bare', str(repository), str(tmp_path / 'served' / 'orders.git')], check=True, capture_output=True)
    asked = []

    class Git(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            path, _, query = self.path.partition('?')
            if not path.startswith('/team/orders.git/'):  # what GitLab does with an address without .git
                self.send_response(301)
                self.send_header('Location', self.path.replace('/team/orders/', '/team/orders.git/'))
                self.end_headers()
                return
            if self.headers.get('Authorization') != basic('x-access-token', 'right').split(': ')[1]:
                self.send_response(401)
                self.send_header('WWW-Authenticate', 'Basic realm="x"')
                self.end_headers()
                return
            r = subprocess.run(['git', 'http-backend'], input=self.rfile.read(int(self.headers.get('Content-Length') or 0)), capture_output=True, env={
                **os.environ, 'GIT_PROJECT_ROOT': str(tmp_path / 'served'), 'GIT_HTTP_EXPORT_ALL': '1', 'PATH_INFO': path.removeprefix('/team'), 'QUERY_STRING': query,
                'REQUEST_METHOD': self.command, 'CONTENT_TYPE': self.headers.get('Content-Type', ''), 'HTTP_CONTENT_ENCODING': self.headers.get('Content-Encoding', '')})
            head, _, answer = r.stdout.partition(b'\r\n\r\n')
            self.send_response(200)
            for line in head.decode().split('\r\n'):
                self.send_header(*line.split(': ', 1))
            self.end_headers()
            self.wfile.write(answer)
        do_POST = do_GET
    address = start(Git)
    host = address.removeprefix('https://')
    real = Repositories._env
    monkeypatch.setattr(Repositories, '_env', lambda self, *a: {**real(self, *a), 'GIT_SSL_CAINFO': str(cert)})
    way_in = lambda saved: Repositories(Tokens(), saved, resolve=resolves_to('127.0.0.1'))
    entry = {'url': address + '/team/orders', 'branch': 'main'}
    assert way_in({host: 'right'}).check(entry) == (True, '1 branches')
    ok, why = way_in({host: 'wrong'}).check(entry)
    assert not ok and 'did not accept the token' in why
    ok, why = way_in({'github.com': 'right', '': 'right'}).check(entry)
    assert not ok and f'add an access token for {host}' in why
    audit = tmp_path / 'audit'
    (audit / '01-overview').mkdir(parents=True)
    (audit / '01-overview' / 'all-resources.json').write_text('[]')
    way_in({host: 'right'}).scan(audit, {'application': {'repositories': [entry]}})
    found = json.loads((audit / '11-repos' / 'repo-scan.json').read_text())['repositories'][0]
    assert found['commit'] and found['files'] == 2 and not found.get('error')


def test_a_wiki_is_reached_at_the_checked_address_and_cannot_answer_forever(monkeypatch, contoso_https):
    start, cert = contoso_https

    class Slow(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            if self.path.endswith('/slow'):
                try:
                    for _ in range(100):
                        self.wfile.write(b' ')
                        threading.Event().wait(.1)  # time.sleep does nothing in these tests
                except OSError:
                    return
            self.wfile.write(b'{"displayName": "Alice"}')
    address = start(Slow)
    real = ssl.create_default_context
    monkeypatch.setattr(hosted_scan.ssl, 'create_default_context', lambda: real(cafile=str(cert)))
    client = hosted_scan.wiki(address, 'x', resolve=resolves_to('127.0.0.1'))
    assert client.check() == 'Alice'
    monkeypatch.setattr(hosted_scan, 'ANSWER_SECONDS', .5)
    started = time.time()
    with pytest.raises(confluence.ConfluenceError):
        client.get('/slow')
    assert time.time() - started < 5
    answers = iter([('140.82.112.3',), ('10.0.0.4',)])  # the name leads elsewhere by the time of the connection
    monkeypatch.setattr(hosted_scan, 'public', lambda ip: ip != '10.0.0.4')
    client = hosted_scan.wiki(address, 'x', resolve=lambda *a, **k: resolves_to(*next(answers))(*a, **k))
    with pytest.raises(confluence.ConfluenceError, match='private network'):
        client.check()


def test_many_small_files_count(tmp_path, monkeypatch):
    for i in range(300):
        (tmp_path / str(i)).touch()
    monkeypatch.setattr(hosted_scan, 'MAX_REPOSITORY_MB', 1)
    with pytest.raises(ValueError, match='too many files'):
        Repositories(Tokens())._git(['sleep', '30'], {'PATH': '/bin:/usr/bin'}, 60, tmp_path)
