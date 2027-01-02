"""Hosted mode: reading people's code repositories and wikis, from addresses they typed.

The server must not become a way into its own network, so: https only, certificates are always checked, redirects are not
followed, and an address that leads to a private network is refused unless the admin lists its host in APPTRACE_HOSTS.
A token only goes to the host it was saved for. Nothing in a repository is run, and each copy is deleted after its scan.
"""

import base64
import ipaddress
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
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


def check_address(url, hosts=(), resolve=socket.getaddrinfo):
    """Raises ValueError unless this https address is public, or its host was allowed by the admin."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https' or not host or parts.password:
        raise ValueError('The address must start with https://.')
    if host in hosts:
        return
    try:
        found = {a[4][0] for a in resolve(host, parts.port or 443, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise ValueError(f'{host} was not found.') from None
    if not found or not all(ipaddress.ip_address(a.split('%')[0]).is_global for a in found):
        raise ValueError(f'{host} is on a private network. The person who runs AppTrace can allow it.')


def explain(url, stderr):
    if repo_scan.AZURE_DEVOPS_HOSTS.match(url) and re.search('Authentication failed|401|403|could not read Username', stderr):
        return 'Azure DevOps did not accept the sign-in. Add or renew an access token with Code (read).'
    if re.search('could not read Username|Authentication failed|terminal prompts disabled', stderr):
        return 'Not found, or not public. Outside Azure DevOps, only public repositories can be read.'
    if re.search(r'error: 30[1278]|redirect', stderr):
        return 'This address redirects to another one. Use the address the repository has now.'
    return repo_scan.explain_git_error(url, stderr)


class Repositories:
    """One person's way into repositories: their Azure DevOps token if they saved one, else their own sign-in."""

    def __init__(self, tokens, pat=None, hosts=(), job=None, resolve=socket.getaddrinfo):
        self._tokens, self._pat, self._hosts, self._job, self._resolve = tokens, pat, hosts, job, resolve

    def _env(self, url, home):
        settings = {'http.followRedirects': 'false', 'core.symlinks': 'false', 'core.hooksPath': '/dev/null',
                    'http.lowSpeedLimit': '1000', 'http.lowSpeedTime': '60'}
        if repo_scan.AZURE_DEVOPS_HOSTS.match(url):  # the only host that ever gets a token
            if self._pat:
                settings['http.extraHeader'] = 'Authorization: Basic ' + base64.b64encode(f':{self._pat}'.encode()).decode()
            else:
                settings['http.extraHeader'] = 'Authorization: Bearer ' + self._tokens.token(AZURE_DEVOPS)
        env = {k: os.environ[k] for k in ('PATH', 'HTTPS_PROXY', 'NO_PROXY', 'SSL_CERT_FILE') if k in os.environ}
        env.update(HOME=str(home), LC_ALL='C', GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                   GIT_ALLOW_PROTOCOL='https', GIT_CONFIG_COUNT=str(len(settings)))
        for i, (k, v) in enumerate(settings.items()):  # not on the command line, where other processes could read it
            env[f'GIT_CONFIG_KEY_{i}'], env[f'GIT_CONFIG_VALUE_{i}'] = k, v
        return env

    def _git(self, cmd, env, timeout, folder=None, **_):
        """Run git. It ends when the audit is stopped, takes too long or fills the disk."""
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
            started = time.time()
            try:
                while True:
                    try:
                        p.wait(.5)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if self._job:
                        self._job.check()
                    if time.time() - started > timeout:
                        raise subprocess.TimeoutExpired('git', timeout)
                    if folder and megabytes(folder) > MAX_REPOSITORY_MB:
                        raise ValueError(f'The repository is larger than {MAX_REPOSITORY_MB} MB.')
            finally:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
            read = lambda f: (f.seek(0), f.read(1_000_000).decode(errors='replace'))[1]
            return subprocess.CompletedProcess(cmd, p.returncode, read(out), read(err))

    def check(self, entry):
        """(True, detail) or (False, why not). Only lists the branches."""
        try:
            check_address(entry['url'], self._hosts, self._resolve)
            with tempfile.TemporaryDirectory() as home:
                env = self._env(entry['url'], home)
                return repo_scan.check(entry, env=env, run=self._git, explain=explain)
        except (ValueError, AzureError) as e:
            return False, str(e)

    def scan(self, audit, config):
        with tempfile.TemporaryDirectory(prefix='apptrace-') as top:
            clone, home = Path(top, 'clone'), Path(top, 'home')
            home.mkdir()

            def checkout(entry):
                shutil.rmtree(clone, ignore_errors=True)  # the one before
                url, branch = entry['url'], entry.get('branch')
                try:
                    check_address(url, self._hosts, self._resolve)
                    r = self._git(['git', 'clone', '--depth', '1', '--single-branch', '--no-tags', *(['--branch', branch] if branch else []),
                                   '--', url, str(clone)], self._env(url, home), CLONE_MINUTES * 60, clone)
                except subprocess.TimeoutExpired:
                    return None, f'Timed out after {CLONE_MINUTES} minutes'
                except (ValueError, AzureError) as e:
                    return None, str(e)
                return (clone, None) if r.returncode == 0 else (None, explain(url, r.stderr))

            def commit(folder):
                env = Repositories(None)._env('', home)
                r = self._git(['git', '-C', str(folder), 'rev-parse', '--short', 'HEAD'], env, 20)
                return r.stdout.strip() if r.returncode == 0 else None
            repo_scan.scan(audit, config, checkout, commit, say=lambda *_: self._job and self._job.check())


def megabytes(folder):
    total = 0
    for top, _, names in os.walk(folder):
        for n in names:
            try:
                total += os.lstat(os.path.join(top, n)).st_size
            except OSError:
                pass
    return total / 1e6


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # urllib then reports the redirect as an error, and the token goes nowhere else


def wiki(address, token, hosts=(), job=None, timeout=60, resolve=socket.getaddrinfo):
    """A Confluence client for this address. Raises ConfluenceError if the server won't connect there."""
    try:
        check_address(address, hosts, resolve)
    except ValueError as e:
        raise confluence.ConfluenceError(str(e)) from None
    opener = urllib.request.build_opener(NoRedirects)

    def open(request, timeout):
        if job:
            job.check()
        return opener.open(request, timeout=timeout)
    return confluence.Confluence(address, token, timeout, open, job.sleep if job else time.sleep)


def scan_wiki(audit, config, token, hosts, job):
    connect = lambda address: wiki(address, token, hosts, job) if token else None
    confluence_scan.scan(audit, config, connect, cache_file=None, say=lambda *_: job.check())
