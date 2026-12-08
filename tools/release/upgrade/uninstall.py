"""Per-user app-data choice for native packages. The package manager owns the payload."""

import argparse
from contextlib import ExitStack, closing
import errno
from functools import cache
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

import betautils_catalog_store as catalog
import betautils_log
import betautils_paths as paths
import betautils_profile_lock as admission
import betautils_runlock as runlock
import betautils_storage as storage
import betautils_upgrade_state as upgrade
from betautils_version import read_version_file

SYSTEM_ENGINE = Path('/usr/lib/betasuite/engine')
BUNDLE = 'org.betasuite.desktop'
CHOICE_SECONDS = 15 * 60
RETRY_PYTHON = 'cleanup-python'
PROFILE_VARS = (
    'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME',
    *paths.OVERRIDES.values(), paths.LOCAL_CONFIG_ENV_VAR, paths.ENV_VAR,
)
CACHE_RECORDS = ('cache_folder.json', 'previous_cache.json')
# The cache directories are reserved namespaces. A relocated root can also
# hold arbitrary folders and files, so never recursively remove the root.
CACHE_ENTRIES = {*storage.RELOCATED_CACHE_NAMES, storage.DOWNLOAD_CACHE, 'file_hashes.json'}
DATA_ENTRIES = {
    'model', 'stickers', 'run_keys', 'runtime', 'migrated_from.json', 'backups',
    catalog.FILE_NAME, catalog.LOCK_NAME, *(catalog.FILE_NAME + suffix for suffix in ('-wal', '-shm', '-journal')),
}
STATE_ENTRIES = {
    *CACHE_RECORDS, *(name + '.tmp' for name in CACHE_RECORDS),
    'logs', 'stats', 'benchmarks', 'migration', 'queue.json', 'pending_config.json',
    'run.lock', 'run.lock' + runlock.HOLDER_SUFFIX, 'upgrade', 'upgrade-profile',
}
CONFIG_ENTRIES = {paths.LOCAL_CONFIG_FILE, 'betaconfig_machine.py'}
WEBKIT_ENTRIES = {
    'CacheStorage', 'WebKitCache', 'cookies', 'mediakeys', 'storage',
    'hsts-storage.sqlite', 'hsts-storage.sqlite-shm', 'hsts-storage.sqlite-wal',
}


class Refused(ValueError):
    """The profile cannot be removed safely."""


def windows_folders():
    import ctypes

    shell = ctypes.WinDLL('shell32')
    buffer = ctypes.create_unicode_buffer(32768)
    result = {}
    for name, folder in (('USERPROFILE', 0x28), ('LOCALAPPDATA', 0x1c), ('APPDATA', 0x1a)):
        if shell.SHGetFolderPathW(None, folder, None, 0, buffer) != 0:
            raise Refused(f'Could not resolve Windows {name} for the current account')
        result[name] = buffer.value
    return result


def windows_appdata_roots(environ):
    home = PureWindowsPath(environ['USERPROFILE'])
    folders = (PureWindowsPath(environ[key]) for key in ('LOCALAPPDATA', 'APPDATA'))
    return tuple(folder for folder in folders if folder.is_absolute() and '..' not in folder.parts
                 and folder != home and folder.is_relative_to(home))


