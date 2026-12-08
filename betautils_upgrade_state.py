"""The on-disk boundary between native installation, recovery and activation."""

import json
import os
from pathlib import Path
import tempfile

import betautils_paths

FORMAT = 1
PHASES = {'preparing', 'prepared', 'installed', 'restoring', 'restored', 'activated'}
BLOCKED_PHASES = PHASES - {'restored', 'activated'}
DIRECTORY = 'upgrade'
RECORD = 'transaction.json'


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
        return record is not None and record['phase'] in BLOCKED_PHASES
    except (OSError, ValueError, TypeError):
        return True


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
