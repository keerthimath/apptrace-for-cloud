"""The settings form: its HTML, its script, and the checks on what it sends. The local server shows it on Home; hosted mode
on its New audit page. What differs between them is decided in form(hosted=...) and, in the script, by HOSTED."""

import html
import json
import re
from collections import Counter

import app_tags
import confluence
import repo_scan
from dashboard_ui import DEFAULT_CONFIG, app_configured, app_selection

# The fields the settings form edits; reset only touches these.
# subscription.name and repositories are deliberately not reset.
FORM_FIELDS = [('organization', 'displayName'), ('subscription', 'displayName'),
               ('application', 'displayName'), ('application', 'keywords'), ('application', 'tags'), ('application', 'match'),
               ('application', 'select')]


def reset(config):
    """Put the form's fields back to their defaults. The subscription, repositories and wiki are kept."""
    for section, key in FORM_FIELDS:
        config.setdefault(section, {})[key] = DEFAULT_CONFIG.get(section, {}).get(
            key, [] if key in ('keywords', 'tags', 'match') else {} if key == 'select' else '')
    return config


def clean_tag_keys(value):
    """{'application': [...], 'project': [...], 'parent': [...]} from a request, or None if unusable."""
    if not isinstance(value, dict):
        return None
    out = {}
    for dim in app_tags.DEFAULT_KEYS:
        keys = [str(k).strip().lower() for k in value.get(dim) or [] if str(k).strip()][:30]
        out[dim] = keys or app_tags.DEFAULT_KEYS[dim]
    return out


def clean_application(app_data):
    """Check and tidy the application part of the settings, in place. Raises ValueError with a message for the person."""
    if 'select' in app_data:
        app_data['select'] = app_tags.normalize_selection(app_data.get('select'))
        app_data['match'], app_data['tags'] = [], []  # the levelled selection replaces the older forms
    if 'match' in app_data and 'select' not in app_data:
        app_data['match'] = app_tags.rules({'application': {'match': app_data.get('match') or []}})
    if 'tagKeys' in app_data:
        cleaned = clean_tag_keys(app_data['tagKeys'])
        if cleaned:
            app_data['tagKeys'] = cleaned
        else:
            app_data.pop('tagKeys')
    if 'tags' in app_data:
        app_data['tags'] = [{'key': str(t['key']).strip(), 'value': str(t['value']).strip()}
                            for t in app_data.get('tags') or []
                            if isinstance(t, dict) and str(t.get('key') or '').strip() and str(t.get('value') or '').strip()]
    if 'repositories' in app_data:
        raw = app_data.get('repositories') or []
        cleaned = [repo_scan.clean_entry(x) for x in raw if x]
        if any(c is None for c in cleaned):
            raise ValueError('Each repository needs an https:// or git@ URL (with an optional '
                            'branch name), or an absolute folder path; folders must be paths inside it (no "..").')
        app_data['repositories'] = cleaned
    if 'confluence' in app_data:
        app_data['confluence'] = confluence.clean_settings(app_data.get('confluence')) or {}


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


LOCAL = {
    'intro': 'Saving updates <code>config/config.json</code>, rebuilds the dashboards right away, then runs a new audit of the '
             'subscription in the background. The dashboards update again when it finishes.',
    'subscriptions': 'The subscription to audit, from <code>az account list</code> on the server.',
    'repos': "Other repositories than Azure DevOps are read with the server's own git sign-in (for GitHub: <code>gh auth setup-git</code>).",
}
HOSTED = {
    'intro': 'These settings are yours: nobody else sees or changes them. Saving keeps them for next time and runs a new audit with '
             'your own Azure access.',
    'subscriptions': 'The subscriptions your account can read.',
    'repos': 'A token is only used for the host it was saved for. Repositories are always read over <code>https://</code>; a '
             '<code>git@</code> address is turned into one.',
    'save': 'Only you can see the report.',
}