def windows_owner(environ):
    """Check the individual SID and the default owner inside this user's AppData."""
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    security.OpenProcessToken.argtypes = (w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
    security.GetTokenInformation.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             w.DWORD, ctypes.POINTER(w.DWORD))
    security.GetNamedSecurityInfoW.argtypes = (
        w.LPWSTR, ctypes.c_int, w.DWORD, ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    )
    security.EqualSid.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    token = w.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())

    def token_information(kind):
        size = w.DWORD()
        security.GetTokenInformation(token, kind, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not security.GetTokenInformation(token, kind, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer

    try:
        user = token_information(1)  # TokenUser
        default = token_information(4)  # TokenOwner
    finally:
        kernel.CloseHandle(token)

    scoped = windows_appdata_roots(environ)

    def owns(path, _info):
        owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        error = security.GetNamedSecurityInfoW(str(path), 1, 1, ctypes.byref(owner),
                                                None, None, None, ctypes.byref(descriptor))
        if error:
            raise ctypes.WinError(error)
        try:
            user_sid = ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0]
            default_sid = ctypes.cast(default, ctypes.POINTER(ctypes.c_void_p))[0]
            # Elevated processes may create files owned by the Administrators
            # group. A shared owner SID alone never authorizes a relocated path.
            return bool(security.EqualSid(owner, user_sid) or (
                security.EqualSid(owner, default_sid) and any(path.is_relative_to(root) for root in scoped)
            ))
        finally:
            kernel.LocalFree(descriptor)

    return owns


@cache
def private_group(group):
    import grp
    import pwd

    user = pwd.getpwuid(os.getuid())
    try:
        members = grp.getgrgid(group).gr_mem
    except KeyError:
        return False
    return group == user.pw_gid and all(name == user.pw_name for name in members) and not any(
        account.pw_gid == group and account.pw_uid != user.pw_uid for account in pwd.getpwall()
    )


def own_on_unix(_path, info):
    return info.st_uid == os.getuid() and (
        not stat.S_ISDIR(info.st_mode)
        or not info.st_mode & 0o002 and (not info.st_mode & 0o020 or private_group(info.st_gid))
    )


def check_prefix(path):
    if not path.is_absolute() or '..' in path.parts or (os.name == 'nt' and len(path.drive) != 2):
        raise Refused(f'Expected an absolute local path, received {path}')
    for entry in (*reversed(path.parents), path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise Refused(f'Links and junctions are unsupported for app data removal: {entry}')
    return info


def validate(path, owns, *, missing=False):
    info = check_prefix(path)
    if info is None:
        if missing:
            return None
        raise FileNotFoundError(errno.ENOENT, 'App data path not found', str(path))
    validate_entry(path, info, owns)
    return info


def validate_entry(path, info, owns):
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise Refused(f'Link or junction at {path}; app data removal stopped')
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise Refused(f'Unsupported file type at {path}')
    if not owns(path, info):
        raise Refused(f'{path} must be owned by this account')


def overlap(first, second):
    return first.is_relative_to(second) or second.is_relative_to(first)


def linked_overlap(first, second):
    return overlap(first, second) or overlap(first.resolve(), second.resolve())


def read_object(file, owns):
    if validate(file, owns, missing=True) is None:
        return None
    with file.open(encoding='utf-8') as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise Refused(f'Expected a BetaSuite record at {file}')
    return value


def cache_folders(profile, effective, default, owns):
    folders = {effective['cache'], default['cache']}
    for name in CACHE_RECORDS:
        record = read_object(profile / name, owns)
        if record is not None:
            folder = record.get('folder')
            if not isinstance(folder, str) or not Path(folder).is_absolute():
                raise Refused(f'Invalid BetaSuite cache location in {profile / name}')
            folders.add(Path(os.path.normpath(folder)))
    return folders


def relocated_entries(path, owns):
    info = validate(path, owns)
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f'Expected a BetaSuite cache directory at {path}')
    entries = []
    for child in sorted(path.iterdir()):
        if not storage.is_relocated_cache_file(path.name, child.name):
            continue
        if not stat.S_ISREG(validate(child, owns).st_mode):
            raise Refused(f'Expected a regular BetaSuite cache file at {child}')
        entries.append(child)
    return entries


def reject_legacy(folder):
    for parent in (folder, *folder.parents):
        if (parent / 'resources').is_dir() and (parent / 'output').is_dir():
            raise Refused(f'{folder} overlaps a 1.x tree at {parent}')


def catalog_media(data, owns):
    database = data / catalog.FILE_NAME
    if validate(database, owns, missing=True) is None:
        return set(), set()
    with database.open('rb') as stream:
        if stream.read(16) != b'SQLite format 3\0':
            return set(), set()
    for suffix in ('-wal', '-shm'):
        validate(database.with_name(database.name + suffix), owns, missing=True)
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
        def read(query):
            return {Path(value) for value, in connection.execute(query) if Path(value).is_absolute()}

        return read('SELECT path FROM folders'), read('SELECT path FROM locations UNION SELECT path FROM outputs')


def targets(environ, engine, owns):
    # Validate the settings file before the path resolver reads its literals.
    plain = {key: value for key, value in environ.items()
             if key not in (*paths.OVERRIDES.values(), paths.LOCAL_CONFIG_ENV_VAR)}
    disabled = dict(plain, BETASUITE_LOCAL_CONFIG='off')
    default = {kind: Path(folder) for kind, folder in paths.os_dirs(environ=disabled).items()}
    config_file = paths._local_config_file(sys.platform, environ)
    if config_file is not None:
        config_file = Path(config_file)
        validate(config_file, owns, missing=True)
    effective = {kind: Path(folder) for kind, folder in paths.os_dirs(environ=environ).items()}
    home = Path(environ['USERPROFILE' if os.name == 'nt' else 'HOME'])
    control = admission.directory(environ)
    # NSIS installs the executable and engine next to the Windows profile
    # directories by default. The engine subtree is the package's own data.
    payload = engine if os.name == 'nt' else engine.parent
    protected = {payload, control, admission.writer_directory(environ),
                 *(profile[kind] for profile in (default, effective)
                                            for kind in ('inputs', 'outputs'))}
    if environ.get(paths.ENV_VAR):
        protected.add(Path(paths.data_root(environ)))
    migration = read_object(default['data'] / 'migrated_from.json', owns)
    if migration and isinstance(migration.get('source'), str) and Path(migration['source']).is_absolute():
        protected.add(Path(migration['source']))
    watched, indexed_media = catalog_media(default['data'], owns)
    protected.update(watched)
    uv = (Path(environ['LOCALAPPDATA']) if os.name == 'nt' else default['cache'].parent) / 'uv'
    protected.add(uv)
    if config_file is not None and config_file != default['config'] / paths.LOCAL_CONFIG_FILE:
        protected.add(config_file)
    caches = cache_folders(default['state'], effective, default, owns)
    roots = {default['config']: CONFIG_ENTRIES, default['data']: DATA_ENTRIES, default['state']: STATE_ENTRIES}
    if len(roots) != 3:
        raise Refused('Config, data and state must have separate BetaSuite directories')
    for folder in caches:
        if any(linked_overlap(folder, root) for root in roots):
            raise Refused(f'Cache folder {folder} overlaps BetaSuite settings, data or state')
    # Tauri's default WebView2 profile is in Local AppData under the bundle ID.
    # Retain any other files users have put next to it.
    if os.name == 'nt':
        for name in ('LOCALAPPDATA', 'APPDATA'):
            roots[Path(environ[name]) / BUNDLE] = {'EBWebView'}
    else:
        # Wry sets both WebKit data and cache paths to Tauri's local data
        # directory. On Linux that is under XDG_DATA_HOME, not XDG_CACHE_HOME.
        roots[default['data'].parents[1] / BUNDLE] = WEBKIT_ENTRIES
    all_roots = {*roots, *caches}
    for folder in all_roots:
        validate(folder, owns, missing=True)
        reject_legacy(folder)
        if home.is_relative_to(folder) or any(
            linked_overlap(folder, item) for item in protected if item != config_file
        ):
            raise Refused(f'App data folder overlaps a protected location: {folder}')
        if any(other != folder and linked_overlap(folder, other) for other in all_roots):
            raise Refused(f'App data folders overlap at {folder}')
    # Keep the records that locate cache data until all cache deletions finish.
    ordered = [(folder, CACHE_ENTRIES) for folder in sorted(caches)]
    ordered.extend((root, names) for root, names in roots.items() if root not in (default['config'], default['state']))
    ordered.append((default['state'], STATE_ENTRIES))
    ordered.append((default['config'], CONFIG_ENTRIES))
    chosen = []
    for root, names in ordered:
        try:
            entries = sorted(root.iterdir())
        except FileNotFoundError:
            continue
        for path in entries:
            name = path.name.lower() if os.name == 'nt' else path.name
            backup = root == default['data'] and re.fullmatch(r'catalog\.sqlite\.v[0-9]+\.bak', name)
            temporary = (
                root in caches and re.fullmatch(r'file_hashes\.json(?:\.[0-9]+(?:\.[0-9]+)?)?\.tmp', name)
                or root == default['state'] and re.fullmatch(r'(?:queue\.json|run\.lock\.json)\.[0-9]+\.tmp', name)
                or root == default['state'] and name == 'pending_config.json.tmp'
                or root == default['config'] and re.fullmatch(r'\.betaconfig_local\.py\.[a-z0-9_]+\.tmp', name)
            )
            if name not in names and not backup and not temporary:
                continue
            validate(path, owns)
            if config_file is not None and config_file in protected and linked_overlap(path, config_file):
                continue
            if any(linked_overlap(path, item) for item in protected):
                raise Refused(f'App data entry overlaps a protected location: {path}')
            if root in caches and root != default['cache'] and name in storage.RELOCATED_CACHE_NAMES:
                chosen.extend(relocated_entries(path, owns))
            else:
                chosen.append(path)
    if indexed_media:
        selected = set(chosen)
        for media in indexed_media:
            if any(path in selected for path in (media, *media.parents)):
                raise Refused(f'App data overlaps an indexed source or output file: {media}')
    return chosen, [root for root, _ in ordered], effective, default


def mount_points():
    if not sys.platform.startswith('linux'):
        return set()
    with open('/proc/self/mountinfo', encoding='utf-8', errors='surrogateescape') as stream:
        return {
            Path(re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), line.split()[4]))
            for line in stream
        }


