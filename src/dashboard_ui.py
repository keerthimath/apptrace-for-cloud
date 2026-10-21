#!/usr/bin/env python3
"""
Shared page shell, styles and scripts for every dashboard page.

All pages (the comprehensive dashboard, the application dashboard and the
web server's home page) are built with page() so they share one look:
the same fonts, colour tokens, navigation bar, theme toggle and
expandable resource rows.
"""

import html
import urllib.parse
import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / 'config' / 'config.json'
AUDIT_DIR_PATTERN = re.compile(r'^audit-(\d{8}_\d{6})$')

DEFAULT_CONFIG = {
    "subscription": {"name": "MySubscription", "displayName": "My Subscription"},
    "application": {"name": "myapp", "displayName": "My Application", "keywords": []},
    "organization": {"name": "My Organization", "displayName": "My Organization"},
}


def load_config():
    """Load config/config.json (falls back to ./config.json, then defaults)."""
    for path in (CONFIG_FILE, Path('config.json'), Path('config/config.json')):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return json.loads(json.dumps(DEFAULT_CONFIG))


SETTINGS_SNAPSHOT = 'settings-used.json'  # in each audit: the settings its dashboards were built with


def _same_subscription(config, sub):
    c = config.get('subscription') or {}
    return bool(sub) and sub.lower() in {str(c.get('name') or '').lower(), str(c.get('displayName') or '').lower()}


def record_settings(audit_dir, config):
    """Keep the settings an audit's dashboards were built with, so switching back to it brings them back."""
    (Path(audit_dir) / SETTINGS_SNAPSHOT).write_text(json.dumps(config, indent=2))


def settings_for_audit(audit_dir, config=None):
    """The settings to build or show an audit with: the current settings when they are for its subscription,
    else the snapshot saved with it, else the current settings pointed at its subscription with no application."""
    from audit_diff import audit_subscription
    config = config or load_config()
    sub = audit_subscription(audit_dir)
    if not sub or _same_subscription(config, sub):
        return config
    try:
        snap = json.loads((Path(audit_dir) / SETTINGS_SNAPSHOT).read_text())
        if _same_subscription(snap, sub):
            return snap
    except (OSError, ValueError):
        pass
    fallback = json.loads(json.dumps(config))
    fallback['subscription'] = {'name': sub, 'displayName': '', 'description': ''}
    fallback['application'] = {'tagKeys': (config.get('application') or {}).get('tagKeys')} \
        if (config.get('application') or {}).get('tagKeys') else {}
    fallback['_noSnapshot'] = True
    return fallback


def find_latest_audit():
    """Return the newest finished audit-YYYYMMDD_HHMMSS directory, or None.

    Audits still running (or that failed) carry an .in-progress marker and are skipped.
    """
    candidates = []
    for base in (ROOT / 'data', Path('data'), Path('.'), ROOT):
        if base.is_dir():
            candidates += [d for d in base.iterdir() if d.is_dir() and AUDIT_DIR_PATTERN.match(d.name)
                           and not (d / '.in-progress').exists()]
    return max(candidates, key=lambda d: d.name, default=None)


def audit_time(audit_dir):
    m = AUDIT_DIR_PATTERN.match(Path(audit_dir).name)
    return datetime.strptime(m.group(1), '%Y%m%d_%H%M%S') if m else None


def app_selection(config):
    """The application's levelled tag selection (see app_tags.py)."""
    import app_tags
    return app_tags.selection(config)


def app_configured(config):
    """True when an application is selected (by tags, keyword or repository)."""
    import app_tags
    app = config.get('application', {})
    return bool(app_tags.selection_configured(app_selection(config)) or [k for k in app.get('keywords') or [] if k]
                or app.get('repositories'))


def names(config):
    sub = config.get('subscription', {})
    org = config.get('organization', {})
    app = config.get('application', {})
    return {
        'subscription': sub.get('displayName') or sub.get('name') or 'Subscription',
        'organization': org.get('displayName') or org.get('name') or '',
        'application': app.get('displayName') or app.get('name') or 'Application',
    }


FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">\n'
         '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500'
         '&family=IBM+Plex+Sans:wght@400;500;600&display=swap">')

