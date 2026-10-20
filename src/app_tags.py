#!/usr/bin/env python3
"""
Which resources belong to an application, by tags.

Teams tag the same thing different ways, so an application is described by
rules, any of which can match:

    "application": {
      "match": [
        {"project": "Devops", "application": ["finops", "toolkit"]},   # project, and any of the applications
        {"project": "finops", "application": "toolkit"},
        {"tag": {"key": "ftk-tool", "value": "FinOps hubs"}}
      ],
      "tagKeys": {                                           # optional; these are the defaults
        "application": ["application", "app", "x_application", "service", "services"],
        "project": ["project", "x_project", "workload", "product", "team", "system", "systems"],
        "parent": ["cm-resource-parent"]
      }
    }

- "project" and "application" take one value or a list (any of them matches),
  and match any of their tag keys, so project=Devops
  matches a resource tagged x_project=devops or workload=DevOps.
- Values are compared loosely: case, spaces, hyphens and underscores are
  ignored ("FinOps hubs" == "finops-hubs").
- A resource's effective tags include tags it inherits: from its resource
  group, from the resource named in a parent tag, and, for Databricks
  components, from their workspace. The resource's own tags win.
- Parent tags are found automatically: any tag whose value is an Azure
  resource ID (e.g. cm-resource-parent, set by Cost Management and the FinOps
  toolkit) points at a parent. tagKeys.parent adds more keys by name.
"""

import re

DEFAULT_KEYS = {
    'application': ['application', 'app', 'x_application', 'service', 'services'],
    'project': ['project', 'x_project', 'workload', 'product', 'team', 'system', 'systems'],
    'parent': ['cm-resource-parent'],
}
# Tag keys that describe ownership or environment, not an application; left out of suggestions.
GENERIC_KEYS = re.compile(r'^(env|environment|owner|cost.?cent(er|re)|created.?by|creator|managed.?by|department|contact|'
                          r'email|region|version|hidden-.*|databricks-?environment|clusterid|clustername|vendor|'
                          r'terraform-managed|iac-.*|ftk-version|cm-resource-parent|publisher|provider|template|'
                          r'.*-instance-name|management_service)$', re.I)


RESOURCE_ID_VALUE = re.compile(r'^/subscriptions/[^/]+/resourcegroups/[^/]+/providers/', re.I)


def detect_parent_keys(resources):
    """{tag key: resources using it} for tags whose value is an Azure resource ID."""
    from collections import Counter
    found = Counter()
    for r in resources:
        for k, v in (r.get('tags') or {}).items():
            if isinstance(v, str) and RESOURCE_ID_VALUE.match(v.strip()) and not k.lower().startswith('hidden-'):
                found[k.lower()] += 1
    return dict(found)


PARENT_TYPE_NAMES = {'microsoft.cloud/hubs': 'FinOps hub'}


def parent_label(resource_id):
    """'Part of FinOps hub contoso-hub' for a parent resource ID."""
    parts = resource_id.strip('/').split('/')
    rtype = '/'.join(parts[5:7]).lower() if len(parts) >= 8 else ''
    kind = PARENT_TYPE_NAMES.get(rtype) or (rtype.split('/')[-1] if rtype else 'resource')
    return f'Part of {kind} {parts[-1]}'


def norm(value):
    """Loose comparison key: case, spaces, hyphens and underscores don't matter."""
    return re.sub(r'[\s_\-.]+', '', str(value or '')).lower()


def tag_keys(config):
    configured = (config.get('application') or {}).get('tagKeys') or {}
    return {dim: [k.lower() for k in (configured.get(dim) or DEFAULT_KEYS[dim])] for dim in DEFAULT_KEYS}


