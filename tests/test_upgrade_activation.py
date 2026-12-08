"""Installed-update admission and migration with disposable profile data."""

from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import betaengine
import betautils_catalog_store as catalog
from betautils_config_store import ConfigStore
import betautils_models as models
import betautils_paths as paths
import betautils_protocol as protocol
import betautils_runlock as runlock
import betautils_upgrade_activation as activation
import betautils_upgrade_state as state
from betautils_version import get_version
from tests import config_harness


class ActivationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(config_harness.preserved())
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.profile = Path(scratch).resolve()
        environment = {
            'HOME': scratch, 'USERPROFILE': scratch, 'LOCALAPPDATA': scratch,
            'XDG_CONFIG_HOME': str(self.profile / 'config'),
            'XDG_DATA_HOME': str(self.profile / 'data'),
            'XDG_STATE_HOME': str(self.profile / 'state'),
            'XDG_CACHE_HOME': str(self.profile / 'cache'),
            'BETASUITE_DATA_ROOT': '',
            'BETASUITE_CACHE_DIR': str(self.profile / 'cache'),
            'BETASUITE_INPUT_DIR': str(self.profile / 'input'),
            'BETASUITE_OUTPUT_DIR': str(self.profile / 'output'),
        }
        self.enterContext(patch.dict(os.environ, environment))
        os.environ.pop('BETASUITE_LOCAL_CONFIG', None)
        self.enterContext(patch.object(runlock, 'library_paths', return_value=[str(self.profile / 'run.lock')]))
        self.directory = state.root()
        self.runtime = Path(paths.kind_dir('data')) / 'runtime'
        self.settings = Path(paths.kind_dir('config')) / 'betaconfig_local.py'
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("items_to_censor = ['exposed_vulva']\n", encoding='utf-8')
        self.runtime.mkdir(parents=True)
        self.setup = self.runtime / 'setup-state.json'
        self.setup.write_text('{"format":1,"package_set":"cpu","completed_before":true}', encoding='utf-8')
        self.venv = self.runtime / 'venv' / 'wheel'
        self.venv.parent.mkdir()
        self.venv.write_bytes(b'previous wheels')
        self.output = self.profile / 'output' / 'existing.mp4'
        self.output.parent.mkdir()
        self.output.write_bytes(b'rendered')
        self.catalog = catalog.default_path()
        bundle = self.directory / 'bundle-fixture'
        bundle.mkdir(parents=True)
        identity = {'kind': 'nsis' if os.name == 'nt' else 'deb', 'old_version': '1.0.0',
                    'target_version': get_version()}
        manifest = json.dumps({'identity': identity, 'runtime': str(self.runtime), 'entries': {}}).encode()
        (bundle / 'manifest.json').write_bytes(manifest)
        self.record = {'format': 1, **identity, 'phase': 'installed', 'bundle': bundle.name,
                       'manifest_sha256': hashlib.sha256(manifest).hexdigest(),
                       'future_field': {'value': [1, 2]}}
        state.write(self.directory, self.record)
        self.logger = Mock(spec=logging.Logger)
        self.runtime_check = self.enterContext(patch.object(activation, 'check_runtime'))
        self.plan_models = activation.required_models
        self.models = self.enterContext(patch.object(activation, 'required_models', return_value=[]))

    def activate(self, *, release=None, wire=1, consent=(), package_set='cpu'):
        return activation.activate(release or get_version(), wire, package_set, consent, self.logger)

    def seed_catalog(self, schema):
        with closing(sqlite3.connect(self.catalog)) as db, db:
            catalog.migrate(db, migrations=catalog.MIGRATIONS[:schema], clock=lambda: 12)
            db.execute("INSERT INTO items(hash, size, name, added_at) VALUES ('sample', 8, 'still.png', 12)")
            db.execute("""INSERT INTO runs(hash, path, started_at, ended_at, outcome, timing)
                          VALUES ('sample', 'still.png', 12, 13, 'processed', '{"decode": 1}')""")
            db.execute("""INSERT INTO feedback(hash, at_seconds, verdict, detection_key, censor_key,
                          encode_key, created_at) VALUES ('sample', 2, 'missed', 'detect', 'censor', 'encode', 12)""")
            db.execute("""INSERT INTO outputs(hash, path, detection_key, censor_key, encode_key, seen_at)
                          VALUES ('sample', ?, 'detect', 'censor', 'encode', 12)""", (str(self.output),))
            if schema >= 6:
                db.execute("UPDATE items SET kind = 'photo'")
                db.execute("INSERT INTO stickers VALUES ('sticker', 'sticker.png', 'Sticker', 2, 3, 12)")
                db.execute("INSERT INTO sticker_tags VALUES ('sticker', 'exposed_vulva')")

    def assert_admission_closed(self):
        self.assertTrue(state.blocks_writes())
        with self.assertRaises(runlock.RunLocked):
            runlock.acquire_library('test')
        with self.assertRaises(catalog.CatalogError):
            catalog.Store()
        self.assertEqual(betaengine.main(['serve']), 2)

    def test_matching_target_migrates_catalog_and_preserves_profile_and_unknown_record_fields(self):
        self.seed_catalog(4)
        self.assert_admission_closed()
        files = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in (self.settings, self.setup, self.venv, self.output)}
        self.assertEqual(self.activate()['models'], [])
        self.assertEqual(state.read(self.directory), {**self.record, 'phase': 'activated', 'regeneration': 'unknown'})
        self.assertFalse(state.blocks_writes())
        with runlock.acquire_library('test'), closing(sqlite3.connect(self.catalog)) as db:
            self.assertEqual(db.execute('SELECT kind FROM items').fetchall(), [('photo',)])
            self.assertEqual(db.execute('SELECT version FROM schema_migrations WHERE version > 4').fetchall(), [(5,), (6,)])
            self.assertEqual(db.execute('SELECT outcome, timing FROM runs').fetchall(), [('processed', '{"decode": 1}')])
            self.assertEqual(db.execute('SELECT verdict, at_seconds FROM feedback').fetchall(), [('missed', 2.0)])
            self.assertEqual(db.execute('SELECT path FROM outputs').fetchall(), [(str(self.output),)])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sticker_tags').fetchall(), [(0,)])
        self.assertEqual(self.activate()['models'], [])
        self.runtime_check.assert_called_once_with('cpu', self.logger)
        for path, values in files.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), values)

    def test_regeneration_uses_effective_cache_keys_and_keeps_outputs(self):
        self.seed_catalog(6)
        store = ConfigStore()
        text = self.settings.read_text(encoding='utf-8')
        cases = (
            ('', 'neither'),
            ('encode_crf = 29\n', 'reencode'),
            ('enable_betasuite_watermark = True\nencode_crf = 29\n', 'rerender'),
            ('global_min_prob = 0.19\nenable_betasuite_watermark = True\n', 'redetect'),
        )
        for old_settings, expected in cases:
            with self.subTest(expected=expected):
                old_keys = store.evaluate(text + old_settings).keys
                state.write(self.directory, {**self.record, 'keys_before': old_keys})
                self.assertEqual(self.activate()['regeneration'], expected)
                self.assertEqual(state.read(self.directory)['regeneration'], expected)
                self.assertEqual(self.activate()['regeneration'], expected)
                self.assertEqual(self.output.read_bytes(), b'rendered')

    def test_schema_at_target_keeps_sticker_metadata_and_gpu_selection(self):
        self.seed_catalog(6)
        self.setup.write_text('{"format":1,"package_set":"gpu","completed_before":true}', encoding='utf-8')
        self.activate(package_set='gpu')
        self.runtime_check.assert_called_once_with('gpu', self.logger)
        with closing(sqlite3.connect(self.catalog)) as db:
            self.assertEqual(db.execute('SELECT file, width, height FROM stickers').fetchall(), [('sticker.png', 2, 3)])
            self.assertEqual(db.execute('SELECT label FROM sticker_tags').fetchall(), [('exposed_vulva',)])
        self.assertEqual(json.loads(self.setup.read_bytes())['package_set'], 'gpu')

    def test_missing_configured_model_requires_consent_for_that_hash(self):
        self.seed_catalog(4)
        model = {'id': 'selected', 'file': 'selected.onnx', 'size': 3, 'sha256': 'b' * 64}
        self.models.return_value = [model]
        downloads = Path(paths.kind_dir('cache')) / 'setup-downloads'
        downloads.mkdir(parents=True)
        (downloads / 'part').write_bytes(b'resumable download')
        with patch.object(models, 'install') as install:
            expected = {'id': 'selected', 'size': 3, 'sha256': 'b' * 64}
            self.assertEqual(self.activate()['models'], [expected])
            self.assertEqual(self.activate(consent=['selected:' + 'a' * 64])['models'], [expected])
            install.assert_not_called()
            self.assertTrue(downloads.exists())
            self.assert_admission_closed()
            with closing(sqlite3.connect(self.catalog)) as db:
                self.assertEqual(catalog.schema_version(db), 4)
            self.assertEqual(self.activate(consent=['selected:' + 'b' * 64])['models'], [])
            install.assert_called_once_with('selected')
            self.assertFalse(downloads.exists())

    def test_configured_model_offer_ignores_other_missing_models(self):
        chosen = {'id': 'configured', 'file': 'configured.onnx', 'size': 3, 'sha256': 'c' * 64}
        other = {'id': 'alternate', 'file': 'alternate.onnx', 'size': 3, 'sha256': 'd' * 64}
        with (patch.object(models, 'load', return_value={'models': [chosen, other]}),
              patch.object(models, 'in_use', return_value={'detector': None, 'person': 'configured', 'custom': {}})):
            self.assertEqual(self.plan_models(models), [chosen])

    def test_interruption_after_migration_resumes_without_reapplying_it(self):
        self.seed_catalog(4)
        with patch.object(state, 'write', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.activate()
        self.assert_admission_closed()
        with closing(sqlite3.connect(self.catalog)) as db:
            previous = db.execute('SELECT * FROM schema_migrations').fetchall()
        self.activate()
        with closing(sqlite3.connect(self.catalog)) as db:
            self.assertEqual(db.execute('SELECT * FROM schema_migrations').fetchall(), previous)
        self.assertEqual(state.read(self.directory)['phase'], 'activated')

    def test_interruption_before_publishing_the_first_catalog_keeps_it_absent(self):
        with patch.object(activation.backup, 'restore_upgrade_snapshot', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.activate()
        self.assertFalse(Path(self.catalog).exists())
        self.assert_admission_closed()
        self.activate()
        with closing(sqlite3.connect(self.catalog)) as db:
            self.assertEqual(catalog.schema_version(db), catalog.LATEST_VERSION)

    def test_unknown_setup_format_incomplete_setup_and_wrong_package_selection_block(self):
        for invalid in (
            {'format': 2, 'package_set': 'cpu', 'completed_before': True},
            {'format': 1, 'package_set': 'cpu'},
            {'format': 1, 'package_set': 'gpu', 'completed_before': True},
        ):
            with self.subTest(invalid=invalid):
                self.setup.write_text(json.dumps(invalid), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'setup-state|first-run'):
                    self.activate()
                self.assertEqual(state.read(self.directory), self.record)
        self.runtime_check.assert_not_called()

    def test_incompatible_shell_protocol_target_and_recovery_phase_cannot_activate(self):
        with self.assertRaisesRegex(ValueError, 'disagrees'):
            self.activate(release='9.0.0')
        with self.assertRaises(protocol.ProtocolError):
            self.activate(wire=999)
        state.write(self.directory, {**self.record, 'target_version': '9.0.0'})
        with self.assertRaisesRegex(ValueError, 'No installed upgrade'):
            self.activate()
        for phase in ('preparing', 'prepared', 'restoring', 'restored'):
            state.write(self.directory, {**self.record, 'phase': phase})
            with self.assertRaisesRegex(ValueError, 'No installed upgrade'):
                self.activate()
            self.assertEqual(state.read(self.directory)['phase'], phase)
        self.runtime_check.assert_not_called()

    def test_newer_catalog_bad_settings_and_failed_import_keep_writers_closed(self):
        self.seed_catalog(4)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute(f'PRAGMA user_version = {catalog.LATEST_VERSION + 1}')
        before = Path(self.catalog).read_bytes()
        with self.assertRaises(catalog.CatalogError):
            self.activate()
        self.assertEqual(Path(self.catalog).read_bytes(), before)
        self.settings.write_text('items_to_censor = 999\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'items_to_censor'):
            self.activate()
        self.runtime_check.side_effect = ImportError('broken runtime')
        with self.assertRaisesRegex(ImportError, 'broken runtime'):
            self.activate()
        self.assert_admission_closed()