def windows_python_alias(runtime, path, target, version):
    minor, _, patch = version.rpartition('.')
    return (patch.isdecimal() and path.parent == runtime / 'python'
            and path.name == f'cpython-{minor}-windows-x86_64-none'
            and target == path.with_name(f'cpython-{version}-windows-x86_64-none'))


def validate_tree(path, owns, mounts, runtime, python_version=None):
    info = path.lstat()
    # On POSIX uv makes internal links in its own Python and virtualenv.
    # rmtree unlinks them without traversal. Relocated caches and everything
    # outside this managed runtime still require an ordinary file or directory.
    if os.name != 'nt' and stat.S_ISLNK(info.st_mode) and path.is_relative_to(runtime):
        if owns(path, info) and path.resolve().is_relative_to(runtime):
            return
    # Windows uv creates one minor-version junction beside the pinned Python.
    # Read its literal target and never walk through the junction. On Windows
    # shutil.rmtree removes directory junctions without visiting their targets.
    if (os.name == 'nt' and python_version is not None and path.parent == runtime / 'python'
            and getattr(info, 'st_reparse_tag', 0) == stat.IO_REPARSE_TAG_MOUNT_POINT):
        target = Path(os.readlink(path).removeprefix('\\\\?\\'))
        if windows_python_alias(runtime, path, target, python_version) and owns(path, info):
            target_info = validate(target, owns, missing=True)
            if target_info is None or stat.S_ISDIR(target_info.st_mode):
                return
    validate_entry(path, info, owns)
    if path in mounts or os.path.ismount(path):
        raise Refused(f'App data removal will not cross a mounted filesystem: {path}')
    if stat.S_ISDIR(info.st_mode):
        children = list(path.iterdir())
        if {'resources', 'output'} <= {child.name for child in children} and (
            (path / 'resources').is_dir() and (path / 'output').is_dir()
        ):
            raise Refused(f'App data contains a protected 1.x tree at {path}')
        for child in children:
            validate_tree(child, owns, mounts, runtime, python_version)


