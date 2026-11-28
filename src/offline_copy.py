#!/usr/bin/env python3
"""An offline copy of an audit's dashboards: one HTML file that opens straight from disk, with no server.

The file holds the subscription's whole inventory (every resource, its settings references, findings and tags), with
no sign-in in front of it. Make one only to hand to someone who may see all of it. The web server offers it to the
owner only.

Usage: python3 src/offline_copy.py [audit_dir] [-o FILE]
       (defaults to the newest audit; writes apptrace-<subscription>-<date>.html in the current folder)
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from dashboard_ui import ROOT, find_latest_audit

TEMPLATE = ROOT / 'web' / 'dist-offline' / 'index.html'  # built by `npm run build` in web/
DATA_FILES = {'all': 'dashboard-data.json', 'app': 'app-data.json'}
ROOT_DIV = '<div id="root"></div>'


class NotBuilt(Exception):
    pass


def file_name(data):
    sub = (data.get('all') or data.get('app') or {}).get('header', {}).get('subscription') or 'audit'
    slug = re.sub(r'[^a-z0-9]+', '-', sub.lower()).strip('-') or 'audit'
    return f'apptrace-{slug}-{datetime.now():%Y-%m-%d}.html'


def load_data(audit_dir):
    data = {}
    for kind, name in DATA_FILES.items():
        path = Path(audit_dir) / name
        if path.exists():
            data[kind] = json.loads(path.read_text(encoding='utf-8'))
    if 'all' not in data:
        raise FileNotFoundError(f'{audit_dir} has no {DATA_FILES["all"]}: run the audit (or regenerate its dashboards) first')
    return data


def build(audit_dir, template=None):
    """The offline copy's HTML and its suggested file name."""
    template = Path(template or TEMPLATE)
    if not template.exists():
        raise NotBuilt(f'{template} is missing: run `npm ci && npm run build` in web/, or use a release, which includes it')
    page = template.read_text(encoding='utf-8')
    if ROOT_DIV not in page:
        raise NotBuilt(f'{template} is not the AppTrace web app')
    data = load_data(audit_dir)
    # Inside <script>, '</' could end the element early and '<!--' changes parsing: escape both.
    payload = json.dumps(data, separators=(',', ':'), ensure_ascii=False).replace('</', '<\\/').replace('<!--', '<\\!--')
    # The data comes before the app's (deferred) module script, so it is there when the app starts.
    page = page.replace(ROOT_DIV, f'<script>window.__APPTRACE_DATA__={payload};</script>{ROOT_DIV}', 1)
    return page, file_name(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('audit_dir', nargs='?', help='audit folder (default: the newest)')
    parser.add_argument('-o', '--output', help='file to write (default: apptrace-<subscription>-<date>.html)')
    args = parser.parse_args(argv)
    audit = Path(args.audit_dir) if args.audit_dir else find_latest_audit()
    if not audit or not audit.is_dir():
        print('No audit directory found. Run an audit first or pass a directory.')
        return 1
    try:
        page, name = build(audit)
    except (NotBuilt, FileNotFoundError) as e:
        print(e)
        return 1
    out = Path(args.output or name)
    out.write_text(page, encoding='utf-8')
    print(f'Wrote {out} ({len(page) // 1024} KB).')
    print('It holds the whole inventory of this subscription and opens without a password: share it only with '
          'people who may see all of it.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
