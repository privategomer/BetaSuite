"""Offline preflight and recovery used by the native BetaSuite packages."""

import argparse
from contextlib import ExitStack, contextmanager
import csv
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile

import betautils_catalog_backup as backup
import betautils_catalog_store as catalog
import betautils_models as models
import betautils_paths as paths
import betautils_runlock as runlock
import betautils_upgrade_state as state
from betautils_version import read_version_file

if __package__:
    from .windows_runtime import managed_junction_names, managed_junction_target
else:
    from windows_runtime import managed_junction_names, managed_junction_target

KINDS = {'deb': 'deb', 'rpm': 'rpm', 'nsis': 'exe'}
HEX = re.compile(r'[a-f0-9]{64}')
VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
HEADROOM_BYTES = 16 * 1024 * 1024
RUNTIME_COMPONENTS = {'uv', 'python', 'venv'}
SYSTEM_ENGINE = Path('/usr/lib/betasuite/engine')
PROFILE_VARS = (
    'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME',
    'BETASUITE_INPUT_DIR', 'BETASUITE_OUTPUT_DIR', 'BETASUITE_LOCAL_CONFIG',
)


class Refused(ValueError):
    """The installer has permission to replace files only after preflight succeeds."""


def version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value) or value == '0.0.0':
        raise Refused(f'Unsupported release version {value!r}. Expected a stable x64 release.')
    return tuple(map(int, value.split('.')))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def is_reparse(info):
    return getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def check_owner(path, info, *, package_helper=False):
    if info.st_uid != os.getuid() and not (package_helper and info.st_uid == 0):
        raise Refused(f'Recovery requires ownership of {path}. Ask your administrator to verify the owner.')


def check_permissions(path, info, *, private=False):
    if info.st_mode & (0o077 if private else 0o022):
        # A shared profile may already have been modified. Never repair it automatically.
        access = 'all access' if private else 'write access'
        raise Refused(
            f'Recovery requires private write access to {path} (mode {stat.S_IMODE(info.st_mode):04o}). '
            f'If you own and trust it, open Properties > Permissions and remove {access} for Group and Others. '
            'Change only this item, then retry. If shared or in doubt, ask your administrator first.'
        )


