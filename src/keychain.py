#!/usr/bin/env python3
"""
Access tokens in the operating system's credential store, one entry per service and host.

Used for the Confluence and Azure DevOps access tokens, so they are never written to config files.
  - macOS: the login Keychain, through the `security` tool (nothing to install)
  - Linux / Windows: the `keyring` package (Secret Service, Windows Credential Locker), if installed:
    pip install keyring
Without either, get() returns None and the scanners fall back to environment variables
(CONFLUENCE_TOKEN, AZURE_DEVOPS_PAT).
"""

import subprocess
import sys

try:
    import keyring  # optional
except ImportError:  # pragma: no cover - depends on the machine
    keyring = None

MACOS = sys.platform == 'darwin'


def available():
    return MACOS or keyring is not None


def get(service, account):
    """The stored secret, or None."""
    if MACOS:
        try:
            out = subprocess.run(['security', 'find-generic-password', '-s', service, '-a', account, '-w'],
                                 capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None
    if keyring is not None:
        try:
            return keyring.get_password(service, account) or None
        except Exception:  # keyring backends raise their own error types
            return None
    return None


def put(service, account, secret, label):
    """Store or replace a secret. Raises ValueError for an unusable value, OSError if the store refuses."""
    secret = (secret or '').strip()
    if not secret or any(c.isspace() for c in secret):
        raise ValueError('Paste the token on its own, without spaces.')
    if MACOS:
        try:
            out = subprocess.run(['security', 'add-generic-password', '-U', '-s', service, '-a', account, '-l', label,
                                  '-w', secret], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise OSError(f'Could not reach the Keychain: {e}') from None
        if out.returncode != 0:
            raise OSError('Could not save the token in the Keychain: ' + (out.stderr.strip() or 'unknown error'))
        return
    if keyring is None:
        raise OSError('No credential store: install the keyring package (pip install keyring), or set the token '
                      'as an environment variable instead.')
    try:
        keyring.set_password(service, account, secret)
    except Exception as e:
        raise OSError(f'Could not save the token: {e}') from None
