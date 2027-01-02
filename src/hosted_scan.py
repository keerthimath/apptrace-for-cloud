"""Hosted mode: reading people's code repositories and wikis, from addresses they typed.

The server must not become a way into its own network, so: https only, certificates are always checked, redirects are not
followed, and an address that leads to a private network is refused unless the admin lists its host in APPTRACE_HOSTS.
The connection then goes to the very address that was checked, so a name can't lead elsewhere a moment later.
A token only goes to the host it was saved for. Nothing in a repository is run, and each copy is deleted after its scan.
Whatever a repository or wiki holds, reading it takes a limited amount of time, memory and disk.
"""

import base64
import http.client
import ipaddress
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import confluence
import confluence_scan
import repo_scan
from azure_client import AzureError

AZURE_DEVOPS = repo_scan.AZURE_DEVOPS_RESOURCE
REPOSITORY = re.compile(r'https://([A-Za-z0-9._-]+@)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d{1,5})?/[A-Za-z0-9._~%/+-]+')
MAX_REPOSITORIES, MAX_REPOSITORY_MB = 20, 300
CLONE_MINUTES = 10
ANSWER_SECONDS = 120  # for one answer of a wiki, however slowly it comes
SSH = re.compile(r'(?:ssh://)?git@([A-Za-z0-9.-]+)(?::\d+/|[:/])/?([^\s:]+)')
# Git may use this much address space, and is the first to go when the container runs out of memory. Not on macOS.
LIMITED = ['/bin/sh', '-c', 'ulimit -v 1500000 2>/dev/null; echo 1000 2>/dev/null > /proc/self/oom_score_adj; exec "$@"', 'sh']


def web_address(url):
    """The https address of a repository given as git@host:org/repo or ssh://git@host/org/repo. Others stay as they are."""
    m = SSH.fullmatch(str(url or '').strip())
    if not m:
        return url
    host, path = m.group(1).lower(), m.group(2)
    if host in ('ssh.dev.azure.com', 'vs-ssh.visualstudio.com') and re.fullmatch(r'v3/[^/]+/[^/]+/[^/]+', path):
        _, org, project, repo = path.split('/')
        return f'https://dev.azure.com/{org}/{project}/_git/{repo}'
    return f'https://{host}/{path}'


def use_web_addresses(application):
    repos = application.get('repositories')
    if isinstance(repos, list):
        application['repositories'] = [{**r, 'url': web_address(r['url'])} if isinstance(r, dict) and r.get('url') else
                                       web_address(r) if isinstance(r, str) else r for r in repos]


def token_key(url):
    """What a repository's token is saved under: its host, or '' for Azure DevOps, which has several."""
    return '' if repo_scan.AZURE_DEVOPS_HOSTS.match(url) else urllib.parse.urlsplit(url).netloc.rpartition('@')[2].lower()


def token_header(url, token):
    """How each Git host wants an access token. The user name matters to Bitbucket only."""
    user = '' if token_key(url) == '' else 'x-access-token'
    if token_key(url) == 'bitbucket.org':
        user = 'x-bitbucket-api-token-auth' if token.startswith('ATATT') else 'x-token-auth'
    return 'Authorization: Basic ' + base64.b64encode(f'{user}:{token}'.encode()).decode()


def check_settings(application):
    """Raises ValueError if the (already tidied) settings name something the hosted server won't read."""
    repos, wiki = application.get('repositories') or [], application.get('confluence') or {}
    if len(repos) > MAX_REPOSITORIES:
        raise ValueError(f'At most {MAX_REPOSITORIES} repositories.')
    for r in repos:
        if not REPOSITORY.fullmatch(r.get('url') or ''):
            raise ValueError('Each repository needs an https:// address, such as https://github.com/org/repo. Folders and git@ '
                             'addresses only work in the local app.')
    if wiki and not wiki['url'].startswith('https://'):
        raise ValueError('The Confluence address must start with https://.')


def public(address):
    """Is this IP address on the internet? Also looks inside IPv6 addresses that stand for an IPv4 one."""
    ip = ipaddress.ip_address(address.split('%')[0])
    inner = ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or (ipaddress.ip_address(int(ip) & 0xffffffff) if ip in NAT64 else None))
    return ip.is_global and not ip.is_multicast and str(ip) != AZURE_PLATFORM and (not inner or public(str(inner)))


NAT64, AZURE_PLATFORM = ipaddress.ip_network('64:ff9b::/96'), '168.63.129.16'  # a public number, but it is Azure's inside