CSS = r'''
:root {
  --bg: #f4f6f8; --surface: #ffffff; --surface-2: #f8fafb;
  --ink: #17212b; --muted: #5d6b78; --faint: #8a97a3;
  --line: #e3e8ed; --line-strong: #cfd7df;
  --accent: #0a6a8c; --accent-soft: #e5f2f7; --on-accent: #ffffff;
  --good: #1b7a4a; --good-soft: #e5f4ec;
  --warn: #9a5b00; --warn-soft: #fbf0dc;
  --bad: #b8324a;  --bad-soft: #fbe8ec;
  --env-prod: #0a6a8c; --env-stage: #7b5cc4; --env-dev: #2f8a5e; --env-test: #b7791f; --env-none: #9aa6b1;
  --shadow: 0 1px 2px rgba(23,33,43,.04), 0 2px 8px rgba(23,33,43,.04);
  --sans: "IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  color-scheme: light;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --bg: #13181d; --surface: #1a2027; --surface-2: #1f262e; --ink: #e6ebef; --muted: #a2afba; --faint: #7a8894;
  --line: #2a333c; --line-strong: #37424d; --accent: #5cb8d8; --accent-soft: #17323d; --on-accent: #0d1a20;
  --good: #5cc48f; --good-soft: #173026; --warn: #e5a94a; --warn-soft: #362a14; --bad: #f07d92; --bad-soft: #3a1d24;
  --env-prod: #5cb8d8; --env-stage: #a98ff0; --env-dev: #5cc48f; --env-test: #e5a94a; --env-none: #6b7883;
  --shadow: none; color-scheme: dark;
} }
:root[data-theme="dark"] {
  --bg: #13181d; --surface: #1a2027; --surface-2: #1f262e; --ink: #e6ebef; --muted: #a2afba; --faint: #7a8894;
  --line: #2a333c; --line-strong: #37424d; --accent: #5cb8d8; --accent-soft: #17323d; --on-accent: #0d1a20;
  --good: #5cc48f; --good-soft: #173026; --warn: #e5a94a; --warn-soft: #362a14; --bad: #f07d92; --bad-soft: #3a1d24;
  --env-prod: #5cb8d8; --env-stage: #a98ff0; --env-dev: #5cc48f; --env-test: #e5a94a; --env-none: #6b7883;
  --shadow: none; color-scheme: dark;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
html, body { margin: 0; }
body { background: var(--bg); color: var(--ink); font: 400 14px/1.5 var(--sans); }
code { font-family: var(--mono); font-size: .92em; }
a { color: var(--accent); }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; vertical-align: 1px; flex: none; }
input:focus-visible, button:focus-visible, select:focus-visible, a:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

/* Navigation */
.topnav { position: sticky; top: 0; z-index: 5; background: var(--surface); border-bottom: 1px solid var(--line); }
.topnav .in { max-width: none; margin: 0; padding: 0 32px; display: flex; align-items: center; gap: 22px; height: 52px; }
.topnav .in:first-child { height: 48px; } .topnav .in.tabs { height: 40px; margin-top: -4px; }
.theme-menu { position: relative; margin-left: auto; }
.topnav .in:first-child { gap: 10px; } .topnav .in:first-child .brand { margin-right: 12px; }
.theme-btn { width: 36px; height: 36px; border: 0; border-radius: 50%; background: none; color: var(--ink); display: grid; place-items: center; cursor: pointer; }
.theme-btn:hover, .theme-btn[aria-expanded="true"] { background: var(--surface-2); }
.menu-pop { position: absolute; right: 0; top: 42px; z-index: 20; min-width: 240px; padding: 4px; background: var(--surface);
  border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 8px 24px rgba(0,0,0,.14); display: grid; }
.menu-pop[hidden] { display: none; }
.profile-menu { position: relative; }
.avatar { width: 34px; height: 34px; border-radius: 50%; border: 0; background: var(--accent-soft); color: var(--accent); font: 600 13px var(--sans);
  letter-spacing: .02em; cursor: pointer; display: grid; place-items: center; }
.avatar:hover, .avatar[aria-expanded="true"] { box-shadow: 0 0 0 2px var(--accent); }
.profile-pop .who { display: grid; padding: 8px 10px 10px; border-bottom: 1px solid var(--line); margin-bottom: 4px; }
.profile-pop .who span { color: var(--muted); font-size: 12.5px; }
.profile-pop a, .profile-pop button { display: flex; justify-content: space-between; gap: 10px; border: 0; background: none; color: var(--ink);
  text-decoration: none; text-align: left; font: 500 13px var(--sans); padding: 8px 10px; border-radius: 6px; cursor: pointer; white-space: nowrap; }
.profile-pop a:hover { background: var(--surface-2); }
.profile-pop .signout { border-top: 1px solid var(--line); margin-top: 4px; border-radius: 0 0 6px 6px; color: var(--bad); }
.profile-pop button:disabled { color: var(--faint); cursor: default; } .profile-pop small { font-weight: 400; }
.theme-pop button { display: flex; justify-content: space-between; gap: 10px; border: 0; background: none; color: var(--ink); text-align: left;
  font: 500 13px var(--sans); padding: 8px 10px; border-radius: 6px; cursor: pointer; white-space: nowrap; }
.theme-pop button:hover { background: var(--surface-2); }
.theme-pop button[aria-checked="true"]::after { content: '\2713'; color: var(--accent); }
.brand { font-weight: 600; font-size: 14px; color: var(--ink); text-decoration: none; white-space: nowrap; }
.brand { display: inline-flex; align-items: center; gap: 9px; } .brand b { font-weight: 600; } .brand .logo { flex: none; }
.brand span, .brand small { color: var(--muted); font-weight: 400; } .brand small { font-size: inherit; margin-left: -4px; }
.navlinks { display: flex; gap: 4px; flex: 1; min-width: 0; overflow-x: auto; }
.navlinks a { color: var(--muted); text-decoration: none; padding: 6px 10px; border-radius: 6px; font-weight: 500; font-size: 13.5px; white-space: nowrap; }
.navlinks a:hover { color: var(--ink); background: var(--surface-2); }
.navlinks a[aria-current="page"] { color: var(--accent); background: var(--accent-soft); }
.icon-btn { border: 1px solid var(--line-strong); background: var(--surface); color: var(--ink); border-radius: 6px;
  padding: 5px 10px; font: 500 12.5px var(--sans); cursor: pointer; white-space: nowrap; }
.icon-btn:hover { border-color: var(--accent); color: var(--accent); }
@media (max-width: 560px) { .brand span, .brand b, .brand small { display: none; } .topnav .in { gap: 10px; padding: 0 16px; } }

/* Page */
.wrap { max-width: none; margin: 0; padding: 28px 32px 64px; display: grid; gap: 20px; }
@media (max-width: 560px) { .wrap { padding: 20px 16px 48px; } }
.pagehead { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px; }
.eyebrow { font-size: 12px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); font-weight: 500; }
h1 { font-size: 26px; font-weight: 600; margin: 2px 0 0; letter-spacing: -.01em; text-wrap: balance; }
.meta { color: var(--muted); font-size: 13px; }
.section-title { font-size: 13px; font-weight: 600; margin: 0 0 8px; display: flex; gap: 8px; align-items: baseline;
  text-transform: uppercase; letter-spacing: .05em; color: var(--muted); }
.section-title .n { font-weight: 500; color: var(--faint); font-variant-numeric: tabular-nums; }
.grp-toggle { display: inline-flex; align-items: center; gap: 8px; background: none; border: 0; padding: 4px 6px 4px 0;
  font: inherit; color: inherit; letter-spacing: inherit; text-transform: inherit; cursor: pointer; border-radius: 6px; }
.grp-toggle:hover { color: var(--ink); }
.gchev { transform: rotate(90deg); transition: transform .18s ease; flex: none; }
.grp.collapsed .gchev { transform: none; }
.grp.collapsed .section-title { margin-bottom: 0; }
.mini { border: 1px solid var(--line-strong); background: var(--surface); color: var(--muted); border-radius: 5px;
  padding: 2px 8px; font: 600 11px var(--sans); letter-spacing: .04em; cursor: pointer; text-transform: none; }
.mini:hover { border-color: var(--accent); color: var(--accent); }
.insights-h { margin: 0 0 10px; font-size: 11.5px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
.sel-flow { display: grid; gap: 12px; }
.sel-part { display: grid; gap: 6px; }
.sel-cap { font-size: 11.5px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
.sel-row { display: flex; flex-wrap: wrap; align-items: stretch; gap: 8px; }
.sel-box { flex: 0 1 auto; min-width: 180px; max-width: 100%; border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; background: var(--surface-2); display: grid; gap: 6px; align-content: start; }
.sel-box .h { font-size: 12px; font-weight: 600; } .sel-box .h small { color: var(--faint); font-weight: 400; margin-left: 4px; }
.sel-box .v { display: flex; flex-wrap: wrap; gap: 5px; }
.sel-box code { background: var(--surface); border: 1px solid var(--line); border-radius: 4px; padding: 1px 6px; font-size: 12px; overflow-wrap: anywhere; }
.sel-and { align-self: center; flex: none; font-size: 10.5px; font-weight: 700; letter-spacing: .06em; color: var(--accent); background: var(--accent-soft); border-radius: 999px; padding: 3px 8px; }
.sel-plus .sel-box { background: none; border-style: dashed; }
@media (max-width: 760px) { .sel-row { flex-direction: column; } .sel-and { align-self: flex-start; margin-left: 12px; } }
.dest .sel-flow { margin: 4px 0; }
.sel-steps { display: grid; gap: 8px; }
.sel-step { display: grid; grid-template-columns: 230px minmax(0, 1fr); gap: 10px; align-items: baseline; font-size: 13px; }
.sel-k { color: var(--muted); font-weight: 500; }
.sel-v { display: flex; flex-wrap: wrap; gap: 5px; min-width: 0; }
.sel-v code { background: var(--surface-2); border: 1px solid var(--line); border-radius: 4px; padding: 1px 6px; font-size: 12px; overflow-wrap: anywhere; }
@media (max-width: 760px) { .sel-step { grid-template-columns: minmax(0, 1fr); gap: 4px; } }
.dest .sel-steps { margin: 4px 0; }
.dest .hint { font-size: 12.5px; color: var(--faint); display: block; margin-top: 4px; }
.insights h2.with-actions { display: flex; align-items: center; justify-content: space-between; }

@media print {
  :root, :root[data-theme="dark"], :root:not([data-theme="light"]) {
    --bg: #ffffff; --surface: #ffffff; --surface-2: #f6f8fa; --ink: #111820; --muted: #4a5763; --faint: #6b7884;
    --line: #d9dfe5; --line-strong: #c3ccd5; --accent: #0a6a8c; --accent-soft: #e5f2f7;
    --good: #1b7a4a; --good-soft: #e5f4ec; --warn: #8a5100; --warn-soft: #fbf0dc; --bad: #a82a40; --bad-soft: #fbe8ec;
    --shadow: none; color-scheme: light;
  }
  @page { margin: 14mm 12mm; }
  body { font-size: 11px; background: #fff; }
  .topnav, .toolbar, .grp-actions, .mini, .chev, .gchev, .idline .btn, .footer { display: none !important; }
  .wrap { padding: 0; max-width: none; gap: 12px; }
  .panelbox, .box { box-shadow: none; }
  .item, .stat, .insights .panelbox, .box { break-inside: avoid; }
  .section-title { break-after: avoid; }
  .name .n, .name .t, .cell { white-space: normal !important; overflow: visible !important; text-overflow: clip !important; }
  /* The chevron is hidden, so rows have five columns; the page is narrow enough to hit the phone layout, so undo it. */
  .row, .colhead { grid-template-columns: minmax(0, 2.4fr) 88px minmax(0, 1.4fr) 70px 110px !important; gap: 10px; padding: 7px 8px; }
  .colhead { display: grid !important; padding-top: 0; padding-bottom: 4px; }
  .colhead span:first-child { display: none; }
  .row .rg, .row .loc { display: block !important; }
  .row .env, .row .flags { grid-column: auto !important; grid-row: auto !important; }
  .row .flags { justify-content: flex-end !important; }
  .name .n { font-size: 11.5px; overflow-wrap: anywhere; }
  .flag { font-size: 10px; padding: 1px 5px; }
  .cols { grid-template-columns: repeat(3, minmax(0, 1fr)) !important; }
  .detail { transition: none; }
  .panel { padding-left: 8px; }
  .find { padding: 2px 4px; }
  .grp.print-skip { display: none !important; }
}
.panelbox { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; box-shadow: var(--shadow); }
.footer { color: var(--faint); font-size: 12.5px; border-top: 1px solid var(--line); padding-top: 14px; }

/* Summary strip */
.summary { display: grid; grid-template-columns: repeat(5, minmax(0,1fr)) minmax(0, 2.2fr); }
.stat { padding: 14px 18px; border-right: 1px solid var(--line); min-width: 0; }
.stat .v { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
.stat .l { font-size: 12px; color: var(--muted); }
.stat.warn .v { color: var(--warn); }
.envbar { padding: 14px 18px; display: grid; gap: 8px; align-content: center; min-width: 0; }
.envbar .bar { display: flex; height: 8px; border-radius: 4px; overflow: hidden; background: var(--line); }
.envbar .bar span { display: block; height: 100%; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--muted); }
.legend b { color: var(--ink); font-weight: 500; font-variant-numeric: tabular-nums; }
@media (max-width: 900px) {
  .summary { grid-template-columns: repeat(5, minmax(0,1fr)); }
  .envbar { grid-column: 1 / -1; border-top: 1px solid var(--line); }
  .stat:nth-child(5) { border-right: 0; }
}
@media (max-width: 560px) {
  .summary { grid-template-columns: repeat(3, minmax(0,1fr)); }
  .stat:nth-child(3) { border-right: 0; } .stat:nth-child(5) { border-right: 1px solid var(--line); }
  .stat:nth-child(n+4) { border-top: 1px solid var(--line); }
}

/* Findings and breakdown */
.insights { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr); gap: 14px; }
@media (max-width: 900px) { .insights { grid-template-columns: minmax(0,1fr); } }
.insights .panelbox { padding: 14px 16px; min-width: 0; }
.insights h2 { margin: 0 0 10px; font-size: 11.5px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
.findlist { display: grid; gap: 2px; }
.find { display: grid; grid-template-columns: 10px minmax(0,1fr) auto; gap: 10px; align-items: center; width: 100%;
  padding: 6px 8px; border: 0; border-radius: 6px; background: none; color: var(--ink); font: 13px var(--sans); text-align: left; cursor: pointer; }
.find:hover { background: var(--surface-2); }
.find[aria-pressed="true"] { background: var(--accent-soft); }
.find .c { color: var(--muted); font-variant-numeric: tabular-nums; }
.find-src { font-size: 11.5px; font-weight: 600; letter-spacing: .05em; text-transform: uppercase; color: var(--muted);
  padding: 10px 8px 4px; display: flex; gap: 6px; }
.find-src:first-child { padding-top: 0; }
.find-src span { color: var(--faint); font-weight: 500; }
.find-more { border: 0; background: none; color: var(--accent); font: 500 12.5px var(--sans); text-align: left; padding: 4px 8px 6px 28px; cursor: pointer; }
.find-more:hover { text-decoration: underline; }
.sev { width: 8px; height: 8px; border-radius: 2px; }
.sev.bad { background: var(--bad); } .sev.warn { background: var(--warn); } .sev.info { background: var(--faint); }
.bars { display: grid; gap: 7px; }
.barrow { display: grid; grid-template-columns: 130px minmax(0,1fr) 36px; gap: 10px; align-items: center; font-size: 13px; }
.barrow .lbl { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.barrow .track { height: 8px; background: var(--surface-2); border-radius: 4px; overflow: hidden; }
.barrow .fill { height: 100%; background: var(--accent); border-radius: 4px; }
.barrow .c { text-align: right; font-variant-numeric: tabular-nums; }

/* Toolbar */
.toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.search { flex: 1 1 260px; position: relative; min-width: 0; }
/* Search on its own row, the filter chips under it, then Group by. */
.icon-tools { display: inline-flex; gap: 4px; margin-left: auto; }
.tool { width: 36px; height: 34px; display: grid; place-items: center; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); color: var(--ink); cursor: pointer; }
.tool:hover { border-color: var(--accent); color: var(--accent); }
.toolbar.stacked { display: grid; gap: 10px; } .toolbar.stacked .search { width: 100%; max-width: 520px; }
.search input { width: 100%; padding: 8px 12px 8px 34px; border: 1px solid var(--line-strong); border-radius: 8px;
  background: var(--surface); color: var(--ink); font: 14px var(--sans); }
.search svg { position: absolute; left: 11px; top: 50%; transform: translateY(-50%); color: var(--faint); }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { border: 1px solid var(--line-strong); background: var(--surface); color: var(--muted); border-radius: 999px;
  padding: 4px 11px; font: 500 12.5px var(--sans); cursor: pointer; display: inline-flex; align-items: center; }
.chip[aria-pressed="true"] { background: var(--ink); color: var(--surface); border-color: var(--ink); }
.chip .x { margin-left: 6px; opacity: .7; }
.sev-chip { gap: 7px; }
.sev.new { background: var(--accent); }
.sev.ext { background: var(--surface); border: 2px solid var(--muted); box-sizing: border-box; }
.sev-chip.ext[aria-pressed="true"] { background: var(--muted); border-color: var(--muted); color: var(--surface); }
.sev-chip.new[aria-pressed="true"] { background: var(--accent); border-color: var(--accent); color: var(--surface); }
.flag.new { background: var(--accent-soft); color: var(--accent); }
.bench { font: 600 10.5px var(--mono); color: var(--accent); background: var(--accent-soft); border-radius: 4px; padding: 1px 5px;
  text-decoration: none; white-space: nowrap; vertical-align: 1px; }
.bench:hover { text-decoration: underline; }
.changes .counts { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px,1fr)); gap: 10px; margin-bottom: 10px; }
.changes .counts > * { background: var(--surface-2); border-radius: 6px; padding: 8px 10px; border: 1px solid transparent; text-align: left; font: inherit; color: inherit; }
.changes .counts button { cursor: pointer; } .changes .counts button:hover { border-color: var(--line); }
.changes .counts button[aria-expanded=true] { border-color: var(--accent); }
.changes .counts button span::after { content: ' \25BE'; color: var(--faint); }
.changes .counts b { display: block; font-size: 18px; font-variant-numeric: tabular-nums; }
.changes .counts span { font-size: 12px; color: var(--muted); }
.changes .lists { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 4px 20px; font-size: 12.5px; }
.changes .lists div { display: flex; gap: 8px; min-width: 0; }
.changes .lists span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.changes .lists .k { flex: none; font-weight: 600; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; padding-top: 1px; }
.changes .lists .k.add { color: var(--warn); } .changes .lists .k.fix { color: var(--good); } .changes .lists .k.res { color: var(--accent); }
@media (max-width: 760px) { .changes .lists { grid-template-columns: minmax(0,1fr); } }
.sev-chip.bad[aria-pressed="true"] { background: var(--bad); border-color: var(--bad); color: var(--surface); }
.sev-chip.warn[aria-pressed="true"] { background: var(--warn); border-color: var(--warn); color: var(--surface); }
.sev-chip[aria-pressed="true"] .sev { background: var(--surface); }
.seg { display: inline-flex; border: 1px solid var(--line-strong); border-radius: 8px; overflow: hidden; background: var(--surface); }
.seg button { border: 0; background: none; padding: 6px 12px; font: 500 13px var(--sans); color: var(--muted); cursor: pointer; }
.seg button + button { border-left: 1px solid var(--line); }
.seg button[aria-pressed="true"] { background: var(--accent-soft); color: var(--accent); }
.tb-label { font-size: 12px; color: var(--muted); }
.spacer { flex: 1; }
.count { font-size: 12.5px; color: var(--muted); font-variant-numeric: tabular-nums; }

/* Resource rows */
.groups { display: grid; gap: 22px; }
.list { overflow: hidden; }
.item + .item { border-top: 1px solid var(--line); }
.row, .colhead { display: grid; grid-template-columns: 18px minmax(0, 2.4fr) 110px minmax(0, 1.3fr) 100px 150px; gap: 14px; }
.row { width: 100%; align-items: center; padding: 11px 16px; background: none; border: 0; text-align: left;
  color: inherit; font: inherit; cursor: pointer; }
.row:hover { background: var(--surface-2); }
.chev { color: var(--faint); transition: transform .18s ease; }
.item.open .chev { transform: rotate(90deg); color: var(--accent); }
.item.open .row { background: var(--surface-2); }
.name { min-width: 0; }
.name .n { font-family: var(--mono); font-size: 13.5px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: block; }
.name .n.friendly { font-family: var(--sans); font-size: 14px; font-weight: 600; }
.name .t { font-size: 12px; color: var(--muted); display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cell { font-size: 13px; color: var(--muted); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pill { display: inline-flex; align-items: center; font-size: 12px; font-weight: 500; color: var(--ink); white-space: nowrap; }
.flags { display: flex; gap: 6px; justify-content: flex-end; flex-wrap: wrap; }
.flag { font-size: 11.5px; font-weight: 500; padding: 2px 8px; border-radius: 4px; white-space: nowrap; }
.flag.bad { background: var(--bad-soft); color: var(--bad); }
.flag.warn { background: var(--warn-soft); color: var(--warn); }
.flag.ok { background: var(--good-soft); color: var(--good); }
.flag.info { background: var(--surface-2); color: var(--faint); border: 1px solid var(--line); }
.colhead { padding: 0 16px 6px; font-size: 11.5px; color: var(--faint); text-transform: uppercase; letter-spacing: .05em; }
.colhead span:last-child { text-align: right; }
@media (max-width: 760px) {
  .row { grid-template-columns: 18px minmax(0,1fr) auto; }
  .row .rg, .row .loc, .colhead { display: none; }
  .row .flags { grid-column: 2 / -1; justify-content: flex-start; }
  .row .env { grid-column: 3; grid-row: 1; }
}

/* Detail panel */
.detail { display: grid; grid-template-rows: 0fr; transition: grid-template-rows .2s ease; }
.item.open .detail { grid-template-rows: 1fr; }
.detail > div { overflow: hidden; }
.panel { padding: 4px 16px 18px 48px; display: grid; gap: 14px; background: var(--surface-2); }
.cols { display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); gap: 14px; }
.stack { display: grid; gap: 14px; align-content: start; min-width: 0; }
@media (max-width: 900px) { .cols { grid-template-columns: minmax(0,1fr); } .panel { padding-left: 16px; } }
.box { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; min-width: 0; }
.box h3 { margin: 0 0 8px; font-size: 11.5px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
dl { margin: 0; display: grid; grid-template-columns: minmax(0, max-content) minmax(0,1fr); gap: 6px 14px; font-size: 13px; }
dt { color: var(--muted); max-width: 40cqw; overflow-wrap: anywhere; }
.box { container-type: inline-size; }
dd { margin: 0; min-width: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
dd.mono { font-family: var(--mono); font-size: 12.5px; }
dd .st { display: inline-block; width: 6px; height: 6px; border-radius: 50%; margin-right: 6px; vertical-align: 2px; }
dd.bad { color: var(--bad); } dd.warn { color: var(--warn); }
dd.bad .st { background: var(--bad); } dd.warn .st { background: var(--warn); }
.evidence { display: grid; gap: 6px; font-size: 13px; }
.evidence div { display: grid; grid-template-columns: 84px minmax(0,1fr); gap: 8px; align-items: baseline; }
.evidence span { overflow-wrap: anywhere; }
.evidence .ek { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .05em; color: var(--accent); }
.repo-list { display: grid; gap: 10px; font-size: 13px; }
.repo-list .r { display: grid; gap: 2px; }
.repo-list .r b { font-family: var(--mono); font-weight: 500; font-size: 12.5px; overflow-wrap: anywhere; }
.repo-list .r span { color: var(--muted); }
details.gaps { margin: 0 0 14px; }
details.gaps > summary { display: inline-flex; gap: 6px; align-items: center; cursor: pointer; list-style: none; font-size: 13px; color: var(--warn); background: var(--warn-soft); border-radius: 999px; padding: 5px 12px; }
details.gaps > summary::-webkit-details-marker { display: none; }
details.gaps > summary::before { content: '\26A0'; } details.gaps > summary::after { content: '\25BE'; opacity: .7; }
details.gaps[open] > summary::after { content: '\25B4'; }
details.gaps > .notice { margin-top: 10px; }
.readme section { padding: 16px 18px; } .readme h2 { margin: 0 0 8px; font-size: 16px; } .readme p { margin: 0 0 8px; max-width: 80ch; }
.rm { display: grid; grid-template-columns: max-content minmax(0,1fr); gap: 8px 18px; margin: 0; } .rm dt { font-weight: 600; } .rm dd { margin: 0; max-width: 80ch; }
@media (max-width: 560px) { .rm { grid-template-columns: minmax(0,1fr); gap: 2px; } .rm dd { margin-bottom: 8px; } }
.docs-h { margin: 12px 0 6px; font-size: 13px; font-weight: 600; } .docs-h.warn { color: var(--warn); }
.docs-value { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px,1fr)); gap: 10px; }
.docs-value div { background: var(--surface-2); border-radius: 6px; padding: 8px 10px; } .docs-value b { display: block; font-size: 18px; }
.docs-value span { font-size: 12px; color: var(--muted); }
.docs-und summary { cursor: pointer; list-style: revert; } .docs-und summary .docs-h { display: inline; }
.unres { display: grid; gap: 4px; font-size: 13px; }
.unres div { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1.2fr); gap: 10px; }
.unres code { overflow-wrap: anywhere; }
.unres span { color: var(--muted); overflow-wrap: anywhere; }
.findings-mini { display: grid; gap: 4px; font-size: 13px; }
.findings-mini div { display: flex; gap: 8px; align-items: center; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.tag { font-size: 12px; border: 1px solid var(--line-strong); border-radius: 4px; padding: 1px 7px; background: var(--surface-2); max-width: 100%; overflow-wrap: anywhere; }
.tag b { font-weight: 500; color: var(--muted); }
.empty { font-size: 13px; color: var(--faint); margin: 0; }
.empty.warn { color: var(--warn); }
.idline { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.idline code { font-size: 12px; color: var(--muted); background: var(--surface); border: 1px solid var(--line);
  border-radius: 6px; padding: 6px 10px; flex: 1 1 300px; min-width: 0; overflow-wrap: anywhere; }
.btn { border: 1px solid var(--line-strong); background: var(--surface); color: var(--ink); border-radius: 6px; padding: 6px 12px;
  font: 500 13px var(--sans); cursor: pointer; text-decoration: none; white-space: nowrap; display: inline-block; }
.btn:hover { border-color: var(--accent); color: var(--accent); }
.btn.primary { background: var(--accent); border-color: var(--accent); color: var(--on-accent); }
.btn.primary:hover { color: var(--on-accent); filter: brightness(1.08); }
.btn:disabled { opacity: .55; cursor: not-allowed; filter: none; }
.btn.danger { color: var(--bad); }
.btn.danger:hover { border-color: var(--bad); color: var(--bad); }
.noresults { padding: 30px; text-align: center; color: var(--muted); }

/* Home page */
.destinations { display: grid; grid-template-columns: minmax(0,1fr); gap: 14px; }
.dest { display: grid; gap: 10px; padding: 18px 20px; text-decoration: none; color: inherit; min-width: 0; }
a.dest:hover { border-color: var(--accent); }
.dest h2 { margin: 0; font-size: 17px; font-weight: 600; }
.dest p, .dest-text { margin: 0; color: var(--muted); }
.dest .go { color: var(--accent); font-weight: 500; font-size: 13.5px; }
.dest dl { font-size: 13px; }
.notice { padding: 12px 16px; border-radius: 8px; font-size: 13.5px; }
.notice.warn { background: var(--warn-soft); color: var(--warn); }
.notice.good { background: var(--good-soft); color: var(--good); }
.notice.bad { background: var(--bad-soft); color: var(--bad); }
.settings { padding: 18px 20px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; min-width: 0; }
.settings h2 { margin: 0; font-size: 15px; font-weight: 600; }
.settings p { margin: 0; color: var(--muted); font-size: 13px; }
.field { display: grid; grid-template-columns: 180px minmax(0,1fr); gap: 12px; align-items: center; }
.field label { color: var(--muted); font-size: 13px; }
.field input, .field select { padding: 8px 10px; border: 1px solid var(--line-strong); border-radius: 6px; background: var(--surface);
  color: var(--ink); font: 14px var(--sans); min-width: 0; width: 100%; }
.field select:disabled { color: var(--faint); }
.field textarea { width: 100%; padding: 8px 10px; border: 1px solid var(--line-strong); border-radius: 6px; background: var(--surface);
  color: var(--ink); font: 13px var(--mono); resize: vertical; box-sizing: border-box; }
.cf-check { display: flex; align-items: center; gap: 8px; margin-top: 8px; font-size: 13.5px; color: var(--ink); }
.cf-check input { width: auto !important; padding: 0; }
.field .label { color: var(--muted); font-size: 13px; }
.field .chips { min-width: 0; }
.rule { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1fr) minmax(0,1.7fr) auto; gap: 8px; align-items: end;
  padding: 10px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface-2); margin-bottom: 8px; }
.rcell { display: grid; gap: 3px; min-width: 0; }
.rcell > span { font-size: 11.5px; color: var(--muted); }
.field .rcell select { padding: 6px 8px; font-size: 13.5px; }
details.picker { border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); min-width: 0; }
details.picker > summary { list-style: none; display: flex; align-items: center; gap: 10px; padding: 8px 10px; cursor: pointer; min-width: 0; }
details.picker > summary::-webkit-details-marker { display: none; }
details.picker[open] > summary { border-bottom: 1px solid var(--line); }
details.picker > :not(summary) { margin: 10px; }
details.picker > input[type="search"] { width: calc(100% - 20px); }
.pk-sel { display: flex; flex-wrap: wrap; gap: 5px; min-width: 0; flex: 1; }
.pk-sel .mini { font-size: 12.5px; padding: 2px 8px; border-radius: 999px; background: var(--accent-soft); color: var(--accent); }
.pk-sel .none { font-size: 13px; color: var(--faint); }
.pk-toggle { flex: none; font-size: 12.5px; font-weight: 600; color: var(--accent); }
.pk-toggle::after { content: ' ▾'; }
details.picker[open] .pk-toggle::after { content: ' ▴'; }
.checks { display: flex; flex-wrap: wrap; gap: 6px; }
.check { display: inline-flex; align-items: center; gap: 7px; border: 1px solid var(--line-strong); border-radius: 999px;
  padding: 5px 11px; font-size: 13px; background: var(--surface); cursor: pointer; }
.check input { margin: 0; accent-color: var(--accent); width: 15px; height: 15px; }
.check:has(input:checked) { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
.check .n, .tagpick .n { color: var(--faint); font-size: 11.5px; margin-left: 2px; }
.tagpick { gap: 6px; }
.chosen { display: grid; gap: 6px; margin-bottom: 10px; }
.chosen-tag { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 8px; align-items: center;
  padding: 6px 8px; border: 1px solid var(--accent); border-radius: 8px; background: var(--accent-soft); }
.chosen-tag .ct-name { color: var(--accent); font-size: 13px; font-weight: 500; overflow-wrap: anywhere; min-width: 0; }
.chosen-tag .n { color: var(--faint); font-size: 11.5px; margin-left: 6px; font-weight: 400; }
.chosen-tag select { padding: 4px 6px; border: 1px solid var(--line-strong); border-radius: 6px; background: var(--surface);
  color: var(--ink); font: 12.5px var(--sans); width: auto; }
.chosen-tag .ct-x { border: 0; background: none; color: var(--muted); font-size: 18px; line-height: 1; cursor: pointer; padding: 0 4px; }
@media (max-width: 560px) { .chosen-tag { grid-template-columns: minmax(0,1fr) auto; } .chosen-tag select { grid-column: 1; grid-row: 2; } }
.tagpick[aria-pressed="true"] { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
.multi { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; min-width: 0; }
.multi select { flex: 1 1 150px; }
.chip.pick { background: var(--accent-soft); color: var(--accent); border-color: var(--accent); padding: 3px 9px; }
.tagpair { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1fr); gap: 8px; }
.rule .rm { padding: 6px 10px; }
@media (max-width: 760px) { .rule { grid-template-columns: minmax(0,1fr); } .rule .rm { justify-self: start; } }
details.tagnames { display: block; }
details.tagnames summary { cursor: pointer; color: var(--accent); font-size: 13px; font-weight: 500; margin-bottom: 8px; }
details.tagnames .field { margin-bottom: 10px; }
.settings-form { display: grid; gap: 14px; min-width: 0; }
details.appsection { border-top: 1px solid var(--line); padding-top: 4px; min-width: 0; }
details.appsection > summary { list-style: none; display: flex; align-items: center; gap: 12px; cursor: pointer; padding: 8px 0; flex-wrap: wrap; }
details.appsection > summary::-webkit-details-marker { display: none; }
details.appsection > summary .subhead { border: 0; margin: 0; padding: 0; }
details.appsection .app-line { color: var(--muted); font-size: 13px; flex: 1; min-width: 0; }
details.appsection .appbody { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; padding-top: 6px; }
.savebar .actions { margin-top: 2px; }
dialog#pwDialog, dialog#viewerDialog { border: 1px solid var(--line-strong); border-radius: 12px; background: var(--surface); color: var(--ink);
  padding: 20px; width: min(420px, calc(100vw - 32px)); box-shadow: 0 20px 60px rgba(0,0,0,.35); }
dialog#pwDialog::backdrop, dialog#viewerDialog::backdrop { background: rgba(10, 14, 18, .55); }
dialog#pwDialog form, dialog#viewerDialog form { display: grid; gap: 12px; }
dialog#pwDialog h2, dialog#viewerDialog h2 { margin: 0; font-size: 17px; font-weight: 600; }
dialog#pwDialog .hint, dialog#viewerDialog .hint { margin: 0; }
dialog#pwDialog input, dialog#viewerDialog input { padding: 9px 11px; border: 1px solid var(--line-strong); border-radius: 6px; background: var(--surface);
  color: var(--ink); font: 15px var(--sans); width: 100%; }
dialog#viewerDialog .actions { display: flex; flex-wrap: wrap; gap: 8px; }
dialog#viewerDialog .newpw { display: flex; gap: 8px; align-items: center; }
dialog#viewerDialog .newpw code { flex: 1; font-size: 18px; letter-spacing: .04em; padding: 10px 12px; border-radius: 8px; background: var(--surface-2); border: 1px solid var(--line); text-align: center; }
dialog#viewerDialog .btn.danger { color: var(--bad); }
dialog#viewerDialog .share { display: grid; gap: 8px; padding-bottom: 12px; border-bottom: 1px solid var(--line); }
dialog#viewerDialog .share-list { display: grid; gap: 4px; max-height: 200px; overflow: auto; }
dialog#viewerDialog { width: min(560px, calc(100vw - 32px)); }
dialog#viewerDialog .share-row { display: grid; grid-template-columns: minmax(0,1fr) auto auto auto; gap: 10px; align-items: center; font-size: 13.5px; padding: 4px 0; }
dialog#viewerDialog .share-row small, dialog#viewerDialog .share-new + div small { color: var(--muted); }
dialog#viewerDialog .share-row code { font-size: 13px; }
dialog#viewerDialog .share-row .btn { padding: 4px 10px; font-size: 12.5px; }
dialog#viewerDialog .share-new { display: flex; gap: 8px; flex-wrap: wrap; }
dialog#viewerDialog select { flex: 1; min-width: 0; padding: 8px 10px; border: 1px solid var(--line-strong); border-radius: 6px; background: var(--surface); color: var(--ink); font: 14px var(--sans); }
@media (max-width: 560px) { dialog#viewerDialog .share-row { grid-template-columns: minmax(0,1fr) auto; } }
.rule.repo { grid-template-columns: minmax(0, 2.2fr) minmax(0, 1fr) minmax(0, 1.4fr) auto; }
.rule.repo input { padding: 6px 8px; font-size: 13.5px; }
.rule .repo-status { grid-column: 1 / -1 !important; margin: 0 !important; }
.repo-status.bad { color: var(--bad); }
@media (max-width: 760px) { .rule.repo { grid-template-columns: minmax(0,1fr); } }
.subhead { margin: 8px 0 0; padding-top: 14px; border-top: 1px solid var(--line); font-size: 14px; font-weight: 600; }
.subhead span { font-weight: 400; color: var(--faint); font-size: 12.5px; margin-left: 6px; }
.field .hint { grid-column: 2; font-size: 12px; color: var(--faint); margin-top: -6px; }
@media (max-width: 560px) { .field { grid-template-columns: minmax(0,1fr); gap: 4px; } .field .hint { grid-column: 1; margin-top: 0; } }
.actions { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
@media (prefers-reduced-motion: reduce) { .detail, .chev, .gchev { transition: none; } }
'''

