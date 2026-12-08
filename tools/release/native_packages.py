#!/usr/bin/env python3
"""Build the native desktop packages on the current x64 platform."""

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[2]
UI = REPO / 'ui'
TAURI = UI / 'src-tauri'
BUILD = REPO / 'build' / 'native-packages'
sys.path[:0] = [str(REPO), str(REPO / 'tools' / 'lib')]

import betautils_log  # noqa: E402
from betautils_version import read_version_file  # noqa: E402
import ffmpeg_pin  # noqa: E402
from third_party_notices import npm_runtime  # noqa: E402

TARGETS = {
    'Linux': ('x86_64-unknown-linux-gnu', 'deb,rpm', 'linux64'),
    'Windows': ('x86_64-pc-windows-msvc', 'nsis', 'win64'),
}
# These crates omit their license texts from the published crate archive.
RUST_LICENSES = {
    'alloc-stdlib-0.3.0': 'alloc-stdlib',
    'dlopen2-0.8.2': 'dlopen2',
    'dlopen2_derive-0.4.3': 'dlopen2',
    'libappindicator-sys-0.10.0': 'libappindicator-sys',
    'selectors-0.41.0': 'selectors',
    'tauri-plugin-2.8.0': 'tauri-plugin',
    'webview2-com-0.39.1': 'webview2-rs',
    'webview2-com-macros-0.8.1': 'webview2-rs',
    'webview2-com-sys-0.39.1': 'webview2-rs',
}
LICENSES = TAURI / 'installer-licenses'
ENGINE_FILES = (
    'beta*.py', ':(exclude)betaconfig_local.py', 'detectors/', 'segmenters/',
    'protocol/', 'i18n/', 'assets/art/', 'assets/icons/', 'assets/setup/',
    'assets/notices/', 'assets/models/catalog.json', 'VERSION', 'LICENSE',
    'NOTICE', 'THIRD_PARTY_NOTICES.md', 'requirements.txt',
    'requirements-cpu.txt', 'requirements-gpu.txt', 'gpu-requirements.txt',
    'tools/bench/betabench.py', 'tools/bench/tune_machine.py',
    'tools/setup/local_config.py',
)


def stage_engine(destination):
    # Copy the current checkout's tracked payload. A local config, test cache
    # or downloaded model left alongside it must never enter a package.
    tracked = subprocess.check_output(['git', 'ls-files', '-z', '--', *ENGINE_FILES], cwd=REPO)
    for relative in filter(None, os.fsdecode(tracked).split('\0')):
        source = REPO / relative
        if source.is_symlink():
            raise ValueError(f'packaged file is a symlink: {relative}')
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    if read_version_file(destination / 'VERSION') == '0.0.0':
        raise ValueError('VERSION must contain a valid, non-placeholder SemVer release')


def stage_media(destination, build, archive, log):
    pin = ffmpeg_pin.load_pin()
    entry = pin['builds'][build]
    if archive is None:
        cache = BUILD / 'downloads'
        cache.mkdir(parents=True, exist_ok=True)
        archive = cache / entry['url'].rsplit('/', 1)[-1]
        if not archive.is_file():
            with tempfile.TemporaryDirectory(dir=cache) as temp:
                download = Path(temp) / archive.name
                ffmpeg_pin.download_archive(download, entry, log)
                download.replace(archive)
    checksum = ffmpeg_pin.check_archive(archive, entry)
    license_path = destination / 'LICENSE.txt'
    names = ffmpeg_pin.unpack(archive, destination / 'bin', license_path)
    suffix = '.exe' if build == 'win64' else ''
    if names != [f'ffmpeg{suffix}', f'ffprobe{suffix}'] or not license_path.is_file():
        raise ValueError(f'{archive} must contain ffmpeg, ffprobe and the full LICENSE.txt')
    (destination / 'SOURCE.txt').write_text(
        f"FFmpeg {pin['version']} ({build})\n\n"
        f"Binary archive: {entry['url']}\n"
        f"Archive SHA-256: {checksum}\n"
        f"FFmpeg source: {pin['source_url']}\n"
        f"Build scripts and dependency recipes: {pin['build_recipe_url']}\n",
        encoding='utf-8',
    )
    log.info('staged pinned ffmpeg and ffprobe for %s from verified archive %s', build, checksum)


