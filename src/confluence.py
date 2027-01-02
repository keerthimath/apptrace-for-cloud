#!/usr/bin/env python3
"""
Confluence Data Center / Server: a small REST client and the access token's place in the macOS Keychain.

The token is a personal access token (Confluence profile > Personal Access Tokens), sent as a Bearer token.
It is kept in the login Keychain under the service below, one entry per wiki host, and never written to
config files. CONFLUENCE_TOKEN in the environment is used when the credential store has none.
"""

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import keychain

KEYCHAIN_SERVICE = 'apptrace-for-cloud-confluence'
LEGACY_SERVICES = ('apptrace-for-azure-confluence', 'azure-resource-auditor-confluence')  # earlier names; still read
URL_RE = re.compile(r'^https?://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9._~/-]*)?$')
SPACE_RE = re.compile(r'^[A-Za-z0-9_~-]{1,255}$')

MAX_ANSWER_BYTES = 20_000_000
PAGE_REF_RE = re.compile(r'^(\d{1,20}|https?://\S+)$')


def clean_settings(value):
    """{'url', 'spaces', 'pages', 'children', 'search'} from the settings form or config, or None without a wiki URL.

    pages: page links or IDs to scan on their own (with their child pages when 'children'); search: also look across
    the whole wiki for the app's keywords."""
    if not isinstance(value, dict):
        return None
    url = str(value.get('url') or '').strip().rstrip('/')
    if not url:
        return None
    if not URL_RE.match(url):
        raise ValueError('The Confluence address should look like https://wiki.example.com (or .../confluence).')
    raw = value.get('spaces') or []
    spaces = [s.strip() for s in (raw.split(',') if isinstance(raw, str) else raw) if str(s).strip()]
    bad = [s for s in spaces if not SPACE_RE.match(s)]
    if bad:
        raise ValueError(f'Not a space key: {bad[0]}. Use the short keys, e.g. ENG, DATA.')
    raw = value.get('pages') or []
    pages = [x.strip() for x in (re.split(r'[\n,]+', raw) if isinstance(raw, str) else raw) if str(x).strip()]
    bad = [x for x in pages if not PAGE_REF_RE.match(x)]
    if bad:
        raise ValueError(f'Not a page link or ID: {bad[0][:80]}')
    return {'url': url, 'spaces': list(dict.fromkeys(spaces)), 'pages': list(dict.fromkeys(pages))[:200],
            'children': bool(value.get('children')), 'search': value.get('search') is not False}


def page_id_for(client, ref):
    """The page ID behind a page link or ID: viewpage.action?pageId=, /spaces/KEY/pages/ID/..., /display/KEY/Title."""
    if ref.isdigit():
        return ref
    parsed = urllib.parse.urlparse(ref)
    qs = urllib.parse.parse_qs(parsed.query)
    if qs.get('pageId'):
        return qs['pageId'][0]
    m = re.search(r'/pages/(\d+)', parsed.path)
    if m:
        return m.group(1)
    m = re.search(r'/display/([^/]+)/([^/?#]+)', parsed.path)
    if m:
        space, title = m.group(1), urllib.parse.unquote_plus(m.group(2))
        found = (client.get('/rest/api/content', {'spaceKey': space, 'title': title, 'type': 'page'}) or {}).get('results') or []
        if found:
            return found[0]['id']
        raise ConfluenceError(f'No page titled "{title}" in space {space}.')
    raise ConfluenceError('Could not tell which page this link points at; use the page ID or a viewpage link.')


def _host(url):
    return urllib.parse.urlparse(url).netloc.lower()


def get_token(url):
    """The token for this wiki from the credential store, else CONFLUENCE_TOKEN, else None."""
    return (keychain.get(KEYCHAIN_SERVICE, _host(url))
            or next((t for t in (keychain.get(s, _host(url)) for s in LEGACY_SERVICES) if t), None)
            or os.environ.get('CONFLUENCE_TOKEN') or None)


def save_token(url, token):
    """Store (or replace) the token in the login Keychain."""
    keychain.put(KEYCHAIN_SERVICE, _host(url), token, f'AppTrace for Cloud: Confluence {_host(url)}')


def has_token(url):
    return bool(url) and get_token(url) is not None


def _origin(url):
    parts = urllib.parse.urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


class Confluence:
    """GET requests against /rest/api with a Bearer token, following pages and waiting out rate limits."""

    def __init__(self, base, token, timeout=60, open=urllib.request.urlopen, sleep=time.sleep):
        self.base = base.rstrip('/')
        self.token = token
        self.timeout = timeout
        self._open, self._sleep = open, sleep

    def get(self, path, params=None, raw=False, attempts=4):
        url = path if path.startswith('http') else self.base + path
        if _origin(url) != _origin(self.base):  # a link in the wiki's own answer could lead anywhere
            raise ConfluenceError('Confluence sent a link to another server. It was not followed.')
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={'Authorization': f'Bearer {self.token}', 'Accept': 'application/json',
                                                   'X-Atlassian-Token': 'no-check'})
        for attempt in range(attempts):
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    body = resp.read(MAX_ANSWER_BYTES + 1)
                    if len(body) > MAX_ANSWER_BYTES:
                        raise ConfluenceError('Confluence sent more than AppTrace reads at once.')
                    return body if raw else json.loads(body or b'null')
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < attempts - 1:
                    wait = str(e.headers.get('Retry-After') or '')
                    self._sleep(min(int(wait) if wait.isdecimal() else 5 * (attempt + 1), 60))
                    continue
                raise ConfluenceError(_explain(e.code, url)) from None
            except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
                raise ConfluenceError(f'Could not reach {self.base}: {getattr(e, "reason", e)}') from None

    def paged(self, path, params, limit=100, max_items=20000):
        """Every result of a list endpoint ('start'/'limit' paging)."""
        start = 0
        while start < max_items:
            data = self.get(path, {**params, 'start': start, 'limit': limit}) or {}
            results = data.get('results') or []
            yield from results
            if len(results) < limit or not (data.get('_links') or {}).get('next'):
                return
            start += len(results)

    def check(self):
        """A cheap call that proves the URL and token work; returns who the token belongs to."""
        me = self.get('/rest/api/user/current') or {}
        if me.get('type') == 'anonymous' or not me:
            raise ConfluenceError('Signed in as anonymous: the token was not accepted.')
        return me.get('displayName') or me.get('username') or 'unknown user'


class ConfluenceError(Exception):
    pass


def _explain(code, url):
    return {401: 'The token was not accepted (401). Create a new personal access token in your Confluence profile.',
            403: 'Access denied (403). The token\'s account cannot read this.',
            404: f'Not found (404): {url.split("?")[0]}. Check the wiki address (some sites live under /confluence) '
                 'and the space keys.'}.get(code, f'Confluence answered {code} for {url.split("?")[0]}.')
