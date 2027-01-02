#!/usr/bin/env python3
"""
Scan code repositories for references to resources in an audit.

Repositories are listed under application.repositories in config/config.json:

    "repositories": [
      "https://github.com/your-org/orders-service",
      { "url": "https://dev.azure.com/your-org/your-project/_git/orders-infra", "branch": "main",
        "paths": ["infra", "src/OrdersApi/appsettings.json"] },
      { "path": "/path/to/a/local/checkout" }
    ]

"paths" limits the scan to those folders or files (relative to the repository root).

Remote repositories are shallow-cloned into data/repos/ (gitignored).
Azure DevOps repositories (dev.azure.com, *.visualstudio.com) sign in with the
personal access token saved in the credential store from Settings, else AZURE_DEVOPS_PAT,
else an Entra ID token from `az login`; other hosts use
your normal git credentials (for private GitHub repos, run `gh auth setup-git`
once). git never prompts, so an audit can't hang. Nothing in the repository
is executed.

What is matched, in every text file:
  - Azure hostnames (storage, Key Vault, OpenAI, SQL, Service Bus, web apps, ...)
  - Key Vault references, resource IDs and storage account names in connection strings
  - Any resource name from the audit (whole-word, 6+ characters)
  - application.keywords, counted per file for context
  - Resource types declared in Bicep, ARM and Terraform files
  - Text that looks like a secret (keys, SAS signatures, passwords): only the file and kind are kept

Only the file path, line number and what was matched are saved, never the
line itself, so secrets in the code are not copied.

Usage: python3 src/repo_scan.py [audit_dir]
Writes <audit_dir>/11-repos/repo-scan.json
"""

import json
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import keychain
from azure_refs import NameMatcher, ResourceIndex, find_refs, secret_kinds
from dashboard_ui import ROOT, find_latest_audit, load_config, settings_for_audit

CLONE_DIR = ROOT / 'data' / 'repos'
SKIP_DIRS = {'.git', 'node_modules', '.venv', 'venv', '__pycache__', 'dist', 'build', 'bin', 'obj', '.terraform',
             'packages', '.next', 'coverage', 'target', 'vendor', '.idea', '.vscode'}
SKIP_SUFFIXES = {'.png', '.jpg', '.jpeg', '.gif', '.ico', '.svg', '.pdf', '.zip', '.gz', '.tar', '.jar', '.dll',
                 '.exe', '.so', '.dylib', '.woff', '.woff2', '.ttf', '.eot', '.mp4', '.mp3', '.lock', '.min.js', '.map'}
MAX_FILE_BYTES = 1_000_000
MAX_HITS = 50_000  # per repository; far more than a real one has, and it keeps memory bounded

IAC_TYPE_RES = [
    re.compile(r"""^[ \t]*resource[ \t]+\w+[ \t]+'(Microsoft\.[A-Za-z]+/[A-Za-z/]+)@""", re.M),       # Bicep
    re.compile(r'"type"\s{0,20}:\s{0,20}"(Microsoft\.[A-Za-z]+/[A-Za-z/]+)"'),                         # ARM
    re.compile(r'^[ \t]*resource[ \t]+"(azurerm_[a-z0-9_]+)"', re.M),                              # Terraform
]


URL_RE = re.compile(r'^(https://[^\s]+|git@[A-Za-z0-9.-]+:[^\s]+|ssh://([A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9.-]*(:\d+)?/[^\s]+)$')
BRANCH_RE = re.compile(r'^[A-Za-z0-9._/][A-Za-z0-9._/-]{0,199}$')


PATH_PART_RE = re.compile(r'^[A-Za-z0-9._ @+-]+$')


def clean_paths(value):
    """Folders or files inside a repository: relative, no '..', ordinary characters. None if any is unusable."""
    raw = value.split(',') if isinstance(value, str) else (value or [])
    out = []
    for item in raw:
        item = str(item).strip().strip('/')
        if not item:
            continue
        parts = item.split('/')
        if any(part in ('', '.', '..') or not PATH_PART_RE.match(part) for part in parts):
            return None
        out.append('/'.join(parts))
    return list(dict.fromkeys(out))[:50]


