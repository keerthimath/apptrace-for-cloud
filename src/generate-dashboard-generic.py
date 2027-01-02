#!/usr/bin/env python3
"""
All-resources dashboard data

Writes dashboard-data.json into an audit directory: every resource in the subscription with its settings, findings,
tags and role assignments. The web app (web/, served at /ui/all) shows it.

Usage: python3 src/generate-dashboard-generic.py [audit_dir]
       (defaults to the newest data/audit-YYYYMMDD_HHMMSS directory)
"""

import sys
from pathlib import Path

import audit_diff
import dashboard_data as dd
from dashboard_ui import GROUP_OPTIONS, find_latest_audit, load_config, names, settings_for_audit
from resource_details import load_resources

DASHBOARD_DATA = 'dashboard-data.json'


def dashboard_data(audit_dir, config):
    """The Full inventory page as data for the web app. Returns (data, resources)."""
    resources = load_resources(audit_dir)
    previous = audit_diff.previous_audit(audit_dir)
    changes = audit_diff.compare(resources, load_resources(previous), audit_dir, previous) if previous else None
    return dd.page('all', header=dd.header(config, 'Full inventory', 'all'), audit=dd.audit_info(Path(audit_dir)),
                   posture=dd.posture_info(audit_dir), changes=dd.changes_data(changes),
                   list=dd.resource_list(resources, default_group='category', group_options=GROUP_OPTIONS,
                                         has_previous=bool(changes))), resources


def write_dashboard_data(audit_dir, config):
    """Write dashboard-data.json; returns the resources."""
    data, resources = dashboard_data(audit_dir, config)
    (Path(audit_dir) / DASHBOARD_DATA).write_text(dd.dumps(data), encoding='utf-8')
    (Path(audit_dir) / 'dashboard.html').unlink(missing_ok=True)  # the HTML page of versions before 0.2
    return resources


def main():
    audit_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else find_latest_audit()
    if not audit_dir or not audit_dir.is_dir():
        print("No audit directory found. Run ./quick-audit.sh or pass a directory.")
        sys.exit(1)

    config = settings_for_audit(audit_dir, load_config())
    print("📊 Building the Full inventory dashboard")
    print(f"   Subscription: {names(config)['subscription']}")
    print(f"   Audit directory: {audit_dir}")
    resources = write_dashboard_data(audit_dir, config)
    print(f"\n✨ Dashboard data written: {Path(audit_dir) / DASHBOARD_DATA} ({len(resources)} resources)")
    print("   Open it with ./start-dashboard.sh (http://localhost:8000/ui/all), or make an offline copy with "
          "python3 src/offline_copy.py")


if __name__ == '__main__':
    main()
