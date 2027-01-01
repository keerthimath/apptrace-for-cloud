"""
The only place AppTrace calls Azure's management API.

AzureClient works for whoever its tokens belong to: give it an object with token(resource) -> access token.
CliTokens gets them from this computer's `az login`.

Read-only by construction: GET, plus the few POSTs in READ_POSTS that only read (Azure uses POST for queries and for
listing app settings). Anything else raises NotReadOnly before a token is even fetched. Tokens are only ever sent to
management.azure.com: other hosts are refused and redirects are not followed. Tokens are never logged or put in errors.
"""

import json
import os
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ARM = 'https://management.azure.com'
MAX_PAGES = 500
RETRY_STATUS = (429, 500, 502, 503, 504)
DENIED_RE = re.compile(r"perform action '([^']+)'")

_SUB = r'/subscriptions/[^/?#]+'
READ_POSTS = [re.compile(p + r'/?$', re.I) for p in (
    r'/providers/Microsoft\.ResourceGraph/resources',
    _SUB + r'/providers/Microsoft\.CostManagement/query',
    _SUB + r'/providers/Microsoft\.PolicyInsights/policyStates/latest/queryResults',
    _SUB + r'/resourceGroups/[^/?#]+/providers/Microsoft\.Web/sites/[^/?#]+/config/(appsettings|connectionstrings)/list',
)]
APP_SETTINGS = READ_POSTS[-1]


class AzureError(Exception):
    """A failed call. status is the HTTP status (None when Azure wasn't reached); denied is the permission it needs."""

    def __init__(self, message, status=None, denied=None):
        super().__init__(message)
        self.status, self.denied = status, denied


class NotReadOnly(AzureError):
    """The call could change something, or would send the token somewhere else. Never sent."""


class CliTokens:
    """Access tokens from this computer's `az login`, for one subscription (its name or ID; None: az's current one)."""

    def __init__(self, subscription=None):
        self.subscription, self.subscription_id = subscription, None
        self._cache, self._lock = {}, threading.Lock()

    def token(self, resource=ARM):
        with self._lock:
            token, expires = self._cache.get(resource, (None, 0))
            if token and expires - time.time() > 300:
                return token
            cmd = ['az', 'account', 'get-access-token', '--resource', resource, '--output', 'json']
            if self.subscription:
                cmd += ['--subscription', self.subscription]
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise AzureError(f'Could not run az: {type(e).__name__}') from None
            if out.returncode != 0:
                raise AzureError(' '.join(out.stderr.split())[:300] or 'No Azure sign-in. Run: az login')
            try:
                data = json.loads(out.stdout)
                token = data['accessToken']
            except (ValueError, KeyError, TypeError):
                raise AzureError('az returned no access token. Run: az login') from None
            self.subscription_id = self.subscription_id or data.get('subscription')
            self._cache[resource] = (token, float(data.get('expires_on') or time.time() + 600))
            return token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib would send the Authorization header along


def _ssl_context():
    """The system's certificates, plus the bundle az itself uses behind a corporate proxy (REQUESTS_CA_BUNDLE)."""
    context = ssl.create_default_context()
    bundle = os.environ.get('REQUESTS_CA_BUNDLE')
    if bundle and os.path.isfile(bundle):
        context.load_verify_locations(cafile=bundle)
    elif not context.cert_store_stats()['x509_ca'] and not os.environ.get('SSL_CERT_FILE'):
        try:  # python.org's macOS build has no certificates until its installer script is run
            import certifi
            context.load_verify_locations(cafile=certifi.where())
        except ImportError:
            pass
    return context