def clean_entry(entry):
    """A repository entry ({'url', 'branch', 'paths'} or {'path', 'paths'}) if it's safe to use, else None."""
    if isinstance(entry, str):
        entry = {'url': entry}
    if not isinstance(entry, dict):
        return None
    url, path, branch = (str(entry.get(k) or '').strip() for k in ('url', 'path', 'branch'))
    if branch and (not BRANCH_RE.match(branch) or '..' in branch):
        return None
    paths = clean_paths(entry.get('paths'))
    if paths is None:
        return None
    extra = {'paths': paths} if paths else {}
    if url:
        return {'url': url, **({'branch': branch} if branch else {}), **extra} if URL_RE.match(url) else None
    if path:
        p = Path(path).expanduser()
        return {'path': str(p), **extra} if p.is_absolute() else None
    return None


def file_kind(rel):
    p = rel.lower()
    name = p.rsplit('/', 1)[-1]
    if p.endswith(('.bicep', '.bicepparam', '.tf', '.tfvars')) or 'azuredeploy' in name or '/infra/' in f'/{p}':
        return 'infrastructure'
    if p.startswith('.github/workflows/') or 'azure-pipelines' in name or p.startswith('.azure-pipelines/') \
            or name in ('azure.yaml', 'azure.yml'):
        return 'pipeline'
    if name.startswith(('appsettings', '.env', 'local.settings', 'application.', 'config.')) \
            or name.endswith(('.env', '.ini', '.properties', '.toml', '.yaml', '.yml', '.json')):
        return 'config'
    return 'code'


def repo_label(entry):
    return entry.get('url') or entry.get('path') or '?'


AZURE_DEVOPS_HOSTS = re.compile(r'^https://([^/@]+@)?(dev\.azure\.com|[a-z0-9-]+\.visualstudio\.com)/', re.I)
AZURE_DEVOPS_RESOURCE = '499b84ac-1321-427f-aa17-267ca6975798'  # Azure DevOps' fixed app ID, for Entra ID tokens
LEGACY_SERVICES = ('apptrace-for-azure-azure-devops', 'azure-resource-auditor-azure-devops')  # earlier names; still read
KEYCHAIN_SERVICE = 'apptrace-for-cloud-azure-devops'  # one Keychain entry: a personal access token for Azure DevOps
_ado_auth = {}


def saved_token():
    return keychain.get(KEYCHAIN_SERVICE, 'dev.azure.com') or next(
        (t for t in (keychain.get(s, 'dev.azure.com') for s in LEGACY_SERVICES) if t), None)


def save_token(token):
    keychain.put(KEYCHAIN_SERVICE, 'dev.azure.com', token, 'AppTrace for Cloud: Azure DevOps')


def git_env(url, pat=None):
    """Environment for git: never prompt, and for Azure DevOps sign in with a personal access token (the one given,
    the Keychain's, or AZURE_DEVOPS_PAT), else with az login.

    The Authorization header goes through GIT_CONFIG_* variables, so it is neither written to the
    clone's config nor visible in the process list."""
    import base64
    import os
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never'}
    if not AZURE_DEVOPS_HOSTS.match(url):
        return env
    if pat:
        return {**env, 'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'http.extraHeader',
                'GIT_CONFIG_VALUE_0': 'Authorization: Basic ' + base64.b64encode(f':{pat}'.encode()).decode()}
    if 'header' not in _ado_auth:
        pat = saved_token() or os.environ.get('AZURE_DEVOPS_PAT')
        if pat:
            _ado_auth['header'] = 'Authorization: Basic ' + base64.b64encode(f':{pat}'.encode()).decode()
        else:
            tok = subprocess.run(['az', 'account', 'get-access-token', '--resource', AZURE_DEVOPS_RESOURCE,
                                  '--query', 'accessToken', '--output', 'tsv'], capture_output=True, text=True)
            _ado_auth['header'] = f'Authorization: Bearer {tok.stdout.strip()}' if tok.returncode == 0 and tok.stdout.strip() else None
    if _ado_auth['header']:
        env.update(GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='http.extraHeader', GIT_CONFIG_VALUE_0=_ado_auth['header'])
    return env