def checked(path, *, missing=False, private=False):
    """Reject symlinks and reparse points along a profile path."""
    if not path.is_absolute() or '..' in path.parts:
        raise Refused(f'Expected an absolute profile path, received {path}')
    for entry in (*reversed(path.parents), path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            if missing:
                break
            raise
        if stat.S_ISLNK(info.st_mode) or is_reparse(info):
            advice = '' if os.name == 'nt' else ' Do not change the link target. Ask your administrator for help.'
            raise Refused(f'Links and junctions are unsupported on recovery paths: {entry}{advice}')
        if entry == path and os.name != 'nt':
            check_owner(entry, info)
            check_permissions(entry, info, private=private)
    return path


def profile_directory():
    if os.name != 'nt' and os.getuid() == 0:
        raise Refused('Run recovery as the desktop user. The package manager alone needs root.')
    if paths.data_root() is not None:
        raise Refused('Use the OS profile for installed releases. The 1.x layout has a separate migration.')
    directory = checked(state.root(), missing=True, private=True)
    checked(directory.parent, missing=True)
    if os.name == 'nt':
        windows_private_directory(directory)
    else:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    checked(directory / state.RECORD, missing=True)
    return checked(directory, private=True)


def upgrade_lock(directory):
    return catalog.FileLock(checked(directory / 'upgrade.lock', missing=True), exclusive=True)


def profile_registration():
    default_state = paths.kind_dir('state', environ={'HOME': os.environ['HOME']})
    return Path(default_state) / 'upgrade-profile'


def register_linux_profile():
    directory = checked(profile_registration(), missing=True, private=True)
    checked(directory.parent, missing=True)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    checked(directory, private=True)
    variables = {name: os.environ[name] for name in PROFILE_VARS if name in os.environ}
    state.write(directory, {'environment': variables})


def use_linux_profile():
    directory = checked(profile_registration(), missing=True, private=True)
    if not directory.exists():
        return
    checked(directory, private=True)
    with checked(directory / state.RECORD).open(encoding='utf-8') as stream:
        variables = json.load(stream)['environment']
    for name in PROFILE_VARS:
        current = os.environ.get(name)
        staged = variables.get(name)
        if current and current != staged:
            raise Refused(f'{name} differs from the staged profile. Stage the previous package from this profile.')
        if staged is not None:
            os.environ[name] = staged
        else:
            os.environ.pop(name, None)


def windows_private_directory(directory):
    # Current-user NSIS and the recovery command must use the real per-user
    # profile. A redirected environment must never select a shared directory.
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    shell = ctypes.WinDLL('shell32')
    if shell.SHGetFolderPathW(None, 0x001c, None, 0, buffer) != 0:
        raise Refused('Could not resolve the Windows Local AppData folder')
    if directory != Path(buffer.value) / 'BetaSuite' / 'state' / state.DIRECTORY:
        raise Refused('LOCALAPPDATA does not name the current Windows user profile')
    if directory.exists():
        return
    system = Path(os.environ['SystemRoot']) / 'System32'
    output = subprocess.check_output([system / 'whoami.exe', '/user', '/fo', 'csv', '/nh'],
                                     encoding='utf-8', errors='replace', timeout=10)
    sid = next(csv.reader(output.splitlines()))[1]
    if not re.fullmatch(r'S-1-(?:[0-9]+-)*[0-9]+', sid):
        raise Refused('Could not read the current Windows user SID')
    directory.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run([system / 'icacls.exe', directory, '/inheritance:r', '/grant:r',
                        f'*{sid}:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F'],
                       check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        directory.rmdir()
        raise


def profile_paths():
    config, data, local_state = (Path(paths.kind_dir(kind)) for kind in ('config', 'data', 'state'))
    configured = os.environ.get(paths.LOCAL_CONFIG_ENV_VAR)
    files = {
        'catalog': data / catalog.FILE_NAME,
        'settings': config / 'betaconfig_local.py',
        'machine-settings': config / 'betaconfig_machine.py',
        'queue': local_state / 'queue.json',
        'pending-settings': local_state / 'pending_config.json',
        'setup-state': data / 'runtime' / 'setup-state.json',
    }
    if configured and configured.lower() not in ('none', 'off'):
        local = Path(os.path.abspath(os.path.expanduser(configured)))
        if not local.is_relative_to(config):
            raise Refused(f'BETASUITE_LOCAL_CONFIG={configured!r} must be inside {config} for an upgrade')
        files['settings'] = local
    files.update({component: data / 'runtime' / component for component in RUNTIME_COMPONENTS})
    for path in files.values():
        checked(path, missing=True)
    for path in (data, config, local_state, data / 'runtime'):
        checked(path, missing=True)
    for suffix in ('-wal', '-shm'):
        checked(Path(str(files['catalog']) + suffix), missing=True)
    return files


@contextmanager
def stopped(files):
    with ExitStack() as stack:
        stack.enter_context(runlock.acquire_library('upgrade', allow_pending=True))
        lock = stack.enter_context(catalog.FileLock(backup._lock_path(str(files['catalog'])), exclusive=True))
        yield lock


def native_engine(kind):
    if kind == 'nsis':
        import winreg
        key = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\BetaSuite'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            directory = winreg.QueryValueEx(handle, 'InstallLocation')[0]
        return Path(directory.strip('"')) / 'engine'
    return SYSTEM_ENGINE


def bundle_entry(bundle, kind, name):
    return bundle / (f'previous.{KINDS[kind]}' if name == 'artifact' else name)


def artifact_identity(kind, artifact, expected, checksum):
    if not isinstance(checksum, str) or not HEX.fullmatch(checksum) or digest(artifact) != checksum:
        raise Refused(f'Previous installer SHA-256 does not match the published value: {artifact}')
    if kind == 'deb':
        values = [subprocess.check_output(['/usr/bin/dpkg-deb', '-f', artifact, field], text=True).strip()
                  for field in ('Package', 'Version', 'Architecture')]
        valid = values == ['betasuite', expected, 'amd64']
    elif kind == 'rpm':
        # A package-file query needs no installed-package database. The
        # package manager owns its transaction lock while running this hook.
        with tempfile.TemporaryDirectory(prefix='betasuite-rpm-query-') as scratch:
            values = subprocess.check_output(
                ['/usr/bin/rpm', '--noplugins', '--dbpath', scratch, '-qp', '--qf',
                 '%{NAME} %{VERSION} %{ARCH}', artifact], text=True, timeout=30,
            ).split()
        valid = values == ['betasuite', expected, 'x86_64']
    else:
        import ctypes
        from ctypes import wintypes
        with artifact.open('rb') as stream:
            if stream.read(2) != b'MZ':
                raise Refused('Expected a Windows x64 BetaSuite NSIS installer')
            stream.seek(60)
            header = int.from_bytes(stream.read(4), 'little')
            stream.seek(header)
            machine = stream.read(6)
        # NSIS uses a 32-bit bootstrap executable for the x64 payload.
        valid = machine in (b'PE\x00\x00L\x01', b'PE\x00\x00d\x86')
        library = ctypes.WinDLL('version', use_last_error=True)
        library.GetFileVersionInfoSizeW.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p)
        library.GetFileVersionInfoW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
        library.VerQueryValueW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)
        size = library.GetFileVersionInfoSizeW(str(artifact), None)
        if valid and size:
            buffer = ctypes.create_string_buffer(size)
            value = ctypes.c_void_p()
            length = wintypes.UINT()
            valid = bool(library.GetFileVersionInfoW(str(artifact), 0, size, buffer))
            if valid and library.VerQueryValueW(buffer, '\\', ctypes.byref(value), ctypes.byref(length)) and length.value >= 52:
                fixed = ctypes.cast(value, ctypes.POINTER(wintypes.DWORD))
                major_minor, patch_build = fixed[4], fixed[5]
                valid = (major_minor >> 16, major_minor & 0xffff, patch_build >> 16) == version(expected)
                valid = valid and bool(library.VerQueryValueW(
                    buffer, r'\VarFileInfo\Translation', ctypes.byref(value), ctypes.byref(length)
                )) and length.value >= 4
                if valid:
                    language, codepage = ctypes.cast(value, ctypes.POINTER(wintypes.WORD))[:2]
                    prefix = rf'\StringFileInfo\{language:04x}{codepage:04x}'
                    for key, expected_value in (('ProductName', 'BetaSuite'), ('BetaSuiteTarget', 'windows-x64-nsis')):
                        valid = valid and bool(library.VerQueryValueW(
                            buffer, prefix + '\\' + key, ctypes.byref(value), ctypes.byref(length)
                        )) and ctypes.wstring_at(value) == expected_value
            else:
                valid = False
        else:
            valid = False
    if not valid:
        raise Refused(f'Expected the official BetaSuite {expected} {kind} x64 installer: {artifact}')


