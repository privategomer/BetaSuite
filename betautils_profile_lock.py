"""Admission shared by desktop and CLI writers and exclusive during uninstall."""

import os
from pathlib import Path

import betautils_paths as paths


def directory(environ=None):
    """Stable location for the package manager to discover per-user consent."""
    environ = os.environ if environ is None else environ
    if os.name == 'nt':
        state = Path(paths._os_kind_dir('state', 'win32', environ))
        return state.parents[1] / 'BetaSuite-uninstall'
    return Path(paths._home(environ, 'xdg', 'linux')) / '.local' / 'state' / 'betasuite-uninstall'


def writer_directory(environ=None):
    environ = os.environ if environ is None else environ
    if os.name == 'nt':
        return directory(environ)
    return Path(paths._os_kind_dir('state', 'linux', environ)).with_name('betasuite-uninstall')


def acquire(*, exclusive=False, environ=None):
    from betautils_catalog_store import FileLock

    root = writer_directory(environ)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return FileLock(root / 'profile.lock', exclusive=exclusive)
