#!/usr/bin/env python3
"""
Flask web server for the AppTrace for Cloud dashboards.

  /                               Home: links to both dashboards and the settings form
  /dashboards/dashboard.html      All resources (from the newest audit)
  /dashboards/app-dashboard.html  Application dashboard
  /dashboards/app-map.html        Application map
  /api/config                     GET the settings, or POST them (password) to save and start a new audit
  /api/config/reset               POST (password) to reset the form's fields
  /api/audit/status               GET the state of the background audit run
  /api/subscriptions              GET subscription names from `az account list` (for the settings form)
  /api/tags                       POST (password) tag keys and values of a subscription, read live with az

Saving and resetting need the password set with: python3 src/admin.py set-password

Run: python3 src/web_server.py [port]
"""

import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import Counter
from datetime import datetime
from pathlib import Path

from datetime import timedelta

from flask import Flask, Response, abort, jsonify, redirect, request, send_from_directory, session

import admin
import confluence
import graph_export
import offline_copy
import app_links
import app_tags
import repo_scan
from dashboard_ui import (AUDIT_DIR_PATTERN, CONFIG_FILE, DEFAULT_CONFIG, ROOT, app_configured, app_selection, audit_meta,
                          audit_time, find_latest_audit, load_config, names, page, record_settings, settings_for_audit,
                          BRAND, CSS, FAVICON, FONTS, LOGO_SVG, THEME_HEAD_JS)
from resource_details import load_resources

app = Flask(__name__)
app.secret_key = admin.session_secret()  # signs the login cookie; kept in config/server.json
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
SESSION_HOURS = 12  # a sign-in without "keep me signed in" lasts this long

# Viewers see everything; only the owner can change settings, run audits or query Azure for the settings form.
OWNER_ONLY = ('/api/config', '/api/tags', '/api/subscriptions', '/api/viewers', '/api/confluence', '/api/repos')
OPEN_PATHS = ('/login', '/logout')

DASHBOARD_FILES = {'dashboard.html', 'app-dashboard.html', 'app-map.html'}
# The fields the settings form edits; reset only touches these.
# subscription.name and repositories are deliberately not reset.
FORM_FIELDS = [('organization', 'displayName'), ('subscription', 'displayName'),
               ('application', 'displayName'), ('application', 'keywords'), ('application', 'tags'), ('application', 'match'),
               ('application', 'select')]