# Applies the saved theme before first paint and wires the toggle.
THEME_HEAD_JS = "try{var t=localStorage.getItem('ara-theme');if(t)document.documentElement.dataset.theme=t;}catch(e){}"

SHELL_JS = r'''
// Copy text, also over plain HTTP: the Clipboard API only works on HTTPS or localhost, so fall back to a hidden
// textarea and the older copy command. button shows the result; selectEl is selected if both are blocked.
window.copyText = function (text, button, selectEl) {
  const label = button.textContent;
  const show = msg => { button.textContent = msg; setTimeout(() => { button.textContent = label; }, 1800); };
  const legacy = () => {
    const ta = document.createElement('textarea');
    ta.value = text; ta.setAttribute('readonly', ''); ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;';
    (button.closest('dialog') || document.body).appendChild(ta);  // inside an open dialog, or focus can't reach it
    ta.focus(); ta.select(); ta.setSelectionRange(0, text.length);
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) {}
    ta.remove();
    if (ok) return show('Copied');
    if (selectEl) getSelection().selectAllChildren(selectEl);
    show(/Mac|iPhone|iPad/.test(navigator.platform) ? 'Press \u2318C' : 'Press Ctrl+C');
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(() => show('Copied'), legacy);
  else legacy();
};
(function () {
  const root = document.documentElement, btn = document.getElementById('themeBtn'), pop = document.getElementById('themePop');
  const ICONS = { light: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M4.6 4.6l1.8 1.8M17.6 17.6l1.8 1.8M2.5 12H5M19 12h2.5M4.6 19.4l1.8-1.8M17.6 6.4l1.8-1.8"/>' };
  const LABELS = { light: 'Light', dark: 'Dark', system: 'Follow the system' };
  const choice = () => { try { const t = localStorage.getItem('ara-theme'); return t === 'light' || t === 'dark' ? t : 'system'; } catch (e) { return 'system'; } };
  const apply = c => {
    if (c === 'system') delete root.dataset.theme; else root.dataset.theme = c;
    try { if (c === 'system') localStorage.removeItem('ara-theme'); else localStorage.setItem('ara-theme', c); } catch (e) {}
    sync();
  };
  const sync = () => {
    const c = choice();
    btn.innerHTML = `<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS.light}</svg>`;
    btn.title = 'Theme: ' + LABELS[c];
    pop.querySelectorAll('[data-theme-choice]').forEach(b => b.setAttribute('aria-checked', b.dataset.themeChoice === c));
    // What "the system" is right now, as the browser reports it (a dark-mode browser setting counts too).
    const sys = pop.querySelector('[data-theme-choice="system"]');
    sys.innerHTML = `<span>Follow the system <small style="color:var(--muted);font-weight:400">· ${systemDark.matches ? 'dark' : 'light'} now</small></span>`;
  };
  const systemDark = matchMedia('(prefers-color-scheme: dark)');
  systemDark.addEventListener('change', () => sync());
  // Drop-down menus in the top bar: one open at a time, closed by a click outside or Escape.
  const menus = [];
  const menu = (button, panel) => {
    const set = show => { panel.hidden = !show; button.setAttribute('aria-expanded', show); };
    button.addEventListener('click', e => { e.stopPropagation(); const show = panel.hidden; menus.forEach(m => m(false)); set(show); });
    menus.push(set);
    return set;
  };
  document.addEventListener('click', e => { if (!e.target.closest('.menu-pop')) menus.forEach(m => m(false)); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') menus.forEach(m => m(false)); });
  const openTheme = menu(btn, pop);
  pop.addEventListener('click', e => { const b = e.target.closest('[data-theme-choice]'); if (b) { apply(b.dataset.themeChoice); openTheme(false); btn.focus(); } });
  sync();
  // Owner only: share a subscription with viewers (one password each, shown once) or revoke it.
  function viewerPassword() {
    const $ = id => document.getElementById(id), dlg = $('viewerDialog'), item = $('viewerPwItem');
    const esc = t => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
    const label = x => esc(x.subscription || x.name) + (x.app ? ` <small>(${esc(x.app)})</small>` : '');
    item.hidden = false;
    const load = () => fetch('/api/viewers').then(r => r.json()).then(d => {
      const shared = new Set(d.shares.map(g => g.subscription));
      $('viewerShares').innerHTML = d.shares.length ? d.shares.map(g =>
        `<div class="share-row"><span>${label(g)}</span><code>••••${esc(g.last4)}</code><small>${esc(g.created)}</small>
         <button type="button" class="btn danger" data-revoke="${esc(g.id)}">Revoke</button></div>`).join('')
        : '<p class="hint">Nothing shared yet: only you can sign in.</p>';
      const keep = $('viewerSub').value;
      $('viewerSub').innerHTML = d.subscriptions.map(x =>
        `<option value="${esc(x.name)}">${esc(x.name)}${x.app ? ' (' + esc(x.app) + ')' : ''}${shared.has(x.name) ? ' · replace password' : ''}</option>`).join('');
      if (keep) $('viewerSub').value = keep;
    }).catch(() => {});
    const send = (body, done) => {
      $('viewerError').hidden = true;
      fetch('/api/viewers', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, password: $('viewerOwnerPw').value }) })
        .then(r => r.json()).then(d => {
          if (d.status !== 'success') { $('viewerError').textContent = d.message || 'That did not work.'; $('viewerError').hidden = false; return; }
          done(d); load();
        }).catch(() => { $('viewerError').textContent = 'Could not reach the server.'; $('viewerError').hidden = false; });
    };
    item.addEventListener('click', () => {
      menus.forEach(m => m(false));
      $('viewerNew').hidden = true; $('viewerError').hidden = true;
      load(); dlg.showModal(); $('viewerOwnerPw').focus();
    });
    $('viewerOwnerPw').addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });  // Enter would close the dialog
    $('viewerGenerate').addEventListener('click', () => send({ action: 'share', subscription: $('viewerSub').value }, d => {
      $('viewerNewFor').innerHTML = `Password for ${label(d.share)}. It is shown only now: copy it and pass it on. Any earlier password for this subscription no longer works.`;
      $('viewerNewPw').textContent = d.password; $('viewerNew').hidden = false;
    }));
    $('viewerShares').addEventListener('click', e => {
      const b = e.target.closest('[data-revoke]');
      if (b && confirm('Revoke this password? Anyone using it is signed out.')) send({ action: 'revoke', id: b.dataset.revoke }, () => { $('viewerNew').hidden = true; });
    });
    $('viewerCopy').addEventListener('click', () => copyText($('viewerNewPw').textContent, $('viewerCopy'), $('viewerNewPw')));
  }
  // Account menu: only when the web server is running, which knows who is signed in to Azure.
  const profile = document.getElementById('profileMenu');
  if (profile && location.protocol.startsWith('http')) {
    menu(document.getElementById('profileBtn'), document.getElementById('profilePop'));
    fetch('/api/me').then(r => r.json()).then(me => {
      document.getElementById('profileBtn').textContent = me.initials || '?';
      document.getElementById('profileBtn').title = me.name || me.email || 'Account';
      document.getElementById('profileName').textContent = me.name || 'Signed in';
      document.getElementById('profileEmail').textContent = (me.role === 'owner' ? 'Owner · ' : '') + (me.email || '');
      profile.hidden = false;
      if (me.role === 'owner') viewerPassword();
    }).catch(() => {});
  }
  // The home page only exists when the web server is running.
  const home = document.querySelector('[data-home]');
  if (home && location.protocol.startsWith('http') && location.pathname.startsWith('/dashboards/')) home.hidden = false;
})();
'''