class AzureClient:
    def __init__(self, tokens, subscription_id=None, opener=None, sleep=time.sleep, app_settings=True):
        """app_settings=False: never ask for app settings or connection strings, whose answers hold secret values."""
        self.tokens = tokens
        self.app_settings = app_settings
        self._subscription_id = subscription_id
        self._opener = opener or urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=_ssl_context()), _NoRedirect())
        self._sleep = sleep

    @property
    def subscription_id(self):
        if not self._subscription_id:
            self.tokens.token(ARM)  # az says which subscription the token is for
            self._subscription_id = getattr(self.tokens, 'subscription_id', None)
            if not self._subscription_id:
                raise AzureError('No subscription selected')
        return self._subscription_id

    # ---- requests

    @staticmethod
    def _url(path, api_version=None, params=None):
        """An ID or path (or a nextLink) as a full URL on Azure's management API."""
        url = path if '://' in path else ARM + urllib.parse.quote(path, safe="/?&=$%:,+()'@!*~;-._")
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != 'https' or parts.netloc.lower() not in ('management.azure.com', 'management.azure.com:443'):
            raise NotReadOnly(f'Refused: {parts.hostname} is not the Azure management API')
        path = urllib.parse.unquote(parts.path) + '/'
        if '/../' in path or '/./' in path:
            raise NotReadOnly('Refused: relative path')
        query = {**({'api-version': api_version} if api_version else {}), **(params or {})}
        if query:
            url += ('&' if parts.query else '?') + urllib.parse.urlencode(query, quote_via=urllib.parse.quote, safe='$')
        return url

    def _send(self, method, url, body=None, attempts=4, timeout=300, retry=RETRY_STATUS):
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        if method != 'GET' and not (method == 'POST' and any(rx.fullmatch(path) for rx in READ_POSTS)):
            raise NotReadOnly(f'Refused: {method} {path} is not a read')
        if not self.app_settings and APP_SETTINGS.fullmatch(path):
            raise NotReadOnly('Refused: app settings are turned off for this audit')
        for attempt in range(attempts):
            headers = {'Authorization': 'Bearer ' + self.tokens.token(ARM), 'Accept': 'application/json, */*',
                       'User-Agent': 'apptrace-for-cloud'}
            data = None
            if method == 'POST':
                data = json.dumps(body or {}).encode()
                headers['Content-Type'] = 'application/json'
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with self._opener.open(request, timeout=timeout) as response:
                    return response.read().decode('utf-8-sig')
            except urllib.error.HTTPError as e:
                error = self._error(e)
                if e.code not in retry or attempt == attempts - 1:
                    raise error from None
                self._sleep(self._wait(e.headers, attempt))
            except (urllib.error.URLError, OSError) as e:
                if attempt == attempts - 1 or isinstance(getattr(e, 'reason', None), ssl.SSLCertVerificationError):
                    raise AzureError(f'Could not reach Azure: {str(getattr(e, "reason", e))[:200]}') from None
                self._sleep(2 ** attempt)

    @staticmethod
    def _wait(headers, attempt):
        """Seconds to wait before trying again: what Azure asks for (at most 2 minutes), else 2, 4, 8."""
        for name, value in (headers or {}).items():
            if name.lower().endswith('retry-after') and str(value).isdigit():  # Cost Management prefixes the name
                return min(int(value), 120)
        return 2 ** (attempt + 1)

    @staticmethod
    def _error(e):
        raw = e.read().decode('utf-8', 'replace') if e.fp else ''
        code = message = ''
        try:
            detail = json.loads(raw)
            detail = detail.get('error', detail) if isinstance(detail, dict) else {}
            if isinstance(detail, dict):
                code, message = detail.get('code') or detail.get('Code') or '', detail.get('message') or detail.get('Message') or ''
        except ValueError:
            pass
        message = ' '.join(str(message).split())[:400]
        denied = DENIED_RE.search(message)
        text = f'permission denied, needs {denied.group(1)}' if denied else \
            ': '.join(x for x in (str(code), message) if x) or f'HTTP {e.code}'
        return AzureError(text, e.code, denied.group(1) if denied else None)

    # ---- reads

    def get(self, path, api_version=None, **params):
        return json.loads(self._send('GET', self._url(path, api_version, params)) or 'null')

    def get_text(self, path, api_version=None, **params):
        return self._send('GET', self._url(path, api_version, params))

    def post(self, path, api_version, body=None, **params):
        return json.loads(self._send('POST', self._url(path, api_version, params), body) or 'null')

    def pages(self, path, api_version=None, *, max_pages=MAX_PAGES, retry=RETRY_STATUS, **params):
        """Each page of a list, as [items]. Raises AzureError if the answer isn't a list."""
        url = self._url(path, api_version, params)
        for _ in range(max_pages):
            data = json.loads(self._send('GET', url, retry=retry) or 'null')
            if not isinstance(data, dict) or not isinstance(data.get('value'), list):
                raise AzureError('Not a list')
            yield data['value']
            if not data.get('nextLink'):
                return
            url = self._url(data['nextLink'])

    def list(self, path, api_version=None, **params):
        return [item for page in self.pages(path, api_version, **params) for item in page]

    def list_in_subscription(self, provider_type, api_version, **params):
        """Every resource of one type, e.g. 'Microsoft.KeyVault/vaults'."""
        return self.list(f'/subscriptions/{self.subscription_id}/providers/{provider_type}', api_version, **params)

    def graph(self, query):
        """Rows of an Azure Resource Graph query on the subscription."""
        rows, skip = [], None
        for _ in range(MAX_PAGES):
            options = {'$top': 1000, 'resultFormat': 'objectArray', **({'$skipToken': skip} if skip else {})}
            data = self.post('/providers/Microsoft.ResourceGraph/resources', '2022-10-01',
                             {'subscriptions': [self.subscription_id], 'query': query, 'options': options}) or {}
            rows += data.get('data') or []
            skip = data.get('$skipToken')
            if not skip:
                break
        return rows


# ---------------------------------------------------------------- shapes

def with_group(item):
    """The item with its resource group's name, taken from its ID (the API doesn't return it)."""
    m = re.search(r'/resourceGroups/([^/]+)', item.get('id') or '', re.I)
    return {**item, 'resourceGroup': m.group(1)} if m else item


def flatten(value):
    """A record with everything under 'properties' moved up one level, at every depth: the shape the audit files have
    (it is what `az ... list` prints). Fields outside 'properties' win when both have one."""
    if isinstance(value, list):
        return [flatten(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {k: flatten(v) for k, v in value.items() if k != 'properties'}
    props = value.get('properties')
    if isinstance(props, dict):
        return {**{k: flatten(v) for k, v in props.items()}, **out}
    return {**out, **({'properties': props} if props is not None else {})}