def rules(config):
    """The application's match rules, including the older single-tag form (application.tags)."""
    app = config.get('application') or {}
    out = []
    for r in app.get('match') or []:
        if not isinstance(r, dict):
            continue
        rule = {}
        for dim in ('project', 'application'):
            raw = r.get(dim)
            values = raw if isinstance(raw, list) else [raw]
            values = list(dict.fromkeys(str(v).strip() for v in values if str(v or '').strip()))[:50]
            if len(values) == 1:
                rule[dim] = values[0]
            elif values:
                rule[dim] = values
        t = r.get('tag') or {}
        if isinstance(t, dict) and str(t.get('key') or '').strip() and str(t.get('value') or '').strip():
            rule['tag'] = {'key': str(t['key']).strip(), 'value': str(t['value']).strip()}
        if rule:
            out.append(rule)
    for t in app.get('tags') or []:  # older config: one exact tag
        if isinstance(t, dict) and t.get('key') and t.get('value'):
            out.append({'tag': {'key': str(t['key']), 'value': str(t['value'])}})
    return out


def as_list(value):
    return value if isinstance(value, list) else [value] if value else []


def selection(config):
    """The app as the settings form shows it: projects, applications and custom tags (any of which includes a resource)."""
    projects, applications, custom = [], [], []
    keys = tag_keys(config)
    for r in rules(config):
        projects += as_list(r.get('project'))
        applications += as_list(r.get('application'))
        t = r.get('tag')
        if t and t['key'].lower() in keys['application']:   # e.g. an older application=x single-tag setting
            applications.append(t['value'])
        elif t and t['key'].lower() in keys['project']:
            projects.append(t['value'])
        elif t:
            custom.append(t)
    dedupe = lambda xs: list({norm(x): x for x in xs}.values())
    return {'projects': dedupe(projects), 'applications': dedupe(applications),
            'tags': list({(norm(t['key']), norm(t['value'])): t for t in custom}.values())}


def selection_to_rules(sel):
    """Inverse of selection(): one rule per part, so any of them includes a resource."""
    out = []
    if sel.get('projects'):
        out.append({'project': sel['projects']})
    if sel.get('applications'):
        out.append({'application': sel['applications']})
    out += [{'tag': t} for t in sel.get('tags') or []]
    return out


def describe_rule(rule):
    parts = [f"{dim} = {' or '.join(as_list(rule[dim]))}" for dim in ('project', 'application') if rule.get(dim)]
    if rule.get('tag'):
        parts.append(f"{rule['tag']['key']} = {rule['tag']['value']}")
    return ' and '.join(parts)


class TagIndex:
    """Effective (own + inherited) tags for every resource."""

    def __init__(self, resources, resource_groups, keys, parents=None):
        """resources: dicts with id, resourceGroup and tags (and optional 'parentId' for Databricks components).
        resource_groups: dicts with name and tags."""
        self.detected_parents = detect_parent_keys(resources)
        keys = {**keys, 'parent': sorted(set(keys['parent']) | set(self.detected_parents))}
        self.keys = keys
        self.own = {r['id'].lower(): {str(k): str(v) for k, v in (r.get('tags') or {}).items() if v not in (None, '')}
                    for r in resources if r.get('id')}
        self.rg_of = {r['id'].lower(): (r.get('resourceGroup') or '').lower() for r in resources if r.get('id')}
        self.rg_tags = {g['name'].lower(): {str(k): str(v) for k, v in (g.get('tags') or {}).items() if v not in (None, '')}
                        for g in resource_groups if g.get('name')}
        self.rg_names = {g['name'].lower(): g['name'] for g in resource_groups if g.get('name')}
        self.parent_of = {}
        for r in resources:
            rid = r['id'].lower() if r.get('id') else None
            if not rid:
                continue
            if r.get('parentId'):
                self.parent_of[rid] = r['parentId'].lower()
                continue
            for k, v in (r.get('tags') or {}).items():
                if k.lower() in keys['parent'] and isinstance(v, str) and v.lower().startswith('/subscriptions/'):
                    self.parent_of[rid] = v.lower().rstrip('/')
                    break
        self.names = {r['id'].lower(): r.get('name') or r['id'].rsplit('/', 1)[-1] for r in resources if r.get('id')}
        self._cache = {}

    def effective(self, rid):
        """{key: (value, source)} where source is None for own tags, else a description of where it came from."""
        rid = rid.lower()
        if rid in self._cache:
            return self._cache[rid]
        self._cache[rid] = {}  # guards against parent cycles
        tags = {}
        rg = self.rg_of.get(rid)
        for k, v in self.rg_tags.get(rg, {}).items():
            tags[k.lower()] = (k, v, f"resource group {self.rg_names.get(rg, rg)}")
        parent = self.parent_of.get(rid)
        if parent:
            label = f"parent {self.names.get(parent, parent.rsplit('/', 1)[-1])}"
            for k, (orig, v, _src) in self.effective(parent).items():
                tags[k] = (orig, v, label)
        for k, v in self.own.get(rid, {}).items():
            tags[k.lower()] = (k, v, None)
        self._cache[rid] = tags
        return tags

    def values(self, rid, dim):
        """[(key, value, source)] for every tag of a dimension (project/application) on a resource."""
        return [(orig, v, src) for k, (orig, v, src) in self.effective(rid).items() if k in self.keys[dim]]

    def match(self, rid, rule):
        """Evidence text if the resource matches the rule, else None."""
        eff = self.effective(rid)
        hits = []
        for dim in ('project', 'application'):
            if rule.get(dim):
                want = {norm(x) for x in as_list(rule[dim])}
                found = [(orig, v, src) for orig, v, src in self.values(rid, dim) if norm(v) in want]
                if not found:
                    return None
                hits.append(found[0])
        if rule.get('tag'):
            k = rule['tag']['key'].lower()
            if k not in eff or norm(eff[k][1]) != norm(rule['tag']['value']):
                return None
            hits.append(eff[k])
        parts = [f"{orig}={v}" + (f" (from {src})" if src else '') for orig, v, src in hits]
        return 'Tagged ' + ', '.join(parts)