RESOURCE_LIST_JS = r'''
(function () {
const DATA = JSON.parse(document.getElementById('dashboard-data').textContent);
const ENV = { Production: 'var(--env-prod)', Staging: 'var(--env-stage)', Development: 'var(--env-dev)', Test: 'var(--env-test)', Unclassified: 'var(--env-none)' };
const ENV_ORDER = Object.keys(ENV);
const SEV_ORDER = { bad: 0, warn: 1, info: 2 };
const LINK_ORDER = ['Tagged for the app', 'Referenced in code', 'Used by the app', 'Deployed with the app', 'Mentioned in app docs', 'Name match only', 'Outside this subscription'];
const BENCH = DATA.benchmark || {}, BENCH_URL = DATA.benchmarkUrls || {};
const benchFor = text => { for (const k in BENCH) if (text.startsWith(k)) return BENCH[k]; return null; };
const benchTag = text => { const c = benchFor(text); return c ? `<a class="bench" href="${BENCH_URL[c]}" target="_blank" rel="noopener" title="Microsoft cloud security benchmark ${c}">MCSB ${c}</a>` : ''; };
const EVIDENCE_LABEL = { tag: 'Tag', code: 'Code', config: 'Config', identity: 'Identity', network: 'Network', deployment: 'Deployment', docs: 'Docs', name: 'Name' };
const RES = DATA.resources;
RES.forEach((r, i) => { r.key = 'r' + i; });
const state = { q: '', env: 'All', sev: null, finding: null, group: DATA.defaultGroup || 'category', open: new Set(), collapsed: new Set() };
const COLLAPSE_KEY = 'ara-collapsed:' + location.pathname.split('/').pop();
try { state.collapsed = new Set(JSON.parse(localStorage.getItem(COLLAPSE_KEY) || '[]')); } catch (e) {}
const saveCollapsed = () => { try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify([...state.collapsed])); } catch (e) {} };
// Groups that start folded (e.g. long lists of jobs). Applied once per group, then the viewer's choice sticks.
(() => {
  const APPLIED_KEY = 'ara-default-folded:' + location.pathname.split('/').pop();
  let applied = [];
  try { applied = JSON.parse(localStorage.getItem(APPLIED_KEY) || '[]'); } catch (e) {}
  const fresh = (DATA.defaultCollapsed || []).filter(k => !applied.includes(k));
  fresh.forEach(k => state.collapsed.add('category|' + k));
  if (fresh.length) { saveCollapsed(); try { localStorage.setItem(APPLIED_KEY, JSON.stringify(applied.concat(fresh))); } catch (e) {} }
})();
const groupKey = k => state.group + '|' + k;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const shortType = t => { const p = t.split('/'); return p[p.length - 1].replace(/([a-z])([A-Z])/g, '$1 $2').replace(/^./, c => c.toUpperCase()); };
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

// ---- Export: CSV downloads and print-to-PDF
const PAGE = (location.pathname.split('/').pop() || 'dashboard.html').replace(/\.html$/, '');
const slug = t => String(t).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'all';
const today = () => new Date().toISOString().slice(0, 10);
function downloadCSV(rows, name) {
  const cell = v => { const t = v == null ? '' : String(v); return /[",\n\r]/.test(t) ? '"' + t.replace(/"/g, '""') + '"' : t; };
  const text = '\ufeff' + rows.map(r => r.map(cell).join(',')).join('\r\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }));
  a.download = `${PAGE}-${name}-${today()}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function resourceRows(list) {
  const head = ['Name', 'Display name', 'Type', 'Category', 'Environment', 'Resource group', 'Location', 'Kind', 'SKU',
                'Critical findings', 'Findings to review', 'Findings', 'Benchmark controls', 'New since last audit',
                'Tags', 'How linked', 'Why linked', 'Created', 'Last changed', 'Resource ID'];
  return [head, ...list.map(r => [
    r.name, r.display || '', r.type, r.category, r.env, r.rg, r.location, r.kind || '', r.sku || '',
    r.findings.filter(f => f[0] === 'bad').length, r.findings.filter(f => f[0] === 'warn').length,
    r.findings.filter(f => f[0] !== 'info').map(f => f[1]).join('; '),
    [...new Set(r.findings.map(f => benchFor(f[1])).filter(Boolean))].join('; '),
    r.isNew ? 'New resource' : [r.joinedApp ? 'Joined the app' : '', ...(r.newFindings || [])].filter(Boolean).join('; '),
    Object.entries(r.tags).map(([k, v]) => `${k}=${v}`).join('; '),
    r.link || '', (r.evidence || []).map(e => e[1]).join('; '), r.created, r.changed, r.id])];
}
function findingRows() {
  const agg = new Map();
  RES.forEach(r => r.findings.forEach(([lvl, text]) => {
    const k = lvl + '|' + text; if (!agg.has(k)) agg.set(k, { lvl, text, names: [] }); agg.get(k).names.push(r.name);
  }));
  const label = { bad: 'Critical', warn: 'To review', info: 'Info' };
  return [['Severity', 'Finding', 'Benchmark control', 'Resources', 'Resource names'],
    ...[...agg.values()].sort((a, b) => SEV_ORDER[a.lvl] - SEV_ORDER[b.lvl] || b.names.length - a.names.length)
      .map(f => [label[f.lvl], f.text, benchFor(f.text) || '', f.names.length, f.names.join('; ')])];
}
// What the top-level export covers: the expanded groups, in the order shown; everything shown when all are collapsed.
const GROUP_LABEL = { category: 'Category', env: 'Environment', rg: 'Resource group', link: 'How linked' };
function exportGroups() {
  const keys = state.visibleGroups || [];
  const open = keys.filter(k => !state.collapsed.has(groupKey(k)));
  return { keys: open.length ? open : keys, all: !open.length || open.length === keys.length };
}
function exportCSV() {
  const { keys, all } = exportGroups();
  const rows = resourceRows(keys.flatMap(k => state.groups.get(k)));
  const label = GROUP_LABEL[state.group] || 'Group';
  let i = 0;
  const grouped = [[`Group (${label})`, ...rows[0]], ...keys.flatMap(k => state.groups.get(k).map(() => [k, ...rows[++i]]))];
  downloadCSV(grouped, `by-${slug(label)}${all ? '' : '-' + (keys.length === 1 ? slug(keys[0]) : 'expanded')}`);
}
let printRestore = null;
function printPage() {
  const { keys } = exportGroups();
  const hidden = (state.visibleGroups || []).filter(k => !keys.includes(k));
  if (keys.some(k => state.collapsed.has(groupKey(k)))) {   // nothing expanded: print every group open
    const folded = keys.filter(k => state.collapsed.has(groupKey(k)));
    folded.forEach(k => state.collapsed.delete(groupKey(k))); render();
    printRestore = () => { folded.forEach(k => state.collapsed.add(groupKey(k))); render(); };
  }
  document.querySelectorAll('.grp').forEach(g => g.classList.toggle('print-skip', hidden.includes(g.dataset.k)));
  window.print();
}
window.addEventListener('afterprint', () => {
  document.querySelectorAll('.print-skip').forEach(g => g.classList.remove('print-skip'));
  if (printRestore) { printRestore(); printRestore = null; }
});

function renderSummary() {
  const OWN = RES.filter(r => !r.external);  // dependencies outside the subscription aren't counted as its resources
  const total = OWN.length;
  const count = f => new Set(OWN.map(f)).size;
  const untagged = OWN.filter(r => !Object.keys(r.tags).length).length;
  const envs = {}; OWN.forEach(r => { envs[r.env] = (envs[r.env] || 0) + 1; });
  const stats = [[total, 'Resources'], [count(r => r.type), 'Resource types'], [count(r => r.rg.toLowerCase()), 'Resource groups'],
                 [count(r => r.location), 'Regions'], [untagged, 'Untagged', untagged ? 'warn' : '']];
  const present = ENV_ORDER.filter(e => envs[e]);
  const seg = present.map(e => `<span style="width:${envs[e] / total * 100}%;background:${ENV[e]}" title="${e}: ${envs[e]}"></span>`).join('');
  const leg = present.map(e => `<span><i class="dot" style="background:${ENV[e]}"></i>${e} <b>${envs[e]}</b></span>`).join('');
  $('#summary').innerHTML = stats.map(([v, l, c]) => `<div class="stat ${c}"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('')
    + `<div class="envbar"><div class="bar" role="img" aria-label="Resources by environment">${seg}</div><div class="legend">${leg}</div></div>`;
}

function renderInsights() {
  const agg = new Map();
  RES.forEach(r => r.findings.forEach(([lvl, text]) => {
    const k = lvl + '|' + text; agg.set(k, { lvl, text, n: (agg.get(k)?.n || 0) + 1 });
  }));
  const items = [...agg.values()].sort((a, b) => SEV_ORDER[a.lvl] - SEV_ORDER[b.lvl] || b.n - a.n);
  // Built-in checks first and in full; Defender and Policy can run to hundreds, so they're grouped and trimmed.
  const SOURCES = [['builtin', 'Built-in checks', ''], ['defender', 'Defender for Cloud', 'Defender: '], ['policy', 'Azure Policy', 'Policy: ']];
  const srcOf = t => t.startsWith('Defender: ') ? 'defender' : t.startsWith('Policy: ') ? 'policy' : 'builtin';
  const TRIM = 6;
  const button = (f, prefix) => `<button type="button" class="find" data-f="${esc(f.lvl + '|' + f.text)}" aria-pressed="${state.finding === f.lvl + '|' + f.text}">
        <i class="sev ${f.lvl}"></i><span>${esc(prefix ? f.text.slice(prefix.length) : f.text)} ${benchTag(f.text)}</span><span class="c">${f.n}</span></button>`;
  const present = SOURCES.filter(([k]) => items.some(f => srcOf(f.text) === k));
  $('#findings').innerHTML = !items.length ? '<p class="empty">No findings in this audit.</p>' : present.map(([k, label, prefix]) => {
    const mine = items.filter(f => srcOf(f.text) === k);
    const open = k === 'builtin' || (state.showAll || new Set()).has(k);
    const shown = open ? mine : mine.slice(0, TRIM);
    const head = present.length > 1 ? `<div class="find-src">${label} <span>${mine.length}</span></div>` : '';
    const more = mine.length > TRIM && k !== 'builtin'
      ? `<button type="button" class="find-more" data-src="${k}">${open ? 'Show fewer' : `Show all ${mine.length}`}</button>` : '';
    return head + shown.map(f => button(f, prefix)).join('') + more;
  }).join('');
  const cats = {}; RES.forEach(r => { cats[r.category] = (cats[r.category] || 0) + 1; });
  const rows = Object.entries(cats).sort((a, b) => b[1] - a[1]);
  const max = rows.length ? rows[0][1] : 1;
  $('#categories').innerHTML = rows.map(([c, n]) => `<div class="barrow"><span class="lbl" title="${esc(c)}">${esc(c)}</span>
    <span class="track"><span class="fill" style="display:block;width:${n / max * 100}%"></span></span><span class="c">${n}</span></div>`).join('');
}

function renderChips() {
  const envs = ENV_ORDER.filter(e => RES.some(r => r.env === e));
  let html = ['All', ...envs].map(e => `<button type="button" class="chip" data-env="${e}" aria-pressed="${state.env === e}">${e === 'All' ? 'All environments' : `<i class="dot" style="background:${ENV[e]}"></i>${e}`}</button>`).join('');
  const inEnv = RES.filter(r => state.env === 'All' || r.env === state.env);
  [['bad', 'Critical'], ['warn', 'To review']].forEach(([lvl, label]) => {
    const n = inEnv.filter(r => r.findings.some(f => f[0] === lvl)).length;
    if (n || state.sev === lvl) html += `<button type="button" class="chip sev-chip ${lvl}" data-sev="${lvl}" aria-pressed="${state.sev === lvl}"><i class="sev ${lvl}"></i>${label} · ${n}</button>`;
  });
  const newCount = inEnv.filter(isChanged).length;
  if (DATA.hasPrevious && (newCount || state.sev === 'new')) html += `<button type="button" class="chip sev-chip new" data-sev="new" aria-pressed="${state.sev === 'new'}"><i class="sev new"></i>New since last audit · ${newCount}</button>`;
  const extCount = inEnv.filter(r => r.external).length;
  if (extCount || state.sev === 'external') html += `<button type="button" class="chip sev-chip ext" data-sev="external" aria-pressed="${state.sev === 'external'}"><i class="sev ext"></i>Outside this subscription · ${extCount}</button>`;
  if (state.finding) html += `<button type="button" class="chip" data-clear-finding aria-pressed="true">${esc(state.finding.split('|')[1])}<span class="x" aria-hidden="true">×</span><span class="sr" hidden>Clear finding filter</span></button>`;
  $('#envChips').innerHTML = html;
}

function isChanged(r) { return r.isNew || r.joinedApp || (r.newFindings || []).length; }

function matches(r) {
  if (state.env !== 'All' && r.env !== state.env) return false;
  if (state.sev === 'new' && !isChanged(r)) return false;
  if (state.sev === 'external' && !r.external) return false;
  if (state.sev && !['new', 'external'].includes(state.sev) && !r.findings.some(f => f[0] === state.sev)) return false;
  if (state.finding && !r.findings.some(([l, t]) => l + '|' + t === state.finding)) return false;
  if (!state.q) return true;
  const hay = [r.name, r.display, r.type, r.rg, r.location, r.kind, r.category, r.link, r.parent, r.search, ...(r.evidence || []).map(e => e[1]),
               ...Object.entries(r.tags).flat()].join(' ').toLowerCase();
  return state.q.toLowerCase().split(/\s+/).every(w => hay.includes(w));
}

function rowHTML(r) {
  const bad = r.findings.filter(f => f[0] === 'bad').length, warn = r.findings.filter(f => f[0] === 'warn').length;
  const untagged = !Object.keys(r.tags).length && !r.fromBilling && !r.external;  // tags and settings unknown for these
  const flags = [
    bad ? `<span class="flag bad">${bad} critical</span>` : '',
    warn ? `<span class="flag warn">${warn} to review</span>` : '',
    !bad && !warn && r.config.length && !r.fromBilling && !r.external ? '<span class="flag ok">No issues</span>' : '',
    r.external ? '<span class="flag info">Outside this subscription</span>' : '',
    r.fromBilling ? '<span class="flag info">From billing</span>' : '',
    untagged ? '<span class="flag info">Untagged</span>' : '',
    r.link === 'Name match only' ? '<span class="flag info">Name match only</span>' : '',
    r.isNew ? '<span class="flag new">New</span>' : r.joinedApp ? '<span class="flag new">Joined app</span>' : '',
    !r.isNew && (r.newFindings || []).length ? `<span class="flag new">${r.newFindings.length} new</span>` : ''
  ].join('');
  const open = state.open.has(r.key);
  const title = r.display
    ? `<span class="n friendly" title="${esc(r.display)}">${esc(r.display)}</span><span class="t">${esc(r.name)} · ${esc(shortType(r.type))}</span>`
    : r.parent
      ? `<span class="n" title="${esc(r.name)}">${esc(r.name)}</span><span class="t">${esc(r.kind[0].toUpperCase() + r.kind.slice(1))} · ${esc(r.parent)}</span>`
      : `<span class="n" title="${esc(r.name)}">${esc(r.name)}</span><span class="t">${esc(shortType(r.type))}${r.kind ? ' · ' + esc(r.kind) : ''}</span>`;
  return `<div class="item ${open ? 'open' : ''}" data-key="${r.key}">
    <button class="row" type="button" aria-expanded="${open}" aria-controls="d-${r.key}">
      <svg class="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
      <span class="name">${title}</span>
      <span class="env pill"><i class="dot" style="background:${ENV[r.env]}"></i>${r.env}</span>
      <span class="cell rg" title="${esc(r.rg)}">${esc(r.rg)}</span>
      <span class="cell loc">${esc(r.location)}</span>
      <span class="flags">${flags}</span>
    </button>
    <div class="detail" id="d-${r.key}"><div>${open ? panelHTML(r) : ''}</div></div>
  </div>`;
}

function panelHTML(r) {
  const kv = rows => rows.filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v, f, mono]) => `<dt>${esc(k)}</dt><dd class="${f || ''}${mono ? ' mono' : ''}">${f ? '<i class="st"></i>' : ''}${esc(v)}</dd>`).join('');
  const looksMono = v => /^(https?:\/\/|[0-9a-f]{8}-)/i.test(v) || /\.(net|com|io)\/?$/.test(v);
  const overview = kv([
    ['Name', r.name, null, true], ['Type', r.type, null, true], ['Category', r.category], ['Workspace', r.parent], ['Resource group', r.rg],
    ['Location', r.location], ['Environment', r.env], ['Kind', r.kind], ['SKU', r.sku],
    ['Provisioning', r.state], ['Created', r.created], ['Last changed', r.changed]
  ]);
  const cfg = r.config.length
    ? `<dl>${kv(r.config.map(([k, v, f]) => [k, v, f, looksMono(v)]))}</dl>`
    : `<p class="empty">The audit doesn't collect settings for ${esc(shortType(r.type).toLowerCase())} resources.</p>`;
  const issues = r.findings.filter(f => f[0] !== 'info');
  const issueHTML = issues.length
    ? `<div class="findings-mini">${issues.map(([l, t]) => `<div><i class="sev ${l}"></i><span>${esc(t)} ${benchTag(t)}${(r.newFindings || []).includes(t) ? ' <span class="flag new">New</span>' : ''}</span></div>`).join('')}</div>`
    : `<p class="empty">${r.config.length ? 'Nothing flagged.' : 'No settings to check.'}</p>`;
  const tags = Object.entries(r.tags);
  const tagHTML = tags.length
    ? `<div class="tags">${tags.map(([k, v]) => `<span class="tag"><b>${esc(k)}</b> ${esc(v)}</span>`).join('')}</div>`
    : '<p class="empty warn">No tags. Add owner, environment and cost-center tags.</p>';
  const a = r.roles;
  const access = a ? `<div class="box"><h3>Role assignments</h3><dl>${kv([['On this resource', String(a.resource)], ['On resource group', String(a.group)], ['From subscription', String(a.subscription)]])}</dl></div>`
    : r.parent ? `<div class="box"><h3>Access</h3><p class="empty">Managed with Databricks permissions inside ${esc(r.parent)}, not Azure roles.</p></div>` : '';
  const openHref = r.openUrl || `https://portal.azure.com/#resource${r.id}`;
  const portal = r.openUrl && r.openLabel === 'Open workspace' ? `<a class="btn" href="https://portal.azure.com/#resource${esc(r.id)}" target="_blank" rel="noopener">Open in Azure portal</a>` : '';
  return `<div class="panel">
    <div class="cols">
      <div class="box"><h3>Overview</h3><dl>${overview}</dl></div>
      <div class="box"><h3>Configuration</h3>${cfg}</div>
      <div class="stack">
        ${r.evidence ? `<div class="box"><h3>Why it's in this app</h3><div class="evidence">${r.evidence.map(([k, t]) =>
          `<div><span class="ek">${EVIDENCE_LABEL[k] || k}</span><span>${esc(t)}</span></div>`).join('')}</div></div>` : ''}
        <div class="box"><h3>Findings · ${issues.length}</h3>${issueHTML}</div>
        <div class="box"><h3>Tags · ${tags.length}</h3>${tagHTML}</div>
        ${access}
      </div>
    </div>
    <div class="idline">
      <code>${esc(r.id)}</code>
      <button class="btn copy" type="button" data-id="${esc(r.id)}">Copy ID</button>
      ${portal}<a class="btn primary" href="${esc(openHref)}" target="_blank" rel="noopener">${esc(r.openLabel || 'Open in Azure portal')}</a>
    </div>
  </div>`;
}

// Icon buttons in the toolbar: the label is the tooltip and what screen readers say.
const TOOL_ICONS = {
  unfold: '<path d="m7 9 5-5 5 5M7 15l5 5 5-5"/>',
  fold: '<path d="m7 4 5 5 5-5M7 20l5-5 5 5"/>',
  rowsMore: '<path d="M4 6h10M4 12h10M4 18h10"/><path d="M19 9v6M16 12h6"/>',
  rowsLess: '<path d="M4 6h10M4 12h10M4 18h10"/><path d="M16 12h6"/>'
};
function toolIcon(el, label, icon) {
  el.title = label; el.setAttribute('aria-label', label);
  el.innerHTML = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${TOOL_ICONS[icon]}</svg>`;
}

function render() {
  const list = RES.filter(matches);
  const keyOf = { category: r => r.category, env: r => r.env, rg: r => r.rg, link: r => r.link || 'Name match only' }[state.group];
  const groups = new Map();
  list.forEach(r => { const k = keyOf(r); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(r); });
  const order = { env: ENV_ORDER, link: LINK_ORDER }[state.group];
  const keys = [...groups.keys()].sort(order
    ? (a, b) => order.indexOf(a) - order.indexOf(b)
    : (a, b) => groups.get(b).length - groups.get(a).length || a.localeCompare(b));
  groups.forEach(g => g.sort((a, b) => (a.display || a.name).localeCompare(b.display || b.name)));
  $('#count').textContent = list.length === RES.length ? plural(RES.length, 'resource') : `${list.length} of ${RES.length} resources`;
  $('#groups').innerHTML = !list.length
    ? `<div class="panelbox noresults">No resources match these filters.</div>`
    : (keys.every(k => state.collapsed.has(groupKey(k))) ? ''  // column labels only matter while a group is open
       : `<div class="colhead"><span></span><span>Name</span><span>Environment</span><span>Resource group</span><span>Region</span><span>Status</span></div>`)
      + keys.map(k => {
        const collapsed = state.collapsed.has(groupKey(k));
        return `<section class="grp${collapsed ? ' collapsed' : ''}" data-k="${esc(k)}"><h2 class="section-title">
          <button type="button" class="grp-toggle" data-k="${esc(k)}" aria-expanded="${!collapsed}">
            <svg class="gchev" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
            ${state.group === 'env' ? `<i class="dot" style="background:${ENV[k]}"></i>` : ''}${esc(k)} <span class="n">${groups.get(k).length}</span>
          </button>
          </h2>
        ${collapsed ? '' : `<div class="panelbox list">${groups.get(k).map(rowHTML).join('')}</div>`}</section>`;
      }).join('');
  const rowsOpen = list.length && list.every(r => state.open.has(r.key));
  const groupsShut = keys.length && keys.every(k => state.collapsed.has(groupKey(k)));
  toolIcon($('#expandAll'), rowsOpen ? 'Collapse all rows' : 'Expand all rows', rowsOpen ? 'rowsLess' : 'rowsMore');
  toolIcon($('#collapseGroups'), groupsShut ? 'Expand all groups' : 'Collapse all groups', groupsShut ? 'unfold' : 'fold');
  state.visibleGroups = keys;
  state.groups = groups;
}

$('#groups').addEventListener('click', e => {
  const copy = e.target.closest('.copy');
  if (copy) {
    copyText(copy.dataset.id, copy, copy.previousElementSibling);
    return;
  }
  const toggle = e.target.closest('.grp-toggle');
  if (toggle) {
    const k = groupKey(toggle.dataset.k);
    state.collapsed.has(k) ? state.collapsed.delete(k) : state.collapsed.add(k);
    saveCollapsed(); render();
    return;
  }
  const row = e.target.closest('.row'); if (!row) return;
  const item = row.parentElement, key = item.dataset.key, r = RES.find(x => x.key === key);
  if (state.open.has(key)) { state.open.delete(key); item.classList.remove('open'); row.setAttribute('aria-expanded', 'false'); }
  else { state.open.add(key); item.querySelector('.detail > div').innerHTML = panelHTML(r); item.classList.add('open'); row.setAttribute('aria-expanded', 'true'); }
});
$('#q').addEventListener('input', e => { state.q = e.target.value.trim(); render(); });
$('#envChips').addEventListener('click', e => {
  const b = e.target.closest('.chip'); if (!b) return;
  if (b.hasAttribute('data-clear-finding')) state.finding = null;
  else if (b.dataset.sev) state.sev = state.sev === b.dataset.sev ? null : b.dataset.sev;
  else state.env = b.dataset.env;
  renderChips(); renderInsights(); render();
});
$('#findings').addEventListener('click', e => {
  const more = e.target.closest('.find-more');
  if (more) {
    state.showAll = state.showAll || new Set();
    state.showAll.has(more.dataset.src) ? state.showAll.delete(more.dataset.src) : state.showAll.add(more.dataset.src);
    renderInsights(); return;
  }
  if (e.target.closest('.bench')) return;  // the benchmark tag is a link, not a filter
  const b = e.target.closest('.find'); if (!b) return;
  state.finding = state.finding === b.dataset.f ? null : b.dataset.f;
  renderChips(); renderInsights(); render();
  if (state.finding) $('#resources').scrollIntoView({ behavior: 'smooth', block: 'start' });
});
$('#groupSeg').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return; state.group = b.dataset.g;
  document.querySelectorAll('#groupSeg button').forEach(x => x.setAttribute('aria-pressed', String(x === b))); render();
});
$('#expandAll').addEventListener('click', () => {
  const list = RES.filter(matches), all = list.every(r => state.open.has(r.key));
  list.forEach(r => all ? state.open.delete(r.key) : state.open.add(r.key));
  if (!all) (state.visibleGroups || []).forEach(k => state.collapsed.delete(groupKey(k)));
  saveCollapsed(); render();
});
$('#exportCsv').addEventListener('click', exportCSV);
$('#exportPdf').addEventListener('click', printPage);
$('#findingsCsv').addEventListener('click', () => downloadCSV(findingRows(), 'findings'));
$('#collapseGroups').addEventListener('click', () => {
  const keys = state.visibleGroups || [], all = keys.every(k => state.collapsed.has(groupKey(k)));
  keys.forEach(k => all ? state.collapsed.delete(groupKey(k)) : state.collapsed.add(groupKey(k)));
  saveCollapsed(); render();
});
if (!document.querySelector(`#groupSeg [data-g="${state.group}"]`)) state.group = 'category';
document.querySelectorAll('#groupSeg button').forEach(x => x.setAttribute('aria-pressed', String(x.dataset.g === state.group)));
renderSummary(); renderInsights(); renderChips(); render();
})();
'''


