#!/usr/bin/env python3
"""
Application Dashboard Generator

Writes app-dashboard.html (and app-map.html, see app_map.py) into an audit directory: the resources that belong
to the application in config/config.json, each with the evidence that links it
(app settings, managed identity roles, network, deployments, code references
or a keyword match). See app_links.py.

Usage: python3 src/generate-app-dashboard-generic.py [audit_dir]
"""

import html
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import app_links
import app_map
import graph_export
import dashboard_data as dd
import audit_diff
import app_tags
from dashboard_ui import (record_settings, settings_for_audit, GROUP_OPTIONS, app_configured, app_selection, audit_meta, find_latest_audit, load_config, names,
                          resource_dashboard)
from resource_details import get_environment, load_resources, workspace_error


def extract_friendly_name(full_name):
    """Turn 'contosoordersprodfunc' style names into something readable."""
    name = re.sub(r'-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$', '', full_name.lower())
    # Strip environment and role suffixes in any order, e.g. "...prodfunc", "...-func-dev".
    while True:
        trimmed = re.sub(r'[-_]?(dev|prod|qa|staging|stage|test|func|apim|api|web|app|kv|sa|db)$', '', name)
        if trimmed == name or not trimmed:
            break
        name = trimmed
    name = name.strip('-_').replace('-', ' ').replace('_', ' ').title()
    return name or full_name


EXTERNAL_CATEGORY = 'Outside this subscription'


def external_record(e):
    """A dashboard row for something the app depends on outside the audited subscription."""
    kind = e['type'].split('/')[-1] if '/' in e['type'] else e['type']
    evidence = [['network' if any(w in s for w in ('peering', 'private endpoint', 'logs')) else 'config', s] for s in e['sources']]
    config = [['Where', e['location'], None], ['Found in', '; '.join(e['sources']), None]]
    if e.get('id'):
        config.append(['Resource ID', e['id'], None])
    return {'name': e['target'], 'display': e['target'], 'type': e['type'] or 'External', 'category': EXTERNAL_CATEGORY,
            'env': get_environment(e['target']), 'rg': e['location'], 'location': '', 'kind': kind, 'sku': None,
            'state': None, 'created': '', 'changed': '', 'tags': {}, 'id': e.get('id') or f"external:{e['target']}",
            'roles': None, 'config': config, 'findings': [], 'external': True, 'evidence': evidence,
            'link': EXTERNAL_CATEGORY}


def app_resources(audit_dir, keywords, selection=None, keys=None):
    evidence, scan, external, edges = app_links.build(audit_dir, keywords, selection, keys)
    selected = []
    for r in load_resources(audit_dir):
        lines = evidence.get(r['id'].lower())
        if lines:
            r['display'] = extract_friendly_name(r['name'])
            r['evidence'] = lines
            r['link'] = app_links.link_group(lines)
            selected.append(r)
    return selected + [external_record(e) for e in external], scan, external, edges


MEMBERSHIP = Path('10-reports') / 'app-membership.json'


def read_membership(audit_dir):
    try:
        return json.loads((Path(audit_dir) / MEMBERSHIP).read_text())
    except (OSError, ValueError):
        return {}


def record_membership(audit_dir, resources):
    """Remember which resources were in the app. 'audited' is what the audit itself showed (first build) and is
    kept when Save rebuilds the dashboard with a new selection; 'current' is the latest build."""
    entry = [{'id': r['id'], 'name': r['name'], 'type': r['type']} for r in resources if not r.get('external')]
    data = read_membership(audit_dir)
    data.setdefault('audited', entry)
    data['current'] = entry
    path = Path(audit_dir) / MEMBERSHIP
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1))


