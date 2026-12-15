"""Installed-update admission and migration with disposable profile data."""

from contextlib import closing
from copy import deepcopy
import hashlib
from io import BytesIO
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
from betautils_config_store import ConfigStore, moved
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
        self.enterContext(config_harness.shipped())
        self.seed_catalog(6)
        store = ConfigStore()
        text = self.settings.read_text(encoding='utf-8')
        target_keys = store.evaluate(text).keys
        cases = (
            ('', [], 'neither'),
            ('encode_crf = 29\n', ['encode'], 'reencode'),
            ('enable_betasuite_watermark = True\nencode_crf = 29\n', ['censor', 'encode'], 'rerender'),
            ('global_min_prob = 0.11\nenable_betasuite_watermark = True\n', ['detection', 'censor'], 'redetect'),
        )
        for old_settings, changed_keys, expected in cases:
            with self.subTest(expected=expected):
                prior = store.evaluate(text + old_settings)
                self.assertEqual(prior.errors, [])
                self.assertEqual(set(prior.keys), {'detection', 'censor', 'encode'})
                for key in prior.keys.values():
                    self.assertIsInstance(key, str)
                    self.assertTrue(key)
                self.assertEqual(moved(prior.keys, target_keys), changed_keys)
                state.write(self.directory, {**self.record, 'keys_before': prior.keys})
                self.assertEqual(self.activate()['regeneration'], expected)
                self.assertEqual(state.read(self.directory)['regeneration'], expected)
                self.assertEqual(self.activate()['regeneration'], expected)
                self.assertEqual(self.output.read_bytes(), b'rendered')

    def test_prior_settings_reject_a_floor_above_an_effective_label_cutoff(self):
        self.enterContext(config_harness.shipped())
        text = self.settings.read_text(encoding='utf-8')
        prior = ConfigStore().evaluate(text + 'global_min_prob = 0.19\nenable_betasuite_watermark = True\n')
        self.assertIn({
            'code': 'config.rule',
            'params': {
                'path': 'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob',
                'rule': 'min_prob.label_below_floor',
                'received': 0.14,
                'comparison_path': 'global_min_prob',
                'comparison_value': 0.19,
            },
        }, [error.as_error() for error in prior.errors])

    def test_regeneration_is_unknown_when_recovery_has_no_prior_keys(self):
        self.seed_catalog(6)
        state.write(self.directory, {**self.record, 'keys_before': None})
        self.assertEqual(self.activate()['regeneration'], 'unknown')
        self.assertEqual(state.read(self.directory)['regeneration'], 'unknown')
        self.assertEqual(self.activate()['regeneration'], 'unknown')
        self.runtime_check.assert_called_once_with('cpu', self.logger)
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

    def model_fixture(self, prior_pin=None, detector_path=None, *, missing_person=False):
        # Use the real selection and installation code with small synthetic weights.
        self.models.side_effect = self.plan_models
        pinned = deepcopy(models.load())
        self.enterContext(patch.object(models, '_catalog', pinned))
        detector = models.entry('nudenet-320n', pinned)
        person = models.entry('rf-detr-seg-nano', pinned)
        target = b'target model bytes'
        detector.update(size=len(target), sha256=hashlib.sha256(target).hexdigest())
        path = Path(models.install_path(detector))
        path.parent.mkdir(parents=True)
        if not missing_person:
            person.update(size=len(target), sha256=detector['sha256'])
            Path(models.install_path(person)).write_bytes(target)
        manifest_path = self.directory / self.record['bundle'] / 'manifest.json'
        manifest = json.loads(manifest_path.read_bytes())
        if prior_pin is not None:
            manifest['prior_model_pins'] = {detector['file']: prior_pin}
        contents = json.dumps(manifest).encode()
        manifest_path.write_bytes(contents)
        self.record['manifest_sha256'] = hashlib.sha256(contents).hexdigest()
        state.write(self.directory, self.record)
        settings = self.settings.read_text(encoding='utf-8')
        settings += ("detector_backend = {'selected': 'nudenet_v3', 'nudenet_v3': "
                     f"{{'model_variant': '320n', 'model_path': {str(detector_path or path)!r}}}}}\n")
        settings += "person_backend = {'selected': 'rf_detr_seg', 'rf_detr_seg': {'model_variant': 'nano'}}\n"
        self.settings.write_text(settings, encoding='utf-8')
        network = self.enterContext(patch('urllib.request.urlopen', autospec=True))
        network.side_effect = AssertionError('unexpected model download')
        return detector, person, path, target, network

    def assert_kept_on_activation(self, path, network):
        contents, mtime = path.read_bytes(), path.stat().st_mtime_ns
        identity = hashlib.sha256(contents).hexdigest()
        store = ConfigStore()
        keys = store.evaluate(self.settings.read_text(encoding='utf-8')).keys
        self.record['keys_before'] = keys
        state.write(self.directory, self.record)
        for _ in range(2):
            self.assertEqual(self.activate()['models'], [])
            self.assertEqual(state.read(self.directory)['regeneration'], 'neither')
            self.assertEqual(models.file_identity(str(path)), identity)
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (contents, mtime))
        network.assert_not_called()

    def test_app_only_activation_keeps_canonical_override_at_unchanged_pin(self):
        target_pin = hashlib.sha256(b'target model bytes').hexdigest()
        _, _, path, _, network = self.model_fixture(prior_pin=target_pin)
        path.write_bytes(b'user model')
        self.assert_kept_on_activation(path, network)

    def test_activation_keeps_canonical_override_even_when_the_catalog_pin_changed(self):
        old_pin = hashlib.sha256(b'old pinned model').hexdigest()
        _, _, path, _, network = self.model_fixture(prior_pin=old_pin)
        path.write_bytes(b'user model')
        self.assert_kept_on_activation(path, network)

    def test_legacy_record_keeps_existing_canonical_model(self):
        _, _, path, _, network = self.model_fixture()
        path.write_bytes(b'old bytes with unknown provenance')
        self.assert_kept_on_activation(path, network)

    def test_legacy_record_offers_genuinely_missing_managed_detector(self):
        detector, _, path, target, network = self.model_fixture()
        self.assertEqual(self.activate()['models'], [activation.model_offer(detector)])
        self.assertEqual(state.read(self.directory)['phase'], 'installed')
        network.assert_not_called()
        self.download_from_fixture(network, target)
        self.assertEqual(self.activate(consent=[f"{detector['id']}:{detector['sha256']}"])['models'], [])
        self.assertEqual(path.read_bytes(), target)
        self.assertNotIn('activation_absent_models', state.read(self.directory))

    def test_missing_detector_at_unchanged_pin_does_not_record_absence(self):
        target_pin = hashlib.sha256(b'target model bytes').hexdigest()
        detector, _, path, target, network = self.model_fixture(prior_pin=target_pin)
        self.download_from_fixture(network, target)
        self.assertEqual(self.activate(consent=[f"{detector['id']}:{detector['sha256']}"])['models'], [])
        self.assertEqual(path.read_bytes(), target)
        self.assertNotIn('activation_absent_models', state.read(self.directory))

    def test_selected_unchanged_pinned_detector_is_kept_with_person_windows_off(self):
        target_pin = hashlib.sha256(b'target model bytes').hexdigest()
        _, person, path, target, network = self.model_fixture(prior_pin=target_pin, missing_person=True)
        path.write_bytes(target)
        self.assertFalse(Path(models.install_path(person)).exists())
        self.assert_kept_on_activation(path, network)
        self.assertEqual(models.in_use()['person'], person['id'])

    def test_custom_detector_is_kept_and_missing_custom_detector_is_rejected(self):
        custom = self.profile / 'custom.onnx'
        _, _, _, _, network = self.model_fixture(detector_path=custom)
        with self.assertRaisesRegex(ValueError, 'Configured custom detector model is missing'):
            self.activate()
        custom.write_bytes(b'custom detector')
        self.assert_kept_on_activation(custom, network)

    def set_person_windows(self, reverse, enabled, custom=None):
        if custom is not None:
            settings = self.settings.read_text(encoding='utf-8').replace(
                "'model_variant': 'nano'", f"'model_variant': 'nano', 'model_path': {str(custom)!r}")
            self.settings.write_text(settings, encoding='utf-8')
        with self.settings.open('a', encoding='utf-8') as stream:
            stream.write(f"reverse = {{'enabled': {reverse}, 'person_windows': {{'enabled': {enabled}}}}}\n")

    def test_missing_custom_person_model_is_ignored_when_reverse_is_off(self):
        _, _, path, target, network = self.model_fixture(missing_person=True)
        path.write_bytes(target)
        self.set_person_windows(False, True, self.profile / 'absent-person.onnx')
        self.assert_kept_on_activation(path, network)

    def test_missing_managed_person_model_is_ignored_when_only_reverse_is_on(self):
        _, _, path, target, network = self.model_fixture(missing_person=True)
        path.write_bytes(target)
        self.set_person_windows(True, False)
        self.assert_kept_on_activation(path, network)

    def test_enabled_missing_managed_person_weight_is_offered(self):
        _, person, path, target, network = self.model_fixture(missing_person=True)
        path.write_bytes(target)
        self.set_person_windows(True, True)
        self.assertEqual(self.activate()['models'], [activation.model_offer(person)])
        self.assertEqual(state.read(self.directory)['phase'], 'installed')
        network.assert_not_called()

    def test_enabled_missing_custom_person_weight_still_fails_validation(self):
        _, _, path, target, network = self.model_fixture(missing_person=True)
        path.write_bytes(target)
        self.set_person_windows(True, True, self.profile / 'absent-person.onnx')
        with self.assertRaisesRegex(ValueError, 'person model .*absent-person.onnx is missing'):
            self.activate()
        self.assertEqual(state.read(self.directory)['phase'], 'installed')
        network.assert_not_called()

    def test_changed_prior_pin_requires_exact_consent_and_retains_old_bytes_on_retry(self):
        old = b'old pinned model'
        prior_pin = hashlib.sha256(old).hexdigest()
        detector, _, path, target, network = self.model_fixture(prior_pin=prior_pin)
        path.write_bytes(old)
        offered = [activation.model_offer(detector)]
        consent = [f"{detector['id']}:{detector['sha256']}"]
        self.assertEqual(self.activate()['models'], offered)
        self.assertEqual(self.activate(consent=[f"{detector['id']}:{prior_pin}"])['models'], offered)
        network.assert_not_called()
        self.assertEqual(path.read_bytes(), old)
        self.assertNotIn('activation_models', state.read(self.directory))
        for body in (b'?' * len(target), target):
            self.download_from_fixture(network, body)
            if body != target:
                with self.assertRaises(models.ModelError) as error:
                    self.activate(consent=consent)
                self.assertEqual(error.exception.code, 'model.hash_mismatch')
                self.assertEqual(path.read_bytes(), old)
            else:
                with patch.object(activation, 'activate_catalog', side_effect=InterruptedError):
                    with self.assertRaises(InterruptedError):
                        self.activate(consent=consent)
                self.assertEqual(path.read_bytes(), target)
            self.assertEqual(state.read(self.directory)['phase'], 'installed')
        bundle = self.directory / self.record['bundle']
        self.assertEqual(state.read(self.directory)['activation_models'], {path.name: prior_pin})
        self.assertEqual((bundle / 'activation-models' / prior_pin).read_bytes(), old)
        self.assertEqual(self.activate()['models'], [])
        self.assertEqual(state.read(self.directory)['phase'], 'activated')
        self.assertEqual(network.call_count, 2)

    def download_from_fixture(self, network, payload):
        response = BytesIO(payload)
        response.status = 200
        network.side_effect = None
        network.return_value = response

    def test_missing_detector_at_changed_pin_records_absence_before_download_and_retries(self):
        old = b'old pinned model'
        prior_pin = hashlib.sha256(old).hexdigest()
        detector, _, path, target, network = self.model_fixture(prior_pin=prior_pin)
        consent = [f"{detector['id']}:{detector['sha256']}"]
        journal = {path.name: detector['sha256']}
        self.assertEqual(self.activate()['models'], [activation.model_offer(detector)])
        self.assertNotIn('activation_absent_models', state.read(self.directory))
        network.assert_not_called()

        def interrupt_install(model_id):
            self.assertEqual(model_id, detector['id'])
            record = state.read(self.directory)
            self.assertEqual(record['activation_absent_models'], journal)
            self.assertNotIn('activation_models', record)
            self.assertFalse(path.exists())
            raise InterruptedError()

        with patch.object(models, 'install', side_effect=interrupt_install):
            with self.assertRaises(InterruptedError):
                self.activate(consent=consent)
        original = state.read(self.directory)
        path.write_bytes(old)
        self.download_from_fixture(network, target)
        with patch.object(activation, 'activate_catalog', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.activate(consent=consent)
        self.assertEqual(state.read(self.directory), original)
        self.assertEqual(path.read_bytes(), target)
        self.assertEqual(self.activate()['models'], [])
        self.assertEqual(state.read(self.directory)['activation_absent_models'], journal)
        network.assert_called_once()

    def test_existing_directory_at_model_path_is_not_recorded_as_absent(self):
        detector, _, path, _, _ = self.model_fixture(prior_pin='a' * 64)
        path.mkdir()
        activation.preserve_model(self.directory, self.record, detector, path, prior_pin='a' * 64)
        self.assertNotIn('activation_absent_models', state.read(self.directory))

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