# A list being inspected: rows of resources under a magnifying glass.
# A cairn: stacked stones marking a trail. The stack is the app's resources; the small top stone is the app.
LOGO_SVG = ('<svg class="logo" viewBox="0 0 64 64" width="26" height="26" aria-hidden="true">'
            '<rect width="64" height="64" rx="15" fill="var(--accent)"/>'
            '<rect x="13" y="42" width="38" height="9" rx="4.5" fill="var(--on-accent)"/>'
            '<rect x="18" y="31" width="28" height="9" rx="4.5" fill="var(--on-accent)" opacity=".8"/>'
            '<rect x="23" y="20" width="18" height="9" rx="4.5" fill="var(--on-accent)" opacity=".6"/>'
            '<circle cx="32" cy="13" r="3" fill="var(--on-accent)"/></svg>')
FAVICON = ('<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,' + urllib.parse.quote(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="15" fill="#0a6a8c"/>'
    '<rect x="13" y="42" width="38" height="9" rx="4.5" fill="#fff"/><rect x="18" y="31" width="28" height="9" rx="4.5" fill="#fff" opacity=".8"/>'
    '<rect x="23" y="20" width="18" height="9" rx="4.5" fill="#fff" opacity=".6"/><circle cx="32" cy="13" r="3" fill="#fff"/></svg>') + '">')