def app_changes(audit_dir, resources):
    """Changes since the previous audit, limited to this app's resources (marks the records too).

    Besides resources created or deleted in Azure, reports resources that joined or left the app because the
    selection or their tags changed, against what the previous audit's app dashboard showed.
    """
    previous = audit_diff.previous_audit(audit_dir)
    if not previous:
        return None
    full = audit_diff.compare(load_resources(audit_dir), load_resources(previous), audit_dir, previous)
    mine = {r['id'].lower(): r for r in resources if not r.get('external')}
    for r, _ in full['newFindings']:
        if r['id'].lower() in mine:
            mine[r['id'].lower()]['newFindings'] = r['newFindings']
    for r in full['newResources']:
        if r['id'].lower() in mine:
            mine[r['id'].lower()]['isNew'] = True
    keep = lambda r: r['id'].lower() in mine
    changes = {**full,
               'newFindings': [(r, t) for r, t in full['newFindings'] if keep(r)],
               'resolvedFindings': [(r, t) for r, t in full['resolvedFindings'] if keep(r)],
               'newResources': [r for r in full['newResources'] if keep(r)],
               'removedResources': []}
    before = read_membership(previous)
    before = before.get('audited') or before.get('current')
    if before is None:  # the previous audit predates membership records; removed resources can't be tied to the app
        return changes
    before = {r['id'].lower(): r for r in before}
    gone = {r['id'].lower() for r in full['removedResources']}
    changes['removedResources'] = [r for rid, r in before.items() if rid in gone]
    changes['joinedApp'] = [r for rid, r in mine.items() if rid not in before and not r.get('isNew')]
    changes['leftApp'] = [r for rid, r in before.items() if rid not in mine and rid not in gone]
    for r in changes['joinedApp']:
        r['joinedApp'] = True
    return changes


def app_config_readable(audit_dir, resources):
    """False when none of the app's web or function apps had readable settings."""
    try:
        cfg = {a['id'].lower(): a for a in json.loads((Path(audit_dir) / '02-compute' / 'app-config.json').read_text())}
    except (OSError, ValueError):
        return False
    apps = [cfg[r['id'].lower()] for r in resources if r['id'].lower() in cfg]
    return any(a.get('settings') is not None for a in apps) or not apps


def databricks_gaps(audit_dir):
    """A notice naming the Databricks workspaces whose contents couldn't be read: nothing inside them (serving
    endpoints, jobs, apps) can be matched to the app."""
    try:
        workspaces = json.loads((Path(audit_dir) / '09-databricks' / 'workspace-components.json').read_text())
    except (OSError, ValueError):
        return ''
    failed = [w for w in workspaces if w.get('error')]
    if not failed:
        return ''
    reasons = sorted({workspace_error(w['error']) for w in failed})
    billing = ('Serving endpoints and jobs billed in the last 30 days are still listed, from Azure billing tags (names '
               'and cost only); idle ones, apps and settings are missing.'
               if (Path(audit_dir) / '09-databricks' / 'billing-tags.json').exists() else
               'Their serving endpoints, jobs and apps can\'t be matched to this app.')
    return (f'<div class="notice warn">Contents of {len(failed)} of {len(workspaces)} Databricks workspaces couldn\'t be read: '
            f'{html.escape(", ".join(w["workspaceName"] for w in failed))}. {html.escape(" ".join(reasons))} '
            f'{billing}</div>')