def explain_git_error(url, stderr):
    lines = [l for l in stderr.strip().splitlines() if l.strip()]
    text = ' '.join(lines)
    if 'TF401019' in text:
        return 'No access to this Azure DevOps repository, or the name is wrong'
    if AZURE_DEVOPS_HOSTS.match(url) and ('Authentication failed' in text or '401' in text or 'could not read Username' in text):
        return 'Azure DevOps sign-in failed: add a personal access token under Settings > Code repositories, or run az login'
    if 'could not read Username' in text or 'Authentication failed' in text:
        return 'Sign-in failed: this repository needs git credentials on the server (for GitHub, run gh auth setup-git)'
    if 'Remote branch' in text and 'not found' in text:
        return 'Branch not found'
    return (lines[-1] if lines else 'git failed')[:200]


def check(entry, pat=None, env=None, run=subprocess.run, explain=explain_git_error):
    """Can this repository be read? (True, detail) or (False, reason). Lists remote branches; nothing is downloaded."""
    if entry.get('path'):
        return (True, 'folder found') if Path(entry['path']).expanduser().is_dir() else (False, 'Folder not found on the server')
    try:
        r = run(['git', 'ls-remote', '--heads', '--', entry['url']], capture_output=True, text=True,
                env=env or git_env(entry['url'], pat), timeout=60)
    except subprocess.TimeoutExpired:
        return False, 'Timed out after 60 seconds'
    if r.returncode != 0:
        return False, explain(entry['url'], r.stderr)
    heads = [l.split('refs/heads/', 1)[1] for l in r.stdout.splitlines() if 'refs/heads/' in l]
    if entry.get('branch') and entry['branch'] not in heads:
        return False, f"Branch {entry['branch']} not found ({len(heads)} branches)"
    return True, f'{len(heads)} branches'


def checkout(entry):
    """Return (local directory, None) for a repository entry, cloning or updating it, or (None, error)."""
    if entry.get('path'):
        path = Path(entry['path']).expanduser()
        return (path, None) if path.is_dir() else (None, 'Folder not found on the server')
    url = entry['url']
    slug = re.sub(r'[^A-Za-z0-9._-]+', '_', re.sub(r'^https?://|\.git$', '', url)).strip('_')
    dest = CLONE_DIR / slug
    branch = entry.get('branch')
    if (dest / '.git').is_dir():
        cmds = [['git', '-C', str(dest), 'fetch', '--depth', '1', '--', 'origin', branch or 'HEAD'],
                ['git', '-C', str(dest), 'checkout', '--force', '--detach', 'FETCH_HEAD']]
    else:
        CLONE_DIR.mkdir(parents=True, exist_ok=True)
        cmds = [['git', 'clone', '--depth', '1', '--single-branch'] + (['--branch', branch] if branch else []) + ['--', url, str(dest)]]
    env = git_env(url)
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600)
        except subprocess.TimeoutExpired:
            return None, 'Timed out after 10 minutes'
        if r.returncode != 0:
            err = explain_git_error(url, r.stderr)
            print(f'   ! {url}: {err}')
            return None, err
    return dest, None


