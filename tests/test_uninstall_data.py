"""The installed helper only removes data owned by an opting-in OS profile."""

import errno
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import betautils_catalog_store as catalog
import betautils_paths as paths
import betautils_profile_lock as admission
import betautils_runlock as runlock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools' / 'release' / 'upgrade'))
import uninstall  # noqa: E402
from windows_runtime import managed_junction_names  # noqa: E402


@unittest.skipUnless(sys.platform == 'linux', 'Linux filesystem fixture')
class AppDataRemoval(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.engine = self.root / 'install' / 'engine'
        self.engine.mkdir(parents=True)
        self.env = {'HOME': str(self.home)}
        self.dirs = {kind: Path(path) for kind, path in paths.os_dirs(environ=self.env).items()}
        self.logger = Mock()

    def write(self, path, text='fixture'):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def remove(self, owns=uninstall.own_on_unix):
        uninstall.remove(self.env, self.engine, owns, self.logger)

    def test_profile_removal_and_repeat_keep_user_files(self):
        settings = self.write(self.dirs['config'] / paths.LOCAL_CONFIG_FILE, 'cache_dir = None')
        owned = [settings, *[
            self.write(self.dirs[kind] / name) for kind, name in (
                ('data', 'catalog.sqlite'), ('data', 'catalog.sqlite-wal'),
                ('data', 'runtime/python/bin/python'), ('data', 'model/fixture.onnx'),
                ('data', 'stickers/fixture.png'), ('data', 'backups/catalog.sqlite'),
                ('data', 'run_keys/detection-fixture.json'), ('cache', 'setup-downloads/uv/fixture'),
                ('cache', 'thumbnails/fixture.png'), ('state', 'logs/ui.log'),
                ('state', 'queue.json'), ('state', 'benchmarks/fixture.json'),
            )
        ]]
        legacy = self.root / 'legacy'
        protected = [
            self.write(legacy / 'output/cache/fixture'),
            self.write(legacy / 'resources/source/source.mp4'),
            self.write(self.dirs['inputs'] / 'uncensored_vids/source.mp4'),
            self.write(self.dirs['outputs'] / 'censored_vids/result.mp4'),
            self.write(self.dirs['data'] / 'user-notes'),
            self.write(self.dirs['config'] / 'user-settings-backup'),
            self.write(self.dirs['cache'] / 'user-note'),
            self.write(self.dirs['state'] / 'user-note'),
            self.write(self.dirs['cache'].parent / 'uv/other-package'),
            self.write(self.root / 'other-home/.local/share/betasuite/data/catalog.sqlite'),
        ]
        self.env[paths.ENV_VAR] = str(legacy)
        python = self.write(self.dirs['data'] / 'runtime/python/bin/python')
        venv = self.dirs['data'] / 'runtime/venv/bin/python'
        venv.parent.mkdir(parents=True)
        venv.symlink_to('../../python/bin/python')
        owned.extend((python, venv))
        for _ in range(2):
            self.remove()
            self.assertTrue(all(not file.exists() for file in owned))
            self.assertTrue(all(file.read_text() == 'fixture' for file in protected))

    def test_linux_webview_profile_uses_the_xdg_data_base_and_retains_unowned_files(self):
        local = self.root / 'xdg-data'
        self.env['XDG_DATA_HOME'] = str(local)
        webview = local / uninstall.BUNDLE
        owned = [
            self.write(webview / 'WebKitCache/Version 17/salt'),
            self.write(webview / 'CacheStorage/salt'),
            self.write(webview / 'storage/salt'),
            self.write(webview / 'hsts-storage.sqlite'),
        ]
        sentinel = self.write(webview / 'other-data')
        self.remove()
        self.assertTrue(all(not path.exists() for path in owned))
        self.assertTrue(sentinel.exists())

    def test_current_previous_and_override_caches_keep_unrecognized_files(self):
        shared = self.root / 'shared-cache'
        previous = self.root / 'previous-cache'
        self.env[paths.CACHE_ENV_VAR] = str(shared)
        self.write(self.dirs['state'] / 'previous_cache.json', json.dumps({'folder': str(previous)}))
        removed, retained = [], []
        for cache in (shared, previous):
            removed.append(self.write(cache / 'thumbnails' / ('a' * 16 + '.png')))
            removed.append(self.write(cache / 'pic_hashes' / ('a' * 16 + '-backend-3-640-0.200-d8be121.gz')))
            retained.append(self.write(cache / 'thumbnails' / 'my-photo.png'))
            retained.append(self.write(cache / 'pic_hashes' / 'notes.gz'))
            retained.append(self.write(cache / 'notes.txt'))
        self.remove()
        self.assertTrue(all(not path.exists() for path in removed))
        self.assertTrue(all(path.exists() for path in retained))
        self.assertTrue(shared.is_dir() and previous.is_dir())

    def test_setting_cache_retains_external_config_and_inputs(self):
        cache = self.root / 'cache'
        self.env[paths.INPUT_ENV_VAR] = str(self.root / 'inputs')
        self.env[paths.OUTPUT_ENV_VAR] = str(self.root / 'outputs')
        config = self.write(self.root / 'config.py', f'cache_dir = {str(cache)!r}')
        self.env[paths.LOCAL_CONFIG_ENV_VAR] = str(config)
        cached = self.write(cache / 'file_hashes.json')
        originals = [self.write(Path(self.env[key]) / title) for key, title in (
            (paths.INPUT_ENV_VAR, 'source.mp4'), (paths.OUTPUT_ENV_VAR, 'result.mp4'),
        )]
        self.remove()
        self.assertFalse(cached.exists())
        self.assertTrue(all(path.exists() for path in [config, *originals]))
        self.assertTrue(all(not (path.parent / 'run.lock').exists() for path in originals))

    def test_refuses_protected_overlap_in_both_directions_and_legacy_tree(self):
        legacy = self.root / 'classic'
        (legacy / 'resources').mkdir(parents=True)
        (legacy / 'output').mkdir()
        settings = self.write(self.dirs['config'] / paths.LOCAL_CONFIG_FILE)
        for bad_cache in (self.home, self.dirs['inputs'], self.dirs['inputs'] / 'cache',
                          self.dirs['data'].parent, self.dirs['state'], legacy / 'output/cache'):
            with self.subTest(bad_cache=bad_cache):
                self.env[paths.CACHE_ENV_VAR] = str(bad_cache)
                with self.assertRaisesRegex(uninstall.Refused, 'overlaps'):
                    self.remove()
                self.assertTrue(settings.exists())

    def test_catalog_watched_folder_and_indexed_file_are_protected(self):
        cache = self.root / 'cache'
        original = self.write(cache / 'thumbnails' / '0123456789abcdef.png')
        self.env[paths.CACHE_ENV_VAR] = str(cache)
        db = self.dirs['data'] / 'catalog.sqlite'
        db.parent.mkdir(parents=True)
        with sqlite3.connect(db) as connection:
            catalog.migrate(connection, str(db))
            connection.execute('INSERT INTO folders (path, added_at) VALUES (?, 0)', (str(cache),))
            connection.commit()
            with self.assertRaisesRegex(uninstall.Refused, 'protected location'):
                self.remove()
            connection.execute('DELETE FROM folders')
            connection.execute('INSERT INTO items (hash, size, name, added_at) VALUES (?, 0, ?, 0)',
                               ('fixture', original.name))
            connection.execute(
                'INSERT INTO locations (hash, path, size, mtime_ns, dev, ino, added_at, seen_at) '
                'VALUES (?, ?, 0, 0, 0, 0, 0, 0)', ('fixture', str(original))
            )
        connection.close()
        with self.assertRaisesRegex(uninstall.Refused, 'indexed source or output'):
            self.remove()
        self.assertTrue(original.exists())

    def test_link_in_owned_tree_refuses_before_deleting_anything(self):
        legacy = self.write(self.root / 'foreign/source.mp4')
        logs = self.dirs['state'] / 'logs'
        logs.mkdir(parents=True)
        (logs / 'linked.mp4').symlink_to(legacy)
        catalog_file = self.write(self.dirs['data'] / 'catalog.sqlite')
        with self.assertRaisesRegex(uninstall.Refused, 'Link'):
            self.remove()
        self.assertTrue(legacy.exists())
        self.assertTrue(catalog_file.exists())
        (logs / 'linked.mp4').unlink()
        cache = self.root / 'linked-cache'
        cache.symlink_to(self.root / 'foreign', target_is_directory=True)
        self.env[paths.CACHE_ENV_VAR] = str(cache)
        with self.assertRaisesRegex(uninstall.Refused, 'Links'):
            self.remove()
        self.assertTrue(legacy.exists())

    def test_managed_runtime_link_outside_the_runtime_is_refused(self):
        outside = self.write(self.root / 'foreign/python')
        link = self.dirs['data'] / 'runtime/venv/bin/python'
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        with self.assertRaisesRegex(uninstall.Refused, 'Link'):
            self.remove()
        self.assertTrue(outside.exists() and link.is_symlink())

    def test_access_failure_is_reported_and_remaining_work_is_retryable(self):
        self.env[paths.CACHE_ENV_VAR] = str(self.root / 'relocated')
        cache = self.write(Path(self.env[paths.CACHE_ENV_VAR]) / 'file_hashes.json')
        settings = self.write(self.dirs['config'] / paths.LOCAL_CONFIG_FILE)
        data = self.write(self.dirs['data'] / 'catalog.sqlite')

        def owns(path, info):
            return path != data and uninstall.own_on_unix(path, info)

        with self.assertRaisesRegex(uninstall.Refused, 'owned by this account'):
            self.remove(owns)
        self.assertTrue(cache.exists())
        real_unlink = Path.unlink

        def denied(path, *args, **kwargs):
            if path == data:
                raise PermissionError(errno.EACCES, 'injected access denial', str(path))
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', denied), self.assertRaisesRegex(uninstall.Refused, 'after 1 entries'):
            self.remove()
        self.assertFalse(cache.exists())
        self.assertTrue(data.exists())
        self.assertTrue(settings.exists())
        self.remove()
        self.assertFalse(data.exists())
        self.assertFalse(settings.exists())

    def test_active_desktop_admission_cli_lock_catalog_and_upgrade_each_block(self):
        target = self.write(self.dirs['config'] / paths.LOCAL_CONFIG_FILE)
        with admission.acquire(environ=self.env), self.assertRaises(catalog.CatalogError):
            self.remove()
        with runlock.acquire('cli', path=str(self.dirs['state'] / 'run.lock')):
            with self.assertRaisesRegex(uninstall.Refused, 'CLI or engine'):
                self.remove()
        with catalog.FileLock(self.dirs['data'] / catalog.LOCK_NAME, exclusive=False):
            with self.assertRaises(catalog.CatalogError):
                self.remove()
        self.write(self.dirs['state'] / 'upgrade/transaction.json', '{"format":1,"phase":"prepared"}')
        with self.assertRaisesRegex(uninstall.Refused, 'pending BetaSuite upgrade'):
            self.remove()
        self.assertTrue(target.exists())
        self.write(self.dirs['state'] / 'upgrade/transaction.json', '{"format":1,"phase":"activated"}')
        self.remove()
        self.assertFalse(target.exists())

    def test_cli_cannot_enter_during_removal_admission(self):
        with patch.dict(os.environ, self.env, clear=True), admission.acquire(exclusive=True, environ=self.env):
            with self.assertRaises(runlock.RunLocked) as raised:
                runlock.acquire_library('cli')
            self.assertIn('uninstall', raised.exception.message())
        self.assertFalse((self.dirs['state'] / 'run.lock').exists())

    def test_writer_admission_with_xdg_state_leaves_the_home_registration_directory_absent(self):
        scratch_state = self.root / 'xdg-state'
        with patch.dict(os.environ, dict(self.env, XDG_STATE_HOME=str(scratch_state)), clear=True):
            registration = self.home / '.local/state/betasuite-uninstall'
            self.assertEqual(admission.directory(), registration)
            with runlock.acquire_profile():
                self.assertTrue((scratch_state / 'betasuite-uninstall/profile.lock').is_file())
                self.assertFalse(registration.exists())
                with self.assertRaises(catalog.CatalogError):
                    admission.acquire(exclusive=True)
            self.assertFalse(registration.exists())


class NativeChoice(unittest.TestCase):
    def test_windows_python_alias_requires_the_same_major_and_minor(self):
        for patch in ('10', '14'):
            self.assertTrue(managed_junction_names('cpython-3.12-windows-x86_64-none',
                                                   f'cpython-3.12.{patch}-windows-x86_64-none'))
        self.assertFalse(managed_junction_names('cpython-3.12-windows-x86_64-none',
                                                'cpython-3.11.9-windows-x86_64-none'))
        self.assertFalse(managed_junction_names('another-junction', 'cpython-3.12.14-windows-x86_64-none'))

    def test_windows_default_owner_scope_is_confined_to_appdata_in_the_current_profile(self):
        home = PureWindowsPath('C:/Users/account')
        local = home / 'AppData/Local'
        roaming = home / 'AppData/Roaming'
        profile = {'USERPROFILE': home, 'LOCALAPPDATA': local, 'APPDATA': roaming}
        self.assertEqual(uninstall.windows_appdata_roots(profile), (local, roaming))
        for outside in (home, home / '../other/AppData/Roaming',
                        home.parent / 'other/AppData/Roaming', PureWindowsPath('D:/Relocated')):
            with self.subTest(outside=outside):
                self.assertEqual(uninstall.windows_appdata_roots(dict(profile, APPDATA=outside)), (local,))

    def test_choice_requires_current_package_kind_identity_and_time(self):
        package = ['deb', '2.1.0', 1, 2, 3]
        choice = {'package': package, 'time': 1000, 'environment': {}}
        valid = uninstall.current_choice
        self.assertTrue(valid(choice, package, 1000))
        self.assertTrue(valid(choice, package, 1000 + uninstall.CHOICE_SECONDS))
        self.assertFalse(valid(None, package, 1000))
        self.assertFalse(valid(choice, package, 999))
        self.assertFalse(valid(choice, package, 1001 + uninstall.CHOICE_SECONDS))
        self.assertFalse(valid(choice, ['rpm', *package[1:]], 1000))
        self.assertFalse(valid(choice, ['deb', '2.1.1', *package[2:]], 1000))
        self.assertFalse(valid(choice, [*package[:-1], 4], 1000))
        self.assertFalse(valid(dict(choice, environment={'HOME': '/other'}), package, 1000))


@unittest.skipUnless(os.name == 'nt', 'Windows junction fixture')
class WindowsRuntimeJunction(unittest.TestCase):
    def test_retained_older_python_alias_and_dangling_retry_allow_profile_cleanup(self):
        from _winapi import CreateJunction

        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder).resolve() / 'data' / 'runtime'
            python = runtime / 'python'
            older = python / 'cpython-3.11.9-windows-x86_64-none'
            current = python / 'cpython-3.12.14-windows-x86_64-none'
            retained = python / 'cpython-3.11-windows-x86_64-none'
            current_alias = python / 'cpython-3.12-windows-x86_64-none'
            for install in (older, current):
                install.mkdir(parents=True)
                (install / 'python.exe').write_bytes(b'fixture interpreter')
            CreateJunction(str(older), str(retained))
            CreateJunction(str(current), str(current_alias))
            self.assertTrue(retained.is_junction())
            self.assertTrue(current_alias.is_junction())
            owns = Mock(return_value=True)
            uninstall.validate_tree(runtime, owns, set(), runtime)
            for unowned in (retained, older):
                owns.side_effect = lambda path, _info: path != unowned
                with self.assertRaises(uninstall.Refused):
                    uninstall.validate_tree(runtime, owns, set(), runtime)
            owns.side_effect = None

            # A failed prior cleanup can remove the sibling before its alias.
            shutil.rmtree(older)
            self.assertTrue(retained.is_junction())
            self.assertFalse(retained.exists())
            uninstall.validate_tree(runtime, owns, set(), runtime)
            shutil.rmtree(runtime)
            self.assertFalse(runtime.exists())

    def test_external_unexpected_and_chained_junctions_are_refused(self):
        from _winapi import CreateJunction

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / 'runtime'
            python = runtime / 'python'
            version = '3.12.14'
            pinned = python / f'cpython-{version}-windows-x86_64-none'
            other = root / 'other-profile' / pinned.name
            pinned.mkdir(parents=True)
            other.mkdir(parents=True)
            sentinel = other / 'keep.txt'
            sentinel.write_text('keep')
            alias = python / 'cpython-3.12-windows-x86_64-none'
            owns = Mock(return_value=True)
            nested = python / 'nested' / pinned.name
            nested.mkdir(parents=True)
            for link, target in ((alias, other), (alias, nested), (alias.with_name('unexpected'), pinned)):
                with self.subTest(link=link, target=target):
                    CreateJunction(str(target), str(link))
                    self.assertTrue(os.path.isjunction(link))
                    with self.assertRaisesRegex(uninstall.Refused, 'Link or junction'):
                        uninstall.validate_tree(runtime, owns, set(), runtime)
                    self.assertEqual(sentinel.read_text(), 'keep')
                    link.rmdir()
            pinned.rmdir()
            CreateJunction(str(other), str(pinned))
            CreateJunction(str(pinned), str(alias))
            with self.assertRaises(uninstall.Refused):
                uninstall.validate_tree(runtime, owns, set(), runtime)
            self.assertEqual(sentinel.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
