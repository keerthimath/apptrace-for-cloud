"""Write the fictional Contoso dashboard data for the web app's tests (web/src/test/*.json).

Run after changing the data shape: python3 tests/make_web_fixtures.py
"""

import copy
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

import dashboard_data as dd  # noqa: E402
from tests.conftest import load_script  # noqa: E402
from tests.fixtures import contoso  # noqa: E402


def main():
    out = ROOT / 'web' / 'src' / 'test'
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        audit = contoso.build(Path(tmp))
        config = copy.deepcopy(contoso.CONFIG)
        all_data, _ = load_script('generate-dashboard-generic.py').dashboard_data(audit, config)
        app_data, _, _ = load_script('generate-app-dashboard-generic.py').app_dashboard_data(audit, config)
    for name, data in (('contoso-all.json', all_data), ('contoso-app.json', app_data)):
        data = {**data, 'generated': '2026-01-01T10:00:00'}  # stable files
        (out / name).write_text(dd.dumps(data) + '\n', encoding='utf-8')
        print('wrote', out / name)


if __name__ == '__main__':
    main()
