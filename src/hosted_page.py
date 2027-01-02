"""Hosted mode's own pages: Reports, New audit, Share reports, an invitation and the read me. The dashboards are the web app."""

import html
import re
from datetime import datetime, timezone

from dashboard_ui import BRAND, CSS, FAVICON, FONTS, LOGO_SVG, SHELL_JS, THEME_HEAD_JS, app_configured, names, page
from hosted_store import TOKEN_DAYS
from settings_form import FORM_JS, destination, form

STYLE = '''<style>
.sleeps{margin:0;color:var(--muted);font-size:13px}
.cards{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr))}.cards .dest{align-content:start}
.pick{width:min(440px,100%);display:grid;gap:4px;font-size:13px;color:var(--muted)}
.pick select,.plain select,.plain input{width:100%;padding:9px 11px;border:1px solid var(--line-strong);border-radius:6px;background:var(--surface);color:var(--ink);font:inherit;font-size:16px}
.plain{display:grid;gap:12px;padding:18px 20px}.plain h2{margin:0;font-size:17px;font-weight:600}.plain p{margin:0}
.plain .top{display:flex;flex-wrap:wrap;gap:10px;justify-content:space-between;align-items:center}
.acts{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.rep{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr) auto;gap:6px 16px;align-items:center;padding:12px 0;border-top:1px solid var(--line)}
.rep small{display:block;color:var(--muted);font-size:13px}.rep .acts{min-width:292px;justify-content:flex-end}.rep .open{color:var(--good);font-weight:500;padding:0 8px}
.rep b{overflow-wrap:anywhere}
@media(max-width:720px){.rep{grid-template-columns:minmax(0,1fr)}.rep .acts{min-width:0;justify-content:flex-start}}
</style>'''

COMMON_JS = r'''
const $ = id => document.getElementById(id);
const post = (url, body) => fetch(url, {method: 'POST', credentials: 'same-origin',
  headers: {'Content-Type': 'application/json', 'X-AppTrace': '1'}, body: JSON.stringify(body || {})})
  .then(async r => { const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error(d.message || 'Something went wrong. Try again.'); return d; });
const say = (text, kind) => { $('say').textContent = text || ''; $('say').className = 'notice ' + (kind || 'bad'); $('say').hidden = !text; };
const when = s => new Date(s * 1000).toLocaleString([], {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
const day = s => new Date(s * 1000).toLocaleDateString([], {day: 'numeric', month: 'short'});
document.querySelectorAll('time[data-t]').forEach(t => { t.textContent = (t.dataset.day ? day : when)(+t.dataset.t); });
document.querySelectorAll('option[data-t]').forEach(o => { o.textContent = o.dataset.label + ' · ' + when(+o.dataset.t) + (o.dataset.end || ''); });
'''

REPORTS_JS = '<script>(function () {' + COMMON_JS + r'''
const pick = $('pick');
if (pick) pick.onchange = () => { location.href = '/view?report=' + encodeURIComponent(pick.value); };
document.addEventListener('click', e => {
  const b = e.target.closest('[data-delete]');
  if (!b || !confirm(b.dataset.ask)) return;
  post('/api/reports/delete', b.dataset.delete === 'all' ? {all: true} : {report: b.dataset.delete})
    .then(() => location.reload()).catch(err => say(err.message));
});
let running = false;
async function poll() {
  const r = await fetch('/api/audit/status', {credentials: 'same-origin'}).catch(() => null);
  if (r && r.status === 401) { location.href = '/signin'; return; }
  const a = r && r.ok ? await r.json() : {state: 'unknown'};
  if (a.state === 'queued' || a.state === 'running') {
    running = true;
    say(a.state === 'running' ? 'Audit running: ' + (a.step || 'starting') + '. You can leave this page open.' : 'An audit is waiting to start.', 'warn');
  } else if (running && a.state === 'finished') { location.reload(); return; }
  else if (running && a.state === 'failed') { running = false; say(a.message || 'The audit failed.'); }
  if (running) setTimeout(poll, 3000);
}
poll();
})();</script>'''

