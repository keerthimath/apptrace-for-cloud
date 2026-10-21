#!/usr/bin/env python3
"""
Compare an audit with the previous finished audit of the same subscription.

Reports new and removed resources, and findings that appeared or were resolved.
Only data both audits collected is compared, so a check added to the auditor
between the two runs doesn't show up as hundreds of "new" findings.
"""

from pathlib import Path

from dashboard_ui import AUDIT_DIR_PATTERN, audit_time


def audit_subscription(audit_dir):
    """The subscription an audit was run against, from its summary file."""
    try:
        for line in (Path(audit_dir) / '10-reports' / 'AUDIT_SUMMARY.txt').read_text(errors='ignore').splitlines():
            if line.startswith('Subscription:') and line.split(':', 1)[1].strip():
                return line.split(':', 1)[1].strip()
    except OSError:
        pass
    return None


def previous_audit(audit_dir):
    """The newest finished audit of the same subscription that ran before this one, or None."""
    audit_dir = Path(audit_dir)
    sub = audit_subscription(audit_dir)
    earlier = [d for d in audit_dir.parent.iterdir()
               if d.is_dir() and AUDIT_DIR_PATTERN.match(d.name) and d.name < audit_dir.name
               and not (d / '.in-progress').exists() and audit_subscription(d) == sub
               and (d / '01-overview' / 'all-resources.json').exists()]
    return max(earlier, key=lambda d: d.name, default=None)


# Data sources a finding or resource depends on; compared only when both audits have them.
SOURCES = {
    'databricks': '09-databricks/workspace-components.json',
    'defender': '07-monitoring/defender.json',
    'policy': '07-monitoring/policy.json',
    'graph': '01-overview/resource-graph.json',
    'appconfig': '02-compute/app-config.json',
    'dbxbilling': '09-databricks/billing-tags.json',
    'children': '01-overview/child-resources.json',
}


def _has(audit_dir, source):
    return (Path(audit_dir) / SOURCES[source]).exists()


def _comparable(curr_dir, prev_dir):
    """Which sources both audits collected."""
    return {s for s in SOURCES if _has(curr_dir, s) and _has(prev_dir, s)}


def _finding_source(text):
    if text.startswith('Defender: '):
        return 'defender'
    if text.startswith('Policy: '):
        return 'policy'
    return None


def compare(curr_records, prev_records, curr_dir, prev_dir):
    """Mark records with what changed and return a summary.

    Sets r['isNew'] on resources that weren't in the previous audit and
    r['newFindings'] (list of texts) on resources whose findings appeared since.
    """
    both = _comparable(curr_dir, prev_dir)

    def keep_resource(r):
        if r.get('fromBilling') and 'dbxbilling' not in both:
            return False
        if r.get('source') == 'children':
            return 'children' in both
        return not r.get('parent') or 'databricks' in both  # Databricks contents need both audits to have them

    def keep_finding(text):
        src = _finding_source(text)
        return src is None or src in both

    def findings(r):
        return {f[1] for f in r['findings'] if f[0] != 'info' and keep_finding(f[1])}

    prev = {r['id'].lower(): r for r in prev_records if keep_resource(r)}
    curr = {r['id'].lower(): r for r in curr_records if keep_resource(r)}
    # A built-in check counts only if the previous audit produced the same finding for the same resource type
    # somewhere (otherwise the check may simply not have existed, or had no data, last time).
    prev_kinds = {(r['type'].lower(), t) for r in prev.values() for t in findings(r) if _finding_source(t) is None}

    def counts(r, text, before):
        if _finding_source(text) is not None:
            return True
        if not before['config']:  # the previous audit didn't inspect this resource's settings
            return False
        return 'graph' in both or (r['type'].lower(), text) in prev_kinds

    summary = {'previous': Path(prev_dir).name, 'previousTime': audit_time(prev_dir),
               'newResources': [], 'removedResources': [], 'newFindings': [], 'resolvedFindings': []}
    for rid, r in curr.items():
        if rid not in prev:
            r['isNew'] = True
            summary['newResources'].append(r)
            continue
        before, now = findings(prev[rid]), findings(r)
        added = sorted(t for t in now - before if counts(r, t, prev[rid]))
        if added:
            r['newFindings'] = added
            summary['newFindings'] += [(r, t) for t in added]
        summary['resolvedFindings'] += [(r, t) for t in sorted(before - now) if counts(prev[rid], t, prev[rid]) and r['config']]
    summary['removedResources'] = [r for rid, r in prev.items() if rid not in curr]
    return summary