def active_writers(effective, default, owns):
    state = default['state']
    pending = read_object(state / upgrade.DIRECTORY / upgrade.RECORD, owns)
    if pending is not None:
        pending = upgrade.read(state / upgrade.DIRECTORY)
        if pending['phase'] in upgrade.BLOCKED_PHASES or 'recovery_pending' in pending:
            raise Refused('Finish or recover the pending BetaSuite upgrade before removing app data')
    library = {state / 'run.lock', *(effective[kind] / 'run.lock' for kind in ('inputs', 'outputs')
                                    if effective[kind] != default[kind])}
    for lock in sorted(library):
        check_prefix(lock)
        if runlock.probe(str(lock)) is not None:
            raise Refused(f'BetaSuite CLI or engine is active ({lock}); close it and retry')
    for lock in (default['data'] / catalog.LOCK_NAME, state / upgrade.DIRECTORY / upgrade.LOCK):
        if validate(lock, owns, missing=True) is not None:
            with catalog.FileLock(lock, exclusive=True):
                pass


def check_linux_desktop(engine):
    if not sys.platform.startswith('linux'):
        return
    binary = str(engine.parent.parent / 'bin' / 'betasuite')
    # The packaged engine lives under lib while the executable lives under bin.
    if engine == SYSTEM_ENGINE:
        binary = '/usr/bin/betasuite'
    for exe in Path('/proc').glob('[0-9]*/exe'):
        try:
            if exe.parent.stat().st_uid == os.getuid() and os.readlink(exe) in (binary, binary + ' (deleted)'):
                raise Refused('Close BetaSuite in this account before removing app data')
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue


def remove(environ, engine, owns, logger):
    with ExitStack() as stack:
        if os.name != 'nt' and admission.writer_directory(environ) != admission.directory(environ):
            default_env = dict(environ, XDG_STATE_HOME='')
            stack.enter_context(admission.acquire(exclusive=True, environ=default_env))
        stack.enter_context(admission.acquire(exclusive=True, environ=environ))
        check_linux_desktop(engine)
        chosen, roots, effective, default = targets(environ, engine, owns)
        active_writers(effective, default, owns)
        mounts = mount_points()
        runtime = default['data'] / 'runtime'
        python_version = None
        if os.name == 'nt' and runtime in chosen:
            with (engine / 'assets' / 'setup' / 'runtime.json').open(encoding='utf-8') as stream:
                python_version = json.load(stream)['python']['version']
        for path in chosen:
            validate_tree(path, owns, mounts, runtime, python_version)
        retry_python = admission.directory(environ) / RETRY_PYTHON
        if os.name == 'nt':
            # A failure can arrive after the managed Python and recovery bundle
            # are gone. Keep a retry interpreter until this transaction finishes.
            info = validate(retry_python, owns, missing=True)
            if info is None:
                with tempfile.TemporaryDirectory(dir=retry_python.parent, prefix='python-') as scratch:
                    staged = Path(scratch) / RETRY_PYTHON
                    copy_python(staged)
                    staged.rename(retry_python)
            else:
                validate_tree(retry_python, owns, mounts, runtime)
        logger.info('Removing %d app data entries for this profile by explicit request', len(chosen))
        removed = 0
        for path in chosen:
            try:
                info = validate(path, owns, missing=True)
                if info is None:
                    continue
                validate_tree(path, owns, mounts, runtime, python_version)
                logger.trace('Removing %s', path)
                if stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(path)
                else:
                    path.unlink()
                removed += 1
            except (OSError, Refused) as error:
                raise Refused(f'Removal stopped after {removed} entries at {path}: {error}. Retry app data removal.') from error
        for folder in reversed(roots):
            # A relocated cache root belongs to the user, even when emptied.
            if folder not in (default[kind] for kind in paths.APP_DATA_KINDS) and folder.name != BUNDLE:
                logger.info('Retaining the relocated cache folder %s and any unrelated files', folder)
                continue
            try:
                folder.rmdir()
            except FileNotFoundError:
                pass
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
                logger.info('Retaining %s because it contains other items', folder)
        if os.name == 'nt':
            shutil.rmtree(retry_python)
        logger.info('App data removal complete (%d entries removed)', removed)


def identity(engine, kind):
    version = engine / 'VERSION'
    info = version.stat()
    return [kind, read_version_file(version), info.st_dev, info.st_ino, info.st_ctime_ns]


def current_choice(choice, package, now):
    if (choice is None or choice.get('package') != package or
            type(choice.get('time')) not in (int, float) or not 0 <= now - choice['time'] <= CHOICE_SECONDS):
        return False
    environment = choice.get('environment')
    return isinstance(environment, dict) and all(
        key in PROFILE_VARS and isinstance(value, str) for key, value in environment.items()
    )


def prepare_control(environ, owns):
    directory = admission.directory(environ)
    validate(directory, owns, missing=True)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != 'nt' and directory.stat().st_mode & 0o077:
        raise Refused(f'App data choice requires a private directory: {directory}')
    for name in ('profile.lock', upgrade.RECORD, 'removal.log'):
        validate(directory / name, owns, missing=True)
    validate(admission.writer_directory(environ), owns, missing=True)
    validate(admission.writer_directory(environ) / 'profile.lock', owns, missing=True)
    return directory


