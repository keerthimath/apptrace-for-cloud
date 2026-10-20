#!/usr/bin/env python3
"""
Password protection and background audit runs for the web server.

The owner password (views everything, saves settings, runs audits) and one password per viewer share
(views one subscription), each stored only as a salted PBKDF2 hash in config/server.json (gitignored).
Viewer shares are made from the owner's account menu in the web app.

    python3 src/admin.py set-password          # owner
    python3 src/admin.py list-shares
    python3 src/admin.py revoke-all-shares
"""

import getpass
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from dashboard_ui import ROOT

SERVER_FILE = ROOT / 'config' / 'server.json'
AUDIT_SCRIPT = ROOT / 'scripts' / 'audit-resources.sh'
LOG_DIR = ROOT / 'data' / 'audit-runs'
ITERATIONS = 600_000
MAX_FAILURES = 5          # wrong passwords allowed per client ...
FAILURE_WINDOW = 15 * 60  # ... in this many seconds


# ---------------------------------------------------------------- password

def _load_server_file():
    try:
        return json.loads(SERVER_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_server_file(data):
    SERVER_FILE.parent.mkdir(parents=True, exist_ok=True)
    SERVER_FILE.write_text(json.dumps(data, indent=2))
    os.chmod(SERVER_FILE, 0o600)


def _hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), ITERATIONS).hex()
    return f'pbkdf2_sha256${ITERATIONS}${salt}${digest}'


def _matches(password, stored):
    try:
        _, iterations, salt, digest = (stored or '').split('$')
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), int(iterations)).hex()
    return hmac.compare_digest(candidate, digest)


def _stamp(stored):
    return hashlib.sha256(stored.encode()).hexdigest()[:16] if stored else None


# ---- owner

def password_is_set():
    return bool(_load_server_file().get('passwordHash'))


def set_password(password):
    password = normalize(password)
    if len(password) < 8:
        raise ValueError('Use at least 8 characters.')
    data = _load_server_file()
    data['passwordHash'] = _hash(password)
    _save_server_file(data)


def check_password(password):
    return _matches(normalize(password), _load_server_file().get('passwordHash'))


def password_stamp():
    """Changes whenever the owner password changes, so sessions signed in with the old one end."""
    return _stamp(_load_server_file().get('passwordHash'))


# ---- viewers: one password per shared subscription, so it's clear which subscription (app) got which password

READABLE = 'abcdefghjkmnpqrstuvwxyz23456789'  # no 0/o, 1/l/i: easy to read out and type on a phone


def generate_password():
    """A random password like 'k7mp-q2xr-9dhv' (about 59 bits)."""
    return '-'.join(''.join(secrets.choice(READABLE) for _ in range(4)) for _ in range(3))


def shares():
    """The viewer shares, without their hashes: [{id, subscription, last4, created}]."""
    return [{k: v for k, v in g.items() if k != 'hash'} for g in _load_server_file().get('viewerShares') or []]


def add_share(subscription):
    """Share a subscription with a new generated password, replacing its previous one (whoever used that is signed
    out). Returns (share, password); the password itself is not kept."""
    password = generate_password()
    share = {'id': secrets.token_hex(6), 'subscription': subscription, 'last4': password[-4:],
             'created': datetime.now().strftime('%Y-%m-%d %H:%M'), 'hash': _hash(password)}
    data = _load_server_file()
    data['viewerShares'] = [g for g in data.get('viewerShares') or [] if g['subscription'] != subscription] + [share]
    for legacy in ('viewerPasswordHash', 'viewerSubscriptions'):  # the single viewer password these replace
        data.pop(legacy, None)
    _save_server_file(data)
    return {k: v for k, v in share.items() if k != 'hash'}, password


def revoke_share(share_id):
    data = _load_server_file()
    data['viewerShares'] = [g for g in data.get('viewerShares') or [] if g['id'] != share_id]
    _save_server_file(data)


def revoke_all_shares():
    data = _load_server_file()
    for key in ('viewerShares', 'viewerPasswordHash', 'viewerSubscriptions'):
        data.pop(key, None)
    _save_server_file(data)


def share_stamp(share_id):
    """The share's stamp while it exists (None once revoked), so its sessions end when it goes."""
    return next((_stamp(g['hash']) for g in _load_server_file().get('viewerShares') or [] if g['id'] == share_id), None)


def share_subscription(share_id):
    return next((g['subscription'] for g in _load_server_file().get('viewerShares') or [] if g['id'] == share_id), None)


