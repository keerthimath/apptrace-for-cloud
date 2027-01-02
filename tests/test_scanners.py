"""Code repository and Confluence scanning: input checks, page and diagram parsing, folder limits and secrets."""

import base64
import json
import tracemalloc
import urllib.parse
import zlib

import pytest

import confluence
import confluence_scan
import repo_scan
from azure_refs import NameMatcher, ResourceIndex


@pytest.mark.parametrize('entry,ok', [
    ({'url': 'https://dev.azure.com/org/proj/_git/repo', 'branch': 'main'}, True),
    ({'url': 'git@github.com:org/repo.git'}, True),
    ({'url': 'file:///etc/passwd'}, False),
    ({'url': 'https://x.example/r', 'branch': '../oops'}, False),
    ({'path': 'relative/folder'}, False),
    ({'path': '/abs', 'paths': ['infra', 'src/api']}, True),
    ({'path': '/abs', 'paths': ['../etc']}, False),
])
def test_repository_entries_are_validated(entry, ok):
    assert (repo_scan.clean_entry(entry) is not None) == ok


def test_repo_scan_limits_to_folders_and_reports_secrets(tmp_path):
    (tmp_path / 'infra').mkdir()
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'infra' / 'main.bicep').write_text("name: 'stordersprod'\nvar c = 'AccountKey=" + 'B' * 60 + "=='\n")
    (tmp_path / 'docs' / 'notes.md').write_text('stordersprod is also mentioned here\n')
    res = [{'id': '/subscriptions/0/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/stordersprod',
            'name': 'stordersprod', 'type': 'Microsoft.Storage/storageAccounts'}]
    files, refs, unresolved, _, _, secrets = repo_scan.scan_repo(tmp_path, 'repo', ResourceIndex(res),
                                                                 NameMatcher(['stordersprod']), [], ['infra'])
    assert files == 1
    assert {r['path'] for r in refs} == {'infra/main.bicep'}
    assert secrets == [{'repo': 'repo', 'path': 'infra/main.bicep', 'kinds': ['storage account key']}]


def test_confluence_settings_are_validated():
    s = confluence.clean_settings({'url': 'https://wiki.example.com/confluence/', 'spaces': 'ENG, DATA',
                                   'pages': '123\nhttps://wiki.example.com/pages/viewpage.action?pageId=456'})
    assert s['url'] == 'https://wiki.example.com/confluence' and s['spaces'] == ['ENG', 'DATA'] and len(s['pages']) == 2
    with pytest.raises(ValueError):
        confluence.clean_settings({'url': 'https://wiki.example.com', 'spaces': 'not a key!'})
    with pytest.raises(ValueError):
        confluence.clean_settings({'url': 'https://wiki.example.com', 'pages': 'not a link'})
    assert confluence.clean_settings({'url': ''}) is None


def test_page_links_resolve_to_ids():
    class FakeClient:
        def get(self, path, params=None):
            assert params == {'spaceKey': 'ENG', 'title': 'Orders Design', 'type': 'page'}
            return {'results': [{'id': '789'}]}
    c = FakeClient()
    assert confluence.page_id_for(c, '123') == '123'
    assert confluence.page_id_for(c, 'https://w.example/pages/viewpage.action?pageId=456') == '456'
    assert confluence.page_id_for(c, 'https://w.example/spaces/ENG/pages/321/Orders') == '321'
    assert confluence.page_id_for(c, 'https://w.example/display/ENG/Orders+Design') == '789'


def test_page_text_keeps_links_and_diagrams_are_decoded():
    text = confluence_scan.page_text('<p>See <a href="https://stordersprod.blob.core.windows.net">blob</a></p>')
    assert 'stordersprod.blob.core.windows.net' in text
    model = '<mxGraphModel><root><mxCell id="2" value="kv-orders-prod.vault.azure.net"/></root></mxGraphModel>'
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = base64.b64encode(comp.compress(urllib.parse.quote(model).encode()) + comp.flush()).decode()
    drawio = f'<mxfile><diagram name="d">{packed}</diagram></mxfile>'.encode()
    assert 'kv-orders-prod.vault.azure.net' in confluence_scan.diagram_text(drawio, 'application/vnd.jgraph.mxfile')


def test_tokens_go_to_the_credential_store(no_credential_store):
    confluence.save_token('https://wiki.example.com', 'abc123')
    assert confluence.get_token('https://wiki.example.com') == 'abc123'
    repo_scan.save_token('pat456')
    assert repo_scan.saved_token() == 'pat456'
    with pytest.raises(ValueError):
        confluence.save_token('https://wiki.example.com', 'has spaces in it')


def test_child_type_skip_rules():
    from collect_details import CHILD_SKIP_RE
    for name in ('deployments', 'apis', 'queues', 'pipelines', 'linkedservices', 'sqlDatabases', 'eventhubs', 'slots'):
        assert not CHILD_SKIP_RE.search(name), name
    for name in ('listKeys', 'secrets', 'namedValues', 'federatedIdentityCredentials', 'diagnosticSettings',
                 'blobServices', 'SOA', 'extensions', 'users', 'backupShortTermRetentionPolicies'):
        assert CHILD_SKIP_RE.search(name), name


def test_child_rows_scrub_secrets_and_add_model_details():
    from collect_details import child_rows
    parent = {'id': '/subscriptions/0/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/ai',
              'type': 'Microsoft.CognitiveServices/accounts'}
    item = {'id': parent['id'] + '/deployments/chat', 'name': 'chat', 'type': 'Microsoft.CognitiveServices/accounts/deployments',
            'sku': {'name': 'GlobalStandard', 'capacity': 50},
            'properties': {'model': {'name': 'gpt-chat', 'version': '1', 'format': 'OpenAI'}, 'provisioningState': 'Succeeded',
                           'note': 'DefaultEndpointsProtocol=https;AccountName=x;AccountKey=' + 'A' * 86 + '==;'}}
    [row] = child_rows(parent, 'deployments', '2024-10-01', [item])
    assert row['model'] == 'gpt-chat' and row['capacity'] == 50 and row['state'] == 'Succeeded'
    assert row.get('_secretsFound') and 'A' * 86 not in json.dumps(row)


def test_a_small_diagram_cannot_fill_the_memory():
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    inner = base64.b64encode(comp.compress(b'<mxGraphModel>' + b' ' * 200_000_000) + comp.flush()).decode()
    tracemalloc.start()
    confluence_scan.diagram_text(f'<mxfile><diagram>{inner}</diagram></mxfile>'.encode(), 'drawio')
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 60_000_000
