"""The owner's offline copy: one HTML file with the audit's data, opening without a server (fictional data)."""

import json

import pytest

import offline_copy
from tests.conftest import load_script
from tests.test_server import sign_in, web  # noqa: F401  (fixture)

TEMPLATE = '<!DOCTYPE html><html><head><script type="module">app()</script></head><body><div id="root"></div></body></html>'


@pytest.fixture
def template(tmp_path, monkeypatch):
    path = tmp_path / 'index.html'
    path.write_text(TEMPLATE)
    monkeypatch.setattr(offline_copy, 'TEMPLATE', path)
    return path


@pytest.fixture
def built(audit, config, app_gen):
    load_script('generate-dashboard-generic.py').write_dashboard_data(audit, config)
    app_gen.write_app_files(audit, config)
    return audit


def _embedded(page):
    return json.loads(page.split('window.__APPTRACE_DATA__=')[1].split(';</script>')[0].replace('<\\/', '</').replace('<\\!--', '<!--'))


def test_copy_embeds_both_pages_before_the_app(built, template):
    page, name = offline_copy.build(built)
    data = _embedded(page)
    assert set(data) == {'all', 'app'} and data['all']['kind'] == 'all' and data['app']['map']['nodes']
    assert page.index('__APPTRACE_DATA__') < page.index('<div id="root">')
    assert name.startswith('apptrace-contoso-prod-') and name.endswith('.html')


def test_text_cannot_break_out_of_the_script(built, template):
    path = built / 'dashboard-data.json'
    data = json.loads(path.read_text())
    data['list']['resources'][0]['name'] = 'x</script><script>alert(1)</script><!--'
    path.write_text(json.dumps(data))
    page, _ = offline_copy.build(built)
    assert page.count('</script>') == TEMPLATE.count('</script>') + 1  # only the data script's own end tag was added
    assert _embedded(page)['all']['list']['resources'][0]['name'].startswith('x</script>')


def test_missing_template_or_data_says_what_to_do(audit, tmp_path, monkeypatch):
    monkeypatch.setattr(offline_copy, 'TEMPLATE', tmp_path / 'nope.html')
    with pytest.raises(offline_copy.NotBuilt, match='npm ci && npm run build'):
        offline_copy.build(audit)
    (tmp_path / 'nope.html').write_text(TEMPLATE)
    with pytest.raises(FileNotFoundError, match='dashboard-data.json'):
        offline_copy.build(audit)


def test_cli_writes_the_file(built, template, tmp_path, capsys):
    out = tmp_path / 'copy.html'
    assert offline_copy.main([str(built), '-o', str(out)]) == 0
    assert '__APPTRACE_DATA__' in out.read_text() and 'whole inventory' in capsys.readouterr().out


def test_only_the_owner_downloads_it(web, server_file, built, template):  # noqa: F811
    r = sign_in(web, 'owner-pass-123').get('/api/offline-copy')
    assert r.status_code == 200 and 'attachment' in r.headers['Content-Disposition'] and b'__APPTRACE_DATA__' in r.data
    _, password = server_file.add_share('Contoso Prod')
    assert sign_in(web, password).get('/api/offline-copy').status_code == 404
    assert web.app.test_client().get('/api/offline-copy').status_code == 401