def head_commit(path):
    r = subprocess.run(['git', '-C', str(path), 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def text_files(root, paths=None):
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root)
        if paths and not any(rel.as_posix() == p or rel.as_posix().startswith(p + '/') for p in paths):
            continue
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or not path.is_file():
            continue
        if path.is_symlink():  # it could point outside the repository
            continue
        if path.suffix.lower() in SKIP_SUFFIXES or path.name.endswith('.min.js'):
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if b'\0' in data[:8192]:
            continue
        yield rel.as_posix(), data.decode('utf-8', errors='ignore')


def scan_repo(root, label, index, matcher, keywords, paths=None, step=lambda: None):
    """step() is called before each file; it can raise to stop."""
    references, unresolved, secrets = [], [], []
    keyword_files = Counter()
    iac_types = Counter()
    files = 0
    for rel, text in text_files(root, paths):
        step()
        files += 1
        kind = file_kind(rel)
        kinds = secret_kinds(text)
        if kinds:
            secrets.append({'repo': label, 'path': rel, 'kinds': kinds})
        if kind == 'infrastructure' or rel.endswith('.json'):
            for rx in IAC_TYPE_RES:
                iac_types.update(rx.findall(text))
        lower = text.lower()
        for k in keywords:
            if k in lower:
                keyword_files[k] += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            if len(line) > 2000 or len(references) + len(unresolved) > MAX_HITS:
                continue
            refs = find_refs(line)
            seen = {r.get('name') or r.get('vault') or (r.get('host') or '').split('.')[0] for r in refs}
            refs += [{'kind': 'name', 'name': n} for n in matcher.find(line) if n not in seen]
            for ref in refs:
                hit = {'repo': label, 'path': rel, 'line': lineno, 'fileKind': kind,
                       'kind': ref['kind'], 'target': index.target_label(ref)}
                targets = index.resolve_all(ref)
                for target in targets:
                    references.append({**hit, 'resourceId': target['id']})
                if not targets and ref['kind'] in ('host', 'keyvault', 'storageAccount', 'resourceId', 'servingEndpoint'):
                    unresolved.append({**hit, 'ref': ref})
    return files, references, unresolved, keyword_files, iac_types, secrets


def scan(audit, config, checkout=checkout, commit=head_commit, say=print, step=lambda: None):
    """Scan the configured repositories for the audit's resources and save what was found in its folder.
    checkout(entry) -> (folder, None) or (None, why not)."""
    app = config.get('application', {})
    entries = [e for e in (clean_entry(x) for x in app.get('repositories') or []) if e]
    if not entries:
        say('No repositories configured. Add application.repositories to config/config.json.')
        return

    def load(rel):
        try:
            return json.loads((audit / rel).read_text())
        except (OSError, ValueError):
            return []

    resources = load('01-overview/all-resources.json')
    index = ResourceIndex(resources, load('09-databricks/databricks-workspaces.json'), load('07-monitoring/app-insights.json'))
    matcher = NameMatcher(r['name'] for r in resources)
    keywords = [k.lower() for k in app.get('keywords', []) if k]

    out = {'scannedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'repositories': [],
           'references': [], 'unresolved': [], 'secrets': []}
    for entry in entries:
        label = repo_label(entry)
        say(f'Scanning {label}...')
        root, error = checkout(entry)
        if not root:
            out['repositories'].append({'repo': label, 'error': error or 'Could not read repository'})
            continue
        files, refs, unresolved, kw, iac, secrets = scan_repo(root, label, index, matcher, keywords, entry.get('paths'), step)
        out['repositories'].append({'repo': label, 'commit': commit(root), 'files': files, 'paths': entry.get('paths') or [],
                                    'keywordFiles': dict(kw), 'declaredTypes': dict(iac.most_common())})
        out['references'] += refs
        out['unresolved'] += unresolved
        out['secrets'] += secrets
        say(f'   {files} files, {len(refs)} references to {len({r["resourceId"] for r in refs})} resources, '
              f'{len(unresolved)} unresolved')

    dest = audit / '11-repos' / 'repo-scan.json'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2))
    say(f'Saved {dest}')


def main():
    audit = Path(sys.argv[1]) if len(sys.argv) > 1 else find_latest_audit()
    if not audit or not audit.is_dir():
        print('No audit directory found.')
        sys.exit(1)
    scan(audit, settings_for_audit(audit, load_config()))


if __name__ == '__main__':
    main()