def form(config, catalog, audit, hosted=False, repo_tokens=(), databricks=False, has_wiki_token=False, password_set=True,
         token_place='the credential store', read_app_settings=False):
    """The form with its data. audit: the folder whose tags and last scans it shows, or None.
    repo_tokens: the hosts a token is saved for; '' is Azure DevOps."""
    esc = lambda s: html.escape(str(s or ''), quote=True)
    embed = lambda value: json.dumps(value).replace('<', '\\u003c')  # so nothing in it can end or change the script element
    app_cfg, sub = config.get('application', {}), config.get('subscription', {})
    sub_id = sub.get('id') if hosted else sub.get('name')
    keywords, keys = [k for k in app_cfg.get('keywords', []) if k], app_tags.tag_keys(config)
    text = HOSTED if hosted else {**LOCAL, 'save': 'You will be asked for the password when you save or reset.' if password_set else
                                  'No password is set yet. On the server, run <code>python3 src/admin.py set-password</code>.'}
    forget = lambda kind, has: f'<button type="button" class="btn" data-forget="{kind}">Remove saved token{'s' if kind == 'repositories' else ''}</button>' if hosted and has else ''
    app_settings = f'''      <div class="field"><span class="label">App settings</span><div>
        <label class="cf-check"><input type="checkbox" id="app_settings"{' checked' if read_app_settings else ''}> Read the settings of web and function apps</label>
        <span class="hint">Finds more links. Azure returns secret values with them; AppTrace uses them for a moment and never saves them. Needs more than Reader, such as Website Contributor.</span></div></div>''' if hosted else ''
    dbx = f'''      <details class="appsection" id="dbxSection">
      <summary><h3 class="subhead">Databricks <span>optional</span></h3><span class="app-line" id="dbxLine"></span><span class="pk-toggle"></span></summary>
      <div class="appbody">
        <div class="field"><span class="label">Workspaces</span>
          <div><div class="repo-acts" style="margin:0 0 10px"><a class="btn" id="dbxConnect" href="/connect/databricks" target="_blank" data-connected="{int(databricks)}">Connect Databricks</a>
          <button type="button" class="btn" id="dbxOff">Disconnect</button></div>
          <span class="hint" id="dbxHint" style="display:block;margin-bottom:8px"></span>
          <span class="hint">Lists the jobs, clusters, serving endpoints, warehouses, pipelines and apps in every workspace you can open: names and settings, never secrets, code or data.</span></div></div>
      </div>
      </details>
''' if hosted else ''
    cf = app_cfg.get('confluence') or {}
    try:
        cf_scan = json.loads((audit / '12-docs' / 'confluence-scan.json').read_text()) if audit else {}
    except (OSError, ValueError):
        cf_scan = {}
    docs = {'url': cf.get('url') or '', 'spaces': cf.get('spaces') or [], 'pages': cf.get('pages') or [],
            'children': bool(cf.get('children')), 'search': cf.get('search') is not False,
            'hasToken': has_wiki_token,
            'lastScan': {'pages': len(cf_scan.get('pages') or []), 'error': cf_scan.get('error'),
                         'appPages': sum(1 for x in cf_scan.get('pages') or [] if x.get('aboutApp')),
                         'at': (cf_scan.get('scannedAt') or '')[:16].replace('T', ' ')} if cf_scan else None}
    repos = {'repos': [e for e in (repo_scan.clean_entry(x) for x in app_cfg.get('repositories') or []) if e],
             'tokens': list(repo_tokens), 'lastScan': last_repo_scan(audit),
             'suggestions': repo_suggestions(audit)}
    return f'''<form id="configForm" class="settings-form" data-hosted="{int(hosted)}" data-tokens="{esc(token_place)}">
  <section class="panelbox settings" aria-labelledby="settingsTitle">
    <div><h2 id="settingsTitle">Settings</h2>
    <p>{text['intro']}</p></div>
      <div class="field"><label for="sub_select">Subscription</label>
        <select id="sub_select" data-current="{esc(sub_id)}" data-name="{esc(sub.get('name'))}">
          <option value="{esc(sub_id)}" selected>{esc(sub.get('name') or 'Loading subscriptions…')}</option>
        </select>
        <input type="text" id="sub_id" value="{esc(config.get('subscription', {}).get('name'))}" placeholder="Subscription name or ID" autocomplete="off" hidden>
        <span class="hint" id="subHint">{text['subscriptions']}</span></div>
      <div class="field"><label for="sub_display">Subscription display name</label>
        <input type="text" id="sub_display" value="{esc(config.get('subscription', {}).get('displayName'))}" placeholder="Optional"></div>
      <div class="field"><label for="org_name">Organization</label>
        <input type="text" id="org_name" value="{esc(config.get('organization', {}).get('displayName'))}" placeholder="Optional"></div>

{app_settings}
      <details class="appsection" id="appSection">
      <summary><h3 class="subhead">Application scope <span>optional</span></h3><span class="app-line" id="appLine"></span><span class="pk-toggle"></span></summary>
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
      <details class="field tagnames"><summary>Tag mapping</summary>
        <div class="field"><label for="keys_app">Application tags</label>
          <input type="text" id="keys_app" value="{esc(', '.join(keys['application']))}"></div>
        <div class="field"><label for="keys_project">Project tags</label>
          <input type="text" id="keys_project" value="{esc(', '.join(keys['project']))}"></div>
        <div class="field"><label for="keys_parent">Parent resource tags <span style="color:var(--faint)">(optional)</span></label>
          <input type="text" id="keys_parent" value="{esc(', '.join(k for k in keys['parent'] if k not in app_tags.DEFAULT_KEYS['parent']))}" placeholder="Usually not needed">
          <span class="hint" id="parentDetected"></span>
          <span class="hint">A resource inherits the tags of the parent resource these tags point at.</span></div>
      </details>
      <div class="field"><span class="label"></span><div><button type="button" class="btn" id="clearApp">Clear application</button></div></div>
      </div>
      </details>

      <details class="appsection" id="repoSection">
      <summary><h3 class="subhead">Code repositories <span>optional</span></h3><span class="app-line" id="repoLine"></span><span class="pk-toggle"></span></summary>
      <div class="appbody">
        <div class="field"><span class="label">Repositories</span>
          <div><div class="chips" id="repoSuggest" style="margin-bottom:8px"></div><div id="repoRows"></div>
          <div class="repo-acts"><select id="addRepo" aria-label="Add a repository">
            <option value="">Add a repository…</option><option value="azure">Azure DevOps</option><option value="github">GitHub</option>
            <option value="gitlab">GitLab</option><option value="bitbucket">Bitbucket</option><option value="other">Other Git server</option>{'' if hosted else '<option value="folder">Folder on this computer</option>'}</select>
          <button type="button" class="btn" id="repoTest">Test connection</button>{forget('repositories', repo_tokens)}</div>
          <div class="hint" id="repoTestOut" role="status"></div>
          <span class="hint">The app's code is scanned during the audit for references to Azure resources (hostnames, Key Vault references, resource IDs and names, infrastructure-as-code). Matching resources join the app as <em>Referenced in code</em>, even when their tags don't say so. Only file paths and line numbers are saved, never the code.</span>
          <span class="hint">{text['repos']}</span></div></div>
      </div>
      </details>

{dbx}
      <details class="appsection" id="docsSection">
      <summary><h3 class="subhead">Documentation (Confluence) <span>optional</span></h3><span class="app-line" id="docsLine"></span><span class="pk-toggle"></span></summary>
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
          <button type="button" class="btn" id="cfTest">Test connection</button>{forget('confluence', has_wiki_token)}</div>
          <span class="hint" id="cfStatus"></span>
          <span class="hint">A personal access token (Confluence profile &gt; Personal Access Tokens) with read access to those spaces. It is saved in {esc(token_place)}, not with the settings. Page text is never saved, only what it mentions.</span></div></div>
      </div>
      </details>
  </section>

  <section class="panelbox settings savebar" aria-label="Save">
      <p class="hint" style="margin:0">{text['save']}</p>
      <div class="actions">
        <button type="submit" class="btn primary">Save and run audit</button>
        <button type="button" class="btn danger" id="resetBtn">Reset to defaults</button>{'<button type="button" class="btn" id="stopBtn" hidden>Stop</button>' if hosted else ''}
      </div>
      <div id="configMsg" class="notice" hidden></div>
      <div id="auditStatus" class="notice" hidden></div>
  </section>
  </form>{'' if hosted else PASSWORD_DIALOG}
<script type="application/json" id="tag-catalog">{embed(catalog)}</script>
<script type="application/json" id="app-selection">{embed(app_selection(config))}</script>
<script type="application/json" id="repo-data">{embed(repos)}</script>
<script type="application/json" id="docs-data">{embed(docs)}</script>'''


