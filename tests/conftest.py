import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from tests.fixtures import contoso  # noqa: E402


def load_script(filename):
    """Import one of the hyphen-named generator scripts in src/."""
    spec = importlib.util.spec_from_file_location(filename.replace('-', '_')[:-3], ROOT / 'src' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def no_credential_store(monkeypatch):
    """Tests never read or write the real Keychain / credential store."""
    import keychain
    stored = {}

    class FakeKeyring:  # stands in for the OS store; keychain.py's own checks still run
        get_password = staticmethod(lambda service, account: stored.get((service, account)))
        set_password = staticmethod(lambda service, account, secret: stored.__setitem__((service, account), secret))
    monkeypatch.setattr(keychain, 'MACOS', False)
    monkeypatch.setattr(keychain, 'keyring', FakeKeyring)
    return stored


@pytest.fixture
def audit(tmp_path):
    return contoso.build(tmp_path)


@pytest.fixture
def config():
    import copy
    return copy.deepcopy(contoso.CONFIG)


@pytest.fixture
def app_gen():
    return load_script('generate-app-dashboard-generic.py')


@pytest.fixture
def server_file(tmp_path, monkeypatch):
    """admin.py with its passwords and shares in a temporary file."""
    import admin
    monkeypatch.setattr(admin, 'SERVER_FILE', tmp_path / 'server.json')
    return admin
