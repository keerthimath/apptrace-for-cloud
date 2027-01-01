#!/usr/bin/env python3
"""
Application dashboard data

Writes app-data.json into an audit directory: the resources that belong to the application in config/config.json,
each with the evidence that links it (app settings, managed identity roles, network, deployments, code references
or a keyword match; see app_links.py), and the app map (app_map.py). Also writes the app graph exports
(graph_export.py). The web app (web/, served at /ui/app and /ui/map) shows it.

Usage: python3 src/generate-app-dashboard-generic.py [audit_dir]
"""

import json
import re
import sys
from pathlib import Path

import app_links
import app_map
import graph_export
import dashboard_data as dd
import audit_diff
import app_tags
from dashboard_ui import (record_settings, settings_for_audit, GROUP_OPTIONS, app_configured, app_selection,
                          find_latest_audit, load_config, names)
from resource_details import get_environment, load_json, load_resources, workspace_error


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
    if any(a.get('settingsOff') for a in load_json(Path(audit_dir) / '02-compute' / 'app-config.json') or []):
        return ("App settings weren't read, because they were turned off for this audit. Resources and outside "
                "dependencies that only appear there are missing, and so is the check for secrets in them.")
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
OLD_PAGES = ['app-dashboard.html', 'app-map.html']  # HTML pages of versions before 0.2
APP_FILES = [APP_DATA, *graph_export.EXPORT_FILES, *OLD_PAGES]


def write_app_files(audit_dir, config):
    """app-data.json (the Application page and app map for the web app) and the app graph exports.
    Returns the app's resources."""
    audit_dir = Path(audit_dir)
    data, resources, graph = app_dashboard_data(audit_dir, config)
    (audit_dir / APP_DATA).write_text(dd.dumps(data), encoding='utf-8')
    for name, text in graph_export.render_all(graph).items():
        (audit_dir / name).write_text(text, encoding='utf-8')
    for name in OLD_PAGES:
        (audit_dir / name).unlink(missing_ok=True)
    return resources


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
    if not app_configured(config):
        remove_app_files(audit_dir)
        print("No application selected (no application.tags, keywords or repositories); skipping the app dashboard.")
        return
    print("📊 Building the application dashboard and app map")
    print(f"   Application: {names(config)['application']}")
    print(f"   Audit directory: {audit_dir}")
    resources = write_app_files(audit_dir, config)
    print(f"\n✅ Application data written: {Path(audit_dir) / APP_DATA} ({len(resources)} resources)")
    print(f"   App graph for other tools: {', '.join(graph_export.EXPORT_FILES)}")
    print("   Open it with ./start-dashboard.sh (http://localhost:8000/ui/app)")


if __name__ == '__main__':
    main()