def catalog(index, rids):
    """What the settings form offers: project and application values, other tags, and suggested rules."""
    from collections import Counter
    proj, app, pairs, other, every, labels = Counter(), Counter(), Counter(), {}, Counter(), {}
    show = {}  # normalized -> most common spelling

    def seen(v):
        n = norm(v)
        show.setdefault(n, Counter())[v] += 1
        return n

    for rid in rids:
        p = {seen(v) for _, v, _ in index.values(rid, 'project')}
        a = {seen(v) for _, v, _ in index.values(rid, 'application')}
        proj.update(p)
        app.update(a)
        pairs.update((x, y) for x in p for y in a)
        for k, (orig, v, src) in index.effective(rid).items():
            if k in index.keys['parent'] and src is None and RESOURCE_ID_VALUE.match(str(v)):
                every[(orig.strip(), str(v))] += 1          # resources pointing at the same parent form a group
                labels[(orig.strip(), str(v))] = parent_label(str(v))
            elif not (k in index.keys['project'] or k in index.keys['application'] or k in index.keys['parent']
                      or k.startswith('hidden-') or len(str(v)) > 120):
                every[(orig.strip(), str(v))] += 1
            if k in index.keys['project'] or k in index.keys['application'] or k in index.keys['parent'] or GENERIC_KEYS.match(k.strip()):
                continue
            entry = other.setdefault(orig, Counter())
            entry[v] += 1
    label = lambda n: show[n].most_common(1)[0][0]
    project_apps = {}
    for (p, a), n in pairs.items():
        project_apps.setdefault(label(p), []).append((label(a), n))
    project_apps = {p: [a for a, _ in sorted(v, key=lambda x: -x[1])] for p, v in project_apps.items()}
    # Every other tag for "custom tags to include": app-specific ones first, generic ones (env, owner…) after.
    other_tags = sorted(({'key': k, 'value': v, 'count': n, 'generic': bool(GENERIC_KEYS.match(k)) and (k, v) not in labels,
                          **({'label': labels[(k, v)]} if (k, v) in labels else {})}
                         for (k, v), n in every.items()),
                        key=lambda t: ('label' not in t, t['generic'], -t['count'], t['key'].lower(), t['value'].lower()))[:500]
    other_keys = sorted(({'key': k, 'count': sum(c.values()), 'values': [{'value': v, 'count': n} for v, n in c.most_common(50)]}
                         for k, c in other.items()), key=lambda e: -e['count'])[:40]
    suggestions = [{'project': label(p), 'application': label(a), 'count': n} for (p, a), n in pairs.most_common(6)]
    paired_apps = {a for (_, a) in pairs}
    suggestions += [{'application': label(a), 'count': n} for a, n in app.most_common(8) if a not in paired_apps][:4]
    suggestions += [{'tag': {'key': e['key'], 'value': e['values'][0]['value']}, 'count': e['values'][0]['count']}
                    for e in other_keys if len(e['values']) <= 5][:4]
    return {
        'projects': [{'value': label(n), 'count': c} for n, c in proj.most_common()],
        'applications': [{'value': label(n), 'count': c} for n, c in app.most_common()],
        'otherKeys': other_keys,
        'otherTags': other_tags,
        'projectApps': project_apps,
        'suggestions': suggestions,
        'keys': index.keys,
        'parentKeys': [{'key': k, 'count': n} for k, n in sorted(index.detected_parents.items(), key=lambda x: -x[1])],
    }


