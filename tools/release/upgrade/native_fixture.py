"""Seed and inspect the disposable profile used by native installer CI."""

from pathlib import Path
import json
import os
import sqlite3
import stat
import sys

action, engine_arg, *options = sys.argv[1:]
engine = Path(engine_arg)
sys.dont_write_bytecode = True
sys.path.insert(0, str(engine))

import betautils_models as models  # noqa: E402
import betautils_paths as paths  # noqa: E402
import betautils_upgrade_state as state  # noqa: E402

config = Path(paths.kind_dir('config'))
data = Path(paths.kind_dir('data'))
settings = config / 'betaconfig_local.py'
catalog = data / 'catalog.sqlite'
runtime = data / 'runtime'
venv = runtime / 'venv' / 'fixture-wheel'
setup = runtime / 'setup-state.json'


def require(condition, message):
    if not condition:
        raise ValueError(message)


if action == 'seed':
    import betautils_catalog_store
    os.umask(0o077)
    config.mkdir(parents=True, exist_ok=True)
    settings.write_text('default_min_track_hits = 2\n', encoding='utf-8')
    venv.parent.mkdir(parents=True, exist_ok=True)
    venv.write_bytes(b'matching pins preserve this environment')
    setup.write_text('{"package_set":"cpu","completed_before":true}', encoding='utf-8')
    store = betautils_catalog_store.Store()
    try:
        with store.write() as connection:
            connection.execute('CREATE TABLE recovery_fixture(value TEXT)')
            connection.execute('INSERT INTO recovery_fixture VALUES (?)', ('original',))
    finally:
        store.close()
elif action == 'damage':
    settings.write_text('default_min_track_hits = 1\n', encoding='utf-8')
    with sqlite3.connect(catalog) as connection:
        connection.execute('UPDATE recovery_fixture SET value = ?', ('interrupted',))
else:
    record = state.read(state.root())
    require(record['phase'] == action, f'expected {action}: {record}')
    bundle = state.root() / record['bundle']
    manifest = state.activation_manifest(state.root(), record)
    # Native fixtures change the version and sometimes runtime pins. Both
    # packages ship the same model catalog.
    pinned = models.load(engine / 'assets/models/catalog.json')
    expected_pins = {row['file']: row['sha256'] for row in models.entries(pinned)}
    require(manifest.get('prior_model_pins') == expected_pins, 'previous model pins were not retained')
    changed_python = options == ['changed-python']
    for component in ('python', 'venv'):
        require((component in manifest['entries']) == changed_python,
                f'unexpected recovery entry for {component} with {options or "matching pins"}')
    require(venv.read_bytes() == b'matching pins preserve this environment', 'venv changed')
    require(settings.read_text(encoding='utf-8') == 'default_min_track_hits = 2\n', 'settings changed')
    require(json.loads(setup.read_text(encoding='utf-8'))['completed_before'], 'setup state changed')
    with sqlite3.connect(catalog) as connection:
        require(connection.execute('SELECT value FROM recovery_fixture').fetchone()[0] == 'original',
                'catalog content changed')
    if os.name != 'nt':
        uid = os.getuid()
        require(stat.S_IMODE(state.root().stat().st_mode) == 0o700, 'recovery root is not private')
        require(all(path.stat().st_uid == uid for path in (
            state.root(), settings, catalog, setup, *bundle.iterdir()
        )), 'package manager wrote into a user profile as root')
    sys.stdout.write(str(bundle) + '\n')