def docs_section(audit_dir, app_cfg, resources):
    """Confluence: what was scanned, the app's pages, app resources no page mentions, and pages with secret-looking text."""
    if not (app_cfg.get('confluence') or {}).get('url'):
        return ''
    esc = html.escape
    try:
        scan = json.loads((Path(audit_dir) / '12-docs' / 'confluence-scan.json').read_text())
    except (OSError, ValueError):
        return ('<div class="notice warn">Confluence is set up but hasn\'t been scanned for this audit yet; '
                'it is scanned during the next audit.</div>')
    if scan.get('error'):
        return f'<div class="notice warn">Confluence wasn\'t scanned: {esc(scan["error"])}</div>'
    # Only what went wrong is spelled out; what was read is listed page by page below.
    problems = [f"space {x['key']}: {x['error']}" for x in scan.get('spaces') or [] if x.get('error')]
    problems += [f"{x['ref'][:60]}: {x['error']}" for x in scan.get('listed') or [] if x.get('error')]
    problems += [f"child pages of {x.get('title')}: {x['childError']}" for x in scan.get('listed') or [] if x.get('childError')]
    search = scan.get('search') or {}
    if search.get('error'):
        problems.append(f"keyword search: {search['error']}")
    if search.get('capped'):
        problems.append(f"keyword search stopped at {search['pages']} pages")
    when = (scan.get('scannedAt') or '')[:16].replace('T', ' ')
    site = re.sub(r'^https?://', '', scan.get('site') or '')
    many_spaces = len({pg.get('space') for pg in scan.get('pages') or []}) > 1
    mine = {r['id'].lower() for r in resources if not r.get('external')}
    mentions = {}
    for ref in scan.get('references') or []:
        if ref['resourceId'].lower() in mine:
            mentions.setdefault(ref['pageId'], set()).add(ref['resourceId'].lower())
    link = lambda pg: f'<a href="{esc(pg["url"])}" target="_blank" rel="noopener">{esc(pg["title"])}</a>'
    documented = set().union(*mentions.values()) if mentions else set()
    secrets = [pg for pg in scan.get('pages') or [] if pg.get('secrets')]
    undocumented = sorted((r for r in resources if r['id'].lower() in mine and r['id'].lower() not in documented
                           and not r.get('parent')), key=lambda r: r['name'].lower())
    counts = {}
    for r in undocumented:
        counts[r['name']] = counts.get(r['name'], 0) + 1
    und = ''.join(f'<code>{esc(n)}{f" ×{c}" if c > 1 else ""}</code>' for n, c in list(counts.items())[:200])
    # What the docs added: confirmed app resources, resources only the docs tie to the app, outside dependencies, secrets,
    # and pages that added nothing (with why), so it's clear whether the scan was worth it.
    confirmed = [r for r in resources if any(e[0] == 'docs' for e in r.get('evidence') or []) and r.get('link') != 'Mentioned in app docs']
    added = [r for r in resources if r.get('link') == 'Mentioned in app docs']
    outside = [r for r in resources if r.get('external') and any(str(c[1]).startswith('Confluence') or 'Confluence:' in str(c[1])
                                                                for c in r.get('config') or [])]
    useful_pages = {x['pageId'] for x in (scan.get('references') or []) + (scan.get('unresolved') or [])}

    def why_empty(pg):
        chars, images = pg.get('textChars'), pg.get('images') or 0
        if chars is not None and chars < 200:
            return f'only images ({images}), which can\'t be read' if images else 'almost no text'
        return 'no resource names or Azure hostnames' + (f'; {images} images not read' if images else '')
    def page_row(pg):
        n = len(mentions.get(pg['id'], ()))
        bits = [pg.get('space') if many_spaces else '', f"updated {pg.get('updated') or '?'}",
                '' if pg.get('aboutApp') else 'not about the app']
        if pg.get('error'):
            bits.append('not read: ' + pg['error'])
        elif pg['id'] in useful_pages:
            bits.append(f'{n} app resource{"" if n == 1 else "s"}' if n else 'outside references only')
        else:
            bits.append('nothing found: ' + why_empty(pg))
        if pg.get('secrets'):
            bits.append('secret-looking text: ' + ', '.join(pg['secrets']))
        return f'<div>{link(pg)}<span>{esc(" · ".join(b for b in bits if b))}</span></div>'
    pages_sorted = sorted(scan.get('pages') or [], key=lambda pg: (pg['id'] not in useful_pages, not pg.get('aboutApp'),
                                                                   pg.get('title', '').lower()))
    rows = ''.join(page_row(pg) for pg in pages_sorted[:60])
    nums = [(len(confirmed), 'app resources confirmed'), (len(added), 'resources added by docs'),
            (len(outside), 'outside dependencies'), (len(secrets), 'pages with secret-looking text')]
    value = ''.join(f'<div><b>{n}</b><span>{esc(label)}</span></div>' for n, label in nums if n)
    return f'''<section class="panelbox" style="padding:14px 16px"><h2 class="insights-h">Confluence</h2>
  <p class="hint" style="margin:0 0 10px;color:var(--faint);font-size:12.5px">{len(scan.get("pages") or [])} pages scanned on {esc(site)} · {esc(when)} UTC</p>
  {f'<div class="notice warn" style="margin-bottom:10px">Couldn\'t read: {esc("; ".join(problems))}</div>' if problems else ''}
  <h3 class="docs-h">What the docs added</h3>{f'<div class="docs-value">{value}</div>' if value else '<p class="hint" style="margin:0">Nothing yet.</p>'}

  <h3 class="docs-h">Pages · {len(scan.get("pages") or [])}</h3>
  <div class="unres">{rows or '<p class="empty">No pages were scanned.</p>'}</div>
  {f'''<details class="docs-und"><summary><h3 class="docs-h">Not mentioned on any page · {len(undocumented)} of {len(mine)} app resources</h3></summary>
  <div class="sel-box" style="background:none;border:0;padding:6px 0"><div class="v">{und or '<p class="empty">Every app resource is mentioned somewhere.</p>'}</div></div></details>''' if documented else ''}
</section>'''


