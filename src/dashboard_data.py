"""Dashboard data for the web app: the same facts the pages show, as plain JSON-ready values.

The React app in web/ renders these. Text never carries HTML; a span in `backticks` is shown as code.
"""

import json
from datetime import datetime

from dashboard_ui import audit_time, names

DATA_VERSION = 1


def jsonable(value):
    """Tuples to lists, sets to sorted lists, datetimes to ISO text, recursively."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(jsonable(v) for v in value)
    if isinstance(value, datetime):
        return value.isoformat(timespec='seconds')
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def dumps(data):
    return json.dumps(jsonable(data), separators=(',', ':'), ensure_ascii=False)


def audit_info(audit_dir):
    when = audit_time(audit_dir)
    return {'folder': audit_dir.name if hasattr(audit_dir, 'name') else str(audit_dir).rsplit('/', 1)[-1],
            'auditedAt': when.isoformat(timespec='minutes') if when else None}


def posture_info(audit_dir):
    from resource_details import posture
    _, p = posture(audit_dir)
    return {'secureScore': p['secureScore'], 'policyResources': p['policyResources']}


def header(config, heading, kind):
    n = names(config)
    return {'kind': kind, 'organization': n['organization'], 'subscription': n['subscription'],
            'application': n['application'], 'heading': heading}


def changes_data(changes):
    """The 'Since the last audit' panel: one group per kind of change, each a list of short texts."""
    if not changes:
        return None
    res = lambda r: f"{r['name']} ({r['type'].split('/')[-1]})"
    groups = [('add', 'new findings', [f"{r['name']}: {t}" for r, t in changes['newFindings']]),
              ('fix', 'resolved findings', [f"{r['name']}: {t}" for r, t in changes['resolvedFindings']]),
              ('res', 'new resources', [res(r) for r in changes['newResources']]),
              ('res', 'removed resources', [res(r) for r in changes['removedResources']])]
    if 'joinedApp' in changes:
        groups += [('res', 'joined the app', [res(r) for r in changes['joinedApp']]),
                   ('res', 'left the app', [res(r) for r in changes['leftApp']])]
    when = changes.get('previousTime')
    return {'previous': changes['previous'], 'previousTime': when.isoformat(timespec='minutes') if when else None,
            'groups': [{'kind': k, 'label': label, 'items': items} for k, label, items in groups]}


def selection_data(sel, keywords=()):
    """How the app's resources are chosen: tag levels joined by AND (each any-of), then what is added on top."""
    tag = lambda t: f"{t['key']} = {t['value']}"
    levels = [('Project', sel['projects'] + [tag(t) for t in sel['tags'] if t['role'] == 'project']),
              ('Application', sel['applications'] + [tag(t) for t in sel['tags'] if t['role'] == 'application']),
              ('Also tagged', [tag(t) for t in sel['tags'] if t['role'] == 'extra'])]
    plus = [('Always included', [tag(t) for t in sel['tags'] if t['role'] == 'include']),
            ('Name contains', [k for k in keywords if k])]
    chain = [{'title': t, 'values': v} for t, v in levels if v]
    plus = [{'title': t, 'values': v} for t, v in plus if v]
    return {'chain': chain, 'plus': plus} if chain or plus else None


def resource_list(resources, *, default_group, group_options, default_collapsed=('Databricks jobs',), has_previous=False):
    from resource_details import BENCHMARK, benchmark_catalog
    return {'resources': resources, 'defaultGroup': default_group,
            'groupOptions': [{'key': k, 'label': label} for k, label in group_options],
            'defaultCollapsed': list(default_collapsed or []), 'hasPrevious': has_previous,
            'benchmark': BENCHMARK, 'benchmarkUrls': benchmark_catalog()}


def page(kind, **parts):
    return {'version': DATA_VERSION, 'kind': kind, 'generated': datetime.now().isoformat(timespec='seconds'), **parts}
