#!/usr/bin/env python3
"""
Flask web server for the AppTrace for Cloud dashboards.

  /                               Home: links to the dashboards and the settings form
  /ui/all, /ui/app, /ui/map       The dashboards: the React web app in web/dist (Full inventory, Application inventory, Dependency map)
  /api/data/all, /api/data/app    Their data, from the viewed subscription's newest audit
  /api/graph/<file>               App graph downloads (owner)
  /api/offline-copy               The dashboards as one HTML file with the data, opening without a server (owner)
  /api/config                     GET the settings, or POST them (password) to save and start a new audit
  /api/config/reset               POST (password) to reset the form's fields
  /api/audit/status               GET the state of the background audit run
  /api/subscriptions              GET subscription names from `az account list` (for the settings form)
  /api/tags                       POST (password) tag keys and values of a subscription, read live with az

Saving and resetting need the password set with: python3 src/admin.py set-password

Run: python3 src/web_server.py [port]
"""

import html
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from datetime import timedelta

from flask import Flask, Response, abort, jsonify, redirect, request, send_from_directory, session

import admin
import collect_inventory
import confluence
import graph_export
import offline_copy
import app_links
import app_tags
import repo_scan
import settings_form
from azure_client import AzureClient, AzureError, CliTokens
from dashboard_ui import (AUDIT_DIR_PATTERN, CONFIG_FILE, ROOT, app_configured, app_selection, audit_meta,
                          audit_time, find_latest_audit, load_config, names, page, record_settings, settings_for_audit,
                          BRAND, CSS, FAVICON, FONTS, LOGO_SVG, THEME_HEAD_JS)
from resource_details import load_resources
from settings_form import FORM_JS, clean_tag_keys, dashboard_stats, destination, tag_catalog
from web_data import ALL_GENERATOR as _all_generator, APP_GENERATOR as _app_generator, DATA_FILES

app = Flask(__name__)
app.secret_key = admin.session_secret()  # signs the login cookie; kept in config/server.json
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
SESSION_HOURS = 12  # a sign-in without "keep me signed in" lasts this long

# Viewers see everything; only the owner can change settings, run audits or query Azure for the settings form.
OWNER_ONLY = ('/api/config', '/api/tags', '/api/subscriptions', '/api/viewers', '/api/confluence', '/api/repos')
OPEN_PATHS = ('/login', '/logout')

OLD_PAGES = {'dashboard.html': '/ui/all', 'app-dashboard.html': '/ui/app', 'app-map.html': '/ui/map'}  # before 0.2

_regenerate_lock = threading.Lock()
limiter = admin.FailureLimiter()
runner = admin.AuditRunner()


VIEW_COOKIE = 'ara-view'  # the subscription being viewed; its newest finished audit is served


def audits_by_subscription():
    """The newest finished audit of each subscription that has one: {subscription name: audit dir}."""
    latest = {}
    for base in {(ROOT / 'data').resolve(), Path('data').resolve()}:
        if not base.is_dir():
            continue
        for d in base.iterdir():
            if d.is_dir() and AUDIT_DIR_PATTERN.match(d.name) and not (d / '.in-progress').exists() \
                    and ((d / 'dashboard-data.json').exists() or (d / 'dashboard.html').exists()):
                sub = audit_subscription(d) or 'Unknown subscription'
                if sub not in latest or d.name > latest[sub].name:
                    latest[sub] = d
    return latest


def visible_audits():
    """{subscription: newest audit} this sign-in may see: all for the owner, the shared one for a viewer."""
    audits = audits_by_subscription()
    if current_role() == 'owner':
        return audits
    shared = (admin.share_subscription(session.get('share')) or '').lower()
    return {sub: d for sub, d in audits.items() if sub.lower() == shared}


def current_audit():
    """The audit pages show: the newest of the subscription picked in the top bar, else the newest overall
    (for viewers: the first subscription shared with them; None when nothing is shared)."""
    audits = visible_audits()
    sub = request.cookies.get(VIEW_COOKIE)
    if sub and sub in audits:
        return audits[sub]
    if current_role() != 'owner':
        return audits[min(audits, key=str.lower)] if audits else None
    return find_latest_audit()


