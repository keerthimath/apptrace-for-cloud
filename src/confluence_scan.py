#!/usr/bin/env python3
"""
Scan Confluence (Data Center / Server) pages for references to resources in an audit.

Settings, under application.confluence in config/config.json (or the home page's Settings):

    "confluence": { "url": "https://wiki.example.com", "spaces": ["ENG", "DATA"] }

The access token lives in the macOS Keychain (see confluence.py).

    "confluence": { "url": "...", "spaces": ["ENG"], "pages": ["https://wiki.example.com/pages/viewpage.action?pageId=123"],
                    "children": true, "search": true }

Which pages:
  - every page in the listed spaces
  - the listed pages (links or IDs), with their child pages when "children" is on
  - unless "search" is off: a search of the whole wiki for application.keywords, to find the app's pages elsewhere
Later runs re-read only pages whose version changed.

What is matched, in each page's content and in its draw.io / Gliffy diagram attachments:
  - Azure hostnames, Key Vault references, resource IDs, storage account names, Databricks serving endpoint URLs
  - any resource name from the audit (whole word, 6+ characters)
  - application.keywords: a page that mentions one is an "app page"
  - text that looks like a secret (account keys, SAS signatures, private keys, passwords): only the kind is kept

Only page titles, links, dates and what was matched are saved, never page content.

Usage: python3 src/confluence_scan.py [audit_dir]
Writes <audit_dir>/12-docs/confluence-scan.json
"""

import base64
import hashlib
import html
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from pathlib import Path

import confluence
from azure_refs import NameMatcher, ResourceIndex, find_refs, secret_kinds
from dashboard_ui import ROOT, find_latest_audit, load_config, settings_for_audit

CACHE_FILE = ROOT / 'data' / 'confluence-cache.json'
MAX_ATTACHMENT_BYTES = 5_000_000
MAX_SEARCH_PAGES = 300
SCANNER_VERSION = 2  # bump when what a page scan extracts changes, so cached results are redone
DIAGRAM_TYPES = ('application/vnd.jgraph.mxfile', 'application/gliffy+json', 'application/gliffy')

TAG_RE = re.compile(r'<[^<>]+>')


def page_text(storage):
    """Storage-format XHTML to text, keeping attribute values (links, macro parameters) where references live."""
    attrs = ' '.join(re.findall(r'(?:href|ri:value|ri:content-title|ac:name|value)="([^"]*)"', storage))
    return html.unescape(TAG_RE.sub(' ', storage) + ' ' + attrs)


def diagram_text(data, media_type):
    """Labels from a draw.io (mxfile, often compressed) or Gliffy diagram."""
    text = data.decode('utf-8', errors='ignore')
    if 'gliffy' in media_type:
        try:
            found = []

            def walk(node):
                if isinstance(node, dict):
                    for k, v in node.items():
                        if k in ('text', 'html', 'tid', 'url') and isinstance(v, str):
                            found.append(v)
                        walk(v)
                elif isinstance(node, list):
                    for v in node:
                        walk(v)
            walk(json.loads(text))
            return html.unescape(TAG_RE.sub(' ', ' '.join(found)))
        except ValueError:
            return ''
    parts = []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return ''
    for diagram in root.iter('diagram'):
        inner = (diagram.text or '').strip()
        if inner and not inner.startswith('<'):  # compressed: base64 -> raw deflate -> URL-encoded XML
            try:
                # At most this much comes out: a few KB can hold gigabytes.
                inner = zlib.decompressobj(-15).decompress(base64.b64decode(inner), MAX_ATTACHMENT_BYTES)
                inner = urllib.parse.unquote(inner.decode('utf-8', errors='ignore'))
            except (ValueError, zlib.error):
                continue
        try:
            sub = ET.fromstring(inner) if inner else diagram
        except ET.ParseError:
            continue
        for cell in sub.iter():
            for key in ('value', 'label', 'link', 'tooltip'):
                if cell.get(key):
                    parts.append(cell.get(key))
    return html.unescape(TAG_RE.sub(' ', ' '.join(parts)))


def analyse(text, matcher, keywords):
    """What a page or diagram mentions: Azure references, resource names, app keywords and secret kinds."""
    refs = find_refs(text)
    seen = {r.get('name') or r.get('vault') or (r.get('host') or '').split('.')[0] for r in refs}
    names = sorted(n for n in matcher.find(text) if n not in seen)
    lower = text.lower()
    return {'refs': refs, 'names': names, 'keywords': sorted(k for k in keywords if k in lower),
            'secrets': secret_kinds(text)}


def merge(a, b):
    return {'refs': a['refs'] + [r for r in b['refs'] if r not in a['refs']],
            'names': sorted(set(a['names']) | set(b['names'])), 'keywords': sorted(set(a['keywords']) | set(b['keywords'])),
            'secrets': sorted(set(a['secrets']) | set(b['secrets']))}