def repo_section(app_cfg, scan, resources):
    """Code repositories: what the code added, then one line per repository (read or not, files, what it gave)."""
    esc = html.escape
    if not app_cfg.get('repositories') and not scan.get('repositories'):
        return ('<div class="notice warn" style="background:var(--surface-2);color:var(--muted)">Add the app\'s code '
                'repositories under Settings to link resources referenced in code.</div>')
    if not scan.get('repositories'):
        return '<div class="notice warn">Repositories are set up but haven\'t been scanned yet; they are scanned during the next audit.</div>'
    confirmed = [r for r in resources if any(e[0] == 'code' for e in r.get('evidence') or []) and r.get('link') != 'Referenced in code']
    added = [r for r in resources if r.get('link') == 'Referenced in code']
    outside = [r for r in resources if r.get('external') and any(str(c[1]).startswith('Code:') or '; Code:' in str(c[1])
                                                                for c in r.get('config') or [])]
    secrets = scan.get('secrets') or []
    nums = [(len(confirmed), 'app resources confirmed'), (len(added), 'resources added by code'),
            (len(outside), 'outside dependencies'), (len({(x['repo'], x['path']) for x in secrets}), 'files with secret-looking text')]
    value = ''.join(f'<div><b>{n}</b><span>{esc(label)}</span></div>' for n, label in nums if n)
    value = f'<div class="docs-value">{value}</div>' if value else '<p class="hint" style="margin:0">Nothing yet.</p>'

    def repo_row(r):
        label = r['repo']
        refs = [x for x in scan.get('references') or [] if x['repo'] == label]
        unres = [x for x in scan.get('unresolved') or [] if x['repo'] == label]
        files_with_secrets = sorted({x['path'] for x in secrets if x['repo'] == label})
        if r.get('error'):
            bits = ['not read: ' + r['error']]
        else:
            bits = [f"{r.get('files', 0)} files" + (f" in {', '.join(r['paths'])}" if r.get('paths') else '')
                    + (f" at {r['commit']}" if r.get('commit') else '')]
            n = len({x['resourceId'] for x in refs})
            if n or unres:
                bits.append(f'{n} resource{"" if n == 1 else "s"} referenced' + (f', {len({x["target"] for x in unres})} outside' if unres else ''))
            elif not r.get('files'):
                bits.append('nothing found: no files' + (' in those folders' if r.get('paths') else ''))
            else:
                bits.append('nothing found: no resource names or Azure hostnames')
            if r.get('declaredTypes'):
                bits.append('declares ' + ', '.join(f"{t.split('/')[-1]} ×{c}" for t, c in list(r['declaredTypes'].items())[:6]))
            if files_with_secrets:
                bits.append('secret-looking text in ' + ', '.join(files_with_secrets[:5]) + (f' and {len(files_with_secrets) - 5} more' if len(files_with_secrets) > 5 else ''))
        return f'<div><code>{esc(label)}</code><span>{esc(" · ".join(bits))}</span></div>'
    rows = ''.join(repo_row(r) for r in scan['repositories'])
    return (f'<section class="panelbox" style="padding:14px 16px"><h2 class="insights-h">Code repositories</h2>'
            f'<h3 class="docs-h">What the code added</h3>{value}'
            f'<h3 class="docs-h">Repositories · {len(scan["repositories"])}</h3><div class="unres">{rows}</div></section>')