# Added to every page the server sends: a subscription picker in the top bar, listing subscriptions that already
# have an audit. Pages opened from disk don't get it.
PICKER_JS = r'''
<script>
(function () {
  // Pages built before the two-row bar: move the tabs under the subscription bar.
  const nav = document.querySelector('.topnav'), links = nav && nav.querySelector('.navlinks');
  if (nav && links && !nav.querySelector('.tabs')) {
    const row = document.createElement('div');
    row.className = 'in tabs';
    row.appendChild(links);
    nav.appendChild(row);
    const css = document.createElement('style');
    css.textContent = '.topnav .in.tabs{height:40px;margin-top:-4px}.topnav .in:first-child{height:48px}'
      + '.topnav .icon-btn{margin-left:auto}';
    document.head.appendChild(css);
  }
  fetch('/api/audits').then(r => r.json()).then(d => {
    const brand = document.querySelector('.topnav .brand');
    if (!brand || d.audits.length < 2) return;
    const sel = document.createElement('select');
    sel.className = 'audit-pick';
    sel.setAttribute('aria-label', 'Subscription to view');
    sel.innerHTML = d.audits.map(a => `<option value="${a.subscription.replace(/"/g, '&quot;')}" ${a.subscription === d.current ? 'selected' : ''}>`
      + `${a.subscription.replace(/</g, '&lt;')} · ${a.when}</option>`).join('');
    const label = brand.querySelector('span');
    if (label) label.hidden = true;
    brand.after(sel);
    sel.addEventListener('change', () => {
      location.href = '/view?subscription=' + encodeURIComponent(sel.value) + '&next=' + encodeURIComponent(location.pathname);
    });
    const css = document.createElement('style');
    css.textContent = '.audit-pick{margin-left:-6px;max-width:260px;padding:4px 8px;border:1px solid var(--line);border-radius:8px;'
      + 'background:var(--surface);color:var(--ink);font:inherit;font-size:13px;cursor:pointer}'
      + '@media (max-width:560px){.audit-pick{max-width:150px}}';
    document.head.appendChild(css);
  }).catch(() => {});
})();
</script>
'''


def current_role():
    """'owner' or 'viewer' for a valid sign-in, else None. A changed password ends sessions made with the old one."""
    role = session.get('role')
    stamp = admin.password_stamp() if role == 'owner' else admin.share_stamp(session.get('share')) if role == 'viewer' else None
    if not stamp or session.get('stamp') != stamp:
        return None
    if not session.get('remember') and time.time() - session.get('at', 0) > SESSION_HOURS * 3600:
        return None
    return role


@app.before_request
def require_sign_in():
    if request.path in OPEN_PATHS:
        return None
    role = current_role()
    if role is None:
        if request.path.startswith('/api/'):
            return jsonify({'status': 'error', 'message': 'Sign in first.'}), 401
        return redirect('/login?next=' + urllib.parse.quote(request.full_path.rstrip('?')))
    if role != 'owner' and request.path.startswith(OWNER_ONLY):
        return jsonify({'status': 'error', 'message': 'Only the owner can do this.'}), 403
    return None


def _safe_next(target):
    return target if target.startswith('/') and not target.startswith('//') and not target.startswith('/login') else '/'


@app.route('/login', methods=['GET', 'POST'])
def login():
    nxt = _safe_next(request.values.get('next', '/'))
    error = ''
    if request.method == 'POST':
        client = request.remote_addr or '?'
        if limiter.blocked(client):
            error = 'Too many wrong passwords. Try again in 15 minutes.'
        else:
            role, share = admin.sign_in(request.form.get('password'))
            if role:
                limiter.reset(client)
                session.clear()
                session.update(role=role, share=share, at=time.time(),
                               stamp=admin.password_stamp() if role == 'owner' else admin.share_stamp(share),
                               remember=bool(request.form.get('remember')))
                session.permanent = bool(request.form.get('remember'))
                return redirect(nxt)
            limiter.fail(client)
            error = 'Wrong password.'
    if not admin.password_is_set():
        error = 'No password is set yet. On the server, run: python3 src/admin.py set-password'
    return Response(login_page(nxt, error), mimetype='text/html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')


