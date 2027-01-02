#!/usr/bin/env python3
"""
Find references to Azure resources in text: hostnames, Key Vault references,
resource IDs, storage account names in connection strings, App Insights keys
and plain resource names.

Used on app settings (during the audit) and on code repositories. Only the
reference is ever returned, never the surrounding value, so secrets in
connection strings are not copied anywhere.
"""

import hashlib
import re
import sys

# Hostname suffix -> resource type it belongs to.
HOST_SUFFIXES = [
    (r'(?:blob|dfs|file|queue|table|web)\.core\.windows\.net', 'Microsoft.Storage/storageAccounts'),
    (r'vault\.azure\.net', 'Microsoft.KeyVault/vaults'),
    (r'openai\.azure\.com', 'Microsoft.CognitiveServices/accounts'),
    (r'cognitiveservices\.azure\.com', 'Microsoft.CognitiveServices/accounts'),
    (r'(?:privatelink\.)?database\.windows\.net', 'Microsoft.Sql/servers'),
    (r'servicebus\.windows\.net', 'Microsoft.ServiceBus/namespaces'),
    (r'documents\.azure\.com', 'Microsoft.DocumentDB/databaseAccounts'),
    (r'(?:scm\.)?azurewebsites\.net', 'Microsoft.Web/sites'),
    (r'search\.windows\.net', 'Microsoft.Search/searchServices'),
    (r'azure-api\.net', 'Microsoft.ApiManagement/service'),
    (r'redis\.cache\.windows\.net', 'Microsoft.Cache/Redis'),
    (r'azurecr\.io', 'Microsoft.ContainerRegistry/registries'),
    (r'postgres\.database\.azure\.com', 'Microsoft.DBforPostgreSQL/flexibleServers'),
    (r'mysql\.database\.azure\.com', 'Microsoft.DBforMySQL/flexibleServers'),
    (r'azuredatabricks\.net', 'Microsoft.Databricks/workspaces'),
    (r'eventgrid\.azure\.net', 'Microsoft.EventGrid/topics'),
    (r'azurestaticapps\.net', 'Microsoft.Web/staticSites'),
    (r'azurefd\.net', 'Microsoft.Cdn/profiles'),
]
# A host name starts here, and not in the middle of one. Without this, "a.a.a.a..." takes time squared.
HOST_START = r'\b(?<![a-z0-9])(?<![a-z0-9]-)(?<![a-z0-9-]\.)'
HOST_RE = re.compile(
    HOST_START + r'((?:[a-z0-9][a-z0-9-]*\.)+?)(' + '|'.join(s for s, _ in HOST_SUFFIXES) + r')\b', re.I)
_SUFFIX_TYPES = [(re.compile(s + '$', re.I), t) for s, t in HOST_SUFFIXES]

KEYVAULT_REF_RE = re.compile(
    r'@Microsoft\.KeyVault\(\s*(?:SecretUri=https://([a-z0-9-]+)\.vault\.azure\.net/secrets/([^/)\s;]+)'
    r'|VaultName=([^;)\s]+);\s*SecretName=([^;)\s]+))', re.I)
RESOURCE_ID_RE = re.compile(
    r'/subscriptions/[0-9a-f-]{36}/resourceGroups/[^/\s"\']+/providers/[A-Za-z.]+/[^\s"\';,)]+', re.I)
SERVING_RE = re.compile(HOST_START + r'([a-z0-9][a-z0-9.-]*\.azuredatabricks\.net)/serving-endpoints/([A-Za-z0-9_.-]+)', re.I)
ACCOUNT_NAME_RE = re.compile(r'\bAccountName=([a-z0-9]{3,24})\b', re.I)
IKEY_RE = re.compile(r'InstrumentationKey=([0-9a-f-]{36})', re.I)

SECRET_NAME_RE = re.compile(r'(key|secret|password|pwd|token|connectionstring|connstr|sas|credential)', re.I)
# Values that are clearly not secrets even when the setting name says "key".
NOT_SECRET_RE = re.compile(r'^(true|false|\d+|[a-z_]+|@Microsoft\.KeyVault\(.*\))$', re.I)