def copy_python(destination):
    """Move the cleanup interpreter out of the runtime it may have to erase."""
    base = Path(sys.base_prefix)
    stdlib_zip = f'python{sys.version_info.major}{sys.version_info.minor}.zip'
    destination.mkdir()
    for source in base.iterdir():
        if source.is_file() and (
            source.suffix.lower() in ('.exe', '.dll', '.pyd', '._pth') or source.name == stdlib_zip
        ):
            shutil.copy2(source, destination / source.name)
    for name in ('DLLs', 'Lib'):
        source = base / name
        if source.is_dir():
            shutil.copytree(source, destination / name, ignore=shutil.ignore_patterns(
                '__pycache__', 'site-packages', 'test', 'tests',
            ))
    if not (destination / 'python.exe').is_file():
        raise Refused('Managed Python could not be copied for app data removal')
    probe = subprocess.run(
        [destination / 'python.exe', '-I', '-B', '-c', 'import ctypes, sqlite3, zipimport'],
        capture_output=True, text=True, errors='replace', timeout=20,
    )
    if probe.returncode:
        raise Refused(f'The copied app data removal interpreter could not start: {probe.stderr.strip()}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'stage', 'keep', 'erase', 'copy-python'))
    parser.add_argument('kind', choices=('deb', 'rpm', 'nsis'))
    parser.add_argument('--destination', type=Path)
    args = parser.parse_args()
    logger = None
    try:
        engine = Path(sys.argv[0]).absolute().parent
        if args.kind == 'nsis':
            if os.name != 'nt' or args.action not in ('erase', 'copy-python'):
                raise Refused('Expected the Windows native uninstaller')
            environ = dict(os.environ)
            folders = windows_folders()
            for name, folder in folders.items():
                if name != 'APPDATA' and name in environ and Path(environ[name]) != Path(folder):
                    raise Refused(f'{name} differs from the current Windows profile')
            environ.update(folders)
            if args.action == 'copy-python':
                if args.destination is None:
                    raise Refused('Missing private installer scratch directory')
                copy_python(args.destination)
                return 0
            owns = windows_owner(environ)
        else:
            import pwd
            if os.getuid() == 0 or engine != SYSTEM_ENGINE:
                raise Refused('Use the installed package as the desktop account')
            account = pwd.getpwuid(os.getuid())
            if Path(os.environ.get('HOME', '')) != Path(account.pw_dir):
                raise Refused('HOME differs from the current account profile')
            environ = dict(os.environ)
            owns = own_on_unix
        directory = admission.directory(environ)
        record = directory / upgrade.RECORD
        if args.kind != 'nsis':
            if args.action == 'keep':
                validate(record, owns, missing=True)
                record.unlink(missing_ok=True)
                print('keep')
                return 0
            choice = read_object(record, owns)
            package = identity(engine, args.kind)
            now = time.time()
            armed = current_choice(choice, package, now)
            if args.action == 'status':
                print('remove' if armed else 'keep')
                return 0
            if args.action == 'erase':
                if not armed:
                    if choice is not None:
                        print('BetaSuite: retaining app data because the removal choice expired or the package changed')
                        record.unlink(missing_ok=True)
                    return 0
                environ = {'HOME': environ['HOME'], **choice['environment']}
        prepare_control(environ, owns)
        logger = betautils_log.tool_logger('uninstall', str(directory / 'removal.log'), 'trace',
                                           None if args.action == 'stage' else 'info', console_stream=sys.stderr,
                                           bounded=True)
        if args.action == 'stage':
            targets(environ, engine, owns)
            with admission.acquire(environ=environ):
                upgrade.write(directory, {
                    'package': package, 'time': now,
                    'environment': {key: environ[key] for key in PROFILE_VARS if key in environ},
                })
            logger.info('Selected removal for this account and package for %d minutes', CHOICE_SECONDS // 60)
            print('remove')
        else:
            remove(environ, engine, owns, logger)
            record.unlink(missing_ok=True)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, catalog.CatalogError, subprocess.SubprocessError) as error:
        detail = str(error)
        if isinstance(error, catalog.CatalogError):
            detail = 'BetaSuite desktop, catalog, CLI or upgrade is using this profile. Close it and retry.'
        message = f'BetaSuite: app data removal did not complete. {detail}'
        if logger is None or args.action == 'stage':
            print(message, file=sys.stderr)
        if logger is not None:
            logger.error('%s', message)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