SHARE_JS = '<script>(function () {' + COMMON_JS + r'''
if ($('invite')) $('invite').onclick = () => post('/api/shares', {subscriptionId: $('sub').value}).then(d => {
  say(''); $('link').value = location.origin + '/invite/' + d.token; $('made').hidden = false; $('link').select();
}).catch(e => say(e.message));
if ($('copy')) $('copy').onclick = () => window.copyText($('link').value, $('copy'), $('link'));
document.addEventListener('click', e => {
  const b = e.target.closest('[data-end]');
  if (b && confirm(b.dataset.ask)) post('/api/shares/end', {id: b.dataset.end}).then(() => location.reload()).catch(err => say(err.message));
});
if ($('accept')) $('accept').onclick = () => post('/api/shares/accept', {token: $('accept').dataset.token})
  .then(() => { location.href = '/'; }).catch(e => say(e.message));
})();</script>'''

_scripts = lambda *pages: [s for p in pages for s in re.findall(r'<script>(.*?)</script>', p, re.S)]
SCRIPTS = [THEME_HEAD_JS, SHELL_JS, *_scripts(FORM_JS, REPORTS_JS, SHARE_JS)]  # the only inline ones a browser may run

esc = lambda s: html.escape(str(s if s is not None else ''), quote=True)


def _time(seconds, day=False):
    text = datetime.fromtimestamp(seconds, timezone.utc).strftime('%-d %b' if day else '%-d %b %H:%M UTC')
    return f'<time data-t="{int(seconds)}"{" data-day=1" if day else ""}>{text}</time>'


def _head(eyebrow, title, meta, side=''):
    return f'''<div class="pagehead"><div><div class="eyebrow">{eyebrow}</div><h1>{title}</h1><div class="meta">{meta}</div></div>{side}</div>'''


def _label(view):
    return ' · '.join(x for x in (view.name, view.application or 'No application', f'shared by {view.owner}' if view.owner else '') if x)


def _shell(title, body, active, view, scripts=''):
    return page(title + ' · AppTrace for Cloud', f'{STYLE}<main class="wrap">{body}</main>', active, view.config if view else None,
                scripts=scripts, hosted=True, exports=bool(view and not view.owner))


def reports_page(views, current, sleeps=False):
    """views: every report this person can open, newest first. current: the one that is open, or None."""
    say = '<div id="say" role="status" hidden></div>'
    if not current:
        return _shell('Reports', _head('AppTrace', 'Reports', 'You have no reports yet.') + say + '''
<section class="panelbox plain"><h2>Run your first audit</h2><p>Choose a subscription and, if you like, an application. The audit
uses your own Azure access, and only you can see the result.</p><div class="acts"><a class="btn primary" href="/audit">Run a new audit</a></div></section>''',
                      'home', None, REPORTS_JS)
    n, stats, app = names(current.config), current.stats, esc(current.application)
    cards = [destination('/ui/all', 'Full inventory', f'Every resource in {esc(n["subscription"])} with its settings, findings, tags and '
                         'role assignments.', stats.get('all') or [], True, '')]
    if current.application:
        cards += [destination('/ui/app', 'Application inventory', f'<b>{app}</b>: its own resources, plus everything they point at.',
                              stats.get('app') or [], True, ''),
                  destination('/ui/map', 'Dependency map', f'How {app} connects: network, identities, data and code.', [], True, '')]
    else:
        cards.append('<div class="panelbox dest"><h2>No application selected</h2><p>This report only has the Full inventory. Choose an '
                     'application under New audit to add the Application inventory and the Dependency map.</p></div>')
    limits = ([] if current.whole else ['It covers only what the account it was made with can read in this subscription. Roles granted on '
                                        'the whole subscription may be missing.']) \
        + ([] if current.app_settings else ['App settings were not read, so some links may be missing.'])
    newest = views[0].id
    options = ''.join(f'<option value="{esc(v.id)}" data-t="{int(v.created)}" data-label="{esc(_label(v))}"{" data-end=" + chr(34) + " (newest)" + chr(34) if v.id == newest else ""}'
                      f'{" selected" if v.id == current.id else ""}>{esc(_label(v))}</option>' for v in views)
    picker = f'<label class="pick">Report<select id="pick">{options}</select></label>'

    def row(v):
        opened = '<span class="open">Open now</span>' if v.id == current.id else f'<a class="btn" href="/view?report={esc(v.id)}" aria-label="Open {esc(_label(v))}">Open</a>'
        own = '' if v.owner else (f'<a class="btn" href="/audit?from={esc(v.id)}">Reuse settings</a>'
                                  f'<button type="button" class="btn danger" data-delete="{esc(v.id)}" data-ask="Delete this report? This cannot be undone." '
                                  f'aria-label="Delete {esc(_label(v))}">Delete</button>')
        detail = f'{esc(v.application or "No application")} · {v.resources} resources' + (f' · shared by {esc(v.owner)}' if v.owner else '')
        return (f'<div class="rep"><div><b>{esc(v.name)}</b><small>{detail}</small></div><div>{_time(v.created)}'
                f'<small>Kept until {_time(v.expires, True)}</small></div><div class="acts">{opened}{own}</div></div>')
    own = [v for v in views if not v.owner]
    delete_all = ('<div class="acts"><button type="button" class="btn danger" data-delete="all" data-ask="Delete all your reports? This cannot be undone.">'
                  'Delete all my reports</button></div>') if len(own) > 1 else ''
    access = f'with {esc(current.owner)}’s Azure access' if current.owner else 'with your Azure access'
    return _shell('Reports', _head(' · '.join(esc(x) for x in (n['organization'], n['subscription']) if x), 'Reports',
                                   f'Audited {_time(current.created)} {access}. Kept until {_time(current.expires, True)}.', picker)
                  + say + f'<div class="cards">{"".join(cards)}</div>'
                  + (f'<div class="notice warn">{" ".join(limits)}</div>' if limits else '')
                  + f'''<section class="panelbox plain"><div class="top"><h2>Report history</h2><a class="btn primary" href="/audit">Run a new audit</a></div>
<div>{"".join(row(v) for v in views)}</div>{delete_all}</section>{f'<p class="sleeps">{SLEEPS}</p>' if sleeps else ''}''', 'home', current, REPORTS_JS)


