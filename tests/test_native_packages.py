"""Installed engine payload and media contracts without a native toolchain."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools' / 'release'))
import native_packages as packages  # noqa: E402


class InstalledLayoutTest(unittest.TestCase):
    def test_builder_accepts_only_native_bundles_and_can_select_one(self):
        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(packages, 'BUILD', Path(scratch)),
            patch.object(packages.platform, 'system', return_value='Linux'),
            patch.object(packages.platform, 'machine', return_value='x86_64'),
            patch.object(packages.betautils_log, 'tool_logger'),
            patch.object(packages, 'package') as build,
        ):
            with patch.object(sys, 'argv', ['native_packages.py', '--bundle', 'rpm']):
                self.assertEqual(packages.main(), 0)
                self.assertEqual(build.call_args.args[:4],
                                 ('Linux', 'x86_64-unknown-linux-gnu', 'rpm', 'linux64'))
            build.reset_mock()
            with (
                patch.object(sys, 'argv', ['native_packages.py', '--bundle', 'nsis']),
                patch.object(sys, 'stderr'),
                self.assertRaises(SystemExit) as error,
            ):
                packages.main()
            self.assertEqual(error.exception.code, 2)
            build.assert_not_called()

    def test_staged_engine_keeps_paths_and_release_version(self):
        with tempfile.TemporaryDirectory() as scratch:
            engine = Path(scratch) / 'engine'
            packages.stage_engine(engine)
            for name in (
                'VERSION', 'betaengine.py', 'betaconfig.py', 'betautils_serve_config_validation.py',
                'protocol/v1/envelope.schema.json',
                'requirements-cpu.txt', 'requirements-gpu.txt', 'requirements.txt',
                'gpu-requirements.txt', 'assets/setup/runtime.json', 'assets/models/catalog.json',
                'assets/icons/censored_play/icon-32.png', 'i18n/en-US/settings.json',
                'tools/bench/tune_machine.py', 'LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md',
            ):
                with self.subTest(name=name):
                    self.assertEqual((engine / name).read_bytes(), (REPO / name).read_bytes())
            self.assertEqual(packages.read_version_file(engine / 'VERSION'),
                             packages.read_version_file(REPO / 'VERSION'))
            for forbidden in ('.git', '.venv', 'betaconfig_local.py', 'tests'):
                self.assertFalse((engine / forbidden).exists())

    def test_staging_checks_the_archive_and_requires_both_tools_and_license(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / 'pinned.zip'
            destination = root / 'engine' / 'ffmpeg'
            license_text = b'complete license text'
            with ZipFile(archive, 'w') as bundle:
                bundle.writestr('pinned/bin/ffmpeg.exe', b'encode')
                bundle.writestr('pinned/bin/ffprobe.exe', b'probe')
                bundle.writestr('pinned/bin/ffplay.exe', b'play')
                bundle.writestr('pinned/LICENSE.txt', license_text)
            pin = packages.ffmpeg_pin.load_pin()
            entry = pin['builds']['win64']
            source_url = 'https://example.org/windows-source.zip'
            with (
                patch.object(packages.ffmpeg_pin, 'load_pin', return_value=pin),
                patch.object(packages, 'source_review', return_value={'source_url': source_url}) as review,
            ):
                with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                    packages.stage_media(destination, 'win64', archive, Mock())
                self.assertFalse(destination.exists())
                entry['sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
                packages.stage_media(destination, 'win64', archive, Mock())
                self.assertEqual(sorted(path.name for path in (destination / 'bin').iterdir()),
                                 ['ffmpeg.exe', 'ffprobe.exe'])
                self.assertEqual((destination / 'LICENSE.txt').read_bytes(), license_text)
                source = (destination / 'SOURCE.txt').read_text(encoding='utf-8')
                review.assert_called_once_with('win64', entry['sha256'])
                for value in (entry['sha256'], entry['url'], pin['source_url'], pin['build_recipe_url'], source_url):
                    self.assertIn(value, source)
                with ZipFile(archive, 'w') as bundle:
                    bundle.writestr('pinned/bin/ffmpeg.exe', b'encode')
                entry['sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
                with self.assertRaisesRegex(ValueError, 'must contain ffmpeg, ffprobe'):
                    packages.stage_media(root / 'incomplete', 'win64', archive, Mock())

    def test_installers_use_the_default_icon_and_linux_decoder_dependencies(self):
        tauri = REPO / 'ui' / 'src-tauri'
        bundle = json.loads((tauri / 'installer.conf.json').read_text(encoding='utf-8'))['bundle']
        nsis = bundle['windows']['nsis']
        self.assertEqual(nsis['installMode'], 'currentUser')
        self.assertEqual((tauri / nsis['installerIcon']).read_bytes(),
                         (REPO / 'assets/icons/censored_play/icon.ico').read_bytes())
        self.assertIn('gstreamer1.0-libav', bundle['linux']['deb']['depends'])
        # Fedora can satisfy the decoder capability without a software decoder.
        self.assertIn('gstreamer1-plugin-openh264', bundle['linux']['rpm']['depends'])
        self.assertIn('gstreamer1(decoder-video/x-h264)()(64bit)', bundle['linux']['rpm']['depends'])

    @unittest.skipIf(os.name == 'nt', 'Linux package script interpreters')
    def test_generated_native_hooks_preserve_first_install(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            engine = root / 'engine'
            packages.stage_engine(engine)
            bundle = {'linux': {'deb': {}, 'rpm': {}}}
            packages.stage_upgrade(root, engine, {'version': '2.0.3', 'bundle': bundle}, 'Linux')
            subprocess.run([sys.executable, '-I', engine / 'upgrade.pyz', '--help'],
                           check=True, capture_output=True)
            subprocess.run([sys.executable, '-I', engine / 'uninstall.pyz', '--help'],
                           check=True, capture_output=True)
            for kind, args in (('deb', ('install',)), ('rpm', ('1',))):
                hooks = bundle['linux'][kind]
                subprocess.run(['/bin/sh', '-n', hooks['preInstallScript']], check=True)
                subprocess.run(['/bin/sh', '-n', hooks['postInstallScript']], check=True)
                subprocess.run(['/bin/sh', hooks['preInstallScript'], *args], check=True)
                post_args = ('configure', '') if kind == 'deb' else ('1',)
                subprocess.run(['/bin/sh', hooks['postInstallScript'], *post_args], check=True)
                remove = hooks['preRemoveScript']
                subprocess.run(['/bin/sh', '-n', remove], check=True)
                for arg in (('upgrade', 'deconfigure', 'failed-upgrade') if kind == 'deb' else ('1', '2')):
                    subprocess.run(['/bin/sh', remove, arg], check=True)

    def test_nsis_preflight_cannot_follow_the_old_uninstaller(self):
        template = (packages.UPGRADE / 'windows-installer.nsi').read_text(encoding='utf-8')
        section = template.split('Section Install', 1)[1].split('SectionEnd', 1)[0]
        self.assertLess(section.index('BETASUITE_BEFORE_PAYLOAD'), section.index('File "${MAINBINARYSRCPATH}"'))
        self.assertLess(section.index('WriteUninstaller'), section.index('BETASUITE_AFTER_PAYLOAD'))
        self.assertNotIn('PageLeaveReinstall', template)

    def test_nsis_app_data_choice_is_gated_and_runs_before_payload_deletion(self):
        template = (packages.UPGRADE / 'windows-installer.nsi').read_text(encoding='utf-8')
        section = template.split('Section Uninstall', 1)[1].split('SectionEnd', 1)[0]
        self.assertLess(section.index('CheckIfAppIsRunning'), section.index('Call un.RemoveBetaSuiteData'))
        self.assertLess(section.index('Call un.RemoveBetaSuiteData'), section.index('Delete resources'))
        gates = section[:section.index('Call un.RemoveBetaSuiteData')]
        self.assertIn('$UpdateMode <> 1', gates)
        self.assertIn('$DeleteAppDataCheckboxState = 1', gates)
        self.assertNotIn('RmDir /r "$LOCALAPPDATA', section)

    def test_nsis_hook_uses_native_build_paths_and_tauri_install_directory(self):
        with tempfile.TemporaryDirectory(prefix='package with spaces ') as scratch:
            root = Path(scratch)
            engine = root / 'engine'
            packages.stage_engine(engine)
            (engine / 'licenses').mkdir()
            nsis = {}
            bundles = {'windows': {'nsis': nsis}}
            packages.stage_upgrade(root, engine, {'version': '2.0.3', 'bundle': bundles}, 'Windows')
            hooks = Path(nsis['installerHooks']).read_text(encoding='utf-8')
            self.assertIn(f'File "/oname=upgrade.pyz" "{engine / "upgrade.pyz"}"', hooks)
            self.assertIn(f'File "/oname=upgrade.json" "{root / "upgrade.json"}"', hooks)
            self.assertIn('ReadRegStr $0 SHCTX "${MANUPRODUCTKEY}" ""', hooks)
            self.assertIn('"$BetaSuitePython" -I -B', hooks)
            for helper in ('upgrade.pyz', 'uninstall.pyz'):
                with ZipFile(engine / helper) as archive:
                    self.assertIn('windows_runtime.py', archive.namelist())


if __name__ == '__main__':
    unittest.main()