def _load_generator(filename):
    spec = importlib.util.spec_from_file_location(filename[:-3].replace('-', '_'), Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_all_generator = _load_generator('generate-dashboard-generic.py')
_app_generator = _load_generator('generate-app-dashboard-generic.py')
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
                    and (d / 'dashboard.html').exists():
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


# Sent with every dashboard a viewer opens: no CSV/PDF/PNG export, and the browser's own print comes out blank.
# (Viewers can still read everything on screen; this stops bulk copies, not looking.)
EXPORT_BUTTONS = ['#exportCsv', '#exportPdf', '#findingsCsv', '#pngBtn', '#graphExport']
VIEWER_LOCK = f'''<style>{', '.join(EXPORT_BUTTONS)} {{ display: none !important; }}
@media print {{ body {{ display: none !important; }} }}</style>
<script>{' '.join(f"document.querySelector('{b}')?.remove();" for b in EXPORT_BUTTONS)}</script>
'''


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
        all_html, all_resources = _all_generator.generate_dashboard_html(audit, config)
        (audit / 'dashboard.html').write_text(all_html)
        _all_generator.write_dashboard_data(audit, config)
        if app_configured(config):
            app_html, app_resources, map_html, graph = _app_generator.generate_app_dashboard(audit, config)
            _app_generator.write_app_files(audit, app_html, map_html, graph)
            _app_generator.write_app_data(audit, config)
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

HOME_JS = r'''
<script>
(function () {
  const $ = id => document.getElementById(id);
  const form = $('configForm'), msg = $('configMsg');
  let CATALOG = JSON.parse($('tag-catalog').textContent);
  const show = (text, kind) => { msg.textContent = text; msg.className = 'notice ' + kind; msg.hidden = false; };
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  // Password pop-up. A password the server accepted is kept in memory (never stored) for 10 minutes.
  let pwCache = null, pwAt = 0;
  const cachedPassword = () => (pwCache && Date.now() - pwAt < 10 * 60 * 1000) ? pwCache : null;
  const rememberPassword = pw => { pwCache = pw; pwAt = Date.now(); };
  const forgetPassword = () => { pwCache = null; };
  function askPassword(title, why, okLabel, error) {
    const cached = cachedPassword();
    if (cached && !error) return Promise.resolve(cached);
    const dlg = $('pwDialog'), input = $('pwInput');
    $('pwTitle').textContent = title; $('pwWhy').textContent = why; $('pwOk').textContent = okLabel;
    $('pwError').hidden = !error; $('pwError').textContent = error || '';
    input.value = '';
    return new Promise(resolve => {
      const done = value => { dlg.close(); cleanup(); resolve(value); };
      const onSubmit = e => { e.preventDefault(); if (input.value.trim()) done(input.value); else input.focus(); };
      const onCancel = () => done(null);
      const onEsc = e => { e.preventDefault(); done(null); };
      const cleanup = () => { $('pwForm').removeEventListener('submit', onSubmit); $('pwCancel').removeEventListener('click', onCancel); dlg.removeEventListener('cancel', onEsc); };
      $('pwForm').addEventListener('submit', onSubmit); $('pwCancel').addEventListener('click', onCancel); dlg.addEventListener('cancel', onEsc);
      dlg.showModal(); setTimeout(() => input.focus(), 50);
    });
  }
  // Runs a request that needs the password; asks again (with the server's message) when it's refused.
  async function withPassword(title, why, okLabel, send) {
    let error = null;
    for (;;) {
      const pw = await askPassword(title, why, okLabel, error);
      if (!pw) return null;
      const r = await send(pw);
      if (r.status === 403 || r.status === 429) {
        forgetPassword();
        error = ((await r.clone().json().catch(() => ({}))).message) || 'Wrong password.';
        if (r.status === 429) { show(error, 'bad'); return null; }
        continue;
      }
      if (r.ok) rememberPassword(pw);
      return r;
    }
  }
  const opt = (value, label, selected) => {
    const o = document.createElement('option'); o.value = value; o.textContent = label; o.selected = !!selected; return o;
  };

  // Subscriptions from az as a dropdown, with "Other" for typing a name or ID.
  const subSel = $('sub_select'), subInput = $('sub_id'), OTHER = '__other__';
  const syncSub = () => { subInput.hidden = subSel.value !== OTHER; if (!subInput.hidden) subInput.focus(); };
  function fillSubs(list) {
    const current = subSel.dataset.current;
    subSel.innerHTML = '';
    if (!current) subSel.appendChild(opt('', 'Choose a subscription', true));
    let found = false;
    list.forEach(s => {
      const isCurrent = s.name === current; found = found || isCurrent;
      subSel.appendChild(opt(s.name, s.name + (s.isDefault ? ' (az default)' : ''), isCurrent));
    });
    if (current && !found) subSel.insertBefore(opt(current, current + ' (saved)', true), subSel.firstChild);
    subSel.appendChild(opt(OTHER, 'Other: type a name or ID'));
    syncSub();
    if (typeof loadTags === 'function') loadTags();
  }
  subSel.addEventListener('change', () => { syncSub(); loadTags(); });
  subInput.addEventListener('change', () => loadTags());
  fetch('/api/subscriptions').then(r => r.json()).then(res => {
    fillSubs(res.subscriptions || []);
    if (res.error) $('subHint').textContent = 'Could not list subscriptions on the server: ' + res.error;
  }).catch(() => { fillSubs([]); $('subHint').textContent = 'Could not load the subscription list. Choose Other to type one.'; });

  // Application: ticked projects, ticked applications and chosen custom tags; a resource matching any of them is in the app.
  const appName = $('app_name');
  let SEL = JSON.parse($('app-selection').textContent);
  let autoName = !appName.value;
  const norm = v => String(v || '').toLowerCase().replace(/[\s_\-.]+/g, '');
  const has = (list, v) => list.some(x => norm(x) === norm(v));
  const without = (list, v) => list.filter(x => norm(x) !== norm(v));
  const autoApps = new Map();  // application ticked because of a project -> the projects that ticked it
  const appsFor = p => { const k = Object.keys(CATALOG.projectApps || {}).find(x => norm(x) === norm(p)); return k ? CATALOG.projectApps[k] : []; };
  function checks(box, items, selected, kind) {
    box.innerHTML = '';
    const all = items.slice();
    selected.forEach(v => { if (!items.some(x => norm(x.value) === norm(v))) all.push({ value: v, missing: true }); });
    if (!all.length) { box.innerHTML = '<p class="empty">None found in these tags.</p>'; return; }
    all.forEach(x => {
      const on = has(selected, x.value), b = document.createElement('button');
      b.type = 'button'; b.className = 'chip tagpick'; b.dataset.kind = kind; b.dataset.value = x.value;
      b.setAttribute('aria-pressed', String(on));
      b.innerHTML = `${on ? '✓ ' : ''}${esc(x.value)}<span class="n">${x.missing ? 'not in these tags' : x.count}</span>`;
      box.appendChild(b);
    });
  }
  const tagKey = t => norm(t.key) + '=' + norm(t.value);
  const ROLE_LABEL = { project: 'Counts as project', application: 'Counts as application', extra: 'Extra filter', include: 'Always include' };
  const defaultRole = key => /project|workload|product|team|system/i.test(key) ? 'project'
    : /repo|app|service/i.test(key) ? 'application' : /parent/i.test(key) ? 'include' : 'extra';
  function tagChips() {
    const q = norm($('tagFilter').value), box = $('customTags'), LIMIT = 80;
    const known = t => CATALOG.otherTags.find(o => tagKey(o) === tagKey(t)) || {};
    // Selected tags first, each with its level.
    const chosenBox = $('chosenTags'); chosenBox.innerHTML = '';
    SEL.tags.forEach((t, i) => {
      const row = document.createElement('div'); row.className = 'chosen-tag';
      const label = t.label || known(t).label || `${t.key} = ${t.value}`;
      row.innerHTML = `<span class="ct-name" title="${esc(t.key + ' = ' + t.value)}">${esc(label)}<span class="n">${known(t).count ?? 'not in these tags'}</span></span>` +
        `<select data-i="${i}" aria-label="Level for ${esc(label)}">${Object.entries(ROLE_LABEL).map(([r, l]) => `<option value="${r}"${t.role === r ? ' selected' : ''}>${l}</option>`).join('')}</select>` +
        `<button type="button" class="ct-x" data-i="${i}" aria-label="Remove ${esc(label)}">×</button>`;
      chosenBox.appendChild(row);
    });
    chosenBox.hidden = !SEL.tags.length;
    const chosen = new Set(SEL.tags.map(tagKey));
    const shown = CATALOG.otherTags.filter(t => !chosen.has(tagKey(t)) && (!q || norm(t.key + t.value + (t.label || '')).includes(q)));
    box.innerHTML = '';
    shown.slice(0, LIMIT).forEach(t => {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'chip tagpick'; b.dataset.key = t.key; b.dataset.value = t.value;
      b.setAttribute('aria-pressed', 'false');
      if (t.label) b.title = `${t.key} = ${t.value}`;
      b.innerHTML = `+ ${esc(t.label || `${t.key} = ${t.value}`)}<span class="n">${t.count}</span>`;
      box.appendChild(b);
    });
    if (!shown.length) box.innerHTML = '<p class="empty">No more tags match.</p>';
    else if (shown.length > LIMIT) box.insertAdjacentHTML('beforeend', `<p class="empty">${shown.length - LIMIT} more; type to filter.</p>`);
    $('tagCount').textContent = SEL.tags.length ? `${SEL.tags.length} custom tag${SEL.tags.length === 1 ? '' : 's'} selected.` : '';
  }

  // Each picker is a dropdown: closed, it shows what's selected; open, the full list of chips.
  function summary(id, selected, available, labelOf) {
    $(id).innerHTML = selected.length
      ? selected.map(v => `<span class="mini">✓ ${esc(labelOf ? labelOf(v) : v)}</span>`).join('')
      : `<span class="none">None selected · ${available} available</span>`;
  }
  const ROLE_SHORT = { project: 'project', application: 'application', extra: 'filter', include: 'always' };
  const tagLabel = t => ((CATALOG.otherTags.find(o => tagKey(o) === tagKey(t)) || {}).label || `${t.key} = ${t.value}`) + ` · ${ROLE_SHORT[t.role] || 'filter'}`;
  function renderSummaries() {
    const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
    const parts = [SEL.projects.length && plural(SEL.projects.length, 'project'), SEL.applications.length && plural(SEL.applications.length, 'application'),
                   SEL.tags.length && plural(SEL.tags.length, 'custom tag')].filter(Boolean);
    $('appLine').textContent = parts.length ? `${appName.value || 'Unnamed'} · ${parts.join(', ')}` : 'No application selected';
    summary('projectSummary', SEL.projects, CATALOG.projects.length);
    summary('appSummary', SEL.applications, CATALOG.applications.length);
    summary('tagSummary', SEL.tags, CATALOG.otherTags.length, tagLabel);
  }
  document.querySelectorAll('details.picker, details.appsection').forEach(d => {  // includes Code repositories
    const label = () => { d.querySelector(':scope > summary .pk-toggle').textContent = d.open ? (d.classList.contains('appsection') ? 'Hide' : 'Done') : (d.classList.contains('appsection') ? 'Edit' : 'Choose'); };
    d.addEventListener('toggle', label); label();
  });
  function renderCatalog() {
    checks($('projectChecks'), CATALOG.projects, SEL.projects, 'project');
    checks($('appChecks'), CATALOG.applications, SEL.applications, 'application');
    tagChips(); renderSummaries();
    const pk = CATALOG.parentKeys || [];
    $('parentDetected').textContent = pk.length
      ? 'Found automatically: ' + pk.map(k => `${k.key} (${k.count} resources)`).join(', ') + '. Add other keys here only if they hold a parent resource ID.'
      : 'None found automatically in these tags. Tags whose value is an Azure resource ID are picked up on their own.';
    $('tagSource').textContent = CATALOG.source === 'live'
      ? `Tags read live from the selected subscription (${CATALOG.resources} resources), including inherited ones.`
      : 'Tags from the latest audit, including inherited ones.';
  }
  const nameFrom = () => { if (autoName || !appName.value) { appName.value = SEL.projects[0] || SEL.applications[0] || (SEL.tags[0] || {}).value || ''; autoName = true; } };
  $('projectChecks').addEventListener('click', e => {
    const b = e.target.closest('.tagpick'); if (!b) return;
    const p = b.dataset.value;
    if (!has(SEL.projects, p)) {
      SEL.projects.push(p);
      appsFor(p).forEach(a => {
        if (!has(SEL.applications, a)) { SEL.applications.push(a); autoApps.set(norm(a), new Set([norm(p)])); }
        else if (autoApps.has(norm(a))) autoApps.get(norm(a)).add(norm(p));
      });
    } else {
      SEL.projects = without(SEL.projects, p);
      for (const [a, ps] of [...autoApps]) {
        ps.delete(norm(p));
        if (!ps.size) { autoApps.delete(a); SEL.applications = without(SEL.applications, a); }
      }
    }
    nameFrom(); renderCatalog();
  });
  $('appChecks').addEventListener('click', e => {
    const b = e.target.closest('.tagpick'); if (!b) return;
    const a = b.dataset.value;
    autoApps.delete(norm(a));  // a hand-made choice sticks when projects change
    SEL.applications = has(SEL.applications, a) ? without(SEL.applications, a) : SEL.applications.concat(a);
    nameFrom(); renderCatalog();
  });
  $('customTags').addEventListener('click', e => {
    const b = e.target.closest('.tagpick'); if (!b) return;
    const known = CATALOG.otherTags.find(o => o.key === b.dataset.key && o.value === b.dataset.value) || {};
    SEL.tags = SEL.tags.concat({ key: b.dataset.key, value: b.dataset.value, role: known.label ? 'include' : defaultRole(b.dataset.key) });
    nameFrom(); tagChips(); renderSummaries();
  });
  $('chosenTags').addEventListener('change', e => {
    const s = e.target.closest('select'); if (!s) return;
    SEL.tags[+s.dataset.i].role = s.value; renderSummaries();
  });
  $('chosenTags').addEventListener('click', e => {
    const x = e.target.closest('.ct-x'); if (!x) return;
    SEL.tags.splice(+x.dataset.i, 1); tagChips(); renderSummaries();
  });
  $('tagFilter').addEventListener('input', tagChips);
  appName.addEventListener('input', () => { autoName = false; renderSummaries(); });
  const keyList = id => $(id).value.split(',').map(k => k.trim()).filter(Boolean);
  const tagKeys = () => ({ application: keyList('keys_app'), project: keyList('keys_project'), parent: keyList('keys_parent') });
  renderCatalog();

  // Reads tags live for another subscription, or after the tag names change (needs the password).
  const chosenSub = () => subSel.value === OTHER ? subInput.value.trim() : subSel.value;
  const loadField = $('tagLoadField'), loadMsg = $('tagLoadMsg'), loadBtn = $('loadTags');
  let keysChanged = false;
  async function loadTags(fromButton) {
    fromButton = fromButton === true;
    const sub = chosenSub();
    if (!sub || sub === OTHER || (sub === CATALOG.subscription && !keysChanged)) { loadField.hidden = true; return; }
    loadField.hidden = false;
    $('appSection').open = true;
    if (!cachedPassword() && !fromButton) { loadMsg.textContent = keysChanged && sub === CATALOG.subscription
      ? 'Load the tags again to use the new tag names.'
      : 'The tags shown are from a different subscription. Load the selected subscription\'s tags to pick from them.'; return; }
    loadBtn.disabled = true; loadMsg.textContent = 'Loading tags of the selected subscription…';
    try {
      const r = await withPassword('Load tags', 'Enter the password to read the selected subscription\'s tags.', 'Load tags',
        pw => fetch('/api/tags', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password: pw, subscription: sub, tagKeys: tagKeys() }) }));
      if (!r) { loadMsg.textContent = 'Tags not loaded.'; return; }
      const res = await r.json();
      if (!r.ok) throw new Error(res.message || r.statusText);
      if (sub !== chosenSub()) return;  // the choice changed while loading
      CATALOG = res; keysChanged = false; renderCatalog(); loadField.hidden = true;
    } catch (err) { loadMsg.textContent = 'Could not load tags: ' + err.message; }
    finally { loadBtn.disabled = false; }
  }
  loadBtn.addEventListener('click', () => loadTags(true));
  ['keys_app', 'keys_project', 'keys_parent'].forEach(id => $(id).addEventListener('change', () => { keysChanged = true; loadTags(); }));
  // Code repositories: rows of URL (or folder path) + optional branch, with the last scan's result.
  let REPOS = JSON.parse($('repo-data').textContent);  // {repos: [{url|path, branch}], lastScan: {label: {...}}}
  function repoRows() {
    const box = $('repoRows'); box.innerHTML = '';
    if (!REPOS.repos.length) box.innerHTML = '<p class="empty">No repositories yet.</p>';
    REPOS.repos.forEach((r, i) => {
      const label = r.url || r.path || '';
      const last = REPOS.lastScan[label];
      const status = !label ? '' : !last ? 'Not scanned yet; it will be scanned in the next audit.'
        : last.error ? `Last scan failed: ${last.error}`
        : `Last scan: ${last.files} files at ${last.commit || '?'}, ${last.references} references to ${last.resources} resources` +
          (last.unresolved ? `, ${last.unresolved} not found in the subscription` : '') + '.';
      const row = document.createElement('div'); row.className = 'rule repo';
      row.innerHTML = `<label class="rcell"><span>URL or folder</span><input type="text" data-i="${i}" data-f="loc" value="${esc(label)}" placeholder="https://github.com/org/repo or /path/on/mac" autocomplete="off" autocapitalize="off" spellcheck="false"></label>` +
        `<label class="rcell"><span>Branch</span><input type="text" data-i="${i}" data-f="branch" value="${esc(r.branch || '')}" placeholder="Default branch" autocomplete="off" autocapitalize="off" spellcheck="false"${r.path ? ' disabled' : ''}></label>` +
        `<label class="rcell"><span>Folders or files</span><input type="text" data-i="${i}" data-f="paths" value="${esc((r.paths || []).join(', '))}" placeholder="Whole repository" autocomplete="off" autocapitalize="off" spellcheck="false"></label>` +
        `<button type="button" class="btn rm" data-i="${i}">Remove</button>` +
        (status ? `<p class="hint repo-status${last && last.error ? ' bad' : ''}">${esc(status)}</p>` : '');
      box.appendChild(row);
    });
    const n = REPOS.repos.filter(r => r.url || r.path).length;
    const scanned = Object.values(REPOS.lastScan).filter(x => !x.error);
    $('repoLine').textContent = !n ? 'No repositories' : `${n} repositor${n === 1 ? 'y' : 'ies'}` +
      (scanned.length ? ` · last scan found ${scanned.reduce((a, x) => a + x.resources, 0)} resources` : '');
    repoSuggest();
  }
  $('repoRows').addEventListener('change', e => {
    const inp = e.target.closest('input'); if (!inp) return;
    const r = REPOS.repos[+inp.dataset.i], v = inp.value.trim();
    if (inp.dataset.f === 'branch') { if (v) r.branch = v; else delete r.branch; }
    else if (inp.dataset.f === 'paths') { const ps = v.split(',').map(x => x.trim().replace(/^\/+|\/+$/g, '')).filter(Boolean); if (ps.length) r.paths = ps; else delete r.paths; }
    else { delete r.url; delete r.path; if (/^(https:\/\/|git@)/.test(v)) r.url = v; else if (v) { r.path = v; delete r.branch; } }
    repoRows();
  });
  $('repoRows').addEventListener('click', e => {
    const b = e.target.closest('.rm'); if (!b) return;
    REPOS.repos.splice(+b.dataset.i, 1); repoRows();
  });
  $('addRepo').addEventListener('click', () => { REPOS.repos.push({}); repoRows(); $('repoRows').querySelector('.repo:last-child input').focus(); });
  function repoSuggest() {
    const box = $('repoSuggest'); box.innerHTML = '';
    const have = new Set(REPOS.repos.map(r => (r.url || '').toLowerCase()));
    const list = (REPOS.suggestions || []).filter(x => !have.has(x.url.toLowerCase()));
    if (!list.length) return;
    box.insertAdjacentHTML('beforeend', '<span class="hint" style="width:100%">Named in resource tags; tap to add:</span>');
    list.forEach(x => {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'chip tagpick'; b.dataset.url = x.url;
      b.innerHTML = `+ ${esc(x.url.replace('https://', ''))}<span class="n">${x.count}</span>`; box.appendChild(b);
    });
  }
  $('repoSuggest').addEventListener('click', e => {
    const b = e.target.closest('.tagpick'); if (!b) return;
    REPOS.repos.push({ url: b.dataset.url }); repoRows();
  });
  repoRows();
  $('ado_token').placeholder = REPOS.hasToken ? 'Azure DevOps token saved in the credential store (type to replace)' : 'Azure DevOps personal access token';
  $('repoTest').addEventListener('click', async () => {
    const out = $('repoTestOut'); out.textContent = 'Testing…';
    try {
      const r = await fetch('/api/repos/test', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ repos: REPOS.repos.filter(x => x.url || x.path), token: $('ado_token').value.trim() }) });
      const d = await r.json();
      out.innerHTML = d.status !== 'success' ? esc(d.message) : (d.results.length ? d.results.map(x =>
        `<div>${x.ok ? '✓' : '✗'} <code>${esc(x.repo)}</code> ${esc(x.detail)}</div>`).join('') : 'No repositories to test.');
    } catch (err) { out.textContent = 'Could not reach the server.'; }
  });

  // Confluence: address, spaces, token (sent once, kept in the credential store), connection test.
  const DOCS = JSON.parse($('docs-data').textContent);
  $('cf_url').value = DOCS.url; $('cf_spaces').value = DOCS.spaces.join(', ');
  $('cf_pages').value = DOCS.pages.join('\n'); $('cf_children').checked = DOCS.children; $('cf_search').checked = DOCS.search;
  $('cf_token').placeholder = DOCS.hasToken ? 'Saved in the Keychain (type to replace)' : 'Personal access token';
  function docsLine() {
    const url = $('cf_url').value.trim(), last = DOCS.lastScan;
    $('docsLine').textContent = !url ? 'Not set up' : url.replace(/^https?:\/\//, '') +
      ` · ${$('cf_spaces').value.split(',').filter(x => x.trim()).length} spaces, ${$('cf_pages').value.split(/[\n,]+/).filter(x => x.trim()).length} pages` +
      (last ? (last.error ? ' · last scan failed' : ` · last scan: ${last.pages} pages, ${last.appPages} about the app`) : '');
  }
  ['cf_url', 'cf_spaces', 'cf_pages'].forEach(id => $(id).addEventListener('input', docsLine)); docsLine();
  $('cfStatus').textContent = DOCS.lastScan && DOCS.lastScan.error ? 'Last scan: ' + DOCS.lastScan.error : '';
  $('cfTest').addEventListener('click', async () => {
    $('cfStatus').textContent = 'Testing…';
    try {
      const r = await fetch('/api/confluence/test', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: $('cf_url').value.trim(), token: $('cf_token').value.trim() }) });
      const d = await r.json();
      $('cfStatus').textContent = d.status === 'success' ? `Connected as ${d.user}.` + (d.spaces ? ' ' + d.spaces : '') : d.message;
    } catch (err) { $('cfStatus').textContent = 'Could not reach the server.'; }
  });

  $('clearApp').addEventListener('click', () => {
    SEL = { projects: [], applications: [], tags: [] }; autoApps.clear(); renderCatalog();
    appName.value = ''; $('app_keywords').value = ''; autoName = true;
  });

  form.addEventListener('submit', async e => {
    e.preventDefault();
    const v = id => $(id).value.trim();
    const body = {
      organization: { displayName: v('org_name') },
      subscription: { name: subSel.value === OTHER ? v('sub_id') : subSel.value, displayName: v('sub_display') },
      confluenceToken: v('cf_token'),
      repoToken: v('ado_token'),
      application: { displayName: v('app_name'), select: SEL, tagKeys: tagKeys(),
                     repositories: REPOS.repos.filter(r => r.url || r.path),
                     confluence: { url: v('cf_url'), spaces: v('cf_spaces'), pages: v('cf_pages'),
                                   children: $('cf_children').checked, search: $('cf_search').checked },
                     keywords: v('app_keywords').split(',').map(k => k.trim()).filter(Boolean) }
    };
    try {
      const r = await withPassword('Save and run audit', 'Enter the password to save the settings and start a new audit.', 'Save and run audit',
        pw => fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, password: pw }) }));
      if (!r) return;
      const res = await r.json();
      if (!r.ok) throw new Error(res.message || r.statusText);
      const g = res.regenerated;
      const rebuilt = g ? ` Dashboards rebuilt: ${g.resources} resources` + (g.appResources === null ? ', no app selected.' : `, ${g.appResources} in the app.`) : '';
      show('Saved.' + rebuilt + (res.auditStarted ? ' New audit started.' : ' An audit was already running; it will use these settings when it builds the dashboards.'), 'good');
      poll();
    } catch (err) { show('Could not save settings: ' + err.message, 'bad'); }
  });
  const reset = $('resetBtn');
  reset.addEventListener('click', async () => {
    if (reset.dataset.armed !== '1') {
      reset.dataset.armed = '1'; reset.textContent = 'Click again to reset names and app';
      setTimeout(() => { reset.dataset.armed = ''; reset.textContent = 'Reset to defaults'; }, 4000);
      return;
    }
    reset.dataset.armed = ''; reset.textContent = 'Reset to defaults';
    const r = await withPassword('Reset to defaults', 'Enter the password to reset the names and the application selection.', 'Reset',
      pw => fetch('/api/config/reset', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password: pw }) }));
    if (!r) return;
    if (r.ok) location.reload(); else show('Could not reset settings: ' + ((await r.json()).message || r.statusText), 'bad');
  });

  // Audit progress. Save and Reset are disabled while an audit runs (the server refuses them too).
  const box = $('auditStatus');
  const saveBtn = document.querySelector('.savebar button[type=submit]');
  let timer = null, wasRunning = false;
  function setRunning(on) {
    saveBtn.disabled = on; reset.disabled = on;
    saveBtn.textContent = on ? 'Audit running…' : 'Save and run audit';
    saveBtn.title = on ? 'An audit is running. You can save again when it finishes.' : '';
  }
  const since = iso => { const m = Math.round((Date.now() - new Date(iso)) / 60000); return m < 1 ? 'just now' : m + ' min ago'; };
  async function poll() {
    clearTimeout(timer);
    let st;
    try { st = await (await fetch('/api/audit/status')).json(); } catch (e) { timer = setTimeout(poll, 10000); return; }
    setRunning(st.state === 'running');
    if (st.state === 'running') {
      wasRunning = true;
      box.className = 'notice warn'; box.hidden = false;
      box.textContent = `Audit running (started ${since(st.startedAt)})` + (st.step ? ` · ${st.step}` : '');
      timer = setTimeout(poll, 5000);
    } else if (st.state === 'finished' || st.state === 'failed') {
      box.hidden = false;
      box.className = 'notice ' + (st.state === 'finished' ? 'good' : 'bad');
      box.textContent = st.state === 'finished'
        ? `Last audit finished ${since(st.finishedAt)}. Dashboards are up to date.`
        : `Last audit failed (exit code ${st.exitCode}). See ${st.log} on the server.`;
      if (wasRunning && st.state === 'finished') setTimeout(() => location.reload(), 1500);
    }
    if (st.state !== 'running') timer = setTimeout(poll, 30000);  // notice audits started from another device
  }
  poll();
})();
</script>
'''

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


def tag_catalog(index, rids, **extra):
    """Project/application values, other tags and suggested rules for the settings form."""
    out = app_tags.catalog(index, rids)
    out.update(extra)
    return out


REPO_TAG_RE = {
    'org': re.compile(r'(azdo|ado|devops|azure_?devops).*(org|organi[sz]ation)$', re.I),
    'project': re.compile(r'(azdo|ado|devops|azure_?devops).*project$', re.I),
    'repo': re.compile(r'(azdo|ado|devops|azure_?devops).*(repo|repository)$', re.I),
}


def repo_suggestions(audit):
    """Azure DevOps repositories named in resource tags (e.g. azdo-org / azdo-project / azdo-repo), with resource counts."""
    try:
        resources = json.loads((audit / '01-overview' / 'all-resources.json').read_text()) if audit else []
    except (OSError, ValueError):
        return []
    found = Counter()
    for r in resources:
        tags = r.get('tags') or {}
        part = {}
        for k, v in tags.items():
            for dim, rx in REPO_TAG_RE.items():
                if rx.search(k.strip()) and str(v).strip():
                    part[dim] = str(v).strip()
        if len(part) == 3:
            found[f"https://dev.azure.com/{part['org']}/{part['project']}/_git/{part['repo']}"] += 1
    return [{'url': u, 'count': n} for u, n in found.most_common(10)]


def last_repo_scan(audit):
    """{repository label: summary of its last scan} from the newest audit."""
    try:
        scan = json.loads((audit / '11-repos' / 'repo-scan.json').read_text()) if audit else {}
    except (OSError, ValueError):
        return {}
    out = {}
    for r in scan.get('repositories') or []:
        label = r.get('repo')
        refs = [x for x in scan.get('references') or [] if x.get('repo') == label]
        out[label] = {'error': r.get('error'), 'files': r.get('files'), 'commit': r.get('commit'),
                      'references': len(refs), 'resources': len({x['resourceId'] for x in refs}),
                      'unresolved': sum(1 for x in scan.get('unresolved') or [] if x.get('repo') == label)}
    return out


def dashboard_stats(resources):
    bad = sum(1 for r in resources for f in r['findings'] if f[0] == 'bad')
    warn = sum(1 for r in resources for f in r['findings'] if f[0] == 'warn')
    return [
        ('Resources', len(resources)),
        ('Resource types', len({r['type'] for r in resources})),
        ('Resource groups', len({r['rg'].lower() for r in resources})),
        ('Findings', f'{bad} critical, {warn} to review'),
    ]


def destination(href, title, text, stats, exists, command):
    rows = ''.join(f'<dt>{html.escape(k)}</dt><dd>{html.escape(str(v))}</dd>' for k, v in stats)
    if exists:
        return f'''<a class="panelbox dest" href="{href}">
  <h2>{html.escape(title)}</h2><div class="dest-text">{text}</div><dl>{rows}</dl><span class="go">Open dashboard →</span></a>'''
    return f'''<div class="panelbox dest">
  <h2>{html.escape(title)}</h2><div class="dest-text">{text}</div><dl>{rows}</dl>
  <span class="notice warn">Not generated yet. Run <code>{command}</code></span></div>'''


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
            '/dashboards/dashboard.html', 'All resources',
            f'Every resource in {esc(n["subscription"])} with its settings, findings, tags and role assignments.',
            dashboard_stats(resources), (audit / 'dashboard.html').exists(),
            'python3 src/generate-dashboard-generic.py')]
        if app_configured(config):
            app_res = _app_generator.app_resources(audit, keywords, sel, keys)[0]
            cards.append(destination(
                '/dashboards/app-dashboard.html', n['application'],
                (app_tags.selection_html(sel, keywords) or 'Resources from the code repositories')
                + '<span class="hint">Plus everything their settings, identities, network, deployments and code point at.</span>',
                dashboard_stats(app_res), (audit / 'app-dashboard.html').exists(),
                'python3 src/generate-app-dashboard-generic.py'))
        else:
            cards.append('<div class="panelbox dest"><h2>No application selected</h2><p>Only the All resources dashboard '
                         'is built. To add an application dashboard, pick one of its tags under Settings.</p></div>')
        dests = '<div class="destinations">' + ''.join(cards) + '</div>'
        meta = audit_meta(audit)
    else:
        dests = ('<div class="notice warn">Nothing has been shared with you yet. Ask the owner to share a subscription.</div>'
                 if current_role() != 'owner' else
                 '<div class="notice warn">No audit data yet. Choose a subscription under Settings and save, '
                 'or run <code>bash scripts/audit-resources.sh</code> on the server.</div>')
        meta = 'No audit yet'

    catalog_json = json.dumps(catalog).replace('</', '<\\/')
    selection_json = json.dumps(sel).replace('</', '<\\/')
    cf = app_cfg.get('confluence') or {}
    try:
        cf_scan = json.loads((audit / '12-docs' / 'confluence-scan.json').read_text()) if audit else {}
    except (OSError, ValueError):
        cf_scan = {}
    docs_json = json.dumps({'url': cf.get('url') or '', 'spaces': cf.get('spaces') or [], 'pages': cf.get('pages') or [],
                            'children': bool(cf.get('children')), 'search': cf.get('search') is not False,
                            'hasToken': confluence.has_token(cf.get('url')),
                            'lastScan': {'pages': len(cf_scan.get('pages') or []), 'error': cf_scan.get('error'),
                                         'appPages': sum(1 for x in cf_scan.get('pages') or [] if x.get('aboutApp')),
                                         'at': (cf_scan.get('scannedAt') or '')[:16].replace('T', ' ')} if cf_scan else None
                            }).replace('</', '<\\/')
    repo_json = json.dumps({'repos': [e for e in (repo_scan.clean_entry(x) for x in app_cfg.get('repositories') or []) if e],
                            'hasToken': bool(repo_scan.saved_token()),
                            'lastScan': last_repo_scan(audit),
                            'suggestions': repo_suggestions(audit)}).replace('</', '<\\/')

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

  <form id="configForm" class="settings-form">
  <section class="panelbox settings" aria-labelledby="settingsTitle">
    <div><h2 id="settingsTitle">Settings</h2>
    <p>Saving updates <code>config/config.json</code>, rebuilds the dashboards right away, then runs a new audit of the
    subscription in the background. The dashboards update again when it finishes.</p></div>
      <div class="field"><label for="sub_select">Subscription</label>
        <select id="sub_select" data-current="{esc(config.get('subscription', {}).get('name'))}">
          <option value="{esc(config.get('subscription', {}).get('name'))}" selected>{esc(config.get('subscription', {}).get('name') or 'Loading subscriptions…')}</option>
        </select>
        <input type="text" id="sub_id" value="{esc(config.get('subscription', {}).get('name'))}" placeholder="Subscription name or ID" autocomplete="off" hidden>
        <span class="hint" id="subHint">The subscription to audit, from <code>az account list</code> on the server.</span></div>
      <div class="field"><label for="sub_display">Subscription display name</label>
        <input type="text" id="sub_display" value="{esc(config.get('subscription', {}).get('displayName'))}" placeholder="Optional"></div>
      <div class="field"><label for="org_name">Organization</label>
        <input type="text" id="org_name" value="{esc(config.get('organization', {}).get('displayName'))}" placeholder="Optional"></div>

      <details class="appsection" id="appSection">
      <summary><h3 class="subhead">Application <span>optional</span></h3><span class="app-line" id="appLine"></span><span class="pk-toggle"></span></summary>
      <div class="appbody">
      <div class="field" id="tagLoadField" hidden><span class="label">Tags</span>
        <div><span class="hint" id="tagLoadMsg"></span>
        <div style="margin-top:6px"><button type="button" class="btn" id="loadTags">Load tags for this subscription</button></div></div></div>
      <div class="field"><span class="label">Projects</span>
        <div><details class="picker"><summary><span class="pk-sel" id="projectSummary"></span><span class="pk-toggle"></span></summary>
          <div class="checks" id="projectChecks"></div></details>
        <span class="hint">Step 1. A resource must have one of the selected projects (or a custom tag marked "Counts as project"). Selecting a project also selects the applications found under it. Leave empty to skip this step.</span></div></div>
      <div class="field"><span class="label">Applications</span>
        <div><details class="picker"><summary><span class="pk-sel" id="appSummary"></span><span class="pk-toggle"></span></summary>
          <div class="checks" id="appChecks"></div></details>
        <span class="hint">Step 2. It must also have one of the selected applications (or a custom tag marked "Counts as application"). Leave empty to skip this step.</span></div></div>
      <div class="field"><span class="label">Custom tags to include</span>
        <div><details class="picker"><summary><span class="pk-sel" id="tagSummary"></span><span class="pk-toggle"></span></summary>
          <div id="chosenTags" class="chosen" hidden></div>
          <input type="search" id="tagFilter" placeholder="Filter tags" aria-label="Filter tags">
          <div class="chips" id="customTags" style="margin-top:8px"></div></details>
        <span class="hint" id="tagCount"></span>
        <span class="hint">Tap a tag to add it, then choose its level: <b>Counts as project</b> or <b>Counts as application</b> (an alternative name for step 1 or 2), <b>Extra filter</b> (step 3: the resource must also have one of these), or <b>Always include</b> (added regardless of the steps, for resources tagged wrongly or by tools).</span></div></div>
      <div class="field"><span class="label"></span><div><span class="hint" id="tagSource"></span>
        <span class="hint">Tags count when they're on the resource, its resource group or its parent resource; case, spaces, hyphens and underscores don't matter. Resources the app's settings, identities, network and deployments point at are added automatically.</span></div></div>
      <div class="field"><label for="app_name">Application name</label>
        <input type="text" id="app_name" value="{esc(app_cfg.get('displayName') if app_configured(config) else '')}" placeholder="Shown in the dashboard"></div>
      <div class="field"><label for="app_keywords">Name keywords</label>
        <input type="text" id="app_keywords" value="{esc(', '.join(keywords))}" placeholder="Optional, e.g. orders, checkout">
        <span class="hint">Also include resources whose name or resource group contains one of these. Weaker than a tag.</span></div>
      <details class="field tagnames"><summary>Tag names</summary>
        <div class="field"><label for="keys_app">Application tags</label>
          <input type="text" id="keys_app" value="{esc(', '.join(keys['application']))}"></div>
        <div class="field"><label for="keys_project">Project tags</label>
          <input type="text" id="keys_project" value="{esc(', '.join(keys['project']))}"></div>
        <div class="field"><label for="keys_parent">Parent resource tags <span style="color:var(--faint)">(optional)</span></label>
          <input type="text" id="keys_parent" value="{esc(', '.join(k for k in keys['parent'] if k not in app_tags.DEFAULT_KEYS['parent']))}" placeholder="Usually not needed">
          <span class="hint" id="parentDetected"></span>
          <span class="hint">A resource inherits the tags of the parent resource these tags point at.</span></div>
      </details>
      <div class="field"><span class="label"></span><div><button type="button" class="btn" id="clearApp">No application</button></div></div>
      </div>
      </details>

      <details class="appsection" id="repoSection">
      <summary><h3 class="subhead">Code repositories <span>optional</span></h3><span class="app-line" id="repoLine"></span><span class="pk-toggle"></span></summary>
      <div class="appbody">
        <div class="field"><span class="label">Repositories</span>
          <div><div class="chips" id="repoSuggest" style="margin-bottom:8px"></div><div id="repoRows"></div>
          <div style="margin-top:8px"><button type="button" class="btn" id="addRepo">Add repository</button></div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px"><input type="password" id="ado_token" autocomplete="off" autocapitalize="off" spellcheck="false" style="flex:1;min-width:200px">
          <button type="button" class="btn" id="repoTest">Test connection</button></div>
          <div class="hint" id="repoTestOut"></div>
          <span class="hint">Azure DevOps access token (optional): a personal access token with <em>Code (read)</em>, saved in the credential store. Without one, Azure DevOps repositories sign in with the server's <code>az login</code>. Folders or files limit a repository's scan to those paths, comma-separated.</span>
          <span class="hint">The app's code is scanned during the audit for references to Azure resources (hostnames, Key Vault references, resource IDs and names, infrastructure-as-code). Matching resources join the app as <em>Referenced in code</em>, even when their tags don't say so. Only file paths and line numbers are saved, never the code.</span>
          <span class="hint">Use an Azure DevOps URL (<code>https://dev.azure.com/org/project/_git/repo</code>), another <code>https://</code> or <code>git@</code> URL, or a folder path on the server; the branch is optional. Azure DevOps repositories sign in with the server's <code>az login</code>, so your account needs read access to them.</span></div></div>
      </div>
      </details>

      <details class="appsection" id="docsSection">
      <summary><h3 class="subhead">Confluence <span>optional</span></h3><span class="app-line" id="docsLine"></span><span class="pk-toggle"></span></summary>
      <div class="appbody">
        <div class="field"><label for="cf_url">Wiki address</label>
          <div><input type="text" id="cf_url" placeholder="https://wiki.example.com" autocomplete="off" autocapitalize="off" spellcheck="false">
          <span class="hint">Confluence Data Center / Server. Some sites live under <code>/confluence</code>.</span></div></div>
        <div class="field"><label for="cf_spaces">Spaces to scan</label>
          <div><input type="text" id="cf_spaces" placeholder="ENG, DATA" autocomplete="off" autocapitalize="characters" spellcheck="false">
          <span class="hint">Space keys, comma-separated: every page in them is read. Leave empty to scan only the pages below.</span></div></div>
        <div class="field"><label for="cf_pages">Pages to scan</label>
          <div><textarea id="cf_pages" rows="3" placeholder="One page link or page ID per line" autocapitalize="off" spellcheck="false"></textarea>
          <label class="cf-check"><input type="checkbox" id="cf_children"> Include their child pages</label>
          <label class="cf-check"><input type="checkbox" id="cf_search"> Also search the whole wiki for the app's keywords</label>
          <span class="hint">Links like <code>…/pages/viewpage.action?pageId=123</code>, <code>…/display/ENG/Page+Title</code> or <code>…/spaces/ENG/pages/123/…</code>, or just the page ID.</span></div></div>
        <div class="field"><label for="cf_token">Access token</label>
          <div><div style="display:flex;gap:8px;flex-wrap:wrap"><input type="password" id="cf_token" autocomplete="off" autocapitalize="off" spellcheck="false" style="flex:1;min-width:200px">
          <button type="button" class="btn" id="cfTest">Test connection</button></div>
          <span class="hint" id="cfStatus"></span>
          <span class="hint">A personal access token (Confluence profile &gt; Personal Access Tokens) with read access to those spaces. It is saved in the credential store, not in the settings file. Page text is never saved, only what it mentions.</span></div></div>
      </div>
      </details>
  </section>

  <section class="panelbox settings savebar" aria-label="Save">
      <p class="hint" style="margin:0">{'You will be asked for the password when you save or reset.' if admin.password_is_set() else 'No password is set yet. On the server, run <code>python3 src/admin.py set-password</code>.'}</p>
      <div class="actions">
        <button type="submit" class="btn primary">Save and run audit</button>
        <button type="button" class="btn danger" id="resetBtn">Reset to defaults</button>
      </div>
      <div id="configMsg" class="notice" hidden></div>
      <div id="auditStatus" class="notice" hidden></div>
  </section>
  </form>

  <dialog id="pwDialog" aria-labelledby="pwTitle">
    <form method="dialog" id="pwForm">
      <h2 id="pwTitle">Password</h2>
      <p class="hint" id="pwWhy"></p>
      <input type="password" id="pwInput" aria-label="Password" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false">
      <p class="notice bad" id="pwError" hidden></p>
      <div class="actions">
        <button type="submit" class="btn primary" id="pwOk" value="ok">Continue</button>
        <button type="button" class="btn" id="pwCancel">Cancel</button>
      </div>
    </form>
  </dialog>

  <div class="footer">Saving runs a new audit. To rebuild the dashboards without one, run the generator scripts on the server.</div>
</main>
<script type="application/json" id="tag-catalog">{catalog_json}</script>
<script type="application/json" id="app-selection">{selection_json}</script>
<script type="application/json" id="repo-data">{repo_json}</script>
<script type="application/json" id="docs-data">{docs_json}</script>'''
    if current_role() != 'owner':
        body = (body[:body.index('  <form id="configForm"')]
                + '  <div class="footer">Signed in as a viewer: browse the dashboards freely. Changing settings and running '
                  'audits needs the owner password.</div>\n</main>')
        return page(f"Audit dashboards · {n['subscription']}", body, 'home', config, served=True, scripts=PICKER_JS)
    return page(f"Audit dashboards · {n['subscription']}", body, 'home', config, served=True, scripts=HOME_JS + PICKER_JS)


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
    keys = _clean_tag_keys(data.get('tagKeys')) or app_tags.tag_keys(load_config())
    cache_key = json.dumps([sub.lower(), keys], sort_keys=True)
    cached = TAG_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < 600:
        return jsonify(cached[1])
    try:
        out = subprocess.run(['az', 'resource', 'list', '--subscription', sub, '--query',
                              '[].{id:id, name:name, resourceGroup:resourceGroup, tags:tags}', '--output', 'json'],
                             capture_output=True, text=True, timeout=300)
        groups = subprocess.run(['az', 'group', 'list', '--subscription', sub, '--query', '[].{name:name, tags:tags}',
                                 '--output', 'json'], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return jsonify({'status': 'error', 'message': str(e)}), 502
    if out.returncode != 0:
        err = ' '.join(out.stderr.split())
        action = re.search(r"perform action '([^']+)'", err)
        message = f'permission denied, needs {action.group(1)}' if action else (err[-300:] or 'az failed')
        return jsonify({'status': 'error', 'message': message}), 502
    resources = json.loads(out.stdout or '[]')
    rgs = json.loads(groups.stdout or '[]') if groups.returncode == 0 else []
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


@app.route('/dashboards/comprehensive')
def comprehensive_dashboard():
    return redirect('/dashboards/dashboard.html')


@app.route('/dashboards/application')
def application_dashboard():
    return redirect('/dashboards/app-dashboard.html')


DATA_FILES = {'all': 'dashboard-data.json', 'app': 'app-data.json'}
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


@app.route('/api/data/<kind>')
def api_data(kind):
    """A dashboard's data for the web app: the subscription being viewed, newest finished audit."""
    if kind not in DATA_FILES:
        abort(404)
    audit = current_audit()
    if not audit or not (audit / DATA_FILES[kind]).exists():
        return jsonify({'error': 'not found'}), 404
    data = json.loads((audit / DATA_FILES[kind]).read_text())
    data['viewer'] = {'role': current_role(), 'exports': current_role() == 'owner'}
    return jsonify(data)


@app.route('/dashboards/<name>')
def dashboard_file(name):
    if name in graph_export.EXPORT_FILES:  # app graph downloads are exports: owner only, like CSV and PDF
        audit = current_audit()
        if current_role() != 'owner' or not audit or not (audit / name).exists():
            abort(404)
        return send_from_directory(audit, name, mimetype=graph_export.EXPORT_FILES[name], as_attachment=True)
    if name not in DASHBOARD_FILES:
        abort(404)
    audit = current_audit()
    if not audit or not (audit / name).exists():
        return redirect('/')
    text = (audit / name).read_text()
    if current_role() != 'owner':
        text = text.replace('</body>', VIEWER_LOCK + '</body>', 1)
    return Response(text.replace('</body>', PICKER_JS + '</body>', 1), mimetype='text/html')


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
    return page('Read me', body, 'readme', config, served=True, scripts=PICKER_JS)


README_HTML = '''<main class="wrap readme">
  <div class="pagehead"><div><div class="eyebrow">Read me</div><h1>AppTrace for Cloud</h1>
  <div class="meta">What this is, how to use it, and the access it needs.</div></div></div>
  <section class="panelbox"><h2>What it does</h2>
    <p>It inventories an Azure subscription<span data-owner> with your <code>az login</code> account</span>, checks each resource's settings, adds
    Defender for Cloud and Azure Policy findings, and works out which resources belong to an application. Everything runs on
    <span data-owner>this computer and the results stay here: dashboards are built from the audit files under <code>data/</code></span><span data-viewer>the owner's computer and the results stay there</span>.</p></section>
  <section class="panelbox"><h2>The pages</h2><dl class="rm">
    <dt>Home</dt><dd><span data-owner>Settings: subscription, the application's tags and keywords, code repositories. <b>Save</b> (with the
      password) rebuilds the dashboards and runs a new audit in the background.</span><span data-viewer>The dashboards
      shared with you, with their headline numbers.</span></dd>
    <dt>All resources</dt><dd>Every resource with its settings, findings, tags and role assignments. Filter by environment,
      severity or a finding<span data-owner>; export CSV or PDF</span>.</dd>
    <dt>The application</dt><dd>Only the app's resources, and why each one is included: tags (project, then application, then
      extra filters), keywords, settings, identities, network, deployments and code. Shows what changed since the last audit
      and what the app depends on outside the subscription.</dd>
    <dt>App map</dt><dd>The app as a diagram, one environment at a time. Red links connect two environments (for example a QA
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
    with viewers from the account menu (<b>Viewer access</b>): each shared subscription gets its own password, which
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


def _clean_tag_keys(value):
    """{'application': [...], 'project': [...], 'parent': [...]} from a request, or None if unusable."""
    if not isinstance(value, dict):
        return None
    out = {}
    for dim in app_tags.DEFAULT_KEYS:
        keys = [str(k).strip().lower() for k in value.get(dim) or [] if str(k).strip()][:30]
        out[dim] = keys or app_tags.DEFAULT_KEYS[dim]
    return out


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
    if isinstance(app_data, dict) and 'select' in app_data:
        app_data['select'] = app_tags.normalize_selection(app_data.get('select'))
        app_data['match'], app_data['tags'] = [], []  # the levelled selection replaces the older forms
    if isinstance(app_data, dict) and 'match' in app_data and 'select' not in app_data:
        app_data['match'] = app_tags.rules({'application': {'match': app_data.get('match') or []}})
    if isinstance(app_data, dict) and 'tagKeys' in app_data:
        cleaned = _clean_tag_keys(app_data['tagKeys'])
        if cleaned:
            app_data['tagKeys'] = cleaned
        else:
            app_data.pop('tagKeys')
    if isinstance(app_data, dict) and 'tags' in app_data:
        app_data['tags'] = [{'key': str(t['key']).strip(), 'value': str(t['value']).strip()}
                            for t in app_data.get('tags') or []
                            if isinstance(t, dict) and str(t.get('key') or '').strip() and str(t.get('value') or '').strip()]
    if isinstance(app_data, dict) and 'repositories' in app_data:
        raw = app_data.get('repositories') or []
        cleaned = [repo_scan.clean_entry(x) for x in raw if x]
        if any(c is None for c in cleaned):
            return jsonify({'status': 'error', 'message': 'Each repository needs an https:// or git@ URL (with an optional '
                            'branch name), or an absolute folder path; folders must be paths inside it (no "..").'}), 400
        app_data['repositories'] = cleaned
    if isinstance(app_data, dict) and 'confluence' in app_data:
        try:
            app_data['confluence'] = confluence.clean_settings(app_data.get('confluence')) or {}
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
    for section, key in FORM_FIELDS:
        config.setdefault(section, {})[key] = DEFAULT_CONFIG.get(section, {}).get(
            key, [] if key in ('keywords', 'tags', 'match') else {} if key == 'select' else '')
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