def access_gaps(*notices):
    """Access warnings, folded into one line that opens on click."""
    notices = [n for n in notices if n]
    if not notices:
        return ''
    word = 'gap limits' if len(notices) == 1 else 'gaps limit'
    return (f'<details class="gaps"><summary>{len(notices)} access {word} what this page can show</summary>'
            f'{"".join(notices)}</details>')


def settings_gap(audit_dir, resources):
    if app_config_readable(audit_dir, resources):
        return ''
    return ('<div class="notice warn">The app settings of its web and function apps couldn\'t be read (your account needs '
            '<code>Microsoft.Web/sites/config/list/action</code>, e.g. Website Contributor), so resources and outside '
            'dependencies they point at may be missing.</div>')


def generate_app_dashboard(audit_dir, config):
    n = names(config)
    keywords = [k for k in config.get('application', {}).get('keywords', []) if k]
    sel = app_selection(config)
    resources, scan, external, edges = app_resources(audit_dir, keywords, sel, app_tags.tag_keys(config))
    changes = app_changes(audit_dir, resources)
    record_membership(audit_dir, resources)
    notices = access_gaps(databricks_gaps(audit_dir), settings_gap(audit_dir, resources))
    nodes, graph_edges = app_map.build_graph(audit_dir, resources, edges, get_environment)
    app_map.add_cross_env_findings(resources, nodes, app_map.cross_env_links(nodes, graph_edges))
    map_html, map_data = app_map.generate_app_map(audit_dir, config, resources, edges, notices)
    graph = graph_export.build(map_data, n['subscription'], n['application'])
    linked = any(r['link'] != 'Name match only' for r in resources)
    return resource_dashboard(
        title=f"{n['application']} · {n['subscription']}",
        eyebrow=f"Application · {html.escape(n['subscription'])}",
        heading=n['application'],
        meta=audit_meta(audit_dir),
        resources=resources,
        config=config,
        active='app',
        default_group='link' if linked else 'env',
        group_options=GROUP_OPTIONS + [('link', 'How linked')],
        intro_html=(f'<section class="panelbox" style="padding:14px 16px"><h2 class="insights-h">How resources are chosen</h2>'
                    f'{app_tags.selection_html(sel, keywords)}<p class="hint" style="margin:8px 0 0;color:var(--faint);font-size:12.5px">'
                    f'Plus everything their settings, identities, network, deployments and code point at.</p></section>'
                    if app_tags.selection_configured(sel) or keywords else ''),
        extra_html=(notices
                    + docs_section(audit_dir, config.get('application', {}), resources)
                    + repo_section(config.get('application', {}), scan, resources)),
        changes=changes,
        footer=f"Generated {datetime.now():%Y-%m-%d %H:%M}. A resource is included when it matches the app's project, then "
               f"application, then extra-filter tags (its own or inherited from its resource group, parent resource or Databricks "
               f"workspace), carries an always-include tag, when its "
               f"name or resource group contains one of the app's keywords, when the app's settings, identity, network or "
               f"deployments point at it, or when the app's code references it.",
        empty_message='No resources match this application. Pick a different tag on the home page, '
                      'or set <code>application.tags</code> or <code>application.keywords</code> in config/config.json.',
    ), resources, map_html, graph



# ---- Data for the web app (web/). Same facts as the HTML sections above, without HTML. ----