def login_page(nxt, error):
    esc = lambda t: html.escape(str(t), quote=True)
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in · AppTrace for Cloud</title>{FAVICON}<script>{THEME_HEAD_JS}</script>{FONTS}<style>{CSS}
.login {{ min-height: 100vh; display: grid; place-items: center; padding: 24px 16px; }}
.login form {{ width: min(380px, 100%); display: grid; gap: 14px; padding: 26px 24px; }}
.login .brand {{ font-size: 16px; }} .login h1 {{ margin: 4px 0 0; font-size: 20px; }}
.login p {{ margin: 0; color: var(--muted); font-size: 13.5px; }}
.login input[type=password] {{ width: 100%; padding: 10px 12px; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); color: var(--ink); font: inherit; box-sizing: border-box; }}
.login label.keep {{ display: flex; gap: 8px; align-items: center; font-size: 13.5px; color: var(--muted); }}
.login .btn {{ justify-content: center; }}
</style></head><body><main class="login"><form class="panelbox" method="post" action="/login">
  <span class="brand">{LOGO_SVG}{BRAND}</span>
  <h1>Sign in</h1><p>Use the owner password, or the viewer password you were given for a subscription.</p>
  {f'<div class="notice bad">{esc(error)}</div>' if error else ''}
  <input type="password" name="password" aria-label="Password" placeholder="Password" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false" autofocus required>
  <label class="keep"><input type="checkbox" name="remember" value="1"> Keep me signed in for 30 days</label>
  <input type="hidden" name="next" value="{esc(nxt)}">
  <button type="submit" class="btn primary">Sign in</button>
</form></main></body></html>'''


def audit_running():
    """An error response while an audit runs: changing settings mid-run would mix two configurations."""
    if runner.status()['state'] == 'running':
        return jsonify({'status': 'error', 'message': 'An audit is already running. Save again when it finishes.'}), 409
    return None


def password_error(data):
    """Return an error response if the request's password is missing or wrong, else None."""
    client = request.remote_addr or '?'
    if not admin.password_is_set():
        return jsonify({'status': 'error', 'message': 'No password is set. On the server, run: python3 src/admin.py set-password'}), 403
    if limiter.blocked(client):
        return jsonify({'status': 'error', 'message': 'Too many wrong passwords. Try again in 15 minutes.'}), 429
    if not admin.check_password((data or {}).get('password')):
        limiter.fail(client)
        return jsonify({'status': 'error', 'message': 'Wrong password.'}), 403
    limiter.reset(client)
    return None


def regenerate_dashboards():
    """Rebuild the dashboards of the configured subscription's newest audit with the current settings.

    Only that subscription's audit: other subscriptions' audits keep the settings they were built with.
    """
    config = load_config()
    sub = str(config.get('subscription', {}).get('name') or '').lower()
    audit = next((d for name, d in audits_by_subscription().items() if name.lower() == sub), None)
    if not audit:
        return None
    record_settings(audit, config)
    with _regenerate_lock:
        all_resources = _all_generator.write_dashboard_data(audit, config)
        if app_configured(config):
            app_resources = _app_generator.write_app_files(audit, config)
        else:
            _app_generator.remove_app_files(audit)
            app_resources = None
    return {'audit': audit.name, 'resources': len(all_resources),
            'appResources': None if app_resources is None else len(app_resources)}


def _save_and_regenerate(config, run_audit=False):
    _write_config(config)
    result = {'status': 'success'}
    try:
        result['regenerated'] = regenerate_dashboards()
    except Exception as e:  # settings are saved even if a dashboard fails to build
        result['regenerated'], result['regenerateError'] = None, str(e)
    if run_audit:
        result['auditStarted'] = runner.start()
        result['audit'] = runner.status()
    return jsonify(result)

SUBSCRIPTION_CACHE = {'at': 0, 'data': None}
TAG_CACHE = {}  # subscription -> (time, catalog)


def audit_subscription(audit):
    """The subscription an audit was run against, from its summary file."""
    try:
        for line in (audit / '10-reports' / 'AUDIT_SUMMARY.txt').read_text(errors='ignore').splitlines():
            if line.startswith('Subscription:') and line.split(':', 1)[1].strip():
                return line.split(':', 1)[1].strip()
    except OSError:
        pass
    return None


@app.route('/')
def index():
    audit = current_audit()
    active = load_config()
    configured_sub = str(active.get('subscription', {}).get('name') or '')
    viewed_sub = audit_subscription(audit) if audit else None
    # Viewing another subscription: show it with the settings saved with its audit. Saving makes it the active one.
    other_sub = bool(audit and viewed_sub and configured_sub and viewed_sub.lower() != configured_sub.lower())
    config = settings_for_audit(audit, active) if other_sub else active
    n = names(config)
    app_cfg = config.get('application', {})
    keywords = [k for k in app_cfg.get('keywords', []) if k]
    sel = app_selection(config)
    keys = app_tags.tag_keys(config)
    esc = lambda s: html.escape(str(s or ''), quote=True)
    catalog = {'projects': [], 'applications': [], 'otherKeys': [], 'otherTags': [], 'projectApps': {}, 'suggestions': [], 'keys': keys}

    if audit:
        resources = load_resources(audit)
        index, tagged = app_links.tag_index(audit, keys)  # includes inherited tags and Databricks contents
        catalog = tag_catalog(index, [r['id'] for r in tagged], source='audit', subscription=audit_subscription(audit))
        cards = [destination(
            '/ui/all', 'Full inventory',
            f'Every resource in {esc(n["subscription"])} with its settings, findings, tags and role assignments.',
            dashboard_stats(resources), (audit / 'dashboard-data.json').exists() or (audit / 'dashboard.html').exists(),
            'python3 src/generate-dashboard-generic.py')]
        if app_configured(config):
            app_res = _app_generator.app_resources(audit, keywords, sel, keys)[0]
            cards.append(destination(
                '/ui/app', 'Application inventory',
                f'<b>{esc(n["application"])}</b>'
                + (app_tags.selection_html(sel, keywords) or 'Resources from the code repositories')
                + '<span class="hint">Plus everything their settings, identities, network, deployments and code point at.</span>',
                dashboard_stats(app_res), (audit / 'app-data.json').exists() or (audit / 'app-dashboard.html').exists(),
                'python3 src/generate-app-dashboard-generic.py'))
        else:
            cards.append('<div class="panelbox dest"><h2>No application selected</h2><p>Only the Full inventory dashboard '
                         'is built. To add an application dashboard, pick one of its tags under Settings.</p></div>')
        dests = '<div class="destinations">' + ''.join(cards) + '</div>'
        meta = audit_meta(audit)
    else:
        dests = ('<div class="notice warn">Nothing has been shared with you yet. Ask the owner to share a subscription.</div>'
                 if current_role() != 'owner' else
                 '<div class="notice warn">No audit data yet. Choose a subscription under Settings and save, '
                 'or run <code>bash scripts/audit-resources.sh</code> on the server.</div>')
        meta = 'No audit yet'

    form = '' if current_role() != 'owner' else settings_form.form(
        config, catalog, audit, repo_tokens=[''] if repo_scan.saved_token() else [],
        has_wiki_token=confluence.has_token((app_cfg.get('confluence') or {}).get('url')), password_set=admin.password_is_set())

    body = f'''<main class="wrap">
  <div class="pagehead"><div>
    <div class="eyebrow">{esc(' · '.join(x for x in (n['organization'], n['subscription']) if x))}</div>
    <h1>Audit dashboards</h1>
    <div class="meta">{meta}</div>
  </div></div>

  {dests}
  {(f'<div class="notice warn">Viewing <b>{esc(viewed_sub)}</b> with the settings saved with its last audit. '
     + ('No settings were saved with it (audited before settings were kept), so the application section is empty. ' if config.get('_noSnapshot') else '')
     + f'The active subscription is <b>{esc(configured_sub)}</b>; saving here makes <b>{esc(viewed_sub)}</b> active and runs a new audit of it.</div>') if other_sub and current_role() == 'owner' else ''}

  {form}

  <div class="footer">Saving runs a new audit. To rebuild the dashboards without one, run the generator scripts on the server.</div>
