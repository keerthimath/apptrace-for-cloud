"""Hosted mode's own two pages: Home (run an audit, pick the application) and Read me. The dashboards are the web app."""

import html

from dashboard_ui import BRAND, CSS, FAVICON, FONTS, LOGO_SVG, THEME_HEAD_JS

STYLE = '''
.hosted{max-width:820px;margin:0 auto;padding:28px 16px 60px;display:grid;gap:18px}
.hosted h1{margin:0;font-size:24px}.hosted h2{margin:0;font-size:16px}.hosted p{margin:0}
.hosted .panelbox{display:grid;gap:12px;padding:18px 20px}
.hosted .muted{color:var(--muted);font-size:13.5px}
.hosted select,.hosted input[type=text]{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid var(--line-strong);border-radius:8px;background:var(--surface);color:var(--ink);font:inherit}
.hosted label.field{display:grid;gap:5px;font-size:13.5px}
.hosted label.tick{display:flex;gap:8px;align-items:flex-start;font-size:14px}
.hosted .row{padding:0;display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.hosted .picks{display:flex;gap:6px 16px;flex-wrap:wrap;max-height:220px;overflow:auto}
.hosted fieldset{border:0;margin:0;padding:0;display:grid;gap:6px}.hosted legend{font-size:13.5px;padding:0 0 6px}
.hosted .notice.info{background:var(--surface-2,var(--bg));border:1px solid var(--line)}
.hosted [hidden]{display:none!important}
'''

SCRIPT = '''
const $ = id => document.getElementById(id);
const post = (url, body) => fetch(url, {method: 'POST', credentials: 'same-origin',
  headers: {'Content-Type': 'application/json', 'X-AppTrace': '1'}, body: JSON.stringify(body || {})})
  .then(async r => { const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error(d.message || 'Something went wrong. Try again.'); return d; });
const say = (id, text, kind) => { $(id).textContent = text || ''; $(id).className = 'notice ' + (kind || 'bad'); $(id).hidden = !text; };
const when = s => new Date(s * 1000).toLocaleString([], {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
let shown = null, timer = null, viewed = null;

const pickViewed = () => { if (viewed && [...$('subscription').options].some(o => o.value === viewed)) $('subscription').value = viewed; };
function picks(box, items, chosen) {
  box.replaceChildren();
  items.slice(0, 200).forEach(item => {
    const label = document.createElement('label'), input = document.createElement('input');
    label.className = 'tick'; input.type = 'checkbox'; input.value = item.value; input.checked = chosen.includes(item.value);
    label.append(input, `${item.value} (${item.count})`); box.append(label);
  });
  if (!items.length) box.textContent = 'No tags like this in the report.';
}
const ticked = id => [...$(id).querySelectorAll('input:checked')].map(i => i.value);

function showReport(r) {
  $('report').hidden = $('appForm').hidden = !r;
  if (!r) { shown = null; return; }
  $('reportTitle').textContent = r.subscription;
  $('reportText').textContent = `${r.resources} resources, audited ${when(r.created)}. Deleted by ${when(r.expires)}.`;
  const limits = [];
  if (!r.wholeSubscription) limits.push('It covers only what you have access to in this subscription. Roles granted on the whole subscription may be missing.');
  if (!r.appSettings) limits.push('App settings were not read, so some links may be missing.');
  say('limits', limits.join(' '), 'warn');
  $('appLink').hidden = $('mapLink').hidden = !r.hasApp;
  const key = r.subscriptionId + r.created;
  if (shown === key) return;   // don't undo ticks while someone is choosing
  shown = key; viewed = r.subscriptionId; pickViewed();
  const a = r.application, s = a.select || {};
  $('appName').value = a.displayName || ''; $('keywords').value = (a.keywords || []).join(', ');
  picks($('projects'), r.projects, s.projects || []); picks($('applications'), r.applications, s.applications || []);
}
function showAudit(a) {
  const busy = a.state === 'queued' || a.state === 'running';
  $('run').disabled = busy; $('stop').hidden = !busy;
  if (a.state === 'queued') say('progress', a.ahead ? `Waiting for ${a.ahead} other audit${a.ahead > 1 ? 's' : ''}.` : 'Starting.', 'info');
  else if (a.state === 'running') say('progress', 'Audit running: ' + (a.step || 'starting') + '. You can leave this page open or come back later.', 'info');
  else if (a.state === 'failed') say('progress', a.message || 'The audit failed.');
  else say('progress', '');
  clearTimeout(timer); if (busy) timer = setTimeout(refresh, 2000);
}
async function refresh() {
  const r = await fetch('/api/state', {credentials: 'same-origin'});
  if (r.status === 401) { location.href = '/signin'; return; }
  const d = await r.json(); showAudit(d.audit); showReport(d.report);
}
fetch('/api/subscriptions', {credentials: 'same-origin'}).then(r => r.json()).then(d => {
  const list = d.subscriptions || [];
  $('subscription').replaceChildren(...list.map(s => new Option(s.name, s.id))); pickViewed();
  if (d.message) say('progress', d.message);
  else if (!list.length) say('progress', 'Your account has no access to any Azure subscription. Ask for Reader on the resource groups you work with.', 'warn');
}).catch(() => say('progress', 'Could not load your subscriptions.'));
$('run').onclick = () => post('/api/audit', {subscriptionId: $('subscription').value, appSettings: $('appSettings').checked})
  .then(refresh).catch(e => say('progress', e.message));
$('stop').onclick = () => post('/api/audit/stop').then(refresh);
$('appForm').onsubmit = e => {
  e.preventDefault();
  post('/api/application', {displayName: $('appName').value, keywords: $('keywords').value.split(','),
    select: {projects: ticked('projects'), applications: ticked('applications')}})
    .then(d => { say('appSaved', d.hasApp ? 'Application updated.' : 'Nothing is selected, so there is no application page.', 'info'); return refresh(); })
    .catch(e => say('appSaved', e.message));
};
$('delete').onclick = () => { if (confirm('Delete all your reports now? This cannot be undone.')) post('/api/reports/delete').then(() => { say('appSaved', ''); return refresh(); }); };
refresh();
'''


