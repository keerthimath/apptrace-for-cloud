"""Hosted mode: each person's reports, in a folder only they can reach, for a limited time.

  <root>/<tenant ID>/<user ID>/audit-YYYYMMDD_HHMMSS/    an audit, with report.json: whose it is, of what, made when

A folder is always derived from the signed-in person's own IDs, which come from their verified sign-in and must be GUIDs.
Nothing here takes a path, a folder name or another person's ID from a request. Reports past their time are never
returned, whether or not the sweep has deleted them yet.
"""

import json
import re
import shutil
import threading
import time
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

from dashboard_ui import AUDIT_DIR_PATTERN

GUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
META = 'report.json'
RUNNING = '.in-progress'
KEEP_PER_SUBSCRIPTION = 2  # the newest, and the one before it for "changes since the last audit"
KEEP_PER_PERSON = 10
ABANDONED_HOURS = 2        # an unfinished audit older than this is left over from a crash

Report = namedtuple('Report', 'path subscription_id subscription created meta')


class Person(namedtuple('Person', 'tenant id name email')):
    """Someone signed in. tenant and id are the sign-in's `tid` and `oid`: they never change and are never reused."""
    __slots__ = ()

    def __new__(cls, tenant, id, name='', email=''):
        tenant, id = str(tenant).lower(), str(id).lower()
        if not GUID.fullmatch(tenant) or not GUID.fullmatch(id):
            raise ValueError('Not a person: the sign-in has no valid tenant and user ID')
        return super().__new__(cls, tenant, id, str(name or ''), str(email or ''))

    @property
    def key(self):
        return self.tenant, self.id


class ReportStore:
    def __init__(self, root, hours=24, clock=time.time):
        self.root, self.seconds, self.clock = Path(root), hours * 3600, clock
        self._lock = threading.Lock()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _folder(self, person):
        return self.root / Person(person.tenant, person.id).tenant / Person(person.tenant, person.id).id

    # ---- one person's reports

    def create(self, person, subscription_id, subscription, **meta):
        """A new, empty audit folder. It isn't a report until finish()."""
        if not GUID.fullmatch(subscription_id.lower()):
            raise ValueError('Not a subscription ID')
        folder = self._folder(person)
        folder.parent.mkdir(exist_ok=True, mode=0o700)
        folder.mkdir(exist_ok=True, mode=0o700)
        for r in self._all(person, expired=True):  # so an expired report is never what a new one is compared with
            if self._expired(r.created):
                self.discard(r)
        created = self.clock()
        for later in range(60):  # two audits in the same second get different names
            name = datetime.fromtimestamp(created + later, timezone.utc).strftime('audit-%Y%m%d_%H%M%S')
            try:
                (folder / name).mkdir(mode=0o700)
                break
            except FileExistsError:
                continue
        else:
            raise OSError('Could not make a folder for the audit')
        path = folder / name
        (path / RUNNING).touch()
        meta = {'tenant': person.tenant, 'person': person.id, 'by': person.email or person.name, 'created': created,
                'subscriptionId': subscription_id.lower(), 'subscription': subscription, **meta}
        (path / META).write_text(json.dumps(meta, indent=2))
        return self._read(path, person)

    def finish(self, person, report, **meta):
        """Make it the subscription's current report, and drop older ones beyond the limits."""
        self.update(report._replace(meta={**report.meta, **meta}))
        (report.path / RUNNING).unlink(missing_ok=True)
        with self._lock:
            newest_first, seen = self._all(person), {}
            for i, r in enumerate(newest_first):
                seen[r.subscription_id] = seen.get(r.subscription_id, 0) + 1
                if seen[r.subscription_id] > KEEP_PER_SUBSCRIPTION or i >= KEEP_PER_PERSON:
                    self.discard(r)

    @staticmethod
    def update(report):
        """Save a report's changed meta."""
        (report.path / META).write_text(json.dumps(report.meta, indent=2))

    def reports(self, person):
        """{subscription ID: this person's newest finished report that hasn't expired}."""
        out = {}
        for r in self._all(person):
            out.setdefault(r.subscription_id, r)
        return out

    def expires(self, report):
        return report.created + self.seconds

    def discard(self, report):
        shutil.rmtree(report.path, ignore_errors=True)

    def delete_all(self, person):
        """Everything this person has, except an audit that is still running."""
        for r in self._all(person, expired=True):
            self.discard(r)

    def _all(self, person, expired=False):
        """Finished reports, newest first."""
        folder = self._folder(person)
        try:
            found = [self._read(d, person) for d in folder.iterdir()
                     if AUDIT_DIR_PATTERN.match(d.name) and d.is_dir() and not d.is_symlink() and not (d / RUNNING).exists()]
        except FileNotFoundError:
            return []
        return sorted((r for r in found if r and (expired or not self._expired(r.created))),
                      key=lambda r: (r.created, r.path.name), reverse=True)

    def _read(self, path, person):
        """The report in a folder, or None if it isn't this person's or can't be read."""
        try:
            meta = json.loads((path / META).read_text())
            if (meta['tenant'], meta['person']) != (person.tenant, person.id):
                return None
            return Report(path, meta['subscriptionId'], meta['subscription'], float(meta['created']), meta)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _expired(self, created):
        return not -300 <= self.clock() - created < self.seconds

    # ---- everyone's, for the clean-up only: returns nothing but a count

    def sweep(self, starting=False):
        """Delete expired reports and abandoned audits. starting: the server just started, so no audit is running."""
        gone = 0
        for path in self.root.glob('*/*/audit-*'):
            try:
                created = float(json.loads((path / META).read_text())['created'])
            except (OSError, ValueError, KeyError, TypeError):
                try:
                    created = path.stat().st_mtime
                except OSError:
                    continue
            running = (path / RUNNING).exists()
            abandoned = running and (starting or self.clock() - created > ABANDONED_HOURS * 3600)
            if abandoned or (not running and self._expired(created)):
                shutil.rmtree(path, ignore_errors=True)
                gone += 1
        for folder in [*self.root.glob('*/*'), *self.root.glob('*')]:
            try:
                folder.rmdir()  # only empty ones
            except OSError:
                pass
        return gone