def check_address(url, hosts=(), resolve=socket.getaddrinfo):
    """The IP addresses to connect to, or none if the admin allowed this host (then any will do). Raises ValueError unless
    this https address is public or allowed."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https' or not host or parts.password:
        raise ValueError('The address must start with https://.')
    if host in hosts:
        return []
    try:
        found = list(dict.fromkeys(a[4][0] for a in resolve(host, parts.port or 443, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        raise ValueError(f'{host} was not found.') from None
    if not found or not all(map(public, found)):
        raise ValueError(f'{host} is on a private network. The person who runs AppTrace can allow it.')
    return found


def explain(url, stderr, token=False):
    host = token_key(url)
    refused = re.search(r'Authentication failed|\b40[13]\b|could not read (Username|Password)|terminal prompts disabled', stderr)
    if refused and not host:
        return 'Azure DevOps did not accept the sign-in. Add or renew an access token with Code (read).'
    if refused or (re.search('not found', stderr, re.I) and 'Remote branch' not in stderr):
        return f"{host} did not accept the token, or it can't read this repository." if token else \
            f'Not found, or private. For a private repository, add an access token for {host}.'
    if re.search(r'error: 30[1278]|redirect', stderr):
        return 'This address redirects to another one. Use the address the repository has now.'
    return repo_scan.explain_git_error(url, stderr)


class Repositories:
    """One person's way into repositories: the token they saved for its host. Azure DevOps without one: their own sign-in."""

    def __init__(self, tokens, saved=None, hosts=(), job=None, resolve=socket.getaddrinfo, seconds=None):
        """saved: {token_key: token}. seconds: for everything together."""
        self._tokens, self._saved, self._hosts, self._job, self._resolve = tokens, saved or {}, hosts, job, resolve
        self._until = seconds and time.time() + seconds

    def _env(self, url, home, addresses=()):
        settings = {'http.followRedirects': 'false', 'core.symlinks': 'false', 'core.hooksPath': '/dev/null',
                    'http.lowSpeedLimit': '1000', 'http.lowSpeedTime': '60'}
        if url:
            parts, key = urllib.parse.urlsplit(url), token_key(url)
            to_this_host = f'http.https://{parts.netloc.rpartition("@")[2]}/.extraHeader'
            if self._saved.get(key):
                settings[to_this_host] = token_header(url, self._saved[key])
            elif repo_scan.AZURE_DEVOPS_HOSTS.match(url):  # the only host that gets the person's own sign-in
                settings[to_this_host] = 'Authorization: Bearer ' + self._tokens.token(AZURE_DEVOPS)
            if addresses:
                only = [a for a in addresses if ':' not in a] or [f'[{a}]' for a in addresses]
                settings['http.curloptResolve'] = f'{parts.hostname}:{parts.port or 443}:{",".join(only)}'
        env = {k: os.environ[k] for k in ('PATH', 'HTTPS_PROXY', 'NO_PROXY', 'SSL_CERT_FILE') if k in os.environ}
        env.update(HOME=str(home), LC_ALL='C', GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                   GIT_ALLOW_PROTOCOL='https', GIT_CONFIG_COUNT=str(len(settings)))
        for i, (k, v) in enumerate(settings.items()):  # not on the command line, where other processes could read it
            env[f'GIT_CONFIG_KEY_{i}'], env[f'GIT_CONFIG_VALUE_{i}'] = k, v
        return env

    def _git(self, cmd, env, timeout, folder=None, **_):
        """Run git. It ends when the audit is stopped, takes too long or fills the disk."""
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            p = subprocess.Popen(LIMITED + cmd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
            until = min(time.time() + timeout, self._until or float('inf'))
            try:
                while True:
                    try:
                        p.wait(.5)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if self._job:
                        self._job.check()
                    if time.time() > until:
                        raise subprocess.TimeoutExpired('git', timeout)
                    if os.fstat(out.fileno()).st_size + os.fstat(err.fileno()).st_size > 20e6:
                        raise ValueError('The repository has too many branches to list.')
                    if folder and megabytes(folder, MAX_REPOSITORY_MB) > MAX_REPOSITORY_MB:
                        raise ValueError(f'The repository is larger than {MAX_REPOSITORY_MB} MB or has too many files.')
            finally:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
            read = lambda f: (f.seek(0), f.read(1_000_000).decode(errors='replace'))[1]
            return subprocess.CompletedProcess(cmd, p.returncode, read(out), read(err))

    def _explain(self, url, stderr):
        return explain(url, stderr, token=bool(self._saved.get(token_key(url))))

    def _tries(self, url):
        """The address, without a user name. GitLab redirects to the one with .git, and redirects aren't followed."""
        parts = urllib.parse.urlsplit(url)
        plain = f'https://{parts.netloc.rpartition("@")[2]}{parts.path.rstrip("/")}'
        return [plain] if token_key(url) == '' or plain.endswith('.git') else [plain, plain + '.git']

    def check(self, entry):
        """(True, detail) or (False, why not). Only lists the branches."""
        try:
            if self._until and time.time() > self._until:
                return False, 'Not tested: the others took too long. Test again with fewer.'
            addresses = check_address(entry['url'], self._hosts, self._resolve)
            with tempfile.TemporaryDirectory() as home:
                for url in self._tries(entry['url']):
                    ok, detail = repo_scan.check({**entry, 'url': url}, env=self._env(url, home, addresses), run=self._git, explain=self._explain)
                    if ok or 'redirects' not in detail:
                        break
                return ok, detail
        except (ValueError, AzureError) as e:
            return False, str(e)

    def scan(self, audit, config):
        with tempfile.TemporaryDirectory(prefix='apptrace-') as top:
            clone, home = Path(top, 'clone'), Path(top, 'home')
            home.mkdir()

            def checkout(entry):
                branch, error = entry.get('branch'), None
                try:
                    addresses = check_address(entry['url'], self._hosts, self._resolve)
                    for url in self._tries(entry['url']):
                        shutil.rmtree(clone, ignore_errors=True)  # the one before
                        r = self._git(['git', 'clone', '--depth', '1', '--single-branch', '--no-tags', *(['--branch', branch] if branch else []),
                                       '--', url, str(clone)], self._env(url, home, addresses), CLONE_MINUTES * 60, clone)
                        if r.returncode == 0:
                            return clone, None
                        error = self._explain(url, r.stderr)
                        if 'redirects' not in error:
                            break
                    return None, error
                except subprocess.TimeoutExpired:
                    return None, f'Timed out after {CLONE_MINUTES} minutes'
                except (ValueError, AzureError) as e:
                    return None, str(e)

            def commit(folder):
                env = Repositories(None)._env('', home)
                r = self._git(['git', '-C', str(folder), 'rev-parse', '--short', 'HEAD'], env, 20)
                return r.stdout.strip() if r.returncode == 0 else None
            check = self._job.check if self._job else lambda: None
            repo_scan.scan(audit, config, checkout, commit, say=lambda *_: check(), step=check)


def megabytes(folder, enough=float('inf')):
    """What a folder takes on disk, counting at least 4 KB for a file. Stops counting when it's more than enough."""
    total = 0
    for top, _, names in os.walk(folder):
        for n in names:
            try:
                total += max(4096, os.lstat(os.path.join(top, n)).st_size)
            except OSError:
                pass
        if total / 1e6 > enough:
            break
    return total / 1e6


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # urllib then reports the redirect as an error, and the token goes nowhere else


class CheckedConnections(urllib.request.HTTPSHandler):
    """https connections to addresses that passed check_address(), each checked when it is made."""

    def __init__(self, hosts, resolve):
        context = ssl.create_default_context()
        super().__init__(context=context)
        self._checked, self._hosts, self._resolve, self.socket = context, hosts, resolve, None

    def https_open(self, request):
        handler = self

        class Connection(http.client.HTTPSConnection):
            def connect(self):
                if not self._tunnel_host:  # through a proxy, the proxy decides
                    host = f'[{self.host}]' if ':' in self.host else self.host
                    found = check_address(f'https://{host}:{self.port}', handler._hosts, handler._resolve)
                    if found:
                        to = next((a for a in found if ':' not in a), found[0])
                        self._create_connection = lambda address, *rest: socket.create_connection((to, address[1]), *rest)
                super().connect()
                handler.socket = self.sock
        return self.do_open(Connection, request, context=self._checked)

    def cut(self):
        try:
            socket.socket.shutdown(self.socket, socket.SHUT_RDWR)  # reading then ends, also in another thread
        except (OSError, TypeError):  # already closed, or none yet
            pass


class Timed:
    """An answer that must be complete by a certain time. The timer cuts the connection when it isn't."""

    def __init__(self, answer, timer, until):
        self._answer, self._timer, self._until = answer, timer, until

    def __enter__(self):
        return self

    def read(self, most=confluence.MAX_ANSWER_BYTES):
        data = self._answer.read(most)
        if time.monotonic() > self._until:  # what there is may be cut off
            raise TimeoutError('the answer took too long')
        return data

    def __exit__(self, *_):
        self._timer.cancel()
        self._answer.close()


def checked_open(hosts=(), job=None, resolve=socket.getaddrinfo):
    """Like urllib's urlopen, but only to addresses the server may connect to, without redirects, and not forever."""
    def open(request, timeout):
        if job:
            job.check()
        connections = CheckedConnections(hosts, resolve)
        opener = urllib.request.build_opener(NoRedirects, connections)
        timer, until = threading.Timer(ANSWER_SECONDS, connections.cut), time.monotonic() + ANSWER_SECONDS
        timer.daemon = True
        timer.start()
        try:
            return Timed(opener.open(request, timeout=timeout), timer, until)
        except BaseException:
            timer.cancel()
            raise
    return open


def wiki(address, token, hosts=(), job=None, timeout=60, resolve=socket.getaddrinfo):
    """A Confluence client for this address. Raises ConfluenceError if the server won't connect there."""
    try:
        check_address(address, hosts, resolve)
    except ValueError as e:
        raise confluence.ConfluenceError(str(e)) from None
    return confluence.Confluence(address, token, timeout, checked_open(hosts, job, resolve), job.sleep if job else time.sleep)


def scan_wiki(audit, config, token, hosts, job):
    connect = lambda address: wiki(address, token, hosts, job) if token else None
    confluence_scan.scan(audit, config, connect, cache_file=None, say=lambda *_: job.check())
