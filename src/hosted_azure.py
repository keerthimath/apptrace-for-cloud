"""Hosted mode: where what must outlive the running copy is kept.

  Files    reports, settings and shares: a blob container in Azure, or a folder when trying it out
  Secrets  people's access tokens: Key Vault in Azure, or this process's memory when trying it out

In Azure the app's managed identity gets in, so there is no key or connection string. Only server code names files and
secrets; nothing from a request ends up in a name without having been checked first.
"""

import json
import re
import secrets
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from azure_client import AzureError

STORAGE, VAULT = 'https://storage.azure.com', 'https://vault.azure.net'
NAME = re.compile(r'[a-z]+(/[A-Za-z0-9_-]+)*(\.[a-z]+)?')


class IdentityTokens:
    """Access tokens of the app's own managed identity, for its storage and its vault only."""

    def __init__(self, client_id):
        self._client_id, self._cache, self._lock = client_id, {}, threading.Lock()

    def __call__(self, resource):
        with self._lock:
            token, until = self._cache.get(resource, (None, 0))
            if until - time.time() > 300:
                return token
            import msal
            import requests
            identity = msal.ManagedIdentityClient(msal.UserAssignedManagedIdentity(client_id=self._client_id), http_client=requests.Session())
            try:
                result = identity.acquire_token_for_client(resource=resource)
            except Exception as e:  # MSAL and requests raise many kinds
                raise AzureError(f"The app's managed identity could not be used ({type(e).__name__})") from None
            if 'access_token' not in result:
                raise AzureError("The app's managed identity gave no token")
            self._cache[resource] = result['access_token'], time.time() + int(result.get('expires_in') or 0)
            return result['access_token']


class Service:
    """Calls to one Azure address, with a few retries. Errors say what failed, never what was sent."""

    def __init__(self, address, resource, token, what, session=None):
        if not re.fullmatch(r'https://[a-z0-9.-]+(/[a-z0-9-]+)?', address):
            raise ValueError(f'Not an address for {what}: {address}')
        if session is None:
            import requests
            session = requests.Session()
        self._address, self._resource, self._token, self._what, self._session = address, resource, token, what, session

    def call(self, method, path, ok, headers=None, **kw):
        status = None
        for attempt in range(4):
            if attempt:
                time.sleep(attempt)
            try:
                r = self._session.request(method, self._address + path, timeout=60, allow_redirects=False,
                                          headers={'Authorization': 'Bearer ' + self._token(self._resource), **(headers or {})}, **kw)
            except OSError:  # requests' errors are OSErrors
                continue
            status = r.status_code
            if status in ok:
                return r
            if status not in (408, 429, 500, 502, 503, 504):
                break
        raise AzureError(f'{self._what} could not be used ({status or "no answer"}). Try again in a few minutes.', status)


def _checked(name):
    if not NAME.fullmatch(name):
        raise ValueError('Not a file name')
    return name


class BlobFiles:
    def __init__(self, container, token, session=None):
        """container: https://<account>.blob.core.windows.net/<container>"""
        self._service = Service(container.rstrip('/'), STORAGE, token, 'The storage for reports', session)
        self._version = {'x-ms-version': '2023-11-03'}

    def get(self, name):
        r = self._service.call('GET', '/' + _checked(name), (200, 404), self._version)
        return r.content if r.status_code == 200 else None

    def put(self, name, data):
        self._service.call('PUT', '/' + _checked(name), (201,), {**self._version, 'x-ms-blob-type': 'BlockBlob',
                                                                 'Content-Type': 'application/octet-stream'}, data=data)

    def delete(self, name):
        self._service.call('DELETE', '/' + _checked(name), (202, 404), self._version)

    def list(self, prefix):
        names, marker = [], ''
        while True:
            query = urllib.parse.urlencode({'restype': 'container', 'comp': 'list', 'prefix': prefix, 'marker': marker})
            page = ElementTree.fromstring(self._service.call('GET', '?' + query, (200,), self._version).content)
            names += [n.text for n in page.iterfind('Blobs/Blob/Name')]
            marker = page.findtext('NextMarker') or ''
            if not marker:
                return names


class FolderFiles:
    """The same, in a folder of this computer."""

    def __init__(self, root):
        self._root = Path(root)

    def get(self, name):
        try:
            return (self._root / _checked(name)).read_bytes()
        except FileNotFoundError:
            return None

    def put(self, name, data):
        path = self._root / _checked(name)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        part = path.with_name(path.name + '.part')
        part.write_bytes(data)
        part.replace(path)

    def delete(self, name):
        (self._root / _checked(name)).unlink(missing_ok=True)

    def list(self, prefix):
        found = (p.relative_to(self._root).as_posix() for p in self._root.rglob('*') if p.is_file() and p.suffix != '.part')
        return sorted(n for n in found if n.startswith(prefix))


class VaultSecrets:
    """Each secret gets a new random name when it's saved, and the old one is deleted. The name is kept with its owner's settings."""
    place = 'Key Vault'

    def __init__(self, vault, token, session=None):
        """vault: https://<name>.vault.azure.net"""
        self._service = Service(vault.rstrip('/'), VAULT, token, 'Key Vault', session)

    def put(self, value):
        name = 'apptrace-' + secrets.token_hex(16)
        self._service.call('PUT', f'/secrets/{name}?api-version=7.4', (200,), {'Content-Type': 'application/json'},
                           data=json.dumps({'value': value}))
        return name

    def get(self, name):
        r = self._service.call('GET', f'/secrets/{self._checked(name)}?api-version=7.4', (200, 404))
        return r.json()['value'] if r.status_code == 200 else None

    def delete(self, name):
        self._service.call('DELETE', f'/secrets/{self._checked(name)}?api-version=7.4', (200, 404))

    @staticmethod
    def _checked(name):
        if not re.fullmatch(r'apptrace-[0-9a-f]{32}', name):
            raise ValueError('Not a secret of this app')
        return name


class MemorySecrets:
    place = 'memory until AppTrace stops'

    def __init__(self):
        self._values = {}

    def put(self, value):
        name = 'apptrace-' + secrets.token_hex(16)
        self._values[name] = value
        return name

    def get(self, name):
        return self._values.get(name)

    def delete(self, name):
        self._values.pop(name, None)