PASSWORD_DIALOG = '''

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
  </dialog>'''


FORM_JS = r'''
<script>
(function () {
  const $ = id => document.getElementById(id);
  const form = $('configForm'), msg = $('configMsg');
  const HOSTED = form.dataset.hosted === '1', TOKENS = form.dataset.tokens;  // the hosted server: no passwords, subscriptions by ID
  let CATALOG = JSON.parse($('tag-catalog').textContent);
  const show = (text, kind) => { msg.textContent = text; msg.className = 'notice ' + kind; msg.hidden = false; };
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  // Password pop-up. A password the server accepted is kept in memory (never stored) for 10 minutes.
  let pwCache = null, pwAt = 0;
  const cachedPassword = () => HOSTED || ((pwCache && Date.now() - pwAt < 10 * 60 * 1000) ? pwCache : null);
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
    if (HOSTED) return send(null);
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
      const id = s.id || s.name, isCurrent = id === current; found = found || isCurrent;
      subSel.appendChild(opt(id, s.name + (s.isDefault ? ' (az default)' : ''), isCurrent));
    });
    if (current && !found) subSel.insertBefore(opt(current, (subSel.dataset.name || current) + ' (saved)', true), subSel.firstChild);
    if (!HOSTED) subSel.appendChild(opt(OTHER, 'Other: type a name or ID'));
    syncSub();
    if (typeof loadTags === 'function') loadTags();
  }
  subSel.addEventListener('change', () => { syncSub(); loadTags(); });
  subInput.addEventListener('change', () => loadTags());
  fetch('/api/subscriptions').then(r => r.json()).then(res => {
    fillSubs(res.subscriptions || []);
    if (res.error) $('subHint').textContent = (HOSTED ? '' : 'Could not list subscriptions on the server: ') + res.error;
  }).catch(() => { fillSubs([]); $('subHint').textContent = 'Could not load the subscription list.' + (HOSTED ? ' Reload the page to try again.' : ' Choose Other to type one.'); });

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
      : CATALOG.source ? 'Tags from the latest audit, including inherited ones.' : '';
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
        pw => fetch('/api/tags', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AppTrace': '1' },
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
  // Code repositories: one card each, with the fields its kind of host needs. Only the address, branch and folders are saved.
  let REPOS = JSON.parse($('repo-data').textContent);  // {repos: [{url|path, branch, paths}], tokens: [hosts], lastScan: {label: {...}}}
  const TYPED = {};  // tokens typed on this page: {host: token}
  const enc = s => encodeURIComponent(s).replace(/['()*!]/g, c => '%' + c.charCodeAt(0).toString(16).toUpperCase());
  const dec = s => { try { return decodeURIComponent(s); } catch (e) { return s; } };
  const BARE = 'autocomplete="off" autocapitalize="off" spellcheck="false"';
  const KINDS = {  // f: [name, label, example]; to: the address; of: the fields, from an address
    azure: { title: 'Azure DevOps', f: [['org', 'Organization', 'contoso'], ['project', 'Project', 'Shop'], ['repo', 'Repository', 'orders-service']],
      to: p => `https://dev.azure.com/${enc(p.org)}/${enc(p.project)}/_git/${enc(p.repo)}`,
      of: u => { let m = u.match(/^https:\/\/(?:[^\/@]+@)?dev\.azure\.com\/([^\/]+)\/(?:([^\/]+)\/)?_git\/([^\/?#]+)/i) ||
                         u.match(/^https:\/\/([a-z0-9-]+)\.visualstudio\.com\/(?:DefaultCollection\/)?(?:([^\/]+)\/)?_git\/([^\/?#]+)/i) ||
                         (HOSTED && u.match(/^(?:ssh:\/\/)?git@ssh\.dev\.azure\.com(?::22)?[:\/]v3\/([^\/]+)\/([^\/]+)\/([^\/]+)$/i));
                 return m && { org: dec(m[1]), project: dec(m[2] || m[3]), repo: dec(m[3]) }; },
      token: () => HOSTED ? 'Needs <em>Code (read)</em>. Without one, it is read as you, if your organization has approved that.' : 'Needs <em>Code (read)</em>. Without one, the server\'s <code>az login</code> is used.' },
    github: host2('GitHub', 'github.com', 'Owner', 'contoso', 'For a private repository: a fine-grained token with <em>Contents: read</em>.'),
    gitlab: { title: 'GitLab', f: [['repo', 'Project path', 'group/project']], to: p => 'https://gitlab.com/' + p.repo.split('/').filter(Boolean).map(enc).join('/'),
      of: u => { const m = at('gitlab.com', u); return m && m.includes('/') && { repo: dec(m) }; },
      token: () => 'For a private project: a token with <em>read_repository</em>.' },
    bitbucket: host2('Bitbucket', 'bitbucket.org', 'Workspace', 'contoso', 'For a private repository: an access token with <em>Repositories: read</em>.'),
    other: { title: 'Other Git server', f: [['url', 'Repository address', HOSTED ? 'https://git.contoso.example/team/orders.git' : 'https:// or git@ address']], to: p => p.url, of: u => ({ url: u }),
      token: () => 'For a private repository: an access token that can read it.' },
    folder: { title: 'Folder on this computer', f: [['path', 'Folder', '/Users/me/code/orders-service']] },
  };
  function at(host, u) {  // the path of an address on this host, also of a git@ one where those become https
    const h = host.replace('.', '\\.'), m = u.match(new RegExp('^https://(?:[^/@]+@)?' + h + '/([^?#]+?)(?:\\.git)?/?$', 'i')) ||
      (HOSTED && u.match(new RegExp('^(?:ssh://)?git@' + h + '[:/](.+?)(?:\\.git)?/?$', 'i')));
    return m && m[1];
  }
  function host2(title, host, owner, example, hint) {
    return { title, f: [['owner', owner, example], ['repo', 'Repository', 'orders-service']], to: p => `https://${host}/${enc(p.owner)}/${enc(p.repo)}`,
      of: u => { const m = (at(host, u) || '').match(/^([^\/]+)\/([^\/]+)$/); return m && { owner: dec(m[1]), repo: dec(m[2]) }; }, token: () => hint };
  }
  function kindOf(r) {  // fills r.kind and r.p from the saved address
    if (r.kind) return;
    if (r.path) { r.kind = 'folder'; r.p = { path: r.path }; return; }
    r.kind = ['azure', 'github', 'gitlab', 'bitbucket', 'other'].find(k => { const p = KINDS[k].of(r.url || ''); if (p) r.p = p; return p; });
  }
  const missing = r => KINDS[r.kind].f.filter(f => !r.p[f[0]]).map(f => f[1]);
  function tokenKey(r) {  // the host a token belongs to; '' is Azure DevOps; null: none
    if (r.kind === 'folder' || (!HOSTED && r.kind !== 'azure')) return null;
    if (r.kind === 'azure') return '';
    const m = (r.url || '').match(/^https:\/\/(?:[^\/@]+@)?([^\/?#]+)/i) || (r.url || '').match(/^(?:ssh:\/\/)?git@([^\/:]+)/i);
    return m ? m[1].toLowerCase() : null;
  }
  const toSend = () => REPOS.repos.filter(r => r.url || r.path).map(r => ({ ...(r.url ? { url: r.url } : { path: r.path }), ...(r.branch ? { branch: r.branch } : {}), ...(r.paths ? { paths: r.paths } : {}) }));
  const tokensToSend = () => HOSTED ? { repoTokens: TYPED, tokens: TYPED } : { repoToken: TYPED[''] || '', token: TYPED[''] || '' };
  function repoStatus(r) {
    const label = r.url || r.path || '', last = REPOS.lastScan[label], lacks = missing(r);
    return lacks.length ? [`Still needed: ${lacks.join(', ')}.`, false] : !last ? ['Not scanned yet; it will be scanned in the next audit.', false]
      : last.error ? [`Last scan failed: ${last.error}`, true]
      : [`Last scan: ${last.files} files at ${last.commit || '?'}, ${last.references} references to ${last.resources} resources` +
          (last.unresolved ? `, ${last.unresolved} not found in the subscription` : '') + '.', false];
  }
  function repoLine() {
    const n = REPOS.repos.length, scanned = Object.values(REPOS.lastScan).filter(x => !x.error);
    $('repoLine').textContent = !n ? 'No repositories' : `${n} repositor${n === 1 ? 'y' : 'ies'}` +
      (scanned.length ? ` · last scan found ${scanned.reduce((a, x) => a + x.resources, 0)} resources` : '');
  }
  function tokenCells() {  // the first card of each host asks for its token
    const asked = new Set();
    REPOS.repos.forEach((r, i) => {
      const cell = $('repoRows').querySelector(`[data-token-of="${i}"]`), key = tokenKey(r);
      const want = key === null ? '' : asked.has(key) ? 'same ' + key : 'ask ' + key;
      if (cell.dataset.shows === want) { asked.add(key); return; }
      cell.dataset.shows = want;
      const name = key || 'Azure DevOps';
      cell.innerHTML = key === null ? '' : asked.has(key) ? `<p class="hint">Uses the access token for ${esc(name)} above.</p>`
        : `<label class="rcell"><span>Access token for ${esc(name)} (optional)</span><input type="password" data-key="${esc(key)}" value="${esc(TYPED[key] || '')}" placeholder="${REPOS.tokens.includes(key) ? `Saved in ${esc(TOKENS)} (type to replace)` : 'Not needed for a public repository'}" ${BARE}></label>` +
          `<p class="hint">${KINDS[r.kind].token()} Saved in ${esc(TOKENS)}.</p>`;
      if (key === '' && !REPOS.tokens.includes('') && cell.querySelector('input')) cell.querySelector('input').placeholder = 'Azure DevOps personal access token';
      asked.add(key);
    });
  }
  function repoRows() {
    const box = $('repoRows'); box.innerHTML = '';
    if (!REPOS.repos.length) box.innerHTML = '<p class="empty">No repositories yet.</p>';
    REPOS.repos.forEach((r, i) => {
      kindOf(r);
      const k = KINDS[r.kind], row = document.createElement('div'); row.className = 'repo-card'; row.dataset.i = i;
      const input = (name, label, value, example) => `<label class="rcell"><span>${label}</span><input type="text" data-f="${name}" value="${esc(value || '')}" placeholder="${esc(example)}" ${BARE}></label>`;
      row.innerHTML = `<div class="top"><b>${k.title}</b><button type="button" class="btn rm" aria-label="Remove this ${k.title} repository">Remove</button></div>` +
        `<div class="cells">${k.f.map(f => input(f[0], f[1], r.p[f[0]], 'e.g. ' + f[2])).join('')}</div>` +
        `<div class="cells">${r.kind === 'folder' ? '' : input('branch', 'Branch (optional)', r.branch, 'Default branch')}${input('paths', 'Folders or files (optional)', (r.paths || []).join(', '), 'Whole repository, or e.g. infra, src/api')}</div>` +
        `<div data-token-of="${i}"></div><p class="hint repo-status"></p>`;
      box.appendChild(row);
      showStatus(r, row);
    });
    tokenCells(); repoLine(); repoSuggest();
  }
  function showStatus(r, row) {
    const [text, bad] = repoStatus(r), p = row.querySelector('.repo-status');
    p.textContent = text; p.classList.toggle('bad', bad);
  }
  $('repoRows').addEventListener('change', e => {
    const inp = e.target, row = inp.closest('.repo-card'); if (!row) return;
    const r = REPOS.repos[+row.dataset.i], v = inp.value.trim(), f = inp.dataset.f;
    if (inp.dataset.key !== undefined) { if (v) TYPED[inp.dataset.key] = v; else delete TYPED[inp.dataset.key]; return; }
    if (f === 'branch') { if (v) r.branch = v; else delete r.branch; }
    else if (f === 'paths') { const ps = v.split(',').map(x => x.trim().replace(/^\/+|\/+$/g, '')).filter(Boolean); if (ps.length) r.paths = ps; else delete r.paths; }
    else if (r.kind !== 'folder' && /^(https:\/\/|git@|ssh:\/\/)/i.test(v)) {  // a whole address, pasted into any field
      r.url = v; delete r.kind; repoRows(); return;
    } else {
      r.p[f] = v; delete r.url; delete r.path;
      if (!missing(r).length) { if (r.kind === 'folder') r.path = v; else r.url = KINDS[r.kind].to(r.p); }
    }
    showStatus(r, row); tokenCells();
  });
  $('repoRows').addEventListener('click', e => {
    const b = e.target.closest('.rm'); if (!b) return;
    REPOS.repos.splice(+b.closest('.repo-card').dataset.i, 1); repoRows(); $('addRepo').focus();
  });
  $('addRepo').addEventListener('change', e => {
    if (!e.target.value) return;
    REPOS.repos.push({ kind: e.target.value, p: {} }); e.target.value = ''; repoRows();
    $('repoRows').querySelector('.repo-card:last-child input').focus();
  });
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
  function reposReady() {  // false, and shows where, when a card isn't filled in
    const i = REPOS.repos.findIndex(r => missing(r).length);
    if (i < 0) return true;
    $('repoSection').open = true;
    const r = REPOS.repos[i], f = KINDS[r.kind].f.find(x => !r.p[x[0]]);
    $('repoRows').querySelector(`.repo-card[data-i="${i}"] [data-f="${f[0]}"]`).focus();
    $('repoTestOut').textContent = `Fill in ${missing(r).join(', ')} of the ${KINDS[r.kind].title} repository, or remove it.`;
    return false;
  }
  repoRows();
  $('repoTest').addEventListener('click', async () => {
    const out = $('repoTestOut'); if (!reposReady()) return;
    if (!REPOS.repos.length) { out.textContent = 'No repositories to test.'; return; }
    out.textContent = 'Testing…'; $('repoTest').disabled = true;
    try {
      const r = await fetch('/api/repos/test', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AppTrace': '1' },
        body: JSON.stringify({ repos: toSend(), ...tokensToSend() }) });
      const d = await r.json();
      out.innerHTML = d.status !== 'success' ? esc(d.message) : d.results.map(x =>
        `<div>${x.ok ? '✓' : '✗'} <code>${esc(x.repo)}</code> ${esc(x.detail)}</div>`).join('');
    } catch (err) { out.textContent = 'Could not reach the server.'; }
    finally { $('repoTest').disabled = false; }
  });

  // Databricks (hosted only): Microsoft asks for the approval in another tab, so nothing typed here is lost.
  if (HOSTED) {
    const showDbx = on => {
      $('dbxConnect').hidden = on; $('dbxOff').hidden = !on;
      $('dbxLine').textContent = on ? 'Connected' : 'Not connected';
      $('dbxHint').textContent = on ? 'Connected. The next audit looks inside your workspaces. Disconnecting stops that; you can also take back the approval at myapps.microsoft.com.'
        : 'Microsoft asks you once to let AppTrace use Databricks as you. That covers all your workspaces. AppTrace only reads.';
    };
    let on = $('dbxConnect').dataset.connected === '1'; showDbx(on);
    document.addEventListener('visibilitychange', async () => {
      if (document.hidden || on) return;
      try { const r = await fetch('/api/databricks'); if (r.ok) showDbx(on = (await r.json()).connected); } catch (e) { /* next time */ }
    });
    $('dbxOff').addEventListener('click', async () => {
      const r = await post('/api/databricks/disconnect');
      if (r.ok) showDbx(on = false); else show('Could not disconnect.', 'bad');
    });
  }

  // Confluence: address, spaces, token (sent once, kept in the credential store), connection test.
  const DOCS = JSON.parse($('docs-data').textContent);
  $('cf_url').value = DOCS.url; $('cf_spaces').value = DOCS.spaces.join(', ');
  $('cf_pages').value = DOCS.pages.join('\n'); $('cf_children').checked = DOCS.children; $('cf_search').checked = DOCS.search;
  $('cf_token').placeholder = DOCS.hasToken ? `Saved in ${TOKENS} (type to replace)` : 'Personal access token';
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
      const r = await fetch('/api/confluence/test', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AppTrace': '1' },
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
    if (!reposReady()) { show('Fill in the repository, or remove it.', 'bad'); return; }
    const v = id => $(id).value.trim();
    const body = {
      organization: { displayName: v('org_name') },
      subscription: { name: subSel.value === OTHER ? v('sub_id') : subSel.value, displayName: v('sub_display') },
      confluenceToken: v('cf_token'),
      ...tokensToSend(),
      appSettings: Boolean($('app_settings') && $('app_settings').checked),
      application: { displayName: v('app_name'), select: SEL, tagKeys: tagKeys(),
                     repositories: toSend(),
                     confluence: { url: v('cf_url'), spaces: v('cf_spaces'), pages: v('cf_pages'),
                                   children: $('cf_children').checked, search: $('cf_search').checked },
                     keywords: v('app_keywords').split(',').map(k => k.trim()).filter(Boolean) }
    };
    try {
      const r = await withPassword('Save and run audit', 'Enter the password to save the settings and start a new audit.', 'Save and run audit',
        pw => fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AppTrace': '1' }, body: JSON.stringify({ ...body, password: pw }) }));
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
      pw => fetch('/api/config/reset', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AppTrace': '1' }, body: JSON.stringify({ password: pw }) }));
    if (!r) return;
    if (r.ok) location.href = location.pathname; else show('Could not reset settings: ' + ((await r.json()).message || r.statusText), 'bad');
  });

  // Hosted only: stop the audit, remove a saved token.
  const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AppTrace': '1' }, body: JSON.stringify(body || {}) });
  if ($('stopBtn')) $('stopBtn').addEventListener('click', () => post('/api/audit/stop').then(poll));
  document.querySelectorAll('[data-forget]').forEach(b => b.addEventListener('click', async () => {
    const r = await post('/api/tokens/delete', { kind: b.dataset.forget });
    if (r.ok) location.reload(); else show((await r.json()).message || 'Could not remove the token.', 'bad');
  }));

  // Audit progress. Save and Reset are disabled while an audit runs (the server refuses them too).
  const box = $('auditStatus');
  const saveBtn = document.querySelector('.savebar button[type=submit]');
  let timer = null, wasRunning = false;
  function setRunning(on) {
    saveBtn.disabled = on; reset.disabled = on;
    if ($('stopBtn')) $('stopBtn').hidden = !on;
    saveBtn.textContent = on ? 'Audit running…' : 'Save and run audit';
    saveBtn.title = on ? 'An audit is running. You can save again when it finishes.' : '';
  }
  const since = iso => { const m = Math.round((Date.now() - new Date(iso)) / 60000); return m < 1 ? 'just now' : m + ' min ago'; };
  async function poll() {
    clearTimeout(timer);
    let st;
    try { st = await (await fetch('/api/audit/status')).json(); } catch (e) { timer = setTimeout(poll, 10000); return; }
    const running = st.state === 'running' || st.state === 'queued';
    setRunning(running);
    if (running) {
      wasRunning = true;
      box.className = 'notice warn'; box.hidden = false;
      box.textContent = st.state === 'queued' ? (st.ahead ? `Waiting for ${st.ahead} other audit${st.ahead > 1 ? 's' : ''}.` : 'Starting.') : `Audit running (started ${since(st.startedAt)})` + (st.step ? ` · ${st.step}` : '');
      timer = setTimeout(poll, HOSTED ? 2000 : 5000);
    } else if (st.state === 'finished' || st.state === 'failed') {
      box.hidden = false;
      box.className = 'notice ' + (st.state === 'finished' ? 'good' : 'bad');
      box.textContent = st.state === 'finished'
        ? `Last audit finished ${since(st.finishedAt)}. Dashboards are up to date.`
        : st.message || `Last audit failed (exit code ${st.exitCode}). See ${st.log} on the server.`;
      if (wasRunning && st.state === 'finished') setTimeout(() => { if (HOSTED) location.href = '/'; else location.reload(); }, 1500);
    }
    if (!running) timer = setTimeout(poll, 30000);  // notice audits started from another device
  }
  poll();
})();
</script>
'''