BRAND = '<b>AppTrace</b> <small>for Cloud</small>'


def nav_html(active, config, served=False):
    """Top navigation. Dashboards link to each other with relative URLs so they
    work from the web server, from a static host and straight from disk."""
    app_name = html.escape(names(config)['application'])
    base = '/dashboards/' if served else ''
    links = [
        ('home', 'Home', '/', not served),
        ('all', 'All resources', f'{base}dashboard.html', False),
    ]
    if app_configured(config):
        links.append(('app', app_name, f'{base}app-dashboard.html', False))
        links.append(('map', 'App map', f'{base}app-map.html', False))
    parts = []
    for key, label, href, hidden in links:
        attrs = ' aria-current="page"' if key == active else ''
        if key == 'home':
            attrs += ' data-home' + (' hidden' if hidden else '')
        parts.append(f'<a href="{href}"{attrs}>{label}</a>')
    # Two rows: which subscription (the server adds a picker next to the name), then the pages for it.
    return f'''<nav class="topnav" aria-label="Dashboards"><div class="in">
  <a class="brand" href="{base}dashboard.html">{LOGO_SVG}{BRAND} <span>· {html.escape(names(config)['subscription'])}</span></a>
  <div class="theme-menu"><button class="theme-btn" id="themeBtn" type="button" aria-label="Theme" aria-haspopup="menu" aria-expanded="false"></button>
    <div class="menu-pop theme-pop" id="themePop" role="menu" hidden>
      <button type="button" role="menuitemradio" data-theme-choice="light">Light</button>
      <button type="button" role="menuitemradio" data-theme-choice="dark">Dark</button>
      <button type="button" role="menuitemradio" data-theme-choice="system">Follow the system</button>
    </div></div>
  <div class="profile-menu" id="profileMenu" hidden><button class="avatar" id="profileBtn" type="button" aria-label="Account" aria-haspopup="menu" aria-expanded="false"></button>
    <div class="menu-pop profile-pop" id="profilePop" role="menu" hidden>
      <div class="who"><b id="profileName">Signed in</b><span id="profileEmail"></span></div>
      <a role="menuitem" href="/readme">Read me</a>
      <button type="button" role="menuitem" id="viewerPwItem" hidden>Viewer access…</button>
      <button type="button" role="menuitem" disabled>Profile settings <small>coming soon</small></button>
      <button type="button" role="menuitem" disabled>Saved views <small>coming soon</small></button>
      <button type="button" role="menuitem" disabled>Notifications <small>coming soon</small></button>
      <a role="menuitem" href="/logout" class="signout">Sign out</a>
    </div></div>
  <dialog id="viewerDialog" aria-labelledby="viewerTitle"><form method="dialog">
    <h2 id="viewerTitle">Viewer access</h2>
    <p class="hint">Each shared subscription has its own viewer password, which only views that subscription. Changes need your owner password.</p>
    <input type="password" id="viewerOwnerPw" aria-label="Your owner password" placeholder="Your owner password" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false">
    <p class="notice bad" id="viewerError" hidden></p>
    <div class="share"><b>Shared</b><div id="viewerShares" class="share-list"></div></div>
    <div class="share"><b>Share a subscription</b>
      <div class="share-new"><select id="viewerSub" aria-label="Subscription to share"></select>
        <button type="button" class="btn primary" id="viewerGenerate">Generate password</button></div>
      <div id="viewerNew" hidden><p class="hint" id="viewerNewFor"></p>
        <div class="newpw"><code id="viewerNewPw"></code><button type="button" class="btn" id="viewerCopy">Copy</button></div></div>
    </div>
    <div class="actions"><button type="submit" class="btn">Close</button></div>
  </form></dialog>
</div><div class="in tabs"><div class="navlinks">{''.join(parts)}</div></div></nav>'''