</main>'''
    if current_role() != 'owner':
        body = (body[:body.index('  <div class="footer">Saving runs')]
                + '  <div class="footer">Signed in as a viewer: browse the dashboards freely. Changing settings and running '
                  'audits needs the owner password.</div>\n</main>')
        return page(f"Audit dashboards · {n['subscription']}", body, 'home', config, served=True, scripts=PICKER_JS)
    return page(f"Audit dashboards · {n['subscription']}", body, 'home', config, served=True, scripts=FORM_JS + PICKER_JS)


@app.route('/api/tags', methods=['POST'])
def subscription_tags():
    """Tag keys and values of any subscription, read live with az (password needed)."""
    data = request.get_json(silent=True) or {}
    denied = password_error(data)
    if denied:
        return denied
    sub = str(data.get('subscription') or '').strip()
    if not sub or sub.startswith('-') or len(sub) > 128:
        return jsonify({'status': 'error', 'message': 'Choose a subscription.'}), 400
    keys = clean_tag_keys(data.get('tagKeys')) or app_tags.tag_keys(load_config())
    cache_key = json.dumps([sub.lower(), keys], sort_keys=True)
    cached = TAG_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < 600:
        return jsonify(cached[1])
    try:
        client = AzureClient(CliTokens(sub))
        resources = collect_inventory.list_resources(client)
    except AzureError as e:
        return jsonify({'status': 'error', 'message': str(e)[-300:]}), 502
    try:
        rgs = client.list(f'/subscriptions/{client.subscription_id}/resourcegroups', '2021-04-01')
    except AzureError:
        rgs = []
    index = app_tags.TagIndex(resources, rgs, keys)
    catalog = tag_catalog(index, [r['id'] for r in resources if r.get('id')], source='live', subscription=sub,
                          resources=len(resources))
    TAG_CACHE[cache_key] = (time.time(), catalog)
    return jsonify(catalog)


@app.route('/api/subscriptions')
def subscriptions():
    """Subscription names from `az account list`, cached for 10 minutes."""
    if SUBSCRIPTION_CACHE['data'] is None or time.time() - SUBSCRIPTION_CACHE['at'] > 600:
        try:
            out = subprocess.run(['az', 'account', 'list', '--query', '[].{name:name, isDefault:isDefault, state:state}',
                                  '--output', 'json'], capture_output=True, text=True, timeout=60)
            if out.returncode != 0:
                return jsonify({'subscriptions': [], 'error': ' '.join(out.stderr.split())[:200] or 'az failed'})
            subs = [s for s in json.loads(out.stdout or '[]') if s.get('state', 'Enabled') == 'Enabled']
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            return jsonify({'subscriptions': [], 'error': str(e)})
        SUBSCRIPTION_CACHE.update(at=time.time(), data=sorted(subs, key=lambda s: (not s.get('isDefault'), s['name'].lower())))
    return jsonify({'subscriptions': [{'name': s['name'], 'isDefault': bool(s.get('isDefault'))} for s in SUBSCRIPTION_CACHE['data']]})


WEB_DIST = ROOT / 'web' / 'dist'  # the React dashboards, built with `npm run build` in web/


@app.route('/ui/')
@app.route('/ui/<path:path>')
def web_ui(path=''):
    """The React dashboards: built files, and index.html for the page routes (all, app, map)."""
    if not (WEB_DIST / 'index.html').exists():
        return Response('The web app is not built. Run <code>npm ci && npm run build</code> in <code>web/</code>, '
                        'or use a release, which includes it.', status=503, mimetype='text/html')
    if path.startswith('assets/'):
        return send_from_directory(WEB_DIST, path)
    return send_from_directory(WEB_DIST, 'index.html', max_age=0)


@app.route('/api/offline-copy')
def api_offline_copy():
    """One HTML file with the viewed audit's dashboards and data, opening without a server. Owner only: it holds
    the whole inventory and has no sign-in in front of it."""
    audit = current_audit()
    if current_role() != 'owner' or not audit:
        abort(404)
    try:
        page, name = offline_copy.build(audit)
    except offline_copy.NotBuilt as e:
        return Response(html.escape(str(e)), status=503, mimetype='text/plain')
    except FileNotFoundError as e:
        return Response(html.escape(str(e)), status=404, mimetype='text/plain')
    return Response(page, mimetype='text/html', headers={'Content-Disposition': f'attachment; filename="{name}"',
                                                         'Cache-Control': 'no-store'})


@app.route('/api/graph/<name>')
def api_graph(name):
    """App graph downloads for the React app map. Exports: owner only."""
    audit = current_audit()
    if name not in graph_export.EXPORT_FILES or current_role() != 'owner' or not audit or not (audit / name).exists():
        abort(404)
    return send_from_directory(audit, name, mimetype=graph_export.EXPORT_FILES[name], as_attachment=True)


def build_missing_data(audit):
    """An audit made before 0.2 has HTML pages and no data files: build them once, with the settings it was made with."""
    config = settings_for_audit(audit, load_config())
    with _regenerate_lock:
        if not (audit / DATA_FILES['all']).exists():
            _all_generator.write_dashboard_data(audit, config)
        if app_configured(config) and not (audit / DATA_FILES['app']).exists():
            _app_generator.write_app_files(audit, config)


@app.route('/api/data/<kind>')
def api_data(kind):
    """A dashboard's data for the web app: the subscription being viewed, newest finished audit."""
    if kind not in DATA_FILES:
        abort(404)
    audit = current_audit()
    if audit and not (audit / DATA_FILES[kind]).exists():
        build_missing_data(audit)
    if not audit or not (audit / DATA_FILES[kind]).exists():
        return jsonify({'error': 'not found'}), 404
    data = json.loads((audit / DATA_FILES[kind]).read_text())
    data['viewer'] = {'role': current_role(), 'exports': current_role() == 'owner'}
    return jsonify(data)


@app.route('/dashboards/<name>')
def old_dashboard_url(name):
    """Links and bookmarks from versions before 0.2, which served HTML pages here."""
    if name in OLD_PAGES:
        return redirect(OLD_PAGES[name], code=301)
    if name in graph_export.EXPORT_FILES:
        return redirect(f'/api/graph/{name}', code=301)
    abort(404)


ME_CACHE = {}


@app.route('/api/me')
def api_me():
    """Who the server is signed in to Azure as, for the account menu (looked up once)."""
    if not ME_CACHE:
        email = name = ''
        try:
            out = subprocess.run(['az', 'account', 'show', '--query', 'user.name', '-o', 'tsv'],
                                 capture_output=True, text=True, timeout=30)
            email = out.stdout.strip() if out.returncode == 0 else ''
            out = subprocess.run(['az', 'ad', 'signed-in-user', 'show', '--query', 'displayName', '-o', 'tsv'],
                                 capture_output=True, text=True, timeout=30)
            name = out.stdout.strip() if out.returncode == 0 else ''
        except (OSError, subprocess.TimeoutExpired):
            pass
        words = re.findall(r'[A-Za-z]+', name) or re.findall(r'[A-Za-z]+', email.split('@')[0])
        initials = (words[0][0] + (words[-1][0] if len(words) > 1 else '')).upper() if words else '?'
        ME_CACHE.update(name=name, email=email, initials=initials)
    if current_role() != 'owner':  # the Azure account is the owner's; a viewer is just "Viewer"
        return jsonify({'name': 'Viewer', 'email': admin.share_subscription(session.get('share')) or '', 'initials': 'V',
                        'role': 'viewer'})
    return jsonify({**ME_CACHE, 'role': 'owner'})


@app.route('/readme')
def readme():
    config = load_config()
    body = README_HTML
    # Owner-only parts (settings, switching, access, sign-in) are left out for viewers, and viewer-only ones for the owner.
    drop = 'data-owner' if current_role() != 'owner' else 'data-viewer'
    body = re.sub(rf'<section class="panelbox" {drop}>.*?</section>\s*', '', body, flags=re.S)
    body = re.sub(rf'<span {drop}>.*?</span>', '', body, flags=re.S)
    return page('How AppTrace works', body, 'readme', config, served=True, scripts=PICKER_JS)


README_HTML = '''<main class="wrap readme">
  <div class="pagehead"><div><div class="eyebrow">How AppTrace works</div><h1>AppTrace for Cloud</h1>
  <div class="meta">What this is, how to use it, and the access it needs.</div></div></div>
  <section class="panelbox"><h2>What it does</h2>
    <p>It inventories an Azure subscription<span data-owner> with your <code>az login</code> account</span>, checks each resource's settings, adds
    Defender for Cloud and Azure Policy findings, and works out which resources belong to an application. Everything runs on
    <span data-owner>this computer and the results stay here: dashboards are built from the audit files under <code>data/</code></span><span data-viewer>the owner's computer and the results stay there</span>.</p></section>
  <section class="panelbox"><h2>The pages</h2><dl class="rm">
    <dt>Home</dt><dd><span data-owner>Settings: subscription, the application's tags and keywords, code repositories. <b>Save</b> (with the
      password) rebuilds the dashboards and runs a new audit in the background.</span><span data-viewer>The dashboards
      shared with you, with their headline numbers.</span></dd>
    <dt>Full inventory</dt><dd>Every resource with its settings, findings, tags and role assignments. Filter by environment,
      severity or a finding<span data-owner>; export CSV or PDF</span>.</dd>
    <dt>Application inventory</dt><dd>Only the app's resources, and why each one is included: tags (project, then application, then
      extra filters), keywords, settings, identities, network, deployments and code. Shows what changed since the last audit
      and what the app depends on outside the subscription.</dd>
    <dt>Dependency map</dt><dd>The app as a diagram, one environment at a time. Red links connect two environments (for example a QA
      app calling a production API): those are listed under the map and flagged as findings, so they can be fixed.</dd>
  </dl></section>
  <section class="panelbox" data-owner><h2>Switching subscriptions</h2>
    <p>The picker in the top bar lists every subscription that already has an audit. Picking one shows its latest audit and
    brings back the settings it was built with; nothing is re-run. Saving on the home page makes it the active subscription
    and audits it again.</p></section>
  <section class="panelbox" data-owner><h2>Access it needs</h2><dl class="rm">
    <dt>Reader</dt><dd>On the subscription: resources, Resource Graph, role assignments, Defender and Policy.</dd>
    <dt>App settings</dt><dd><code>Microsoft.Web/sites/config/list/action</code> (e.g. Website Contributor) to see what web
      and function apps connect to. Setting values are never saved, only what they point at.</dd>
    <dt>Databricks</dt><dd>A user in each workspace to list serving endpoints, jobs and apps. Without it, endpoints and jobs
      are still found from Azure billing (Cost Management Reader).</dd>
    <dt>Code</dt><dd>Read access to the Azure DevOps repositories listed in settings.</dd>
    <dt>Confluence</dt><dd>A personal access token with read access to the spaces listed in settings (kept in the
      credential store). Pages that mention the app's keywords become its documentation.</dd>
  </dl><p class="hint">Missing access shows as an "access gaps" note at the top of the page it affects.</p></section>
  <section class="panelbox" data-owner><h2>Signing in</h2>
    <p>The <b>owner</b> password views everything, changes settings and runs audits. The owner shares a subscription
    with viewers from the account menu (<b>Share reports</b>): each shared subscription gets its own password, which
    only views that subscription. Sign out from the account menu. On the server: <code>python3 src/admin.py set-password</code>
    changes the owner password; <code>list-shares</code> and <code>revoke-all-shares</code> manage viewer access.</p></section>