def copy_contents(origin, destination):
    shutil.copyfileobj(origin, destination)
    destination.flush()
    os.fsync(destination.fileno())


def copy_file(source, target):
    with source.open('rb') as origin, target.open('xb') as destination:
        copy_contents(origin, destination)
    shutil.copymode(source, target)


def verify_staged_linux_installer(kind, target, release, checksum):
    try:
        if not checked(target).is_file():
            raise Refused('Expected a regular installer file.')
        artifact_identity(kind, target, release, checksum)
    except (Refused, PermissionError, subprocess.CalledProcessError) as error:
        raise Refused(
            f'Cannot reuse the staged installer at {target}. {error} '
            'To stage a fresh copy, move only the named file aside if it is a regular file you own '
            'and can safely move, then select the official installer again. '
            'If it is shared, belongs to another user, or is a link, ask your administrator for help.'
        ) from error


def stage_linux_installer(kind, source, target, release, checksum):
    if not target.exists() and not target.is_symlink():
        require_space(target.parent, source.stat().st_size)
        with (source.open('rb') as origin,
              tempfile.NamedTemporaryFile(dir=target.parent, prefix='.staging-', suffix=target.suffix) as stream):
            copy = Path(stream.name)
            copy_contents(origin, stream)
            artifact_identity(kind, checked(copy, private=True), release, checksum)
            try:
                # Publish the verified inode without overwriting a file that appeared during staging.
                os.link(copy, target)
            except FileExistsError:
                verify_staged_linux_installer(kind, target, release, checksum)
        state.sync_directory(target.parent)
    else:
        verify_staged_linux_installer(kind, target, release, checksum)


def stage(directory, kind, source, checksum):
    old_version = read_version_file(native_engine(kind) / 'VERSION')
    version(old_version)
    with upgrade_lock(directory):
        record = state.read(directory)
        if record and record['phase'] in state.BLOCKED_PHASES:
            raise Refused('Finish or recover the pending upgrade before staging another installer')
        artifact_identity(kind, source, old_version, checksum)
        inbox = directory / 'previous'
        inbox.mkdir(mode=0o700, exist_ok=True)
        checked(inbox, private=True)
        filename = f'{checksum}.{KINDS[kind]}'
        target = inbox / filename
        if os.name != 'nt':
            stage_linux_installer(kind, source, target, old_version, checksum)
        else:
            if not target.exists():
                require_space(directory, source.stat().st_size)
                with tempfile.TemporaryDirectory(dir=inbox) as temp:
                    copy = Path(temp) / filename
                    copy_file(source, copy)
                    if digest(copy) != checksum:
                        raise Refused('The installer changed while it was being copied')
                    copy.replace(target)
                    state.sync_directory(inbox)
            artifact_identity(kind, checked(target), old_version, checksum)
        state.write(inbox, {'kind': kind, 'version': old_version, 'sha256': checksum})


def staged_artifact(directory, kind, release):
    inbox = checked(directory / 'previous', private=True)
    staged = json.loads(checked(inbox / state.RECORD).read_text(encoding='utf-8'))
    if (staged['kind'], staged['version']) != (kind, release) or not HEX.fullmatch(staged['sha256']):
        raise Refused(f'Stage the published BetaSuite {release} {kind} package and its SHA-256 first')
    artifact = inbox / f"{staged['sha256']}.{KINDS[kind]}"
    if os.name != 'nt':
        verify_staged_linux_installer(kind, artifact, release, staged['sha256'])
    else:
        artifact_identity(kind, checked(artifact), release, staged['sha256'])
    return artifact


def installed_keys(engine, venv, logger):
    """Use the previous engine's own read-only key calculation before replacement."""
    python = venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if os.name == 'nt':
        checked(python, missing=True)
    if not python.is_file():
        return None
    probe = (
        'import json, sys\n'
        'sys.path.insert(0, sys.argv[1])\n'
        'from betautils_config_store import ConfigStore, current_keys\n'
        'ConfigStore().reload()\n'
        'print(json.dumps(current_keys()))\n'
    )
    try:
        data = subprocess.check_output([python, '-I', '-B', '-c', probe, engine], cwd=engine,
                                       stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=30)
        keys = json.loads(data)
        if isinstance(keys, dict) and all(isinstance(keys.get(key), str) and keys[key]
                                          for key in ('detection', 'censor', 'encode')):
            return keys
        raise ValueError('Invalid cache keys from the previous engine')
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logger.warning('Cannot resolve previous cache keys: %s', error)
        return None


def pins(engine):
    with (engine / 'assets/setup/runtime.json').open(encoding='utf-8') as stream:
        runtime = json.load(stream)
    return {
        'uv': runtime['uv'],
        'python': runtime['python'],
        'cpu': {name: digest(engine / name) for name in ('requirements-cpu.txt', 'requirements.txt')},
        'gpu': {name: digest(engine / name) for name in
                ('requirements-gpu.txt', 'requirements.txt', 'gpu-requirements.txt')},
    }


def installed_model_pins(engine, logger):
    try:
        previous = models.load(engine / 'assets/models/catalog.json')
    except (models.CatalogError, OSError, ValueError, TypeError, AttributeError) as error:
        logger.warning('Cannot resolve previous model catalog pins: %s', error)
        return None
    return {row['file']: row['sha256'] for row in models.entries(previous)}