def page(title, body, active, config, served=False, scripts=''):
    """Wrap body in the shared document shell."""
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
{FAVICON}
<script>{THEME_HEAD_JS}</script>
{FONTS}
<style>{CSS}</style>
</head>
<body>
{nav_html(active, config, served)}
{body}
<script>{SHELL_JS}</script>
{scripts}
</body>
</html>
'''


GROUP_OPTIONS = [('category', 'Category'), ('env', 'Environment'), ('rg', 'Resource group')]


def resource_dashboard(*, title, eyebrow, heading, meta, resources, config, active,
                       default_group='category', footer='', empty_message='',
                       group_options=None, extra_html='', default_collapsed=('Databricks jobs',), changes=None,
                       intro_html=''):
    """Build a full resource dashboard page (summary, findings, expandable rows)."""
    from resource_details import BENCHMARK, benchmark_catalog
    data = json.dumps({'resources': resources, 'defaultGroup': default_group,
                       'defaultCollapsed': list(default_collapsed or []), 'hasPrevious': bool(changes),
                       'benchmark': BENCHMARK, 'benchmarkUrls': benchmark_catalog()}, separators=(',', ':'), default=str)
    extra_html = changes_html(changes) + extra_html
    data = data.replace('</', '<\\/')
    if not resources:
        body = f'''<main class="wrap">
  <div class="pagehead"><div><div class="eyebrow">{eyebrow}</div><h1>{html.escape(heading)}</h1><div class="meta">{meta}</div></div></div>
  <div class="notice warn">{empty_message or 'No resources found in this audit.'}</div>
{extra_html}
</main>'''
        return page(title, body, active, config)

    body = f'''<main class="wrap">
  <div class="pagehead"><div>
    <div class="eyebrow">{eyebrow}</div>
    <h1>{html.escape(heading)}</h1>
    <div class="meta">{meta}</div>
  </div></div>
{intro_html}
  <section class="panelbox summary" id="summary" aria-label="Summary"></section>

  <div class="insights">
    <section class="panelbox"><h2 class="with-actions">Findings <button type="button" class="mini" id="findingsCsv" title="Download findings as CSV">CSV</button></h2><div class="findlist" id="findings"></div></section>
    <section class="panelbox"><h2>By category</h2><div class="bars" id="categories"></div></section>
  </div>
{extra_html}
  <div class="toolbar stacked" id="resources">
    <label class="search">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
      <input id="q" type="search" placeholder="Search name, type, resource group, tag…" aria-label="Search resources">
    </label>
    <div class="chips" id="envChips" role="group" aria-label="Filters"></div>
  </div>
  <div class="toolbar">
    <span class="tb-label">Group by</span>
    <div class="seg" id="groupSeg" role="group" aria-label="Group by">
      {''.join(f'<button type="button" data-g="{g}">{label}</button>' for g, label in group_options or GROUP_OPTIONS)}
    </div>
    <span class="count" id="count"></span>
    <span class="spacer"></span>
    <span class="icon-tools">
    <button class="tool" id="exportCsv" type="button" title="Export CSV: the expanded groups, grouped as shown (every group when all are collapsed)" aria-label="Export CSV"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4 17v2.5h16V17"/></svg></button>
    <button class="tool" id="exportPdf" type="button" title="Save as PDF: the expanded groups, grouped as shown (every group when all are collapsed)" aria-label="Save as PDF"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 9V3.5h10V9"/><rect x="3.5" y="9" width="17" height="8" rx="2"/><path d="M7 14.5h10v6H7z"/></svg></button>
    <button class="tool" id="collapseGroups" type="button"></button>
    <button class="tool" id="expandAll" type="button"></button>
    </span>
  </div>

  <div class="groups" id="groups"></div>
  <div class="footer">{footer}</div>
