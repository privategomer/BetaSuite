"""Exercise installer recovery with a synthetic profile and whole catalog."""

from contextlib import closing, contextmanager, nullcontext
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import venv

from tools.release.upgrade import recovery as upgrade
import betautils_catalog_store as catalog
import betautils_models as models
import betautils_runlock as runlock
import betautils_upgrade_state as state


class WindowsLocationTest(unittest.TestCase):
    def test_native_engine_unquotes_registered_install_location(self):
        with tempfile.TemporaryDirectory(prefix='install folder ') as scratch:
            registry = Mock()
            registry.QueryValueEx.return_value = (f'"{scratch}"', 1)
            registry.OpenKey.return_value.__enter__ = Mock()
            registry.OpenKey.return_value.__exit__ = Mock()
            with patch.dict(sys.modules, winreg=registry):
                self.assertEqual(upgrade.native_engine('nsis'), Path(scratch) / 'engine')


@unittest.skipUnless(os.name == 'nt', 'Windows managed Python junctions')
class WindowsJunctionTest(unittest.TestCase):
    def setUp(self):
        from _winapi import CreateJunction

        self.create_junction = CreateJunction
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix='upgrade junctions '))
        self.root = Path(scratch).resolve()
        self.runtime = self.root / 'runtime'
        self.python = self.runtime / 'python'
        self.direct = self.python / 'cpython-3.12.14-windows-x86_64-none'
        self.alias = self.python / 'cpython-3.12-windows-x86_64-none'
        self.direct.mkdir(parents=True)
        (self.direct / 'python.exe').write_bytes(b'fixture Python')

    def test_selects_direct_interpreter_without_entering_managed_alias(self):
        self.create_junction(str(self.direct), str(self.alias))
        self.assertTrue(self.alias.is_junction())
        self.assertEqual(upgrade.windows_python(self.runtime), self.direct / 'python.exe')

    def test_refuses_external_unexpected_and_chained_aliases(self):
        external = self.root / self.direct.name
        wrong_minor = self.python / 'cpython-3.11.14-windows-x86_64-none'
        nested = self.direct / self.direct.name
        for target in (external, wrong_minor, nested):
            target.mkdir()
            (target / 'python.exe').write_bytes(b'unexpected Python')
        for alias, target in ((self.alias, external), (self.alias, wrong_minor), (self.alias, nested),
                              (self.python / 'unexpected', self.direct)):
            with self.subTest(alias=alias, target=target):
                self.create_junction(str(target), str(alias))
                try:
                    with self.assertRaises(upgrade.Refused):
                        upgrade.windows_python(self.runtime)
                    with self.assertRaises(upgrade.Refused):
                        upgrade.inventory(self.python, self.runtime)
                finally:
                    alias.rmdir()
        shutil.rmtree(self.direct)
        self.create_junction(str(external), str(self.direct))
        self.create_junction(str(self.direct), str(self.alias))
        with self.assertRaises(upgrade.Refused):
            upgrade.windows_python(self.runtime)

    def test_profile_paths_and_other_runtime_locations_still_reject_junctions(self):
        self.create_junction(str(self.direct), str(self.alias))
        with self.assertRaises(upgrade.Refused):
            upgrade.checked(self.alias / 'python.exe')
        elsewhere = self.runtime / 'venv'
        elsewhere.mkdir()
        self.create_junction(str(self.direct), str(elsewhere / self.alias.name))
        with self.assertRaises(upgrade.Refused):
            upgrade.inventory(elsewhere, self.runtime)


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        if os.name != 'nt':
            self.addCleanup(os.umask, os.umask(0o077))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        environment = {
            'HOME': str(root), 'USERPROFILE': str(root), 'LOCALAPPDATA': str(root),
            'XDG_CONFIG_HOME': str(root / 'config'), 'XDG_DATA_HOME': str(root / 'data'),
            'XDG_STATE_HOME': str(root / 'state'), 'BETASUITE_DATA_ROOT': '',
            'BETASUITE_INPUT_DIR': '', 'BETASUITE_OUTPUT_DIR': '', 'BETASUITE_LOCAL_CONFIG': '',
        }
        self.enterContext(patch.dict(os.environ, environment))
        # Some engine tests intentionally initialize betaconst before their
        # profile variables change. Give the lock API its scratch lock.
        self.enterContext(patch.object(runlock, 'default_path', return_value=str(root / 'run.lock')))
        self.directory = state.root()
        self.directory.mkdir(parents=True, mode=0o700)
        self.logger = Mock()
        self.files = upgrade.profile_paths()
        self.engine = root / 'engine'
        self.engine.mkdir()
        self.old, self.target = '2.0.0', '2.0.2'
        (self.engine / 'VERSION').write_text(self.old, encoding='utf-8')
        pin_dir = self.engine / 'assets/setup'
        pin_dir.mkdir(parents=True)
        (pin_dir / 'runtime.json').write_text(
            json.dumps({'uv': 'old-uv', 'python': 'old-python'}), encoding='utf-8'
        )
        for name in ('requirements.txt', 'requirements-cpu.txt', 'requirements-gpu.txt', 'gpu-requirements.txt'):
            (self.engine / name).write_text('old requirements', encoding='utf-8')
        self.target_pins = upgrade.pins(self.engine)
        self.helper = root / 'upgrade.pyz'
        self.helper.write_bytes(b'fake recovery helper')
        self.files['settings'].parent.mkdir(parents=True)
        self.files['settings'].write_text('setting = 7\n', encoding='utf-8')
        self.files['setup-state'].parent.mkdir(parents=True)
        self.files['setup-state'].write_text('{"package_set":"cpu","completed_before":true}', encoding='utf-8')
        self.files['venv'].mkdir()
        (self.files['venv'] / 'installed').write_bytes(b'old wheel')
        with self.open_catalog() as database:
            database.execute('CREATE TABLE recovery_fixture(value TEXT)')
            database.execute('INSERT INTO recovery_fixture VALUES (?)', ('committed WAL data',))
        artifact = root / 'previous.deb'
        artifact.write_bytes(b'synthetic package')
        self.checksum = upgrade.digest(artifact)
        self.identity = self.enterContext(patch.object(upgrade, 'artifact_identity', wraps=self.check_hash))
        with patch.object(upgrade, 'native_engine', return_value=self.engine):
            upgrade.stage(self.directory, 'deb', artifact, self.checksum)

    @contextmanager
    def open_catalog(self):
        store = catalog.Store(str(self.files['catalog']))
        try:
            with store.write() as connection:
                yield connection
        finally:
            store.close()

    def check_hash(self, kind, path, release, checksum):
        self.assertEqual(kind, 'deb')
        self.assertEqual(release, self.old)
        if upgrade.digest(path) != checksum:
            raise upgrade.Refused('checksum mismatch')

    def prepare(self, target=None):
        upgrade.prepare(self.directory, 'deb', self.engine, self.old, target or self.target,
                        self.target_pins, 17, self.helper, self.logger)
        return state.read(self.directory)

    def installed(self):
        (self.engine / 'VERSION').write_text(self.target, encoding='utf-8')
        upgrade.installed(self.directory, 'deb', self.engine, self.target)

    def restore(self):
        upgrade.restore(self.directory, 'deb', self.engine, Mock())

    def previous_reinstalled(self):
        (self.engine / 'VERSION').write_text(self.old, encoding='utf-8')
        upgrade.installed(self.directory, 'deb', self.engine, self.old)

    def test_preflight_is_retryable_and_matching_pins_leave_venv_out(self):
        transaction = self.prepare()
        self.assertEqual(transaction['phase'], 'prepared')
        self.assertEqual(self.prepare(), transaction)
        self.assertEqual(self.prepare(), transaction)
        bundle, manifest = upgrade.read_verified(self.directory, transaction)
        self.assertNotIn('venv', manifest['entries'])
        self.assertEqual(upgrade.digest(bundle / 'previous.deb'), self.checksum)
        self.assertEqual((self.files['venv'] / 'installed').read_bytes(), b'old wheel')
        self.installed()
        self.installed()
        self.assertEqual(state.read(self.directory)['phase'], 'installed')

    def test_preflight_snapshots_previous_model_pins_through_install_and_rollback(self):
        previous = models.load(models.CATALOG_PATH)
        catalog_path = self.engine / 'assets/models/catalog.json'
        catalog_path.parent.mkdir()
        catalog_path.write_text(json.dumps(previous), encoding='utf-8')
        expected = {row['file']: row['sha256'] for row in previous['models']}
        self.prepare()
        # The target can ship a different hash at the same filename.
        previous['models'][0]['sha256'] = 'a' * 64
        catalog_path.write_text(json.dumps(previous), encoding='utf-8')
        self.prepare()
        for phase in ('prepared', 'installed', 'restoring', 'restored'):
            with self.subTest(phase=phase):
                record = state.read(self.directory)
                self.assertEqual(record['phase'], phase)
                manifest = state.activation_manifest(self.directory, record)
                self.assertEqual(manifest['prior_model_pins'], expected)
            if phase == 'prepared':
                self.installed()
                self.installed()
            elif phase == 'installed':
                with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
                    self.restore()
            elif phase == 'restoring':
                self.previous_reinstalled()
                self.restore()
        self.restore()
        self.assertEqual(state.read(self.directory), record)

    def test_preflight_can_prepare_without_a_valid_previous_model_catalog(self):
        catalog_path = self.engine / 'assets/models/catalog.json'
        catalog_path.parent.mkdir()
        catalog_path.write_text('{"format":1,"models":[null]}', encoding='utf-8')
        record = self.prepare()
        manifest = state.activation_manifest(self.directory, record)
        self.assertNotIn('prior_model_pins', manifest)
        self.assertTrue(any('previous model catalog' in args[0]
                            for args, _ in self.logger.warning.call_args_list))

    def test_offline_staging_verifies_the_selected_file_and_reuses_the_copy(self):
        source = self.engine.parent / 'download.deb'
        source.write_bytes(b'synthetic package')
        with patch.object(upgrade, 'native_engine', return_value=self.engine):
            with patch.object(upgrade, 'require_space', side_effect=AssertionError('copy already staged')):
                upgrade.stage(self.directory, 'deb', source, self.checksum)
            source.write_bytes(b'tampered')
            with self.assertRaisesRegex(upgrade.Refused, 'checksum mismatch'):
                upgrade.stage(self.directory, 'deb', source, self.checksum)
        staged = upgrade.staged_artifact(self.directory, 'deb', self.old)
        self.assertEqual(staged.read_bytes(), b'synthetic package')

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_new_linux_offline_copy_is_private_and_reused(self):
        source = self.engine.parent / 'download.deb'
        with patch.object(upgrade, 'native_engine', return_value=self.engine):
            for mode in (0o664, 0o644, 0o777):
                with self.subTest(mode=oct(mode)):
                    source.write_bytes(f'package from {mode:04o}'.encode())
                    source.chmod(mode)
                    checksum = upgrade.digest(source)
                    mask = os.umask(0o000)
                    try:
                        upgrade.stage(self.directory, 'deb', source, checksum)
                    finally:
                        os.umask(mask)
                    staged = upgrade.staged_artifact(self.directory, 'deb', self.old)
                    before = staged.stat()
                    with patch.object(upgrade, 'require_space', side_effect=AssertionError('copy already staged')):
                        upgrade.stage(self.directory, 'deb', source, checksum)
                    self.assertTrue(os.path.samestat(before, staged.stat()))
                    self.assertFalse(source.samefile(staged))
                    self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
                    self.assertEqual(stat.S_IMODE(source.stat().st_mode), mode)
                    self.assertEqual(upgrade.digest(source), checksum)
                    self.assertEqual(upgrade.digest(staged), checksum)

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions and links')
    def test_existing_linux_staged_installer_is_preserved_on_refusal(self):
        source = self.engine.parent / 'previous.deb'
        staged = upgrade.staged_artifact(self.directory, 'deb', self.old)
        receipt = staged.parent / state.RECORD
        receipt_bytes = receipt.read_bytes()
        original = staged.read_bytes()

        def refuse(reason):
            with self.assertRaisesRegex(upgrade.Refused, reason) as refusal:
                upgrade.stage(self.directory, 'deb', source, self.checksum)
            self.assertIn(str(staged), str(refusal.exception))
            self.assertIn('select the official installer again', str(refusal.exception))
            self.assertEqual(receipt.read_bytes(), receipt_bytes)
            self.assertEqual(upgrade.digest(source), self.checksum)

        with patch.object(upgrade, 'native_engine', return_value=self.engine):
            staged.chmod(0o644)
            upgrade.stage(self.directory, 'deb', source, self.checksum)
            self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o644)
            staged.chmod(0o000)

            def deny_staged_read(kind, path, release, checksum):
                if path == staged:
                    raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
                return self.check_hash(kind, path, release, checksum)

            # Root can read mode 0000. Emulate the desktop user's failed read in that case.
            denied = patch.object(self.identity, 'side_effect', deny_staged_read) if os.getuid() == 0 else nullcontext()
            with denied:
                refuse('Cannot reuse the staged installer')
            self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o000)
            staged.chmod(0o664)
            for _ in range(2):
                refuse('private write access')
                self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o664)
                self.assertEqual(staged.read_bytes(), original)
            moved = staged.rename(self.engine.parent / 'moved.deb')
            staged.write_bytes(b'wrong bytes')
            refuse('checksum mismatch')
            self.assertEqual(staged.read_bytes(), b'wrong bytes')
            staged.unlink()
            missing = self.engine.parent / 'missing.deb'
            staged.symlink_to(missing)
            refuse('Links and junctions')
            self.assertEqual(staged.readlink(), missing)
            self.assertFalse(missing.exists())
            staged.unlink()
            staged.mkdir()
            refuse('regular installer file')
            staged.rmdir()
            upgrade.stage(self.directory, 'deb', source, self.checksum)
            self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(moved.stat().st_mode), 0o664)
            self.assertEqual(moved.read_bytes(), original)

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_linux_checks_the_candidate_before_publishing(self):
        source = self.engine.parent / 'download.deb'
        source.write_bytes(b'new package')
        checksum = upgrade.digest(source)
        inbox = self.directory / 'previous'
        target = inbox / f'{checksum}.deb'
        existing_files = set(inbox.iterdir())
        receipt = inbox / state.RECORD
        receipt_bytes = receipt.read_bytes()
        copy_contents = upgrade.copy_contents

        def copy_with_fault(origin, destination):
            copy_contents(origin, destination)
            if fault == 'mode':
                os.fchmod(destination.fileno(), 0o644)
            if fault == 'checksum':
                destination.write(b'corruption')
                destination.flush()

        def verify(kind, path, release, expected):
            self.check_hash(kind, path, release, expected)
            if path != source:
                self.assertFalse(target.exists())
                if fault == 'identity':
                    raise upgrade.Refused('invalid package identity')

        with patch.object(upgrade, 'native_engine', return_value=self.engine):
            for fault, reason in (('mode', 'private write access'), ('checksum', 'checksum mismatch'),
                                  ('identity', 'invalid package identity')):
                with (self.subTest(fault=fault),
                      patch.object(upgrade, 'copy_contents', side_effect=copy_with_fault),
                      patch.object(upgrade, 'artifact_identity', side_effect=verify)):
                    with self.assertRaisesRegex(upgrade.Refused, reason):
                        upgrade.stage(self.directory, 'deb', source, checksum)
                    self.assertEqual(set(inbox.iterdir()), existing_files)
                    self.assertEqual(receipt.read_bytes(), receipt_bytes)
                    self.assertEqual(upgrade.digest(source), checksum)
            upgrade.stage(self.directory, 'deb', source, checksum)
            self.assertEqual(upgrade.staged_artifact(self.directory, 'deb', self.old), target)

    @unittest.skipIf(os.name == 'nt', 'POSIX installer publication')
    def test_linux_staging_does_not_replace_a_concurrent_copy(self):
        source = self.engine.parent / 'download.deb'
        source.write_bytes(b'new package')
        checksum = upgrade.digest(source)
        target = self.directory / 'previous' / f'{checksum}.deb'
        receipt = target.parent / state.RECORD
        receipt_bytes = receipt.read_bytes()

        def verify(kind, path, release, expected):
            self.check_hash(kind, path, release, expected)
            if path != source and path != target:
                self.assertFalse(target.exists())
                target.write_bytes(b'concurrent file')

        with (patch.object(upgrade, 'native_engine', return_value=self.engine),
              patch.object(upgrade, 'artifact_identity', side_effect=verify)):
            with self.assertRaisesRegex(upgrade.Refused, 'checksum mismatch'):
                upgrade.stage(self.directory, 'deb', source, checksum)
        self.assertEqual(target.read_bytes(), b'concurrent file')
        self.assertEqual(receipt.read_bytes(), receipt_bytes)
        self.assertFalse(list(target.parent.glob('.staging-*')))

    @unittest.skipIf(os.name == 'nt', 'POSIX backup modes')
    def test_backup_copy_still_preserves_source_mode(self):
        source = self.files['settings']
        target = self.engine.parent / 'settings.backup'
        source.chmod(0o640)
        upgrade.copy_file(source, target)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

    def test_preflight_runs_the_previous_engine_key_calculation_before_replacement(self):
        venv.create(self.files['venv'], with_pip=False)
        keys = {'detection': 'old-d', 'censor': 'old-c', 'encode': 'old-e'}
        (self.engine / 'betautils_config_store.py').write_text(
            'class ConfigStore:\n    def reload(self):\n        pass\n'
            f'def current_keys():\n    return {keys!r}\n', encoding='utf-8',
        )
        transaction = self.prepare()
        self.assertEqual(transaction['keys_before'], keys)
        (self.engine / 'betautils_config_store.py').unlink()
        self.assertEqual(self.prepare()['keys_before'], keys)

    def test_missing_previous_keys_warn_through_the_recovery_logger(self):
        venv.create(self.files['venv'], with_pip=False)
        catalog_path = self.engine / 'assets/models/catalog.json'
        catalog_path.parent.mkdir()
        shutil.copyfile(models.CATALOG_PATH, catalog_path)
        transaction = self.prepare()
        self.assertIsNone(transaction['keys_before'])
        self.assertEqual(transaction['phase'], 'prepared')
        self.logger.warning.assert_called_once()
        message, error = self.logger.warning.call_args.args
        self.assertIn('Cannot resolve previous cache keys', message)
        self.assertIsInstance(error, upgrade.subprocess.CalledProcessError)

    def test_post_activation_rollback_preserves_current_profile_and_forward_repair(self):
        transaction, model, _ = self.record_absent_model()
        state.write(self.directory, {**transaction, 'phase': 'activated', 'unknown': {'keep': 7}})
        self.files['settings'].write_text('setting = 22\n', encoding='utf-8')
        with self.open_catalog() as db:
            db.execute("UPDATE recovery_fixture SET value = 'written after activation'")
        with self.assertRaisesRegex(upgrade.Refused, 'predates writes'):
            self.restore()
        with self.assertRaisesRegex(upgrade.Refused, 'outside offline recovery'):
            upgrade.prepare(self.directory, 'deb', self.engine, self.target, self.old,
                            self.target_pins, 17, self.helper, self.logger)
        newer = self.engine.parent / 'current.deb'
        newer.write_bytes(b'verified current package')
        checksum = upgrade.digest(newer)
        with (patch.object(upgrade, 'native_engine', return_value=self.engine),
              patch.object(upgrade, 'artifact_identity') as verify):
            upgrade.stage(self.directory, 'deb', newer, checksum)
            with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
                upgrade.restore(self.directory, 'deb', self.engine, Mock(), preserve=True)
            self.assertTrue(all(call.args[2:] == (self.target, checksum) for call in verify.call_args_list))
        saved = state.read(self.directory)
        self.assertEqual(saved['phase'], 'restoring')
        self.assertEqual(saved['unknown'], {'keep': 7})
        self.assertTrue(state.blocks_writes())
        forward, manifest = upgrade.read_verified(self.directory, saved['forward'])
        self.assertEqual((forward / 'repair-models' / model.name).read_bytes(), b'target model')
        self.assertEqual(manifest['models'][model.name]['sha256'], upgrade.digest(model))
        self.previous_reinstalled()
        self.restore()
        self.restore()
        self.assertFalse(model.exists())
        self.assertEqual(self.files['settings'].read_text(encoding='utf-8'), 'setting = 7\n')
        with self.open_catalog() as db:
            self.assertEqual(db.execute('SELECT value FROM recovery_fixture').fetchone()[0], 'committed WAL data')
            db.execute("UPDATE recovery_fixture SET value = 'written while downgraded'")
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            upgrade.restore(self.directory, 'deb', self.engine, Mock(), repair=True)
        self.installed()
        upgrade.restore(self.directory, 'deb', self.engine, Mock(), repair=True)
        upgrade.restore(self.directory, 'deb', self.engine, Mock(), repair=True)
        self.assertEqual(model.read_bytes(), b'target model')
        self.assertEqual(self.files['settings'].read_text(encoding='utf-8'), 'setting = 22\n')
        with self.open_catalog() as db:
            self.assertEqual(db.execute('SELECT value FROM recovery_fixture').fetchone()[0], 'written after activation')
        record = state.read(self.directory)
        self.assertNotIn('activation_absent_models', record)
        bundle, manifest = upgrade.read_verified(self.directory, record['forward'])
        self.assertEqual(manifest['models'], {model.name: None})
        with closing(sqlite3.connect(bundle / 'catalog')) as db:
            self.assertEqual(db.execute('SELECT value FROM recovery_fixture').fetchone()[0], 'written while downgraded')

    def record_absent_model(self):
        pinned = models.load(models.CATALOG_PATH)
        row = pinned['models'][0]
        catalog_path = self.engine / 'assets/models/catalog.json'
        catalog_path.parent.mkdir()
        catalog_path.write_text(json.dumps(pinned), encoding='utf-8')
        self.prepare()
        self.installed()
        model = upgrade.model_path(row['file'])
        self.assertFalse(model.exists())
        model.parent.mkdir(parents=True, exist_ok=True)
        target = b'target model'
        record = {**state.read(self.directory),
                  'activation_absent_models': {model.name: hashlib.sha256(target).hexdigest()}}
        state.write(self.directory, record)
        model.write_bytes(target)
        return record, model, row['sha256']

    def test_pre_activation_rollback_displaces_model_acquired_at_changed_pin_and_retries(self):
        record, model, _ = self.record_absent_model()
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            self.restore()
        self.assertEqual(model.read_bytes(), b'target model')
        self.previous_reinstalled()
        original = upgrade.replace_component

        def interrupt(source, target, entry, bundle_name, **kwargs):
            original(source, target, entry, bundle_name, **kwargs)
            if target == model:
                raise InterruptedError()

        with patch.object(upgrade, 'replace_component', side_effect=interrupt):
            with self.assertRaises(InterruptedError):
                self.restore()
        restoring = state.read(self.directory)
        self.assertEqual(restoring['phase'], 'restoring')
        self.assertFalse(model.exists())
        aside = model.with_name(f".{model.name}.{record['bundle']}.displaced")
        self.assertEqual(aside.read_bytes(), b'target model')
        model.write_bytes(b'recreated model')
        with self.assertRaises(upgrade.Refused) as conflict:
            self.restore()
        self.assertIn(str(model), str(conflict.exception))
        self.assertEqual(state.read(self.directory), restoring)
        self.assertEqual(model.read_bytes(), b'recreated model')
        self.assertEqual(aside.read_bytes(), b'target model')

        resolved = model.with_suffix('.saved')
        model.rename(resolved)
        for _ in range(2):
            self.restore()
            self.assertFalse(model.exists())
            self.assertEqual(state.read(self.directory)['phase'], 'restored')
        self.assertEqual(resolved.read_bytes(), b'recreated model')
        self.assertEqual(aside.read_bytes(), b'target model')

    def test_restore_refuses_malformed_absence_records_before_changes(self):
        record, model, prior_pin = self.record_absent_model()
        target_pin = upgrade.digest(model)
        cases = (
            {'activation_absent_models': None},
            {'activation_absent_models': [model.name]},
            {'activation_absent_models': {model.name: None}},
            {'activation_absent_models': {model.name: 'invalid'}},
            {'activation_absent_models': {model.name: prior_pin}},
            {'activation_absent_models': {'../outside.onnx': target_pin}},
            {'activation_absent_models': {'unknown.onnx': target_pin}},
            {'activation_models': {model.name: prior_pin}},
        )
        for change in cases:
            with self.subTest(change=change):
                invalid = {**record, **change}
                state.write(self.directory, invalid)
                with self.assertRaisesRegex(upgrade.Refused, 'Invalid .*model'):
                    self.restore()
                self.assertEqual(state.read(self.directory), invalid)
                self.assertEqual(model.read_bytes(), b'target model')

    def test_recovery_restores_original_bytes_of_a_model_replaced_during_activation(self):
        record = self.prepare()
        self.installed()
        model = upgrade.model_path('fixture.onnx')
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b'old model')
        from betautils_upgrade_activation import preserve_model
        record = state.read(self.directory)
        preserve_model(self.directory, record, {'file': model.name}, model)
        model.write_bytes(b'replacement model')
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            self.restore()
        self.previous_reinstalled()
        self.restore()
        self.restore()
        self.assertEqual(model.read_bytes(), b'old model')

    def test_restore_after_install_twice_recovers_settings_runtime_and_catalog(self):
        self.target_pins['python'] = 'new-python'
        self.prepare()
        self.installed()
        self.files['settings'].write_text('setting = 100\n', encoding='utf-8')
        (self.files['venv'] / 'installed').write_bytes(b'new wheel')
        with closing(sqlite3.connect(self.files['catalog'])) as connection, connection:
            connection.execute('DELETE FROM recovery_fixture')
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            self.restore()
        self.assertEqual(state.read(self.directory)['phase'], 'restoring')
        self.previous_reinstalled()
        self.restore()
        expected = state.read(self.directory)
        for _ in range(2):
            self.restore()
            self.assertEqual(state.read(self.directory), expected)
        self.assertEqual(expected['phase'], 'restored')
        self.assertEqual(self.files['settings'].read_text(encoding='utf-8'), 'setting = 7\n')
        self.assertEqual((self.files['venv'] / 'installed').read_bytes(), b'old wheel')
        with self.open_catalog() as connection:
            self.assertEqual(connection.execute('SELECT value FROM recovery_fixture').fetchone()[0],
                             'committed WAL data')

    def test_snapshot_includes_live_wal_without_mutating_source(self):
        with closing(sqlite3.connect(self.files['catalog'])) as raw:
            raw.execute('PRAGMA journal_mode=WAL')
            raw.execute('PRAGMA wal_autocheckpoint=0')
            raw.execute('INSERT INTO recovery_fixture VALUES (?)', ('WAL only',))
            raw.commit()
            self.assertTrue(Path(str(self.files['catalog']) + '-wal').exists())
            record = self.prepare()
            bundle, _ = upgrade.read_verified(self.directory, record)
            with closing(sqlite3.connect(bundle / 'catalog')) as copy:
                self.assertEqual(copy.execute('SELECT count(*) FROM recovery_fixture').fetchone()[0], 2)

    def test_live_cli_catalog_and_another_installer_each_refuse(self):
        with runlock.acquire_library('fixture'):
            with self.assertRaises(runlock.RunLocked):
                self.prepare()
        with self.open_catalog():
            with self.assertRaises(catalog.CatalogError):
                self.prepare()
        with catalog.FileLock(self.directory / 'upgrade.lock', exclusive=True):
            with self.assertRaises(catalog.CatalogError):
                self.prepare()
        self.assertIsNone(state.read(self.directory))

    def test_prepared_blocks_writers_and_a_competing_version(self):
        self.prepare()
        with self.assertRaises(runlock.RunLocked):
            runlock.acquire_library('fixture')
        with self.assertRaises(catalog.CatalogError):
            catalog.Store()
        with self.assertRaisesRegex(upgrade.Refused, 'different upgrade'):
            self.prepare('2.0.3')

    def test_tampering_is_detected_before_restore_changes_destinations(self):
        transaction = self.prepare()
        bundle, _ = upgrade.read_verified(self.directory, transaction)
        (bundle / 'settings').write_text('tampered', encoding='utf-8')
        with self.assertRaisesRegex(upgrade.Refused, 'integrity check failed'):
            self.restore()
        self.assertEqual(self.files['settings'].read_text(encoding='utf-8'), 'setting = 7\n')
        self.assertEqual(state.read(self.directory)['phase'], 'prepared')

    def test_manifest_tampering_is_detected_before_restore(self):
        transaction = self.prepare()
        manifest = self.directory / transaction['bundle'] / 'manifest.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')
        with self.assertRaisesRegex(upgrade.Refused, 'manifest failed integrity'):
            self.restore()

    @unittest.skipIf(os.name == 'nt', 'Linux native profile discovery')
    def test_graphical_installer_can_find_a_staged_custom_xdg_profile(self):
        custom_state = os.environ['XDG_STATE_HOME']
        upgrade.register_linux_profile()
        with patch.dict(os.environ, {'XDG_STATE_HOME': ''}):
            upgrade.use_linux_profile()
            self.assertEqual(os.environ['XDG_STATE_HOME'], custom_state)
        with patch.dict(os.environ, {'XDG_STATE_HOME': '/other'}):
            with self.assertRaisesRegex(upgrade.Refused, 'differs from the staged profile'):
                upgrade.use_linux_profile()

    @unittest.skipIf(os.name == 'nt', 'Linux package maintainer helper ownership')
    def test_root_owned_package_helper_is_the_only_ownership_exception(self):
        info = self.helper.stat()
        package_file = SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_size=info.st_size)
        with patch.object(Path, 'lstat', return_value=package_file), patch.object(upgrade.os, 'getuid', return_value=1000):
            with self.assertRaisesRegex(upgrade.Refused, 'verify the owner'):
                upgrade.checked(self.helper)
            with self.assertRaisesRegex(upgrade.Refused, 'requires ownership'):
                upgrade.inventory(self.helper)
            self.assertEqual(upgrade.inventory(self.helper, package_helper=True)['sha256'],
                             upgrade.digest(self.helper))

    def test_low_disk_and_disk_full_mid_snapshot_leave_original_and_allow_retry(self):
        with patch.object(upgrade.shutil, 'disk_usage', return_value=Mock(free=0)):
            with self.assertRaises(OSError) as error:
                self.prepare()
            self.assertEqual(error.exception.errno, errno.ENOSPC)
        with patch.object(upgrade, 'copy_file', side_effect=OSError(errno.ENOSPC, 'disk full')):
            with self.assertRaises(OSError):
                self.prepare()
        self.assertIsNone(state.read(self.directory))
        self.assertFalse(list(self.directory.glob('bundle-*')))
        self.assertEqual(self.files['settings'].read_text(encoding='utf-8'), 'setting = 7\n')
        self.assertEqual(self.prepare()['phase'], 'prepared')

    def test_interrupted_preparation_resumes_under_the_same_versions(self):
        incomplete = self.directory / 'bundle-interrupted'
        incomplete.mkdir(mode=0o700)
        (incomplete / 'partial').write_bytes(b'interrupted snapshot')
        state.write(self.directory, {'format': 1, 'kind': 'deb', 'phase': 'preparing',
                                     'old_version': self.old, 'target_version': self.target,
                                     'working': incomplete.name})
        self.assertEqual(self.prepare()['phase'], 'prepared')
        self.assertFalse(incomplete.exists())

    def test_interrupted_restore_repeats_safely(self):
        self.prepare()
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            self.restore()
        self.previous_reinstalled()
        original = upgrade.replace_component
        call_count = 0

        def interrupt(*args, **kwargs):
            nonlocal call_count
            original(*args, **kwargs)
            call_count += 1
            if call_count == 1:
                raise KeyboardInterrupt

        with patch.object(upgrade, 'replace_component', side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore()
        self.assertEqual(state.read(self.directory)['phase'], 'restoring')
        self.restore()
        self.restore()
        self.assertEqual(state.read(self.directory)['phase'], 'restored')

    def test_wrong_version_recovery_is_refused(self):
        self.prepare()
        (self.engine / 'VERSION').write_text('3.0.0', encoding='utf-8')
        with self.assertRaisesRegex(upgrade.Refused, 'neither recovery version'):
            self.restore()

    def test_recovery_waits_for_the_exact_native_installer_process(self):
        transaction = self.prepare()
        installer = {'pid': os.getpid(), 'birth': upgrade.process_birth(os.getpid())}
        state.write(self.directory, {**transaction, 'installer': installer})
        with self.assertRaisesRegex(upgrade.Refused, 'native installer to finish'):
            self.restore()
        installer['birth'] = 'a reused PID'
        state.write(self.directory, {**transaction, 'installer': installer})
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            self.restore()

    @unittest.skipIf(os.name == 'nt' or os.getuid() == 0, 'Linux desktop user')
    def test_reinstall_retries_only_after_the_user_fixes_the_named_folder(self):
        folder = self.directory.parent
        for mode in (0o775, 0o755, 0o755, 0o757):
            with self.subTest(mode=oct(mode)):
                folder.chmod(mode)
                if mode == 0o755:
                    self.assertEqual(upgrade.profile_directory(), self.directory)
                    self.assertIsNone(self.prepare(self.old))
                else:
                    with self.assertRaises(upgrade.Refused) as refusal:
                        upgrade.profile_directory()
                    message = str(refusal.exception)
                    self.assertIn(str(folder), message)
                    self.assertIn(f'{mode:04o}', message)
                    self.assertIn('remove write access for Group and Others', message)
                    self.assertIn('only this item', message)
                self.assertEqual(folder.stat().st_mode & 0o777, mode)
                self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_upgrade_refuses_writable_profile_entries_without_repairing_them(self):
        model = upgrade.model_path('fixture.onnx')
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b'model')
        wheel = self.files['venv'] / 'installed'
        for path, check in (
            (self.files['settings'].parent, self.prepare),
            (self.files['settings'], self.prepare),
            (self.files['catalog'].parent, self.prepare),
            (self.files['catalog'], self.prepare),
            (self.files['setup-state'].parent, self.prepare),
            (self.files['setup-state'], self.prepare),
            (self.directory / 'upgrade.lock', self.prepare),
            (model, lambda: upgrade.model_path(model.name)),
            (wheel, lambda: upgrade.inventory(self.files['venv'], self.files['venv'].parent)),
        ):
            with self.subTest(path=path):
                mode = path.stat().st_mode & 0o777
                path.chmod(mode | 0o020)
                try:
                    with self.assertRaises(upgrade.Refused) as refusal:
                        check()
                    self.assertIn(str(path), str(refusal.exception))
                    self.assertIn('only this item', str(refusal.exception))
                    self.assertEqual(path.stat().st_mode & 0o777, mode | 0o020)
                finally:
                    path.chmod(mode)
        self.assertIsNone(state.read(self.directory))
        self.assertEqual(self.files['settings'].read_bytes(), b'setting = 7\n')
        transaction = self.prepare()
        self.assertEqual(transaction['phase'], 'prepared')
        self.assertEqual(self.prepare(), transaction)

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_recovery_permissions_and_symlink_escape(self):
        with patch.object(upgrade.os, 'getuid', return_value=self.directory.stat().st_uid):
            if self.directory.stat().st_uid != 0:
                self.assertEqual(upgrade.profile_directory(), self.directory)
                self.directory.chmod(0o755)
                with self.assertRaisesRegex(upgrade.Refused, 'private write access') as refusal:
                    upgrade.profile_directory()
                self.assertIn('all access', str(refusal.exception))
                self.assertEqual(self.directory.stat().st_mode & 0o777, 0o755)
                self.directory.chmod(0o700)
        self.files['settings'].unlink()
        self.files['settings'].symlink_to(self.helper)
        with self.assertRaisesRegex(upgrade.Refused, 'Links and junctions') as refusal:
            self.prepare()
        self.assertIn('Do not change', str(refusal.exception))
        self.assertTrue(self.files['settings'].is_symlink())
        self.assertEqual(self.helper.read_bytes(), b'fake recovery helper')

    @unittest.skipIf(os.name == 'nt', 'uv Linux venv links')
    def test_relative_and_absolute_runtime_links_survive_rollback(self):
        python = self.files['python']
        venv = self.files['venv']
        python.mkdir()
        (python / 'interpreter').write_bytes(b'synthetic interpreter')
        (venv / 'relative').symlink_to('../python/interpreter')
        (venv / 'absolute').symlink_to(python / 'interpreter')
        self.target_pins['python'] = 'changed python pin'
        self.prepare()
        with self.assertRaisesRegex(upgrade.Refused, 'awaiting installation'):
            self.restore()
        self.previous_reinstalled()
        (venv / 'absolute').unlink()
        (python / 'interpreter').write_bytes(b'different interpreter')
        self.restore()
        self.assertEqual((venv / 'relative').read_bytes(), b'synthetic interpreter')
        self.assertEqual((venv / 'absolute').read_bytes(), b'synthetic interpreter')

    @unittest.skipUnless(os.name == 'nt', 'Windows managed Python junctions')
    def test_changed_python_restores_junctions_to_final_siblings_and_retries(self):
        from _winapi import CreateJunction

        python = self.files['python']
        aliases = {}
        for minor, patch_version in (('3.11', '3.11.9'), ('3.12', '3.12.13')):
            direct = python / f'cpython-{patch_version}-windows-x86_64-none'
            direct.mkdir(parents=True)
            (direct / 'python.exe').write_text(patch_version, encoding='utf-8')
            alias = python / f'cpython-{minor}-windows-x86_64-none'
            CreateJunction(str(direct), str(alias))
            aliases[alias.name] = direct.name

        identity = {'kind': 'nsis', 'old_version': self.old, 'target_version': self.target}
        artifact = self.directory / 'previous.exe'
        artifact.write_bytes(b'synthetic previous installer')
        with upgrade.stopped(self.files) as lock:
            bundle = upgrade.make_bundle(self.directory, identity, self.files, {'python', 'venv'},
                                         artifact, self.helper, lock)
        manifest = bundle / 'manifest.json'
        record = {**identity, 'format': state.FORMAT, 'phase': 'restoring',
                  'bundle': bundle.name, 'manifest_sha256': upgrade.digest(manifest),
                  'rollback_version': self.old}
        _, contents = upgrade.read_verified(self.directory, record)
        self.assertEqual(contents['python_junctions'], aliases)
        for alias in aliases:
            self.assertFalse((bundle / 'python' / alias).is_junction())
            self.assertNotIn(alias, contents['entries']['python']['children'])
        state.write(self.directory, record)
        shutil.rmtree(python)
        (self.files['venv'] / 'installed').write_bytes(b'new wheel')

        def interrupt_junctions(source, destination):
            if Path(destination).name == next(reversed(aliases)):
                raise OSError('interrupted junction repair')
            CreateJunction(source, destination)

        with patch('_winapi.CreateJunction', side_effect=interrupt_junctions):
            with self.assertRaisesRegex(OSError, 'interrupted junction repair'):
                upgrade.restore(self.directory, 'nsis', self.engine, self.logger)
        self.assertEqual(state.read(self.directory)['phase'], 'restoring')
        self.assertTrue((python / next(iter(aliases))).is_junction())
        for _ in range(2):
            upgrade.restore(self.directory, 'nsis', self.engine, self.logger)
            self.assertEqual(state.read(self.directory)['phase'], 'restored')
            for alias, sibling in aliases.items():
                junction = python / alias
                self.assertTrue(junction.is_junction())
                self.assertEqual(Path(os.readlink(junction).removeprefix('\\\\?\\')), python / sibling)
            self.assertEqual((self.files['venv'] / 'installed').read_bytes(), b'old wheel')

        # Even a newly checksummed manifest cannot direct creation outside Python.
        outside = python.parent / aliases[next(reversed(aliases))]
        for target in (str(outside), '..\\external', next(iter(aliases.values()))):
            changed = {**contents, 'python_junctions': {next(reversed(aliases)): target}}
            manifest.write_text(json.dumps(changed), encoding='utf-8')
            with self.assertRaisesRegex(upgrade.Refused, 'Invalid managed Python junctions'):
                upgrade.read_verified(self.directory, {**record, 'manifest_sha256': upgrade.digest(manifest)})

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing')
    def test_windows_probe_refuses_files_with_exclusive_handles(self):
        shell = self.engine.parent / 'betasuite.exe'
        shell.write_bytes(b'synthetic binary')
        with upgrade_windows_lock(shell):
            with self.assertRaisesRegex(upgrade.Refused, 'anything using'):
                upgrade.windows_idle(self.engine)
        upgrade.windows_idle(self.engine)


@contextmanager
def upgrade_windows_lock(path):
    import ctypes
    from ctypes import wintypes
    dll = ctypes.WinDLL('kernel32', use_last_error=True)
    dll.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    dll.CreateFileW.restype = wintypes.HANDLE
    dll.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = dll.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        dll.CloseHandle(handle)
