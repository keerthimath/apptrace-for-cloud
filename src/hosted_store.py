"""Hosted mode: each person's reports, settings and shares.

Reports are worked on in a folder of their own, and each finished one is kept as one file (see hosted_azure.py):

  <root>/<tenant ID>/<user ID>/audit-YYYYMMDD_HHMMSS/        the working copy, with report.json: whose it is, of what, made when
  reports/<tenant ID>/<user ID>/audit-YYYYMMDD_HHMMSS.zip    the kept one, fetched again after the app has been stopped
  people/<tenant ID>/<user ID>.json                          their settings
  people/shares.json                                         who lets whom see which subscription's reports

Folders and files are always derived from the signed-in person's own IDs, which come from their verified sign-in and must
be GUIDs, or from a share's owner. Nothing here takes a path or another person's ID from a request. Reports past their
time are never returned, whether or not the sweep has deleted them yet.
"""

import hashlib
import hmac
import io
import json
import re
import secrets
import shutil
import sys
import threading
import time
import zipfile
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from azure_client import AzureError
from dashboard_ui import AUDIT_DIR_PATTERN

GUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
KEPT = re.compile(rf'reports/({GUID.pattern})/({GUID.pattern})/(audit-\d{{8}}_\d{{6}})\.zip')
META = 'report.json'
RUNNING = '.in-progress'
DAYS = 30
KEEP_PER_PERSON = 60
ABANDONED_HOURS = 2  # an unfinished audit older than this is left over from a crash
INVITATION_DAYS = 7
SHARES_PER_PERSON = 50
TOKEN_DAYS = 180  # access tokens of someone who hasn't run an audit for this long are deleted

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


def _name_time(audit):
    return datetime.strptime(audit, 'audit-%Y%m%d_%H%M%S').replace(tzinfo=timezone.utc).timestamp()