</main>'''


@app.route('/api/viewers', methods=['GET', 'POST'])
def api_viewers():
    """Owner only: the subscriptions shared with viewers (one password each); share one (password shown once) or revoke."""
    audits = audits_by_subscription()

    def app_name(sub):
        cfg = settings_for_audit(audits[sub]) if sub in audits else {}
        return names(cfg)['application'] if cfg and app_configured(cfg) else ''

    if request.method == 'GET':
        return jsonify({'shares': [{**g, 'app': app_name(g['subscription'])} for g in admin.shares()],
                        'subscriptions': [{'name': sub, 'app': app_name(sub)} for sub in sorted(audits, key=str.lower)]})
    data = request.get_json(silent=True) or {}
    denied = password_error(data)  # the owner password again, as for Save
    if denied:
        return denied
    if data.get('action') == 'share' and data.get('subscription') in audits:
        share, password = admin.add_share(data['subscription'])
        return jsonify({'status': 'success', 'share': {**share, 'app': app_name(share['subscription'])}, 'password': password})
    if data.get('action') == 'revoke':
        admin.revoke_share(str(data.get('id') or ''))
        return jsonify({'status': 'success'})
    return jsonify({'status': 'error', 'message': 'Pick a subscription that has an audit.'}), 400


@app.route('/api/repos/test', methods=['POST'])
def api_repos_test():
    """Owner only: can each repository be read (with the token typed, else the stored one, else az login)?"""
    data = request.get_json(silent=True) or {}
    entries = [repo_scan.clean_entry(x) for x in data.get('repos') or []][:20]
    if any(e is None for e in entries):
        return jsonify({'status': 'error', 'message': 'Fix the repository rows first (URL or folder, optional branch and folders).'})
    token = str(data.get('token') or '').strip() or None
    results = []
    for e in entries:
        ok, detail = repo_scan.check(e, token)
        results.append({'repo': repo_scan.repo_label(e), 'ok': ok, 'detail': detail})
    return jsonify({'status': 'success', 'results': results})


@app.route('/api/confluence/test', methods=['POST'])
def api_confluence_test():
    """Owner only: check the Confluence address and token (the one typed, else the stored one) and the spaces."""
    data = request.get_json(silent=True) or {}
    try:
        settings = confluence.clean_settings({'url': data.get('url'), 'spaces': []})
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)})
    if not settings:
        return jsonify({'status': 'error', 'message': 'Add the wiki address first.'})
    token = str(data.get('token') or '').strip() or confluence.get_token(settings['url'])
    if not token:
        return jsonify({'status': 'error', 'message': 'Paste a personal access token first.'})
    client = confluence.Confluence(settings['url'], token, timeout=20)
    try:
        user = client.check()
    except confluence.ConfluenceError as e:
        return jsonify({'status': 'error', 'message': str(e)})
    return jsonify({'status': 'success', 'user': user})


@app.route('/api/audits')
def api_audits():
    current = current_audit()
    audits = sorted(visible_audits().items(), key=lambda kv: kv[0].lower())
    return jsonify({'current': audit_subscription(current) if current else None,
                    'audits': [{'subscription': sub, 'audit': d.name, 'when': _when(d)} for sub, d in audits]})


def _when(audit):
    t = audit_time(audit)
    return f"{t.day} {t.strftime('%b %H:%M')}" if t else audit.name


@app.route('/view')
def view_subscription():
    """Switch the dashboards to another subscription's newest audit, without running anything."""
    sub = request.args.get('subscription', '')
    nxt = request.args.get('next', '/')
    if not nxt.startswith('/') or nxt.startswith('//'):
        nxt = '/'
    resp = redirect(nxt)
    if sub in visible_audits():
        resp.set_cookie(VIEW_COOKIE, sub, max_age=30 * 86400, samesite='Lax', httponly=True)
    return resp


def _write_config(data):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, 'w') as f:
        json.dump(data, f, indent=2)


@app.route('/api/config', methods=['GET', 'POST'])
def api_config():
    if request.method == 'GET':
        return jsonify(load_config())
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'status': 'error', 'message': 'Expected a JSON object'}), 400
    denied = password_error(data)
    if denied:
        return denied
    busy = audit_running()
    if busy:
        return busy
    data.pop('password', None)
    app_data = data.get('application')
    if isinstance(app_data, dict):
        try:
            settings_form.clean_application(app_data)
        except ValueError as e:
            return jsonify({'status': 'error', 'message': str(e)}), 400
    repo_token = str(data.pop('repoToken', '') or '').strip()  # Azure DevOps token: to the credential store, never the config
    if repo_token:
        try:
            repo_scan.save_token(repo_token)
        except (ValueError, OSError) as e:
            return jsonify({'status': 'error', 'message': str(e)}), 400
    token = str(data.pop('confluenceToken', '') or '').strip()  # never stored in config: it goes to the credential store
    if token:
        url = ((app_data or {}).get('confluence') or {}).get('url')
        if not url:
            return jsonify({'status': 'error', 'message': 'Add the Confluence address before the token.'}), 400
        try:
            confluence.save_token(url, token)
        except (ValueError, OSError) as e:
            return jsonify({'status': 'error', 'message': str(e)}), 400
    sub_data = data.get('subscription')
    if isinstance(sub_data, dict) and not str(sub_data.get('name') or '').strip():
        return jsonify({'status': 'error', 'message': 'Choose a subscription.'}), 400
    # Merge so fields the form doesn't show (names, descriptions) are kept.
    config = load_config()
    for section, values in data.items():
        if isinstance(values, dict):
            config.setdefault(section, {}).update(values)
    try:
        resp = _save_and_regenerate(config, run_audit=True)
        resp.delete_cookie(VIEW_COOKIE)  # after saving, show the subscription being audited again
        return resp
    except OSError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/api/audit/status')
def audit_status():
    return jsonify(runner.status())


@app.route('/api/config/reset', methods=['POST'])
def reset_config():
    denied = password_error(request.get_json(silent=True))
    if denied:
        return denied
    busy = audit_running()
    if busy:
        return busy
    # Only the form's fields go back to defaults; subscription.name, repositories etc. are kept.
    config = load_config()
    settings_form.reset(config)
    try:
        return _save_and_regenerate(config)
    except OSError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Serve the audit dashboards, settings and sign-in.')
    parser.add_argument('port', nargs='?', type=int, default=int(os.environ.get('PORT', 8000)), help='port (default 8000)')
    parser.add_argument('--host', default=os.environ.get('HOST', '127.0.0.1'),
                        help='address to listen on (default 127.0.0.1: this machine only)')
    parser.add_argument('--lan', action='store_true', help='listen on every network interface (same as --host 0.0.0.0)')
    parser.add_argument('--cert', default=os.environ.get('SSL_CERT'), help='TLS certificate (PEM) to serve HTTPS')
    parser.add_argument('--key', default=os.environ.get('SSL_KEY'), help='TLS private key (PEM) for --cert')
    args = parser.parse_args(argv)
    host = '0.0.0.0' if args.lan else args.host
    if bool(args.cert) != bool(args.key):
        parser.error('--cert and --key go together')
    scheme = 'https' if args.cert else 'http'
    print(f"""
    Audit dashboards on {scheme}://localhost:{args.port}/   (listening on {host})
    Started {datetime.now():%Y-%m-%d %H:%M}. Press Ctrl+C to stop.""")
    if host not in ('127.0.0.1', 'localhost', '::1'):
        print('    Reachable from other devices on the network.' + ('' if args.cert else
              ' Plain HTTP: passwords cross the network unencrypted. Use --cert/--key on networks you don\'t trust.'))
    if not admin.password_is_set():
        print('    No owner password yet. Set one first: python3 src/admin.py set-password')
    app.run(debug=os.environ.get('FLASK_DEBUG') == '1', host=host, port=args.port,
            ssl_context=(args.cert, args.key) if args.cert else None)


if __name__ == '__main__':
    main()