def databricks_gap_text(audit_dir):
    try:
        workspaces = json.loads((Path(audit_dir) / '09-databricks' / 'workspace-components.json').read_text())
    except (OSError, ValueError):
        return None
    failed = [w for w in workspaces if w.get('error')]
    if not failed:
        return None
    reasons = sorted({workspace_error(w['error']) for w in failed})
    billing = ('Serving endpoints and jobs billed in the last 30 days are still listed, from Azure billing tags (names '
               'and cost only); idle ones, apps and settings are missing.'
               if (Path(audit_dir) / '09-databricks' / 'billing-tags.json').exists() else
               'Their serving endpoints, jobs and apps can\'t be matched to this app.')
    return (f"Contents of {len(failed)} of {len(workspaces)} Databricks workspaces couldn't be read: "
            f"{', '.join(w['workspaceName'] for w in failed)}. {' '.join(reasons)} {billing}")


def settings_gap_text(audit_dir, resources):
    if app_config_readable(audit_dir, resources):
        return None
    return ("The app settings of its web and function apps couldn't be read (your account needs "
            "`Microsoft.Web/sites/config/list/action`, e.g. Website Contributor), so resources and outside "
            "dependencies they point at may be missing.")


def docs_data(audit_dir, app_cfg, resources):
    """Confluence: what was scanned, what the docs added, the pages, and app resources no page mentions."""
    if not (app_cfg.get('confluence') or {}).get('url'):
        return None
    try:
        scan = json.loads((Path(audit_dir) / '12-docs' / 'confluence-scan.json').read_text())
    except (OSError, ValueError):
        return {'state': 'notScanned', 'message': "Confluence is set up but hasn't been scanned for this audit yet; "
                                                  "it is scanned during the next audit."}
    if scan.get('error'):
        return {'state': 'error', 'message': f"Confluence wasn't scanned: {scan['error']}"}
    problems = [f"space {x['key']}: {x['error']}" for x in scan.get('spaces') or [] if x.get('error')]
    problems += [f"{x['ref'][:60]}: {x['error']}" for x in scan.get('listed') or [] if x.get('error')]
    problems += [f"child pages of {x.get('title')}: {x['childError']}" for x in scan.get('listed') or [] if x.get('childError')]
    search = scan.get('search') or {}
    if search.get('error'):
        problems.append(f"keyword search: {search['error']}")
    if search.get('capped'):
        problems.append(f"keyword search stopped at {search['pages']} pages")
    many_spaces = len({pg.get('space') for pg in scan.get('pages') or []}) > 1
    mine = {r['id'].lower() for r in resources if not r.get('external')}
    mentions = {}
    for ref in scan.get('references') or []:
        if ref['resourceId'].lower() in mine:
            mentions.setdefault(ref['pageId'], set()).add(ref['resourceId'].lower())
    documented = set().union(*mentions.values()) if mentions else set()
    secrets = [pg for pg in scan.get('pages') or [] if pg.get('secrets')]
    undocumented = sorted((r for r in resources if r['id'].lower() in mine and r['id'].lower() not in documented
                           and not r.get('parent')), key=lambda r: r['name'].lower())
    counts = {}
    for r in undocumented:
        counts[r['name']] = counts.get(r['name'], 0) + 1
    confirmed = [r for r in resources if any(e[0] == 'docs' for e in r.get('evidence') or []) and r.get('link') != 'Mentioned in app docs']
    added = [r for r in resources if r.get('link') == 'Mentioned in app docs']
    outside = [r for r in resources if r.get('external') and any(str(c[1]).startswith('Confluence') or 'Confluence:' in str(c[1])
                                                                for c in r.get('config') or [])]
    useful_pages = {x['pageId'] for x in (scan.get('references') or []) + (scan.get('unresolved') or [])}

    def why_empty(pg):
        chars, images = pg.get('textChars'), pg.get('images') or 0
        if chars is not None and chars < 200:
            return f"only images ({images}), which can't be read" if images else 'almost no text'
        return 'no resource names or Azure hostnames' + (f'; {images} images not read' if images else '')

    def page_row(pg):
        n = len(mentions.get(pg['id'], ()))
        bits = [pg.get('space') if many_spaces else '', f"updated {pg.get('updated') or '?'}",
                '' if pg.get('aboutApp') else 'not about the app']
        if pg.get('error'):
            bits.append('not read: ' + pg['error'])
        elif pg['id'] in useful_pages:
            bits.append(f'{n} app resource{"" if n == 1 else "s"}' if n else 'outside references only')
        else:
            bits.append('nothing found: ' + why_empty(pg))
        if pg.get('secrets'):
            bits.append('secret-looking text: ' + ', '.join(pg['secrets']))
        return {'title': pg.get('title', ''), 'url': pg.get('url'), 'detail': ' · '.join(b for b in bits if b)}

    pages_sorted = sorted(scan.get('pages') or [], key=lambda pg: (pg['id'] not in useful_pages, not pg.get('aboutApp'),
                                                                   pg.get('title', '').lower()))
    return {'state': 'scanned', 'site': re.sub(r'^https?://', '', scan.get('site') or ''),
            'scannedAt': (scan.get('scannedAt') or '')[:16], 'pageCount': len(scan.get('pages') or []),
            'problems': problems,
            'added': [{'count': n, 'label': label} for n, label in (
                (len(confirmed), 'app resources confirmed'), (len(added), 'resources added by docs'),
                (len(outside), 'outside dependencies'), (len(secrets), 'pages with secret-looking text')) if n],
            'pages': [page_row(pg) for pg in pages_sorted[:60]],
            'undocumented': ({'count': len(undocumented), 'of': len(mine),
                              'names': [{'name': n, 'times': c} for n, c in list(counts.items())[:200]]}
                             if documented else None)}