def scan_page(client, page_id, matcher, keywords):
    page = client.get(f'/rest/api/content/{page_id}', {'expand': 'body.storage,version,space'}) or {}
    body = page_text(((page.get('body') or {}).get('storage') or {}).get('value') or '')
    found = analyse((page.get('title') or '') + ' \n ' + body, matcher, keywords)  # the title counts too
    found['textChars'] = len(' '.join(body.split()))  # how much readable text there was, to explain empty results
    found['images'] = 0
    diagrams = 0
    try:
        for att in client.paged(f'/rest/api/content/{page_id}/child/attachment', {'expand': 'extensions'}, limit=50, max_items=200):
            ext = att.get('extensions') or {}
            media = (ext.get('mediaType') or (att.get('metadata') or {}).get('mediaType') or '').lower()
            if media.startswith('image/'):
                found['images'] += 1
            if not (media in DIAGRAM_TYPES or att.get('title', '').lower().endswith(('.drawio', '.gliffy'))):
                continue
            if (ext.get('fileSize') or 0) > MAX_ATTACHMENT_BYTES:
                continue
            link = (att.get('_links') or {}).get('download')
            if link:
                data = client.get(link, raw=True)
                if len(data) > MAX_ATTACHMENT_BYTES:  # the size above is only what the wiki says it is
                    continue
                found = {**found, **merge(found, analyse(diagram_text(data, media or 'drawio'), matcher, keywords))}
                diagrams += 1
    except confluence.ConfluenceError:
        pass  # attachments are a bonus; the page itself was read
    return page, found, diagrams


def child_pages(client, page_id, max_pages=2000, max_depth=12):
    """Every page under a page: the descendants call, or, where a server fails on it (some Data Center versions
    answer 500), the direct-children call one level at a time. Returns (pages, error or None)."""
    try:
        return list(client.paged(f'/rest/api/content/{page_id}/descendant/page', {'expand': 'version,space'},
                                 max_items=max_pages)), None
    except confluence.ConfluenceError:
        pass
    found, level, error = [], [page_id], None
    for _ in range(max_depth):
        nxt = []
        for pid in level:
            try:
                kids = list(client.paged(f'/rest/api/content/{pid}/child/page', {'expand': 'version,space'}, max_items=max_pages))
            except confluence.ConfluenceError as e:
                error = str(e)
                continue
            found += kids
            nxt += [k['id'] for k in kids]
            if len(found) >= max_pages:
                return found[:max_pages], f'stopped at {max_pages} pages'
        if not nxt:
            break
        level = nxt
    return found, error


