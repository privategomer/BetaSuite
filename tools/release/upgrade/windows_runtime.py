"""Classify the minor-version junctions uv leaves in managed Windows Python."""

import os
from pathlib import Path
import re
import stat

WINDOWS_PYTHON = re.compile(r'cpython-([0-9]+\.[0-9]+)\.[0-9]+-windows-x86_64-none')


def managed_junction_names(alias, target):
    match = WINDOWS_PYTHON.fullmatch(target)
    return match is not None and alias == f'cpython-{match[1]}-windows-x86_64-none'


def managed_junction_target(runtime, path, info):
    # Read the literal target so classification never follows the junction.
    if (runtime is not None and path.parent == runtime / 'python'
            and getattr(info, 'st_reparse_tag', 0) == stat.IO_REPARSE_TAG_MOUNT_POINT):
        target = Path(os.readlink(path).removeprefix('\\\\?\\'))
        if target.parent == path.parent and managed_junction_names(path.name, target.name):
            return target
    return None