def repos_data(app_cfg, scan, resources):
    """Code repositories: what the code added, then one entry per repository."""
    if not app_cfg.get('repositories') and not scan.get('repositories'):
        return {'state': 'none', 'message': "Add the app's code repositories under Settings to link resources referenced in code."}
    if not scan.get('repositories'):
        return {'state': 'notScanned', 'message': "Repositories are set up but haven't been scanned yet; "
                                                  "they are scanned during the next audit."}
    confirmed = [r for r in resources if any(e[0] == 'code' for e in r.get('evidence') or []) and r.get('link') != 'Referenced in code']
    added = [r for r in resources if r.get('link') == 'Referenced in code']
    outside = [r for r in resources if r.get('external') and any(str(c[1]).startswith('Code:') or '; Code:' in str(c[1])
                                                                for c in r.get('config') or [])]
    secrets = scan.get('secrets') or []

    def repo_row(r):
        label = r['repo']
        refs = [x for x in scan.get('references') or [] if x['repo'] == label]
        unres = [x for x in scan.get('unresolved') or [] if x['repo'] == label]
        files_with_secrets = sorted({x['path'] for x in secrets if x['repo'] == label})
        if r.get('error'):
            bits = ['not read: ' + r['error']]
        else:
            bits = [f"{r.get('files', 0)} files" + (f" in {', '.join(r['paths'])}" if r.get('paths') else '')
                    + (f" at {r['commit']}" if r.get('commit') else '')]
            n = len({x['resourceId'] for x in refs})
            if n or unres:
                bits.append(f'{n} resource{"" if n == 1 else "s"} referenced' + (f', {len({x["target"] for x in unres})} outside' if unres else ''))
            elif not r.get('files'):
                bits.append('nothing found: no files' + (' in those folders' if r.get('paths') else ''))
            else:
                bits.append('nothing found: no resource names or Azure hostnames')
            if r.get('declaredTypes'):
                bits.append('declares ' + ', '.join(f"{t.split('/')[-1]} ×{c}" for t, c in list(r['declaredTypes'].items())[:6]))
            if files_with_secrets:
                bits.append('secret-looking text in ' + ', '.join(files_with_secrets[:5])
                            + (f' and {len(files_with_secrets) - 5} more' if len(files_with_secrets) > 5 else ''))
        return {'repo': label, 'detail': ' · '.join(bits)}

    return {'state': 'scanned',
            'added': [{'count': n, 'label': label} for n, label in (
                (len(confirmed), 'app resources confirmed'), (len(added), 'resources added by code'),
                (len(outside), 'outside dependencies'),
                (len({(x['repo'], x['path']) for x in secrets}), 'files with secret-looking text')) if n],
            'repositories': [repo_row(r) for r in scan['repositories']]}