def audit_page(current, config, catalog, audit, **options):
    return _shell('New audit', _head('Settings', 'New audit', 'Saving keeps these settings for your next visit, then audits the subscription with your own Azure access.')
                  + form(config, catalog, audit, hosted=True, **options), 'audit', current, FORM_JS)


def share_page(current, subscriptions, given, received):
    """subscriptions: {ID: name} this person has reports of. given, received: shares."""
    who = lambda p: esc(p['name'] or p['email'])
    given = ''.join(f'''<div class="rep"><div><b>{esc(s['subscription'])}</b><small>{f"{who(s['viewer'])} · {esc(s['viewer']['email'])}" if s['viewer'] else 'Invitation not used yet'}</small></div>
<div>{'Since' if s['viewer'] else 'Invited'} {_time(s['created'], True)}</div><div class="acts"><button type="button" class="btn danger" data-end="{esc(s['id'])}" data-ask="Revoke this? It works right away.">Revoke</button></div></div>''' for s in given)
    received = ''.join(f'''<div class="rep"><div><b>{esc(s['subscription'])}</b><small>From {who(s['owner'])}</small></div><div>Since {_time(s['created'], True)}</div>
<div class="acts"><button type="button" class="btn" data-end="{esc(s['id'])}" data-ask="Stop seeing these reports?">Remove</button></div></div>''' for s in received)
    options = ''.join(f'<option value="{esc(i)}">{esc(n)}</option>' for i, n in subscriptions.items())
    new = f'''<label class="pick">Subscription<select id="sub">{options}</select></label>
<div class="acts"><button type="button" class="btn primary" id="invite">Create invitation link</button></div>
<div id="made" hidden><p>Send this link to one person. It works once, for 7 days, and is shown only now.</p>
<div class="acts" style="margin-top:8px"><input id="link" readonly aria-label="Invitation link" style="flex:1;min-width:200px"><button type="button" class="btn" id="copy">Copy</button></div></div>''' \
        if subscriptions else '<p>Run an audit first. Then you can share its subscription’s reports.</p>'
    return _shell('Share reports', _head('Account', 'Share reports', 'Let a colleague see a subscription’s reports. They can’t run audits with your access, change anything or download copies.')
                  + f'''<div id="say" role="status" hidden></div>
<section class="panelbox plain"><h2>Invite someone</h2><p>They sign in with Microsoft, so there is no password to pass on. Your Entra admin must have let them use AppTrace.
They see all your reports of that subscription, also later ones, until you revoke it.</p>{new}</section>
<section class="panelbox plain"><h2>Shared by you</h2><div>{given or '<p class="hint">Nothing is shared: only you can see your reports.</p>'}</div></section>
{f'<section class="panelbox plain"><h2>Shared with you</h2><div>{received}</div></section>' if received else ''}''', 'share', current, SHARE_JS)


