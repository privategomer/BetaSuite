"""The on-disk boundary between native installation, recovery and activation."""

import json
import hashlib
import os
from pathlib import Path
import re
import tempfile

import betautils_paths

FORMAT = 1
PHASES = {'preparing', 'prepared', 'installed', 'restoring', 'restored', 'activated'}
BLOCKED_PHASES = PHASES - {'restored', 'activated'}
DIRECTORY = 'upgrade'
RECORD = 'transaction.json'
LOCK = 'upgrade.lock'


def root():
    return Path(betautils_paths.kind_dir('state')) / DIRECTORY


def read(directory):
    try:
        with (directory / RECORD).open(encoding='utf-8') as stream:
            record = json.load(stream)
    except FileNotFoundError:
        return None
    if (
        not isinstance(record, dict) or type(record.get('format')) is not int or record['format'] != FORMAT
        or record.get('phase') not in PHASES
    ):
        raise ValueError('Unsupported BetaSuite upgrade transaction. Use offline recovery.')
    return record


def blocks_writes():
    try:
        record = read(root())
        return record is not None and (record['phase'] in BLOCKED_PHASES or 'recovery_pending' in record)
    except (OSError, ValueError, TypeError):
        return True


def lock(directory):
    from betautils_catalog_store import FileLock
    return FileLock(directory / LOCK, exclusive=True)


def activation_manifest(directory, record):
    name = record.get('bundle')
    if not isinstance(name, str) or not re.fullmatch(r'bundle-[a-z0-9_]+', name):
        raise ValueError('Invalid upgrade recovery bundle name')
    bundle = directory / name
    path = bundle / 'manifest.json'
    if bundle.is_symlink() or path.is_symlink():
        raise ValueError('Upgrade recovery bundle must be local to the profile')
    contents = path.read_bytes()
    if hashlib.sha256(contents).hexdigest() != record.get('manifest_sha256'):
        raise ValueError('Upgrade recovery manifest failed integrity verification')
    return json.loads(contents)


def sync_directory(directory):
    if os.name == 'nt':
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(directory, record):
    with tempfile.NamedTemporaryFile(
        mode='w', encoding='utf-8', dir=directory, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(record, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(directory / RECORD)
        sync_directory(directory)
    finally:
        temporary.unlink(missing_ok=True)