</main>'''
    scripts = (f'<script type="application/json" id="dashboard-data">{data}</script>\n'
               f'<script>{RESOURCE_LIST_JS}</script>')
    return page(title, body, active, config, scripts=scripts)


def changes_html(changes, limit=50):
    """The 'Since last audit' panel: one count per kind of change; click a count to see its list."""
    if not changes:
        return ''
    esc = lambda s: html.escape(str(s))
    when = changes.get('previousTime')
    stamp = f"{when.day} {when.strftime('%b %Y, %H:%M')}" if when else changes['previous']
    res = lambda r: f"{r['name']} ({r['type'].split('/')[-1]})"
    groups = [('add', 'new findings', [f"{r['name']}: {t}" for r, t in changes['newFindings']]),
              ('fix', 'resolved findings', [f"{r['name']}: {t}" for r, t in changes['resolvedFindings']]),
              ('res', 'new resources', [res(r) for r in changes['newResources']]),
              ('res', 'removed resources', [res(r) for r in changes['removedResources']])]
    if 'joinedApp' in changes:  # app dashboard: resources that joined or left the app without being created or deleted
        groups += [('res', 'joined the app', [res(r) for r in changes['joinedApp']]),
                   ('res', 'left the app', [res(r) for r in changes['leftApp']])]
    tiles, lists = [], []
    for i, (k, label, items) in enumerate(groups):
        if not items:
            tiles.append(f'<div><b>{len(items)}</b><span>{label}</span></div>')
            continue
        tiles.append(f'<button type="button" aria-expanded="false" aria-controls="chg{i}" onclick="'
                     f"var o=this.getAttribute('aria-expanded')!=='true';"
                     f"this.closest('.changes').querySelectorAll('.counts button').forEach(function(b){{b.setAttribute('aria-expanded','false');document.getElementById(b.getAttribute('aria-controls')).hidden=true}});"
                     f"this.setAttribute('aria-expanded',o);document.getElementById('chg{i}').hidden=!o\">"
                     f'<b>{len(items)}</b><span>{label}</span></button>')
        more = f'<p class="empty" style="margin-top:6px">and {len(items) - limit} more; use the New since last audit filter.</p>' if len(items) > limit else ''
        lists.append(f'<div id="chg{i}" hidden><div class="lists">'
                     + ''.join(f'<div><span class="k {k}">&bull;</span><span title="{esc(t)}">{esc(t)}</span></div>' for t in items[:limit])
                     + f'</div>{more}</div>')
    body = ''.join(lists) if lists else '<p class="empty">Nothing changed: same resources, same findings.</p>'
    return f'''<section class="panelbox changes" style="padding:14px 16px">
    <h2 style="margin:0 0 10px;font-size:11.5px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)">Since the last audit &middot; {esc(stamp)}</h2>
    <div class="counts">{''.join(tiles)}</div>
    {body}</section>'''


def posture_meta(audit_dir):
    """' · Secure score 54% · 97 resources non-compliant with policy' for the page header."""
    from resource_details import posture
    _, p = posture(audit_dir)
    parts = []
    if p['secureScore'] is not None:
        parts.append(f"Defender secure score {p['secureScore']}%")
    if p['policyResources'] is not None:
        parts.append(f"{p['policyResources']} resources non-compliant with Azure Policy")
    return ''.join(f' &middot; {x}' for x in parts)


def audit_meta(audit_dir):
    when = audit_time(audit_dir)
    stamp = f"{when.day} {when.strftime('%b %Y, %H:%M')}" if when else 'Unknown date'
    return f'Audited {stamp} · <code>{html.escape(Path(audit_dir).name)}</code>'