class ReportStore:
    def __init__(self, root, files, days=DAYS, clock=time.time):
        self.root, self.files, self.seconds, self.clock = Path(root), files, days * 86400, clock
        self._lock, self._fetched, self._fetching = threading.Lock(), set(), {}
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _folder(self, person):
        person = Person(person.tenant, person.id)
        return self.root / person.tenant / person.id

    @staticmethod
    def _kept(person, audit=''):
        person = Person(person.tenant, person.id)
        return f'reports/{person.tenant}/{person.id}/' + (f'{audit}.zip' if audit else '')

    # ---- one person's reports

    def create(self, person, subscription_id, subscription, **meta):
        """A new, empty audit folder. It isn't a report until finish()."""
        if not GUID.fullmatch(subscription_id.lower()):
            raise ValueError('Not a subscription ID')
        for r in self._all(person, expired=True):  # so an expired report is never what a new one is compared with
            if self._expired(r.created):
                self.discard(r)
        folder = self._open_folder(person)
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
        """Keep it, and drop the oldest ones beyond the limit. It can be seen once it is safely kept."""
        report = report._replace(meta={**report.meta, **meta})
        (report.path / META).write_text(json.dumps(report.meta, indent=2))
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as z:
            for p in sorted(report.path.rglob('*')):
                if p.is_file() and p.name != RUNNING:
                    z.write(p, p.relative_to(report.path).as_posix())
        self.files.put(self._kept(person, report.path.name), data.getvalue())
        (report.path / RUNNING).unlink(missing_ok=True)
        for r in self._all(person)[KEEP_PER_PERSON:]:
            self.discard(r)

    def reports(self, person):
        """This person's finished reports that haven't expired, newest first."""
        return self._all(person)

    def expires(self, report):
        return report.created + self.seconds

    def discard(self, report):
        """Delete a report everywhere. The kept file goes first: if that fails, the report still shows and can be tried again."""
        if not (report.path / RUNNING).exists():
            self.files.delete(self._kept(Person(report.meta['tenant'], report.meta['person']), report.path.name))
        shutil.rmtree(report.path, ignore_errors=True)

    def _open_folder(self, person):
        folder = self._folder(person)
        folder.parent.mkdir(exist_ok=True, mode=0o700)
        folder.mkdir(exist_ok=True, mode=0o700)
        return folder

    def _fetch(self, person):
        """Once after each start: bring the person's kept reports back."""
        if person.key in self._fetched:
            return
        with self._lock:
            mine = self._fetching.setdefault(person.key, threading.Lock())
        with mine:
            if person.key in self._fetched:
                return
            found = [m.group(3) for m in map(KEPT.fullmatch, self.files.list(self._kept(person))) if m]
            wanted = [a for a in found if not self._expired(_name_time(a) - 60) and not (self._folder(person) / a).exists()]
            if wanted:
                with ThreadPoolExecutor(8) as pool:
                    list(pool.map(lambda a: self._unpack(person, a), wanted))
            self._fetched.add(person.key)

    def _unpack(self, person, audit):
        data = self.files.get(self._kept(person, audit))
        if data is None:
            return
        part = self._open_folder(person) / f'.{audit}'
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(mode=0o700)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.extractall(part)
        part.rename(part.with_name(audit))

    def _all(self, person, expired=False):
        """Finished reports, newest first."""
        self._fetch(person)
        try:
            found = [self._read(d, person) for d in self._folder(person).iterdir()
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
        if starting:
            return gone  # the kept ones can wait: nobody should have to wait for them
        try:
            for name in self.files.list('reports/'):
                m = KEPT.fullmatch(name)
                if m and self.clock() - _name_time(m.group(3)) >= self.seconds:
                    self.files.delete(name)
        except AzureError as e:
            print(f'Clean-up: {e}', file=sys.stderr)
        return gone


class PeopleSettings:
    """What each person last saved in the settings form, and the names of their secrets."""

    def __init__(self, files, clock=time.time):
        self._files, self.lock, self.clock, self._looked = files, threading.RLock(), clock, 0

    @staticmethod
    def _name(person):
        person = Person(person.tenant, person.id)
        return f'people/{person.tenant}/{person.id}.json'

    def get(self, person):
        data = self._files.get(self._name(person))
        return json.loads(data) if data else {}

    def change(self, person, **values):
        with self.lock:
            settings = {**self.get(person), **values}
            self._files.put(self._name(person), json.dumps(settings).encode())
            return settings

    def forget_unused(self, secrets):
        """Once a day: delete the access tokens of people who stopped using AppTrace. Their other settings stay."""
        if self.clock() - self._looked < 86400:
            return
        self._looked = self.clock()
        try:
            for name in self._files.list('people/'):
                m = re.fullmatch(rf'people/({GUID.pattern})/({GUID.pattern})\.json', name)
                if not m:
                    continue
                with self.lock:
                    person = Person(*m.groups())
                    mine = self.get(person)
                    if not mine.get('secrets'):
                        continue
                    if not mine.get('used'):
                        self.change(person, used=self.clock())
                    elif self.clock() - mine['used'] > TOKEN_DAYS * 86400:
                        for kept in mine['secrets'].values():
                            for secret in kept.values():
                                secrets.delete(secret)
                        self.change(person, secrets={})
        except AzureError as e:
            print(f'Clean-up: {e}', file=sys.stderr)


class Shares:
    """Who lets whom see which subscription's reports. An invitation works once; only a hash of its link is kept."""
    FILE = 'people/shares.json'

    def __init__(self, files, clock=time.time):
        self._files, self._clock, self._lock, self._list = files, clock, threading.Lock(), None

    def _open(self, share):
        return share['viewer'] is None and self._clock() - share['created'] < INVITATION_DAYS * 86400

    def _load(self):
        if self._list is None:
            self._list = json.loads(self._files.get(self.FILE) or b'[]')
        return [dict(s) for s in self._list if s['viewer'] or self._open(s)]

    def _save(self, shares):
        self._files.put(self.FILE, json.dumps(shares).encode())
        self._list = shares

    @staticmethod
    def _who(person):
        return {'tenant': person.tenant, 'id': person.id, 'name': person.name, 'email': person.email}

    @staticmethod
    def _is(entry, person):
        return bool(entry) and (entry['tenant'], entry['id']) == person.key

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def invite(self, owner, subscription_id, subscription):
        """A new invitation's secret part. It is returned only here."""
        token = secrets.token_urlsafe(32)
        with self._lock:
            shares = self._load()
            if sum(self._is(s['owner'], owner) for s in shares) >= SHARES_PER_PERSON:
                raise ValueError('You have many shares already. Revoke some first.')
            shares.append({'id': secrets.token_hex(8), 'hash': self._hash(token), 'owner': self._who(owner), 'viewer': None,
                           'subscriptionId': subscription_id, 'subscription': subscription, 'created': self._clock()})
            self._save(shares)
        return token

    def _find(self, shares, token):
        hashed = self._hash(token)
        return next((s for s in shares if self._open(s) and hmac.compare_digest(s['hash'], hashed)), None)

    def invitation(self, token):
        with self._lock:
            return self._find(self._load(), token)

    def accept(self, token, person):
        """Ties the invitation to this person. None when it was used, has expired, or is their own."""
        with self._lock:
            shares = self._load()
            share = self._find(shares, token)
            if not share or self._is(share['owner'], person):
                return None
            same = lambda s: self._is(s['viewer'], person) and s['owner']['id'] == share['owner']['id'] \
                and s['subscriptionId'] == share['subscriptionId']
            share.update(viewer=self._who(person), hash='', created=self._clock())
            self._save([s for s in shares if s is share or not same(s)])
            return share

    def by(self, person):
        with self._lock:
            return [s for s in self._load() if self._is(s['owner'], person)]

    def with_(self, person):
        with self._lock:
            return [s for s in self._load() if self._is(s['viewer'], person)]

    def end(self, person, share_id):
        """The owner revokes it, or the viewer gives it up. Anyone else changes nothing."""
        with self._lock:
            shares = self._load()
            left = [s for s in shares if s['id'] != share_id or not (self._is(s['owner'], person) or self._is(s['viewer'], person))]
            if len(left) != len(shares):
                self._save(left)
            return len(left) != len(shares)
