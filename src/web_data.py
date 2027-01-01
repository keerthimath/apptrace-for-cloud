"""The two scripts that turn an audit into the dashboards' data, loaded for the servers, and the files they write."""

import importlib.util
from pathlib import Path

DATA_FILES = {'all': 'dashboard-data.json', 'app': 'app-data.json'}


def load_generator(filename):
    spec = importlib.util.spec_from_file_location(filename[:-3].replace('-', '_'), Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ALL_GENERATOR = load_generator('generate-dashboard-generic.py')
APP_GENERATOR = load_generator('generate-app-dashboard-generic.py')