def meta(page, base):
    v = page.get('version') or {}
    return {'id': page['id'], 'title': page.get('title') or '', 'space': (page.get('space') or {}).get('key'),
            'url': base + ((page.get('_links') or {}).get('webui') or f"/pages/viewpage.action?pageId={page['id']}"),
            'version': v.get('number'), 'updated': (v.get('when') or '')[:10]}


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def scan(audit, config, connect=None, cache_file=CACHE_FILE, say=print):
    """Scan the configured wiki for the audit's resources and save what was found in its folder.
    connect(address) -> a confluence.Confluence, or None without a token. cache_file: None reads every page again."""
    app = config.get('application', {})
    settings = confluence.clean_settings(app.get('confluence'))
    if not settings:
        say('No Confluence wiki configured (application.confluence.url).')
        return
    base = settings['url']
    out = {'scannedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'site': base,
           'spaces': [], 'listed': [], 'search': None, 'pages': [], 'references': [], 'unresolved': [], 'error': None}
    dest = audit / '12-docs' / 'confluence-scan.json'
    dest.parent.mkdir(parents=True, exist_ok=True)

    try:
        client = (connect or local_client)(base)
    except confluence.ConfluenceError as e:
        out['error'] = str(e)
        dest.write_text(json.dumps(out, indent=2))
        say(out['error'])
        return
    if not client:
        out['error'] = 'No access token. Add one in the settings, under Documentation (Confluence).'
        dest.write_text(json.dumps(out, indent=2))
        say(out['error'])
        return
    try:
        say(f'Confluence: signed in as {client.check()}')
    except confluence.ConfluenceError as e:
        out['error'] = str(e)
        dest.write_text(json.dumps(out, indent=2))
        say(out['error'])
        return

    resources = load_json(audit / '01-overview' / 'all-resources.json', [])
    index = ResourceIndex(resources, load_json(audit / '09-databricks' / 'databricks-workspaces.json', []),
                          load_json(audit / '07-monitoring' / 'app-insights.json', []))
    matcher = NameMatcher(r['name'] for r in resources)
    keywords = [k.lower() for k in app.get('keywords', []) if k and len(k) >= 3]
    # A page's cached result is reused while its version and what we look for (names, keywords) are unchanged.
    lookfor = hashlib.sha256(json.dumps([SCANNER_VERSION, sorted(matcher.names), sorted(keywords)]).encode()).hexdigest()[:16]
    cache = load_json(cache_file, {}) if cache_file else {}
    site_cache = cache.setdefault(base, {})

    # Which pages: every page in the listed spaces, plus pages anywhere that mention an app keyword.
    pages = {}
    for key in settings['spaces']:
        try:
            listed = [p for p in client.paged('/rest/api/content', {'spaceKey': key, 'type': 'page', 'expand': 'version,space'})]
            out['spaces'].append({'key': key, 'pages': len(listed)})
            pages.update({p['id']: p for p in listed})
            say(f'   space {key}: {len(listed)} pages')
        except confluence.ConfluenceError as e:
            out['spaces'].append({'key': key, 'error': str(e)})
            say(f'   ! space {key}: {e}')
    for ref in settings['pages']:
        try:
            pid = confluence.page_id_for(client, ref)
            top = client.get(f'/rest/api/content/{pid}', {'expand': 'version,space'})
        except confluence.ConfluenceError as e:
            msg = 'Page not found, or the token\'s account can\'t see it.' if '(404)' in str(e) else str(e)
            out['listed'].append({'ref': ref, 'error': msg})
            say(f'   ! page {ref}: {msg}')
            continue
        pages[top['id']] = top
        entry = {'ref': ref, 'id': top['id'], 'title': top.get('title'), 'children': 0}
        if settings['children']:
            kids, error = child_pages(client, top['id'])
            pages.update({p['id']: p for p in kids})
            entry['children'] = len(kids)
            if error:
                entry['childError'] = error
        out['listed'].append(entry)
        say(f"   page {top.get('title')!r}" + (f" and {entry['children']} child pages" if settings['children'] else '')
              + (f" (child pages: {entry['childError']})" if entry.get('childError') else ''))
    if keywords and settings['search']:
        cql = 'type=page AND (' + ' OR '.join(f'text ~ "{k.replace(chr(34), "")}"' for k in keywords) + ')'
        try:
            found = list(client.paged('/rest/api/content/search', {'cql': cql, 'expand': 'version,space'}, limit=50,
                                      max_items=MAX_SEARCH_PAGES))
            out['search'] = {'keywords': keywords, 'pages': len(found), 'capped': len(found) >= MAX_SEARCH_PAGES}
            pages.update({p['id']: p for p in found if p['id'] not in pages})
            say(f'   keyword search: {len(found)} pages')
        except confluence.ConfluenceError as e:
            out['search'] = {'keywords': keywords, 'error': str(e)}
            say(f'   ! keyword search: {e}')

    fetched = 0
    for pid, listed in pages.items():
        m = meta(listed, base)
        cached = site_cache.get(pid)
        if cached and cached.get('version') == m['version'] and cached.get('lookfor') == lookfor:
            found, diagrams = cached['found'], cached.get('diagrams', 0)
        else:
            try:
                page, found, diagrams = scan_page(client, pid, matcher, keywords)
                m = meta(page, base)
                fetched += 1
            except confluence.ConfluenceError as e:
                out['pages'].append({**m, 'error': str(e)})
                continue
            site_cache[pid] = {'version': m['version'], 'lookfor': lookfor, 'found': found, 'diagrams': diagrams}
        about_app = bool(found['keywords'])
        out['pages'].append({**m, 'aboutApp': about_app, 'keywords': found['keywords'], 'secrets': found['secrets'],
                             'diagrams': diagrams, 'textChars': found.get('textChars'), 'images': found.get('images', 0)})
        hit = {'pageId': pid, 'title': m['title'], 'url': m['url'], 'aboutApp': about_app}
        refs = found['refs'] + [{'kind': 'name', 'name': n} for n in found['names']]
        for ref in refs:
            targets = index.resolve_all(ref)
            for target in targets:
                out['references'].append({**hit, 'kind': ref['kind'], 'target': index.target_label(ref), 'resourceId': target['id']})
            if not targets and ref['kind'] in ('host', 'keyvault', 'storageAccount', 'resourceId', 'servingEndpoint'):
                out['unresolved'].append({**hit, 'kind': ref['kind'], 'target': index.target_label(ref), 'ref': ref})
    site_cache_ids = set(pages)
    cache[base] = {k: v for k, v in site_cache.items() if k in site_cache_ids}  # forget pages that are gone
    if cache_file:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache))
    dest.write_text(json.dumps(out, indent=2))
    app_pages = sum(1 for p in out['pages'] if p.get('aboutApp'))
    say(f'   {len(out["pages"])} pages ({fetched} read, the rest unchanged since last scan), {app_pages} about the app, '
          f'{len({r["resourceId"] for r in out["references"]})} resources mentioned, {len(out["unresolved"])} unresolved')
    say(f'Saved {dest}')


def local_client(address):
    token = confluence.get_token(address)
    return confluence.Confluence(address, token) if token else None


def main():
    audit = Path(sys.argv[1]) if len(sys.argv) > 1 else find_latest_audit()
    if not audit or not audit.is_dir():
        print('No audit directory found.')
        sys.exit(1)
    try:
        scan(audit, settings_for_audit(audit, load_config()))
    except ValueError as e:
        print(e)
        sys.exit(1)


if __name__ == '__main__':
    main()