# ---------------------------------------------------------------- levelled selection
#
# What the settings form saves (application.select). A resource is in the app when it matches
#   project level  (any selected project, or any tag with role "project")
#   AND application level (any selected application, or any tag with role "application")
#   AND extra filters (any tag with role "extra")
# where an empty level doesn't restrict, OR it carries a tag with role "include" (always included).

ROLES = ('project', 'application', 'extra', 'include')


def default_role(key):
    """A sensible level for a custom tag, from its key name."""
    k = key.lower()
    if re.search(r'project|workload|product|team|system', k):
        return 'project'
    if re.search(r'repo|app|service', k):
        return 'application'
    if k in DEFAULT_KEYS['parent'] or 'parent' in k:
        return 'include'
    return 'extra'


def normalize_selection(sel):
    """Clean a selection from a request or config: {'projects', 'applications', 'tags': [{key, value, role}]}."""
    sel = sel if isinstance(sel, dict) else {}
    clean = lambda xs: list({norm(x): str(x).strip() for x in (xs if isinstance(xs, list) else []) if str(x or '').strip()}.values())[:200]
    tags = {}
    for t in sel.get('tags') if isinstance(sel.get('tags'), list) else []:
        if isinstance(t, dict) and str(t.get('key') or '').strip() and str(t.get('value') or '').strip():
            key, value = str(t['key']).strip(), str(t['value']).strip()
            role = t.get('role') if t.get('role') in ROLES else default_role(key)
            tags[(norm(key), norm(value))] = {'key': key, 'value': value, 'role': role}
    return {'projects': clean(sel.get('projects')), 'applications': clean(sel.get('applications')), 'tags': list(tags.values())[:200]}


def selection(config):
    """The app's levelled selection: application.select, or converted from older match rules / single tags."""
    app = config.get('application') or {}
    if isinstance(app.get('select'), dict):
        return normalize_selection(app['select'])
    keys = tag_keys(config)
    projects, applications, custom = [], [], []
    for r in rules(config):
        projects += as_list(r.get('project'))
        applications += as_list(r.get('application'))
        t = r.get('tag')
        if t and t['key'].lower() in keys['application']:
            applications.append(t['value'])
        elif t and t['key'].lower() in keys['project']:
            projects.append(t['value'])
        elif t:
            custom.append({**t, 'role': default_role(t['key'])})
    return normalize_selection({'projects': projects, 'applications': applications, 'tags': custom})


def selection_configured(sel):
    return bool(sel['projects'] or sel['applications'] or sel['tags'])


def _tag_hit(index, rid, tag):
    eff = index.effective(rid).get(tag['key'].lower())
    return eff if eff and norm(eff[1]) == norm(tag['value']) else None


def _fmt(hit):
    orig, v, src = hit
    return f"{orig}={v}" + (f" (from {src})" if src else '')