def affected(before, after, setup):
    if before == after:
        return set()
    result = {'uv'} if before['uv'] != after['uv'] else set()
    if before['python'] != after['python']:
        return result | {'python', 'venv'}
    changes = {'cpu', 'gpu'}
    if setup.is_file():
        mode = json.loads(setup.read_text(encoding='utf-8')).get('package_set')
        if mode in changes:
            changes = {mode}
    if any(before[mode] != after[mode] for mode in changes):
        result.add('venv')
    return result


def windows_junction(path, info, runtime):
    target = managed_junction_target(runtime, path, info)
    if target is not None and checked(target / 'python.exe', missing=True).is_file():
        return target.name
    raise Refused(f'Unexpected Windows reparse point: {path}')


def inventory(path, runtime=None, *, package_helper=False):
    """Describe complete trees without following a link out of the managed runtime."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if os.name != 'nt':
        check_owner(path, info, package_helper=package_helper)
    if is_reparse(info):
        return {'junction': windows_junction(path, info, runtime)}
    if stat.S_ISLNK(info.st_mode):
        link = os.readlink(path)
        destination = Path(os.path.normpath(path.parent / link))
        if runtime is None or not destination.is_relative_to(runtime):
            raise Refused(f'Unexpected link outside the managed runtime: {path}')
        return {'link': link}
    if os.name != 'nt':
        check_permissions(path, info)
    mode = stat.S_IMODE(info.st_mode)
    if stat.S_ISDIR(info.st_mode):
        return {'mode': mode, 'children': {child.name: inventory(child, runtime) for child in sorted(path.iterdir())}}
    if stat.S_ISREG(info.st_mode):
        return {'mode': mode, 'bytes': info.st_size, 'sha256': digest(path)}
    raise Refused(f'Unsupported recovery file: {path}')


def tree_bytes(entry):
    if entry is None:
        return 0
    return entry.get('bytes', 0) + sum(tree_bytes(child) for child in entry.get('children', {}).values())


def duplicate(source, target, entry):
    if 'link' in entry:
        target.symlink_to(entry['link'])
    elif 'children' in entry:
        target.mkdir(mode=0o700)
        for name, child in entry['children'].items():
            duplicate(source / name, target / name, child)
        target.chmod(entry['mode'])
        state.sync_directory(target)
    else:
        copy_file(source, target)


def require_space(path, needed):
    while not path.exists():
        path = path.parent
    free = shutil.disk_usage(path).free
    if free < needed + HEADROOM_BYTES:
        raise OSError(errno.ENOSPC, f'{path} has {free} bytes free. Need {needed + HEADROOM_BYTES} bytes.')


def windows_python(runtime):
    root = checked(runtime / 'python', missing=True)
    candidates = []
    if root.is_dir():
        for child in sorted(root.iterdir()):
            info = child.lstat()
            if is_reparse(info):
                windows_junction(child, info, runtime)
                continue
            if stat.S_ISDIR(info.st_mode):
                executable = checked(child / 'python.exe', missing=True)
                if executable.is_file():
                    candidates.append(executable)
    if not candidates:
        raise Refused('BetaSuite needs its managed Python for offline recovery. Finish first run and retry.')
    return candidates[0]


def windows_idle(engine):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    candidates = (engine.parent / 'betasuite.exe', engine.parent / 'uninstall.exe', *engine.rglob('*'))
    for path in candidates:
        if not path.is_file():
            continue
        handle = kernel.CreateFileW(str(path), 0x80010000, 0, None, 3, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            raise Refused(f'Close BetaSuite and anything using {path}, then run the installer again')
        kernel.CloseHandle(handle)


def assert_idle(kind, engine):
    if kind == 'nsis':
        windows_idle(engine)
        return
    shell = str(engine.parent.parent.parent / 'bin' / 'betasuite')
    for process in Path('/proc').glob('[0-9]*/exe'):
        try:
            executable = os.readlink(process)
        except OSError:
            continue
        if executable in (shell, shell + ' (deleted)'):
            raise Refused('Close BetaSuite before replacing or restoring its files')


def process_birth(pid):
    """A process identity that a reused PID cannot inherit."""
    if os.name != 'nt':
        try:
            raw = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8')
        except FileNotFoundError:
            return None
        return raw[raw.rfind(')') + 2:].split()[19]
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return None
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        if code.value != 259:
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        birth = times[0]
        return str((birth.dwHighDateTime << 32) | birth.dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def assert_installer_exited(record):
    installer = record.get('installer')
    if installer and process_birth(installer['pid']) == installer['birth']:
        raise Refused('Wait for the native installer to finish before attempting recovery')


def save(directory, record, phase):
    record = {**record, 'phase': phase}
    state.write(directory, record)
    return record


def remove_bundle(directory, name):
    if name and re.fullmatch(r'bundle-[a-z0-9_]+', name):
        bundle = directory / name
        if bundle.exists():
            shutil.rmtree(checked(bundle, private=True))


def verify_python_junctions(contents, kind):
    junctions = contents.get('python_junctions', {})
    if not isinstance(junctions, dict) or (junctions and kind != 'nsis'):
        raise Refused('Invalid managed Python junctions in recovery manifest')
    children = (contents['entries'].get('python') or {}).get('children', {})
    present = {name.casefold() for name in children}
    for alias, sibling in junctions.items():
        if (not isinstance(sibling, str) or not managed_junction_names(alias, sibling)
                or alias.casefold() in present):
            raise Refused(f'Invalid managed Python junctions in recovery manifest: {alias}')
        executable = (children.get(sibling) or {}).get('children', {}).get('python.exe') or {}
        if 'sha256' not in executable:
            raise Refused(f'Invalid managed Python junctions in recovery manifest: {alias} has no direct interpreter')


def read_verified(directory, record):
    name = record.get('bundle')
    checksum = record.get('manifest_sha256')
    if not isinstance(name, str) or not re.fullmatch(r'bundle-[a-z0-9_]+', name):
        raise Refused('Invalid recovery bundle name')
    bundle = checked(directory / name, private=True)
    manifest = checked(bundle / 'manifest.json')
    if digest(manifest) != checksum:
        raise Refused('Recovery manifest failed integrity verification')
    contents = json.loads(manifest.read_text(encoding='utf-8'))
    if contents['identity'] != {key: record[key] for key in ('kind', 'old_version', 'target_version')}:
        raise Refused('Recovery bundle is for a different update')
    runtime = Path(contents['runtime'])
    for name, entry in contents['entries'].items():
        if name not in profile_paths() and name not in {'artifact', 'helper', 'recovery-python'}:
            raise Refused(f'Unknown recovery component {name}')
        # Absolute uv/venv links refer to the original runtime. Relative links
        # are evaluated in that same layout when validating the copy.
        check_runtime = runtime if name in RUNTIME_COMPONENTS else None
        if bundle_inventory(bundle_entry(bundle, record['kind'], name), check_runtime, name) != entry:
            raise Refused(f'Recovery integrity check failed for {name}')
    verify_python_junctions(contents, record['kind'])
    return bundle, contents


def bundle_inventory(path, runtime, name):
    if runtime is None:
        return inventory(path)
    # Relative links can cross from venv into python. Validate their virtual
    # paths rather than following them inside the staging directory.
    return inventory_virtual(path, runtime, runtime / name)


def inventory_virtual(path, runtime, original):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        link = os.readlink(path)
        if not Path(os.path.normpath(original.parent / link)).is_relative_to(runtime):
            raise Refused(f'Unexpected runtime link: {path}')
        return {'link': link}
    if stat.S_ISDIR(info.st_mode) and not is_reparse(info):
        checked(path)
        return {'mode': stat.S_IMODE(info.st_mode),
                'children': {child.name: inventory_virtual(child, runtime, original / child.name)
                             for child in sorted(path.iterdir())}}
    return inventory(path)


def model_path(name):
    if not isinstance(name, str) or not name or Path(name).name != name or name in ('.', '..'):
        raise Refused(f'Invalid recovery model filename {name!r}')
    return checked(Path(paths.legacy_path('resources', 'model')) / name, missing=True)


def make_bundle(directory, identity, files, selection, artifact, helper, lock, *,
                install=None, working=None, publish=None, model_names=(), prior_model_pins=None):
    kind = identity['kind']
    runtime = files['setup-state'].parent
    sources = {name: path for name, path in files.items()
               if name not in RUNTIME_COMPONENTS or name in selection}
    sources.update(artifact=artifact, helper=helper)
    if kind == 'nsis':
        sources['recovery-python'] = windows_python(runtime).parent
    entries = {name: inventory(path, runtime if name in selection else None, package_helper=name == 'helper')
               for name, path in sources.items()}
    python_children = (entries.get('python') or {}).get('children', {})
    python_junctions = {name: entry['junction'] for name, entry in python_children.items()
                        if 'junction' in entry}
    for alias in python_junctions:
        del python_children[alias]
    extra = sum(Path(str(files['catalog']) + suffix).stat().st_size for suffix in ('-wal',)
                if Path(str(files['catalog']) + suffix).exists())
    models = {name: inventory(model_path(name)) for name in model_names}
    needed = sum(tree_bytes(entry) for entry in (*entries.values(), *models.values())) + extra
    require_space(directory, needed)
    if install:
        destination, install_bytes = install
        require_space(destination, install_bytes + (needed if destination.stat().st_dev == directory.stat().st_dev else 0))
    bundle = Path(tempfile.mkdtemp(prefix='bundle-', dir=directory))
    try:
        if working:
            working(bundle)
        for name, source in sources.items():
            entry = entries[name]
            if entry is None:
                continue
            if name == 'catalog':
                backup.backup(str(bundle / 'catalog.sqlite'), path=str(source), held_lock=lock)
                (bundle / 'catalog.sqlite').rename(bundle / name)
                with (bundle / name).open('rb+') as stream:
                    os.fsync(stream.fileno())
                entries[name] = inventory(bundle / name)
            else:
                duplicate(source, bundle_entry(bundle, kind, name), entry)
        if kind == 'nsis':
            (bundle / 'recover.cmd').write_bytes(
                b'@echo off\r\n'
                b'"%~dp0recovery-python\\python.exe" -I -B "%~dp0helper" restore nsis\r\n'
                b'set "result=%ERRORLEVEL%"\r\n'
                b'if /i not "%~1"=="/quiet" pause\r\n'
                b'exit /b %result%\r\n'
            )
        manifest_data = {'identity': identity, 'runtime': str(runtime),
                         'paths': {name: str(path) for name, path in files.items()}, 'entries': entries}
        if prior_model_pins is not None:
            manifest_data['prior_model_pins'] = prior_model_pins
        if python_junctions:
            # Keep the backup tree link-free so the previous installer can
            # verify its existing entries when it runs during offline rollback.
            manifest_data['python_junctions'] = python_junctions
        if models:
            model_backup = bundle / 'repair-models'
            model_backup.mkdir(mode=0o700)
            for name, entry in models.items():
                if entry is not None:
                    duplicate(model_path(name), model_backup / name, entry)
            state.sync_directory(model_backup)
            manifest_data['models'] = models
        state.write(bundle, manifest_data)
        manifest = bundle / 'manifest.json'
        (bundle / state.RECORD).rename(manifest)
        state.sync_directory(bundle)
        state.sync_directory(directory)
        if publish:
            publish(bundle, digest(manifest))
        return bundle
    except BaseException:
        # A record may already name the bundle if its directory sync failed.
        published = state.read(directory)
        if not published or bundle.name not in (published.get('bundle'), (published.get('forward') or {}).get('bundle')):
            shutil.rmtree(bundle)
        raise


def prepare(directory, kind, engine, old, target, target_pins, install_bytes, helper, logger, installer=None):
    version(old)
    with upgrade_lock(directory):
        record = state.read(directory)
        if record and 'recovery_pending' in record:
            raise Refused('Complete the current profile preservation before installing another release')
        if (record and record['phase'] == 'restoring' and record['kind'] == kind
                and record['old_version'] == target and old in (record['target_version'], target)):
            read_verified(directory, record)
            require_space(engine.parent, install_bytes)
            assert_idle(kind, engine)
            save(directory, {**record, 'installer': installer}, 'restoring')
            return
        if version(target) < version(old):
            raise Refused(f'Cannot install {target} over {old} outside offline recovery')
        if record and record['phase'] in state.BLOCKED_PHASES:
            if (record['kind'], record['target_version']) != (kind, target):
                raise Refused('A different upgrade is pending. Recover it before installing another release.')
            if record['phase'] in ('prepared', 'installed') and old in (record['old_version'], target):
                read_verified(directory, record)
                require_space(engine.parent, install_bytes)
                assert_idle(kind, engine)
                save(directory, {**record, 'installer': installer}, record['phase'])
                return
            if record['phase'] != 'preparing' or old != record['old_version']:
                raise Refused('The pending upgrade must be recovered first')
        if old == target:
            assert_idle(kind, engine)
            return
        identity = {'kind': kind, 'old_version': old, 'target_version': target}
        files = profile_paths()
        checked(Path(backup._lock_path(str(files['catalog']))), missing=True)
        if read_version_file(engine / 'VERSION') != old:
            raise Refused('Installed package metadata and engine version disagree')
        artifact = staged_artifact(directory, kind, old)
        # Announce before probing open writers. New processes cannot enter
        # while the snapshot is in progress.
        previous = record
        previous_bundle = record and (record.get('previous_bundle') or record.get('bundle'))
        if record and record['phase'] == 'preparing':
            remove_bundle(directory, record.get('working'))
        record = save(directory, {'format': state.FORMAT, 'previous_bundle': previous_bundle,
                                  'installer': installer, **identity}, 'preparing')
        try:
            with stopped(files) as lock:
                assert_idle(kind, engine)
                selection = affected(pins(engine), target_pins, files['setup-state'])
                if kind == 'nsis':
                    executable = windows_python(files['python'].parent)
                    logger.debug('Selected direct managed Python for native recovery: %s', executable)
                keys_before = installed_keys(engine, files['venv'], logger)
                prior_model_pins = installed_model_pins(engine, logger)

                def working(bundle):
                    nonlocal record
                    record = save(directory, {**record, 'working': bundle.name}, 'preparing')

                def publish(bundle, checksum):
                    nonlocal record
                    record = {**record, 'bundle': bundle.name, 'manifest_sha256': checksum,
                              'keys_before': keys_before}
                    del record['working'], record['previous_bundle']
                    read_verified(directory, record)
                    save(directory, record, 'prepared')

                bundle = make_bundle(directory, identity, files, selection, artifact, helper,
                                     lock, install=(engine.parent, install_bytes),
                                     working=working, publish=publish, prior_model_pins=prior_model_pins)
            if previous_bundle != bundle.name:
                remove_bundle(directory, previous_bundle)
        except BaseException:
            current = state.read(directory)
            if current and current['phase'] == 'preparing':
                if previous is None:
                    (directory / state.RECORD).unlink(missing_ok=True)
                    state.sync_directory(directory)
                else:
                    state.write(directory, previous)
            raise


def installed(directory, kind, engine, target):
    with upgrade_lock(directory):
        record = state.read(directory)
        if not record or record['phase'] in ('activated', 'restored'):
            return
        if record['kind'] != kind or read_version_file(engine / 'VERSION') != target:
            raise Refused('Installed payload does not match the prepared upgrade')
        if record['phase'] == 'restoring' and record['old_version'] == target:
            read_verified(directory, record)
            save(directory, {**record, 'rollback_version': target}, 'restoring')
            return
        if record['target_version'] != target or record['phase'] not in ('prepared', 'installed'):
            raise Refused('Installed version does not match the pending upgrade')
        read_verified(directory, record)
        save(directory, record, 'installed')


def replace_component(source, target, entry, bundle_name, *, junctions=None):
    checked(target, missing=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    aside = checked(target.with_name(f'.{target.name}.{bundle_name}.displaced'), missing=True)
    if entry is None:
        if target.exists() and not aside.exists():
            target.rename(aside)
        return
    require_space(target.parent, tree_bytes(entry))
    with tempfile.TemporaryDirectory(prefix='.betasuite-restore-', dir=target.parent) as directory:
        ready = Path(directory) / 'ready'
        duplicate(source, ready, entry)
        if target.is_dir():
            if aside.exists():
                shutil.rmtree(target)
            else:
                target.rename(aside)
        elif not aside.exists() and target.exists():
            target.rename(aside)
        ready.replace(target)
        if junctions:
            from _winapi import CreateJunction

            # Junctions use absolute paths and need their targets to exist.
            # The restoring phase keeps writers out until all are rebuilt.
            for alias, sibling in junctions.items():
                CreateJunction(str(target / sibling), str(target / alias))
        state.sync_directory(target.parent)


def recovery_models(bundle, contents, record):
    result = {}
    saved_models = record.get('activation_models', {})
    absent_models = record.get('activation_absent_models', {})
    if not isinstance(saved_models, dict) or not isinstance(absent_models, dict):
        raise Refused('Invalid saved activation model records')
    prior_pins = contents.get('prior_model_pins', {})
    for name, target_pin in absent_models.items():
        destination = model_path(name)
        prior_pin = prior_pins.get(name) if isinstance(prior_pins, dict) else None
        if (name in saved_models or not isinstance(prior_pin, str) or not HEX.fullmatch(prior_pin)
                or not isinstance(target_pin, str) or not HEX.fullmatch(target_pin) or prior_pin == target_pin):
            raise Refused(f'Invalid absent activation model record: {name}')
        result[destination] = (None, None)
    for name, entry in contents.get('models', {}).items():
        destination = model_path(name)
        source = bundle / 'repair-models' / name
        if inventory(source) != entry:
            raise Refused(f'Forward repair model failed integrity verification: {name}')
        result[destination] = (source, entry)
    for name, checksum in saved_models.items():
        destination = model_path(name)
        if not isinstance(checksum, str) or not HEX.fullmatch(checksum):
            raise Refused(f'Invalid saved model checksum: {name}')
        source = checked(bundle / 'activation-models' / checksum)
        entry = inventory(source)
        if not source.is_file() or digest(source) != checksum:
            raise Refused(f'Saved model failed integrity verification: {name}')
        result[destination] = (source, entry)
    return result


def preserve_current(directory, record, identity, files, selection, artifact, helper, lock,
                     model_names, publish, action, engine):
    if record.get('recovery_pending') not in (None, action):
        raise Refused('A different recovery operation is pending')
    remove_bundle(directory, record.get('recovery_working'))
    record = {**record, 'recovery_pending': action}
    state.write(directory, record)
    assert_idle(record['kind'], engine)

    def working(bundle):
        state.write(directory, {**record, 'recovery_working': bundle.name})

    def ready(bundle, checksum):
        saved = {**identity, 'bundle': bundle.name, 'manifest_sha256': checksum}
        read_verified(directory, saved)
        publish(saved)

    return make_bundle(directory, identity, files, selection, artifact, helper, lock,
                       working=working, publish=ready, model_names=model_names)


def restore(directory, kind, engine, logger, *, preserve=False, repair=False, helper=None):
    with upgrade_lock(directory):
        record = state.read(directory)
        if not record or record.get('kind') != kind or record['phase'] not in (
            'prepared', 'installed', 'activated', 'restoring', 'restored',
        ):
            raise Refused('There is no pre-activation upgrade to recover')
        action = 'repair' if repair else 'restore'
        if record.get('recovery_pending') not in (None, action):
            raise Refused('Resume the pending recovery operation')
        if record['phase'] == 'restoring' and record.get('recovery_action', 'restore') != action:
            raise Refused(f"Resume the pending {record['recovery_action']} operation")
        if record['phase'] == 'activated' and (not preserve or repair):
            raise Refused('The old snapshot predates writes after activation. Stage the current package and use restore --preserve-current.')
        bundle, contents = read_verified(directory, record)
        files = profile_paths()
        if contents['paths'] != {name: str(path) for name, path in files.items()}:
            raise Refused('Run recovery with the same profile paths that were backed up')
        current = read_version_file(engine / 'VERSION')
        old, target = record['old_version'], record['target_version']
        if current not in (old, target, '0.0.0'):
            raise Refused(f'Installed version {current} is neither recovery version {old} nor target {target}')
        if record['phase'] == 'restored':
            if current != old:
                raise Refused(f'This recovery was completed for {old}, but the installed version is {current}')
            if not repair or record.get('recovery_action') == 'repair':
                return
            if not record.get('forward'):
                raise Refused('There is no preserved forward repair')
        if repair and record['phase'] not in ('restored', 'restoring'):
            raise Refused('Finish the offline restore before running forward repair')
        assert_installer_exited(record)
        assert_idle(kind, engine)
        models = recovery_models(bundle, contents, record)
        with stopped(files) as lock:
            if record['phase'] == 'activated':
                if current != target:
                    raise Refused(f'Preservation requires the activated BetaSuite {target} package')
                artifact = staged_artifact(directory, kind, current)
                logger.info('Saving the current profile and package. The previous snapshot ends before activation.')

                def publish_forward(saved):
                    clean = {key: value for key, value in record.items()
                             if key not in ('recovery_pending', 'recovery_working', 'rollback_version')}
                    save(directory, {**clean, 'forward': saved, 'recovery_action': action}, 'restoring')

                identity = {'kind': kind, 'old_version': target, 'target_version': old}
                saved = preserve_current(directory, record, identity, files,
                                         RUNTIME_COMPONENTS & contents['entries'].keys(), artifact,
                                         helper or bundle / 'helper', lock, [p.name for p in models],
                                         publish_forward, action, engine)
                logger.info('Retained forward repair in %s', saved)
                record = state.read(directory)
            elif repair and record['phase'] == 'restored':
                forward = record['forward']
                next_bundle, next_contents = read_verified(directory, forward)
                if next_contents['paths'] != contents['paths']:
                    raise Refused('The forward repair belongs to another profile')
                if (forward['old_version'], forward['target_version']) != (target, old):
                    raise Refused('The forward repair is for a different version')
                next_models = recovery_models(next_bundle, next_contents, forward)

                def publish_repair(saved):
                    clean = {key: value for key, value in record.items()
                             if key not in ('recovery_pending', 'recovery_working', 'rollback_version',
                                            'activation_models', 'activation_absent_models')}
                    save(directory, {**clean, **forward, 'forward': saved, 'recovery_action': action}, 'restoring')

                identity = {'kind': kind, 'old_version': old, 'target_version': target}
                saved = preserve_current(directory, record, identity, files,
                                         RUNTIME_COMPONENTS & next_contents['entries'].keys(),
                                         bundle_entry(bundle, kind, 'artifact'), helper or bundle / 'helper',
                                         lock, [p.name for p in next_models], publish_repair, action, engine)
                logger.info('Retained the downgraded profile in %s', saved)
                record, bundle, contents = state.read(directory), next_bundle, next_contents
                old, models = record['old_version'], next_models
            save(directory, record, 'restoring')
            if current != old or record.get('rollback_version') != old:
                artifact = bundle_entry(bundle, kind, 'artifact')
                if kind == 'nsis':
                    logger.info('Run "%s" /S /UPDATE and rerun recovery', artifact)
                elif kind == 'deb':
                    logger.info('Run sudo dpkg -i %s and rerun recovery', shlex.quote(str(artifact)))
                else:
                    logger.info('Run sudo rpm -U --oldpackage %s and rerun recovery', shlex.quote(str(artifact)))
                raise Refused(f'Offline recovery is awaiting installation of BetaSuite {old}')
            for name, entry in contents['entries'].items():
                if name not in files:
                    continue
                destination = files[name]
                if name == 'catalog' and entry is not None:
                    require_space(destination.parent, tree_bytes(entry))
                    backup.restore_upgrade_snapshot(str(bundle / name), str(destination), lock)
                    state.sync_directory(destination.parent)
                else:
                    junctions = contents.get('python_junctions') if name == 'python' else None
                    replace_component(bundle / name, destination, entry, bundle.name, junctions=junctions)
            for destination, (source, entry) in models.items():
                replace_component(source, destination, entry, bundle.name)
                if entry is None:
                    if os.path.lexists(destination):
                        raise Refused(f'Move the model at {destination} to another path and retry offline recovery')
                    state.sync_directory(destination.parent)
            save(directory, record, 'restored')
            logger.info('Restored BetaSuite %s and its saved profile', old)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage', 'prepare', 'installed', 'restore', 'repair'))
    parser.add_argument('kind', choices=KINDS)
    parser.add_argument('--artifact', type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--old')
    parser.add_argument('--target')
    parser.add_argument('--metadata', type=Path)
    parser.add_argument('--installer-pid', type=int)
    parser.add_argument('--preserve-current', action='store_true')
    parser.add_argument('--console-level', choices=('trace', 'debug', 'info', 'warn', 'error'), default='info')
    args = parser.parse_args()
    logger = None
    try:
        if os.name != 'nt':
            os.umask(0o077)
            if args.action in ('prepare', 'installed'):
                use_linux_profile()
        directory = profile_directory()
        from betautils_log import tool_logger
        checked(directory / 'recovery.log', missing=True)
        logger = tool_logger('upgrade', directory / 'recovery.log', file_level='trace',
                             console_level=args.console_level, console_stream=sys.stderr)
        if args.action == 'stage':
            if args.artifact is None or not args.sha256:
                raise Refused('Stage needs --artifact and the published --sha256')
            stage(directory, args.kind, args.artifact.absolute(), args.sha256.lower())
            if os.name != 'nt':
                register_linux_profile()
            logger.info('Previous %s staged with the published SHA-256', args.kind)
        elif args.action in ('prepare', 'installed'):
            engine = args.engine or native_engine(args.kind)
            version(args.target)
            if args.action == 'prepare':
                metadata = json.loads(args.metadata.read_text(encoding='utf-8'))
                birth = process_birth(args.installer_pid) if args.installer_pid else None
                if args.installer_pid and birth is None:
                    raise Refused('The native installer exited before preflight completed')
                installer = {'pid': args.installer_pid, 'birth': birth} if birth else None
                prepare(directory, args.kind, engine, args.old, args.target, metadata['pins'],
                        metadata['bytes'], Path(sys.argv[0]).resolve(), logger, installer)
                record = state.read(directory)
                if record and record['phase'] == 'prepared':
                    logger.info('Retained the previous installer and data before replacement in %s',
                                directory / record['bundle'])
            else:
                installed(directory, args.kind, engine, args.target)
            logger.info('%s checked for BetaSuite %s', args.action, args.target)
        else:
            restore(directory, args.kind, args.engine or native_engine(args.kind), logger,
                    preserve=args.preserve_current, repair=args.action == 'repair',
                    helper=Path(sys.argv[0]).resolve())
        return 0
    except FileNotFoundError as error:
        message = f'{error}. Stage the previous official installer before retrying an upgrade.'
    except (OSError, ValueError, TypeError, KeyError, catalog.CatalogError,
            runlock.RunLocked, backup.BackupError, subprocess.SubprocessError) as error:
        message = error.message() if isinstance(error, runlock.RunLocked) else str(error)
    if logger is None:
        sys.stderr.write(f'BetaSuite upgrade: {message}\n')
    else:
        logger.error('BetaSuite upgrade: %s', message)
    return 1


if __name__ == '__main__':
    sys.exit(main())