def sign_in(password):
    """('owner', None), ('viewer', share id) or (None, None). Shares are narrowed by their last 4 characters first,
    so a sign-in costs one or two hash checks however many shares there are."""
    password = normalize(password)
    if check_password(password):
        return 'owner', None
    for g in _load_server_file().get('viewerShares') or []:
        if g.get('last4') == password[-4:] and _matches(password, g['hash']):
            return 'viewer', g['id']
    return None, None


def session_secret():
    """The key that signs login cookies, created on first use."""
    data = _load_server_file()
    if not data.get('sessionKey'):
        data['sessionKey'] = secrets.token_hex(32)
        _save_server_file(data)
    return data['sessionKey']


DASHES = dict.fromkeys(map(ord, '\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d'), '-')


def normalize(password):
    """Undo what phone keyboards do to typed passwords: surrounding spaces and 'smart' dashes."""
    return (password or '').strip().translate(DASHES)


class FailureLimiter:
    """Blocks a client after too many wrong passwords."""

    def __init__(self):
        self.failures = {}
        self.lock = threading.Lock()

    def _recent(self, client):
        now = time.time()
        self.failures[client] = [t for t in self.failures.get(client, []) if now - t < FAILURE_WINDOW]
        return self.failures[client]

    def blocked(self, client):
        with self.lock:
            return len(self._recent(client)) >= MAX_FAILURES

    def fail(self, client):
        with self.lock:
            self._recent(client).append(time.time())

    def reset(self, client):
        with self.lock:
            self.failures.pop(client, None)


# ---------------------------------------------------------------- audit runs

class AuditRunner:
    """Runs scripts/audit-resources.sh in the background, one run at a time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.log_path = None
        self.started = None
        self.finished = None
        self.exit_code = None

    def start(self):
        """Start a run. Returns False if one is already running."""
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return False
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            self.started = datetime.now()
            self.finished = self.exit_code = None
            self.log_path = LOG_DIR / f'run-{self.started:%Y%m%d_%H%M%S}.log'
            log = open(self.log_path, 'w')
            env = dict(os.environ)
            env['PATH'] = f'{Path(sys.executable).parent}{os.pathsep}{env.get("PATH", "")}'
            self.proc = subprocess.Popen(['bash', str(AUDIT_SCRIPT)], cwd=ROOT, stdout=log,
                                         stderr=subprocess.STDOUT, env=env, start_new_session=True)
            threading.Thread(target=self._wait, args=(self.proc, log), daemon=True).start()
            return True

    def _wait(self, proc, log):
        code = proc.wait()
        log.close()
        with self.lock:
            self.exit_code = code
            self.finished = datetime.now()

    def _step(self):
        """The section or step the run is on, from its log."""
        try:
            lines = self.log_path.read_text(errors='ignore').splitlines()
        except (OSError, AttributeError):
            return None
        for line in reversed(lines):
            line = line.strip()
            if line.startswith('--- SECTION'):
                return line.strip('- ')
            if line.startswith(('Collecting', 'Generating', 'Scanning')):
                return line.rstrip('.')
        return None

    def status(self):
        with self.lock:
            running = bool(self.proc and self.proc.poll() is None)
            state = 'running' if running else 'idle' if self.proc is None else \
                'finished' if self.exit_code == 0 else 'failed'
            return {
                'state': state,
                'startedAt': self.started.isoformat(timespec='seconds') if self.started else None,
                'finishedAt': self.finished.isoformat(timespec='seconds') if self.finished else None,
                'exitCode': self.exit_code,
                'step': self._step() if self.proc else None,
                'log': (self.log_path.relative_to(ROOT).as_posix() if self.log_path.is_relative_to(ROOT)
                        else str(self.log_path)) if self.log_path else None,
            }


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ''
    if command == 'set-password':
        first = getpass.getpass('New owner password: ')
        if first != getpass.getpass('Repeat it: '):
            print('The passwords did not match. Nothing was changed.')
            sys.exit(1)
        try:
            set_password(first)
        except ValueError as e:
            print(e)
            sys.exit(1)
        print(f'Owner password saved (hashed) to {SERVER_FILE}. Anyone signed in with the old one is signed out.')
    elif command == 'list-shares':
        for g in shares() or [{'subscription': 'No viewer shares', 'last4': '', 'created': ''}]:
            print(f"{g['subscription']:32} {('••••' + g['last4']) if g['last4'] else '':10} {g['created']}")
    elif command == 'revoke-all-shares':
        revoke_all_shares()
        print('All viewer shares revoked; only the owner can sign in.')
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
