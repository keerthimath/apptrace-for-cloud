#!/usr/bin/env python3
"""
All-resources dashboard generator

Writes dashboard.html into an audit directory: every resource in the
subscription with its settings, findings, tags and role assignments.

Usage: python3 src/generate-dashboard-generic.py [audit_dir]
       (defaults to the newest data/audit-YYYYMMDD_HHMMSS directory)
"""

import html
import sys
from datetime import datetime
from pathlib import Path

import audit_diff
import dashboard_data as dd
from dashboard_ui import settings_for_audit, audit_meta, find_latest_audit, load_config, names, posture_meta, resource_dashboard
from resource_details import load_resources


def generate_dashboard_html(audit_dir, config):
    n = names(config)
    resources = load_resources(audit_dir)
    previous = audit_diff.previous_audit(audit_dir)
    changes = audit_diff.compare(resources, load_resources(previous), audit_dir, previous) if previous else None
    eyebrow = html.escape(' · '.join(x for x in (n['organization'], n['subscription']) if x))
    return resource_dashboard(
        title=f"All resources · {n['subscription']}",
        eyebrow=eyebrow,
        heading='All resources',
        meta=audit_meta(audit_dir) + posture_meta(audit_dir),
        changes=changes,
        resources=resources,
        config=config,
        active='all',
        default_group='category',
        footer=f"Generated {datetime.now():%Y-%m-%d %H:%M} from <code>{html.escape(str(audit_dir))}</code>",
        empty_message=f'No resources found. Check that <code>{html.escape(str(audit_dir))}/01-overview/all-resources.json</code> exists.',
    ), resources



def dashboard_data(audit_dir, config):
    """The All resources page as data for the web app."""
    from dashboard_ui import GROUP_OPTIONS
    resources = load_resources(audit_dir)
    previous = audit_diff.previous_audit(audit_dir)
    changes = audit_diff.compare(resources, load_resources(previous), audit_dir, previous) if previous else None
    return dd.page('all', header=dd.header(config, 'All resources', 'all'), audit=dd.audit_info(Path(audit_dir)),
                   posture=dd.posture_info(audit_dir), changes=dd.changes_data(changes),
                   list=dd.resource_list(resources, default_group='category', group_options=GROUP_OPTIONS,
                                         has_previous=bool(changes))), resources


DASHBOARD_DATA = 'dashboard-data.json'


def write_dashboard_data(audit_dir, config):
    """The All resources page's data for the web app (dashboard-data.json)."""
    data, _ = dashboard_data(audit_dir, config)
    (Path(audit_dir) / DASHBOARD_DATA).write_text(dd.dumps(data), encoding='utf-8')


def main():
    audit_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else find_latest_audit()
    if not audit_dir or not audit_dir.is_dir():
        print("No audit directory found. Run ./quick-audit.sh or pass a directory.")
        sys.exit(1)

    config = settings_for_audit(audit_dir, load_config())
    print("📊 Generating dashboard")
    print(f"   Subscription: {names(config)['subscription']}")
    print(f"   Audit directory: {audit_dir}")

    html_content, resources = generate_dashboard_html(audit_dir, config)
    output_file = Path(audit_dir) / 'dashboard.html'
    output_file.write_text(html_content)
    write_dashboard_data(audit_dir, config)

    print(f"\n✨ Dashboard created: {output_file} ({len(resources)} resources)")
    print(f"   open {output_file}")


if __name__ == '__main__':
    main()