def copy_license_files(source, destination, declared=None):
    prefixes = ('license', 'licence', 'copying', 'copyright', 'notice', 'unlicense')
    files = [
        path for path in source.iterdir()
        if path.is_file() and path.name.casefold().startswith(prefixes)
    ]
    if declared:
        files.append(source / declared)
    for folder in source.iterdir():
        if folder.is_dir() and folder.name.casefold() == 'licenses':
            files.extend(path for path in folder.rglob('*') if path.is_file())
    for path in set(files):
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return bool(files)


def stage_licenses(destination, target, log):
    metadata = subprocess.check_output(
        ['cargo', 'metadata', '--format-version', '1', '--locked', '--filter-platform', target],
        cwd=TAURI,
    )
    for package in json.loads(metadata)['packages']:
        if package['source'] is None:
            continue
        name = f"{package['name']}-{package['version']}"
        source = Path(package['manifest_path']).parent
        target_dir = destination / 'rust' / name
        if not copy_license_files(source, target_dir, package.get('license_file')):
            fallback = RUST_LICENSES.get(name)
            if fallback is None:
                raise ValueError(f'{name} has no license text; record its upstream license in {LICENSES}')
            shutil.copytree(LICENSES / fallback, target_dir)
    lock = json.loads((UI / 'package-lock.json').read_text(encoding='utf-8'))
    for module, version in npm_runtime(lock).items():
        name = module.rsplit('node_modules/', 1)[1]
        if not copy_license_files(UI / module, destination / 'npm' / f'{name}-{version}'):
            raise ValueError(f'{name} has no standalone license text in node_modules')
    if target.endswith('-linux-gnu'):
        shutil.copytree(LICENSES / 'gst-plugin-tauri', destination / 'gst-plugin-tauri')
    log.info('staged full license texts for the desktop components')


def package(system, target, bundles, build, archive, log):
    cli = UI / 'node_modules' / '@tauri-apps' / 'cli' / 'tauri.js'
    if not cli.is_file():
        raise ValueError('run npm ci in ui/ to install the locked Tauri CLI')
    if system == 'Linux' and not any(
        subprocess.run(['pkg-config', '--exists', package_name], check=False).returncode == 0
        for package_name in ('ayatana-appindicator3-0.1', 'appindicator3-0.1')
    ):
        raise ValueError('missing AppIndicator development files; install libayatana-appindicator3-dev '
                         'on Ubuntu or libayatana-appindicator-gtk3-devel on Fedora')
    with tempfile.TemporaryDirectory(prefix='package-', dir=BUILD) as temp:
        scratch = Path(temp)
        engine = scratch / 'engine'
        stage_engine(engine)
        stage_media(engine / 'ffmpeg', build, archive, log)
        stage_licenses(engine / 'licenses', target, log)
        config = json.loads((TAURI / 'installer.conf.json').read_text(encoding='utf-8'))
        config['version'] = read_version_file(engine / 'VERSION')
        config['bundle']['useLocalToolsDir'] = True
        if system == 'Linux':
            # The desktop filename must match the GTK application's Wayland ID.
            config['productName'] = 'betasuite'
        config['bundle']['resources'] = {engine.as_posix(): 'engine'}
        overlay = scratch / 'installer.json'
        overlay.write_text(json.dumps(config), encoding='utf-8')
        log.info('building %s version %s for %s', bundles, config['version'], target)
        command = ['node', str(cli), 'build', '--config', str(overlay),
                   '--target', target, '--bundles', bundles, '--', '--locked']
        with subprocess.Popen(
            command, cwd=UI, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace',
        ) as child:
            for line in child.stdout:
                log.info('%s', line.rstrip())
            if child.wait():
                raise subprocess.CalledProcessError(child.returncode, command)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', choices=('deb', 'rpm', 'nsis'), help='build just one native package')
    parser.add_argument('--ffmpeg-archive', type=Path, help='local archive to verify against the platform pin')
    parser.add_argument('--console-level', choices=ffmpeg_pin.LEVELS, default='info')
    args = parser.parse_args()
    system = platform.system()
    if system not in TARGETS or platform.machine().lower() not in ('amd64', 'x86_64'):
        parser.error(f'host {system} {platform.machine()} is unsupported; use x64 Linux or Windows')
    target, bundles, media = TARGETS[system]
    if args.bundle is not None and args.bundle not in bundles.split(','):
        parser.error(f'--bundle={args.bundle} is unsupported on {system}; valid choices: {bundles}')
    BUILD.mkdir(parents=True, exist_ok=True)
    log = betautils_log.tool_logger('native_packages', BUILD / 'build.log', file_level='trace',
                                   console_level=args.console_level)
    try:
        package(system, target, args.bundle or bundles, media, args.ffmpeg_archive, log)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        log.error('%s', error)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