def invite_page(share, token, own=False):
    if not share or own:
        text = 'This is your own invitation. Send the link to the person you want to share with.' if own else \
            'This invitation was already used, was revoked or is older than 7 days. Ask for a new one.'
        return _shell('Invitation', _head('Account', 'Invitation', '') + f'<section class="panelbox plain"><p>{text}</p><div class="acts"><a class="btn" href="/">Go to Reports</a></div></section>', 'share', None)
    owner = esc(share['owner']['name'] or share['owner']['email'])
    return _shell('Invitation', _head('Account', 'Invitation', '') + f'''<div id="say" role="status" hidden></div>
<section class="panelbox plain"><h2>{owner} wants to share reports with you</h2><p>You'll see {owner}’s reports of <b>{esc(share['subscription'])}</b>. {owner} will see your name and email address.</p>
<div class="acts"><button type="button" class="btn primary" id="accept" data-token="{esc(token)}">Accept</button><a class="btn" href="/">Not now</a></div></section>''', 'share', None, SHARE_JS)


SLEEPS = 'AppTrace goes to sleep after about 30 minutes without use. Your reports and settings stay; you may have to sign in again.'


def message_page(title, text, links):
    """A page for someone who isn't signed in. text is HTML; links: [(label, address)], the first one stands out."""
    buttons = ''.join(f'<a class="btn{" primary" if i == 0 else ""}" href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'
                      for i, (label, href) in enumerate(links))
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · AppTrace for Cloud</title>{FAVICON}<script>{THEME_HEAD_JS}</script>{FONTS}<style>{CSS}</style>{STYLE}</head><body>
<nav class="topnav" aria-label="AppTrace"><div class="in"><a class="brand" href="/">{LOGO_SVG}{BRAND}</a></div></nav>
<main class="wrap" style="max-width:720px;margin:0 auto"><section class="panelbox plain"><h1 style="margin:0">{html.escape(title)}</h1><p>{text}</p><div class="acts">{buttons}</div></section></main></body></html>'''


def readme_page(current, days, secrets_place, sleeps=False):
    part = lambda title, *text: f'<section class="panelbox plain"><h2>{title}</h2>{"".join(f"<p>{t}</p>" for t in text)}</section>'
    return _shell('How AppTrace works', _head('Help', 'How AppTrace works', 'What it does with your access, and how long it keeps things.')
                  + part('Your access, your report', 'AppTrace reads Azure as you. You see what your own roles allow, and nothing else. Two people can get different reports for the same application.',
                         "It only reads. It can't change anything in Azure.")
                  + part('The tabs', '<b>Reports</b> opens your newest report and lists the earlier ones. <b>New audit</b> holds your settings and starts an audit.',
                         "<b>Full inventory</b> lists every resource with its settings, findings, tags and role assignments. <b>Application inventory</b> lists one application's resources and why each one belongs to it. "
                         '<b>Dependency map</b> draws them, one environment at a time; red links connect two environments.')
                  + part('What is kept, and for how long', f'Each report is kept for {days} days, or until you delete it. Your settings are kept until you reset them.' + (f' {SLEEPS}' if sleeps else ''),
                         f'Access tokens for repositories and Confluence are kept in {secrets_place}, never with the settings or in a report. They are deleted after {TOKEN_DAYS} days without an audit, or when you remove them. Code and page text are never kept, only what they mention.')
                  + part('Sharing', 'Only you can see your reports, unless you invite someone under Share reports. They sign in with Microsoft, can only look, and you can revoke it at any time.')
                  + part('What can be missing', "With Reader on a resource group you see that group. Links that lead out of it show as a name only, and roles granted on the whole subscription may not be listed.",
                         "Reader can't read app settings. To include them you need a role such as Website Contributor, and to tick that setting.",
                         "A private repository needs an access token for its host. Azure DevOps can also be read as you, if your organization has approved that.",
                         'To see what is inside Databricks workspaces, such as jobs and clusters, use Connect Databricks under New audit. Workspaces you can\'t open, or that only allow private access, stay closed.'), 'readme', current)


def view_application(config):
    return names(config)['application'] if app_configured(config) else ''