def app_dashboard_data(audit_dir, config):
    """The Application page and its app map as data for the web app. Returns (data, resources, graph)."""
    keywords = [k for k in config.get('application', {}).get('keywords', []) if k]
    sel = app_selection(config)
    resources, scan, external, edges = app_resources(audit_dir, keywords, sel, app_tags.tag_keys(config))
    changes = app_changes(audit_dir, resources)
    record_membership(audit_dir, resources)
    nodes, graph_edges = app_map.build_graph(audit_dir, resources, edges, get_environment)
    app_map.add_cross_env_findings(resources, nodes, app_map.cross_env_links(nodes, graph_edges))
    map_data = app_map.map_data(audit_dir, resources, edges)
    n = names(config)
    graph = graph_export.build(map_data, n['subscription'], n['application'])
    linked = any(r['link'] != 'Name match only' for r in resources)
    notices = [t for t in (databricks_gap_text(audit_dir), settings_gap_text(audit_dir, resources)) if t]
    app_cfg = config.get('application', {})
    data = dd.page('app', header=dd.header(config, n['application'], 'app'), audit=dd.audit_info(Path(audit_dir)),
                   changes=dd.changes_data(changes), selection=dd.selection_data(sel, keywords), accessGaps=notices,
                   docs=docs_data(audit_dir, app_cfg, resources), repos=repos_data(app_cfg, scan, resources),
                   list=dd.resource_list(resources, default_group='link' if linked else 'env',
                                         group_options=GROUP_OPTIONS + [('link', 'How linked')],
                                         has_previous=bool(changes)),
                   map=map_data)
    return data, resources, graph

APP_DATA = 'app-data.json'
APP_FILES = ['app-dashboard.html', 'app-map.html', APP_DATA, *graph_export.EXPORT_FILES]


def write_app_files(audit_dir, app_html, map_html, graph):
    """The app dashboard, the app map and the graph exports, side by side in the audit folder."""
    audit_dir = Path(audit_dir)
    (audit_dir / 'app-dashboard.html').write_text(app_html)
    (audit_dir / 'app-map.html').write_text(map_html)
    for name, text in graph_export.render_all(graph).items():
        (audit_dir / name).write_text(text, encoding='utf-8')


def write_app_data(audit_dir, config):
    """The Application page's data for the web app (app-data.json)."""
    data, _, _ = app_dashboard_data(audit_dir, config)
    (Path(audit_dir) / APP_DATA).write_text(dd.dumps(data), encoding='utf-8')


def remove_app_files(audit_dir):
    for name in APP_FILES:
        (Path(audit_dir) / name).unlink(missing_ok=True)


def main():
    audit_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else find_latest_audit()
    if not audit_dir or not audit_dir.is_dir():
        print("No audit directory found. Run ./quick-audit.sh or pass a directory.")
        sys.exit(1)

    config = settings_for_audit(audit_dir, load_config())
    record_settings(audit_dir, config)
    output_file = Path(audit_dir) / 'app-dashboard.html'
    if not app_configured(config):
        remove_app_files(audit_dir)
        print("No application selected (no application.tags, keywords or repositories); skipping the app dashboard.")
        return
    print("📊 Generating application dashboard")
    print(f"   Application: {names(config)['application']}")
    print(f"   Audit directory: {audit_dir}")

    html_content, resources, map_html, graph = generate_app_dashboard(audit_dir, config)
    write_app_files(audit_dir, html_content, map_html, graph)
    write_app_data(audit_dir, config)

    print(f"\n✅ Application dashboard created: {output_file} ({len(resources)} resources)")
    print(f"   open {output_file}")
    print(f"   App graph for other tools: {', '.join(graph_export.EXPORT_FILES)}")


if __name__ == '__main__':
    main()