NAV = ('<div class="in tabs"><div class="navlinks"><a href="/">Home</a><a href="/readme">Read me</a>'
       '<a href="/logout">Sign out</a></div></div>')


def _page(title, body, script='', nav=True):
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · AppTrace for Cloud</title>{FAVICON}<script>{THEME_HEAD_JS}</script>{FONTS}<style>{CSS}{STYLE}</style></head><body>
<nav class="topnav" aria-label="AppTrace"><div class="in"><a class="brand" href="/">{LOGO_SVG}{BRAND}</a></div>
{NAV if nav else ''}</nav>
<main class="hosted">{body}</main>{f'<script>{script}</script>' if script else ''}</body></html>'''


SLEEPS = 'AppTrace stops after about 30 minutes without use. That signs you out and deletes your reports, so download an offline copy of any you want to keep.'


def home_page(person, sleeps=False):
    who = html.escape(person.email or person.name)
    return _page('Home', f'''
<div><h1>Your audits</h1><p class="muted">Signed in as {who}. Audits use your own Azure access, and only you can see the results.</p>{f'<p class="muted">{SLEEPS}</p>' if sleeps else ''}</div>
<section class="panelbox" aria-labelledby="newTitle"><h2 id="newTitle">New audit</h2>
  <label class="field">Subscription<select id="subscription"></select></label>
  <label class="tick"><input type="checkbox" id="appSettings"><span>Read app settings
    <span class="muted">Finds more links. Azure returns secret values with them; AppTrace uses them for a moment and never saves them. Needs more than Reader.</span></span></label>
  <div class="row"><button class="btn primary" id="run" type="button">Run audit</button><button class="btn" id="stop" type="button" hidden>Stop</button></div>
  <div id="progress" role="status" hidden></div></section>
<section class="panelbox" id="report" aria-labelledby="reportTitle" hidden><h2 id="reportTitle"></h2>
  <p id="reportText"></p><div id="limits" hidden></div>
  <div class="row"><a class="btn primary" href="/ui/all">All resources</a><a class="btn" id="appLink" href="/ui/app" hidden>Application</a>
  <a class="btn" id="mapLink" href="/ui/map" hidden>App map</a><button class="btn" id="delete" type="button">Delete my reports</button></div></section>
<form class="panelbox" id="appForm" aria-labelledby="appTitle" hidden><h2 id="appTitle">Choose the application</h2>
  <p class="muted">A resource belongs to the application if it matches anything you tick, or has a keyword in its name.</p>
  <label class="field">Name shown<input type="text" id="appName" maxlength="100"></label>
  <fieldset><legend>Projects</legend><div class="picks" id="projects"></div></fieldset>
  <fieldset><legend>Applications</legend><div class="picks" id="applications"></div></fieldset>
  <label class="field">Keywords, separated by commas<input type="text" id="keywords"></label>
  <div class="row"><button class="btn primary" type="submit">Show this application</button></div>
  <div id="appSaved" role="status" hidden></div></form>''', SCRIPT)


def message_page(title, text, links):
    """A page for someone who isn't signed in. text is HTML; links: [(label, address)], the first one stands out."""
    buttons = ''.join(f'<a class="btn{" primary" if i == 0 else ""}" href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'
                      for i, (label, href) in enumerate(links))
    return _page(title, f'<section class="panelbox"><h1>{html.escape(title)}</h1><p>{text}</p><div class="row">{buttons}</div></section>', nav=False)


def readme_page(hours, sleeps=False):
    return _page('Read me', f'''
<div><h1>How this works</h1></div>
<section class="panelbox"><h2>Your access, your report</h2>
<p>AppTrace reads Azure as you. You see what your own roles allow, and nothing else. Two people can get different reports for the same application.</p>
<p>It only reads. It can't change anything in Azure.</p></section>
<section class="panelbox"><h2>How long reports are kept</h2>
<p>Reports are deleted after {hours} hours, or when you choose Delete my reports. {SLEEPS if sleeps else 'A restart of the service can delete them sooner.'}</p></section>
<section class="panelbox"><h2>What can be missing</h2>
<p>With Reader on a resource group you see that group. Links that lead out of it show as a name only, and roles granted on the whole subscription may not be listed.</p>
<p>Reader can't read app settings. To include them you need a role such as Website Contributor, and to tick "Read app settings".</p></section>''')