# Text that looks like a secret. Only the kind is ever reported, never the value.
SECRET_PATTERNS = [
    ('storage account key', re.compile(r'AccountKey=[A-Za-z0-9+/]{40,}={0,2}')),
    ('shared access key', re.compile(r'SharedAccessKey=[A-Za-z0-9+/]{20,}={0,2}')),
    ('SAS signature', re.compile(r'[?&]sig=[A-Za-z0-9%+/]{20,}')),
    ('private key', re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')),
    ('password in a connection string', re.compile(r'(?:Password|Pwd)=[^;"\'<\s{}$]{6,}', re.I)),
    ('client secret', re.compile(r'client[_-]?secret["\']?\s*[:=]\s*["\']?[A-Za-z0-9~._-]{20,}', re.I)),
]


def secret_kinds(text):
    """The kinds of secret-looking text in a piece of text (empty when none)."""
    return sorted({kind for kind, rx in SECRET_PATTERNS if rx.search(text)})


# Values that are secrets whatever field they sit in (e.g. a token pasted into an HTTP action's header).
SECRET_VALUE_PATTERNS = SECRET_PATTERNS + [
    ('Databricks token', re.compile(r'\bdapi[0-9a-f]{32}(?:-\d+)?\b')),
    ('GitHub token', re.compile(r'\bgh[pousr]_[A-Za-z0-9]{36,}\b')),
    ('bearer token', re.compile(r'^\s*Bearer\s+(?![@{\[])[A-Za-z0-9._~+/=-]{20,}', re.I)),
]
# Fields that hold credentials. Their values are always dropped; a literal value (not a parameter reference or
# expression such as "@parameters('key')" or "[parameters('key')]") also counts as a secret found.
SENSITIVE_KEY_RE = re.compile(r'(connectionstring|password|secret|accesskey|sharedkey|primarykey|secondarykey|sastoken|'
                              r'instrumentationkey|api[-_]?key|token|authorization|functions?[-_]?key|'
                              r'sharedaccesssignature)$', re.I)
EXPRESSION_RE = re.compile(r'^\s*(?:@|\[|\{\{|\$\{)')
# Named values that aren't secrets whatever their name says: expressions, plain URLs (TOKEN_URL) and resource IDs.
PLAIN_VALUE_RE = re.compile(r'^\s*(?:@|\[|\{\{|\$\{|https?://[^?@\s]*$|/subscriptions/)', re.I)


def scrub_secrets(value, path=''):
    """(value without credentials, [{'path', 'kind'}] for the secrets that were removed).

    Credential fields are dropped, and any other value that looks like a secret is replaced with '[removed]'.
    Only where a secret was and what kind it was is reported, never the secret."""
    found = []

    def walk(v, where):
        if isinstance(v, dict):
            out = {}
            for k, item in v.items():
                here = f'{where}.{k}' if where else k
                if k == 'InstrumentationKey' and isinstance(item, str):
                    out['ikeyHash'] = ikey_hash(item)
                elif SENSITIVE_KEY_RE.search(k) and not isinstance(item, bool):  # enableRbacAuthorization: true
                    if isinstance(item, str) and len(item.strip()) >= 16 and not EXPRESSION_RE.match(item):
                        kinds = [kind for kind, rx in SECRET_VALUE_PATTERNS if rx.search(item)]
                        found.append({'path': here, 'kind': kinds[0] if kinds else f'{k} value'})
                else:
                    out[k] = walk(item, here)
            # A named value, e.g. a container's environment variable {name: DB_PASSWORD, value: ...}.
            if isinstance(v.get('name'), str) and isinstance(v.get('value'), str) and SECRET_NAME_RE.search(v['name']) \
                    and len(v['value'].strip()) >= 8 and not PLAIN_VALUE_RE.match(v['value']) \
                    and not NOT_SECRET_RE.match(v['value']) and out.get('value') == v['value']:
                del out['value']
                found.append({'path': f"{where}.{v['name']}", 'kind': 'secret in a named value'})
            return out
        if isinstance(v, list):
            return [walk(item, f'{where}[{i}]') for i, item in enumerate(v)]
        if isinstance(v, str) and len(v) >= 20:
            kinds = [kind for kind, rx in SECRET_VALUE_PATTERNS if rx.search(v)]
            if kinds:
                found.append({'path': where, 'kind': kinds[0]})
                return '[removed]'
        return v

    return walk(value, path), found


def ikey_hash(ikey):
    """App Insights keys are matched by hash so the key itself is never stored."""
    return hashlib.sha256(ikey.lower().encode()).hexdigest()[:16]


def host_type(host):
    for rx, t in _SUFFIX_TYPES:
        if rx.search(host):
            return t
    return None


PIECE, OVERLAP = 2000, 600


def find_refs(text):
    """Return the Azure references in a piece of text as a list of dicts. A long text is read in overlapping pieces, each
    reference once: no single search can then take long, whatever the text is."""
    if len(text) > PIECE:
        found = {}
        for start in range(0, len(text) - OVERLAP, PIECE - OVERLAP):
            end = start + PIECE
            # What touches the end may be cut off there: the next piece has all of it.
            for end_at, ref in _find(text, start, end):
                if end_at < end or end >= len(text):
                    found.setdefault(tuple(sorted((k, str(v)) for k, v in ref.items())), ref)
        return list(found.values())
    return [ref for _, ref in _find(text)]


def _find(text, start=0, end=sys.maxsize):
    """(where it ends, reference) for each one between start and end. What is before start still counts as its context."""
    refs = []
    for m in KEYVAULT_REF_RE.finditer(text, start, end):
        refs.append((m.end(), {'kind': 'keyvault', 'vault': (m.group(1) or m.group(3)).lower(),
                               'secret': m.group(2) or m.group(4)}))
    for m in HOST_RE.finditer(text, start, end):
        host = (m.group(1) + m.group(2)).lower()
        refs.append((m.end(), {'kind': 'host', 'host': host, 'type': host_type(host)}))
    for m in SERVING_RE.finditer(text, start, end):
        refs.append((m.end(), {'kind': 'servingEndpoint', 'host': m.group(1).lower(), 'name': m.group(2)}))
    for m in RESOURCE_ID_RE.finditer(text, start, end):
        refs.append((m.end(), {'kind': 'resourceId', 'id': m.group(0).rstrip('/').lower()}))
    for m in ACCOUNT_NAME_RE.finditer(text, start, end):
        refs.append((m.end(), {'kind': 'storageAccount', 'name': m.group(1).lower()}))
    for m in IKEY_RE.finditer(text, start, end):
        refs.append((m.end(), {'kind': 'appInsights', 'ikeyHash': ikey_hash(m.group(1))}))
    return refs


class NameMatcher:
    """Finds whole-word mentions of known resource names in text."""

    def __init__(self, names, min_length=6):
        self.names = sorted({n.lower() for n in names if n and len(n) >= min_length}, key=len, reverse=True)
        self.rx = re.compile(r'(?<![a-z0-9-])(' + '|'.join(map(re.escape, self.names)) + r')(?![a-z0-9-])', re.I) \
            if self.names else None

    def find(self, text):
        return {m.group(1).lower() for m in self.rx.finditer(text)} if self.rx else set()


def sanitize_settings(items, name_matcher=None):
    """Reduce app settings or connection strings to names plus references.

    items: [{'name': ..., 'value': ..., 'type'?: ...}] as returned by az.
    The value is dropped; only what it points at is kept.
    """
    out = []
    for item in items or []:
        name = item.get('name') or ''
        value = str(item.get('value') or '')
        refs = find_refs(value)
        if name_matcher:
            known = {r.get('name') for r in refs} | {r.get('vault') for r in refs}
            refs += [{'kind': 'name', 'name': n} for n in name_matcher.find(value) if n not in known]
        entry = {'name': name, 'refs': refs}
        if item.get('type'):
            entry['type'] = item['type']
        is_kv = any(r['kind'] == 'keyvault' for r in refs)
        entry['keyVaultReference'] = is_kv
        if not is_kv and value and SECRET_NAME_RE.search(name) and not NOT_SECRET_RE.match(value):
            entry['plainSecret'] = True
        if not is_kv and value and ('AccountKey=' in value or 'SharedAccessKey=' in value or 'Password=' in value):
            entry['plainSecret'] = True
        out.append(entry)
    return out


class ResourceIndex:
    """Resolves references from find_refs() to resources in the inventory."""

    def __init__(self, resources, databricks=None, app_insights=None):
        self.by_id = {r['id'].lower(): r for r in resources if r.get('id')}
        self.by_name = {}
        for r in resources:
            self.by_name.setdefault(r['name'].lower(), []).append(r)
        self.by_host = {}
        for w in databricks or []:
            url = ((w.get('properties') or {}).get('workspaceUrl') or '').lower()
            if url and w.get('id', '').lower() in self.by_id:
                self.by_host[url] = self.by_id[w['id'].lower()]
        self.by_ikey = {}
        for c in app_insights or []:
            h = (c.get('properties') or {}).get('ikeyHash')
            if h and c.get('id', '').lower() in self.by_id:
                self.by_ikey[h] = self.by_id[c['id'].lower()]

    def _named(self, name, rtype=None):
        matches = self.by_name.get(name.lower(), [])
        if rtype:
            typed = [r for r in matches if r['type'].lower() == rtype.lower()]
            if typed:
                return typed[0]
            # Event Hubs share the servicebus.windows.net suffix with Service Bus.
            if rtype == 'Microsoft.ServiceBus/namespaces':
                typed = [r for r in matches if r['type'].lower() == 'microsoft.eventhub/namespaces']
                if typed:
                    return typed[0]
            return None
        return matches[0] if len(matches) == 1 else None

    def resolve(self, ref):
        """Return the resource a reference points at, or None."""
        kind = ref.get('kind')
        if kind == 'resourceId':
            rid = ref['id']
            while rid.count('/') > 8 and rid not in self.by_id:  # child resource -> parent, one segment at a time
                rid = rid.rsplit('/', 1)[0]  # (child paths aren't always type/name pairs, e.g. .../delegations/microsoft.web/serverfarms)
            return self.by_id.get(rid)
        if kind == 'keyvault':
            return self._named(ref['vault'], 'Microsoft.KeyVault/vaults')
        if kind == 'storageAccount':
            return self._named(ref['name'], 'Microsoft.Storage/storageAccounts')
        if kind == 'appInsights':
            return self.by_ikey.get(ref['ikeyHash'])
        if kind == 'host':
            host = ref['host']
            if host in self.by_host:
                return self.by_host[host]
            first = host.split('.')[0]
            if ref.get('type') == 'Microsoft.Web/sites':
                first = first.split('-')[0] if first not in self.by_name and '-' in first else first
            return self._named(first, ref.get('type')) if ref.get('type') else None
        if kind == 'servingEndpoint':
            ws = self.by_host.get(ref['host'])
            return self.by_id.get(f"{ws['id']}/servingEndpoints/{ref['name']}".lower(), ws) if ws else None
        if kind == 'name':
            return self._named(ref['name'])
        return None

    def resolve_all(self, ref):
        """Like resolve(), but a plain name shared by several resources returns all of them."""
        if ref.get('kind') == 'name':
            return list(self.by_name.get(ref['name'].lower(), []))
        target = self.resolve(ref)
        return [target] if target else []

    def target_label(self, ref):
        return {'keyvault': lambda: ref['vault'], 'host': lambda: ref['host'], 'resourceId': lambda: ref['id'].rsplit('/', 1)[-1],
                'storageAccount': lambda: ref['name'], 'name': lambda: ref['name'],
                'appInsights': lambda: 'App Insights key',
                'servingEndpoint': lambda: f"{ref['host']}/serving-endpoints/{ref['name']}"}.get(ref.get('kind'), lambda: '?')()