def match_selection(index, rid, sel):
    """Evidence text if the resource belongs to the app, else None."""
    for t in sel['tags']:
        if t['role'] == 'include':
            hit = _tag_hit(index, rid, t)
            if hit:
                return f'Always included: {_fmt(hit)}'
    parts, constrained = [], False
    for level in ('project', 'application'):
        values = sel[level + 's']
        tags = [t for t in sel['tags'] if t['role'] == level]
        if not values and not tags:
            continue
        constrained = True
        want = {norm(v) for v in values}
        hit = next((h for h in index.values(rid, level) if norm(h[1]) in want), None)
        hit = hit or next((h for h in (_tag_hit(index, rid, t) for t in tags) if h), None)
        if not hit:
            return None
        parts.append(f"{level.capitalize()} {_fmt(hit)}")
    extra = [t for t in sel['tags'] if t['role'] == 'extra']
    if extra:
        constrained = True
        hit = next((h for h in (_tag_hit(index, rid, t) for t in extra) if h), None)
        if not hit:
            return None
        parts.append(f"Filter {_fmt(hit)}")
    return ('Tagged: ' + ' · '.join(parts)) if constrained else None


def describe_selection(sel):
    """'project retail or commerce → application orders or checkout → any of env=prod; always: …'"""
    def level(name):
        vals = sel[name + 's'] + [f"{t['key']}={t['value']}" for t in sel['tags'] if t['role'] == name]
        return f"{name} {' or '.join(vals)}" if vals else None
    steps = [x for x in (level('project'), level('application')) if x]
    extra = [f"{t['key']}={t['value']}" for t in sel['tags'] if t['role'] == 'extra']
    if extra:
        steps.append('any of ' + ', '.join(extra))
    always = [f"{t['key']}={t['value']}" for t in sel['tags'] if t['role'] == 'include']
    text = ' → '.join(steps)
    if always:
        text += ('; ' if text else '') + 'always: ' + ', '.join(always)
    return text


def selection_steps(sel, keywords=()):
    """[(label, [values])] describing the selection step by step, for display."""
    steps = []
    for n, level, label in ((1, 'project', 'Project is one of'), (2, 'application', 'Application is one of')):
        vals = sel[level + 's'] + [f"{t['key']} = {t['value']}" for t in sel['tags'] if t['role'] == level]
        if vals:
            steps.append((('AND ' if steps else '') + f'Step {n} · {label}', vals))
    extra = [f"{t['key']} = {t['value']}" for t in sel['tags'] if t['role'] == 'extra']
    if extra:
        steps.append((('AND ' if steps else '') + f'Step 3 · Also has one of', extra))
    always = [f"{t['key']} = {t['value']}" for t in sel['tags'] if t['role'] == 'include']
    if always:
        steps.append(('Always included (any of)', always))
    kws = [k for k in keywords if k]
    if kws:
        steps.append(('Also added by name (keywords, any of)', kws))
    return steps


def selection_html(sel, keywords=()):
    """The selection as boxes: the tag levels joined by AND (each box is any-of), then what is added on top."""
    import html
    esc = html.escape
    tag = lambda t: f"{t['key']} = {t['value']}"
    box = lambda title, vals: (f'<div class="sel-box"><div class="h">{esc(title)}<small>any of</small></div>'
                               f'<div class="v">{"".join(f"<code>{esc(v)}</code>" for v in vals)}</div></div>')
    levels = [('Project', sel['projects'] + [tag(t) for t in sel['tags'] if t['role'] == 'project']),
              ('Application', sel['applications'] + [tag(t) for t in sel['tags'] if t['role'] == 'application']),
              ('Also tagged', [tag(t) for t in sel['tags'] if t['role'] == 'extra'])]
    chain = [box(title, vals) for title, vals in levels if vals]
    plus = [box(title, vals) for title, vals in (
        ('Always included', [tag(t) for t in sel['tags'] if t['role'] == 'include']),
        ('Name contains', [k for k in keywords if k])) if vals]
    parts = []
    if chain:
        caption = 'Tagged resources: must match every box' if len(chain) > 1 else 'Tagged resources'
        parts.append(f'<div class="sel-part"><div class="sel-cap">{caption}</div>'
                     f'<div class="sel-row">{'<span class="sel-and">AND</span>'.join(chain)}</div></div>')
    if plus:
        parts.append(f'<div class="sel-part sel-plus"><div class="sel-cap">{"Plus" if chain else "Resources"}</div>'
                     f'<div class="sel-row">{"".join(plus)}</div></div>')
    return f'<div class="sel-flow">{"".join(parts)}</div>' if parts else ''
