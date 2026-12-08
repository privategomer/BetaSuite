"""Validate an installed desktop update while the ordinary writers are closed."""

from contextlib import closing
from importlib.metadata import version as distribution_version
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

import betautils_catalog_backup as backup
import betautils_catalog_store as catalog
import betautils_runlock as runlock
import betautils_upgrade_state as state


def check_runtime(package_set, logger):
    import cv2
    import numpy
    import onnxruntime

    distribution = 'onnxruntime-gpu' if package_set == 'gpu' else 'onnxruntime'
    logger.info('Selected %s runtime imports passed: %s %s, numpy %s, OpenCV %s',
                package_set, distribution, distribution_version(distribution),
                numpy.__version__, cv2.__version__)
    if package_set == 'gpu' and 'CUDAExecutionProvider' not in onnxruntime.get_available_providers():
        raise ValueError('The selected GPU runtime has no CUDA execution provider')


def check_settings(logger):
    import betautils_config as config
    from betautils_config_store import ConfigStore
    import betautils_local as local

    # Resolve the overrides exactly as a normal engine would. Keep the original
    # file, including explicit values equal to a previous release's defaults.
    ConfigStore().reload()
    errors = config._collect_validation_errors()
    if errors:
        raise ValueError('Settings validation failed: ' + '; '.join(map(str, errors)))
    if local.LOADED is not None:
        for retired in local.LOADED.retired:
            logger.warning('%s', retired)
        for warning in local.new_key_warnings(local.LOADED):
            logger.warning('%s', warning)
    logger.info('Settings passed registry validation with the target defaults')


def required_models(models, prior_pins, logger):
    from betautils_hash import sha256_for_file
    from betautils_paths import resolve
    from betautils_reverse import person_windows_enabled

    pinned = models.load()
    selected = models.in_use(pinned)
    active_kinds = models.KINDS if person_windows_enabled() else ('detector',)
    required = []
    for kind in active_kinds:
        custom = selected['custom'].get(kind)
        if custom is not None and not Path(resolve(custom)).is_file():
            raise ValueError(f'Configured custom {kind} model is missing: {custom}')
        if selected[kind] is None:
            continue
        row = models.entry(selected[kind], pinned)
        path = Path(models.install_path(row))
        prior_pin = prior_pins.get(row['file'])
        if not path.is_file():
            logger.info('Offering configured model %s because its file is missing', row['id'])
        # A catalog change only replaces bytes verified against the old pin.
        elif (prior_pin is not None and prior_pin != row['sha256']
              and sha256_for_file(path, use_memo=False) == prior_pin):
            logger.info('Offering configured model %s because its verified previous pin changed from %s to %s',
                        row['id'], prior_pin, row['sha256'])
        else:
            continue
        required.append(row)
    return required


def model_offer(row):
    return {key: row[key] for key in ('id', 'size', 'sha256')}


def preserve_model(directory, record, row, path, prior_pin=None):
    name = row['file']
    if name in record.get('activation_models', {}) or name in record.get('activation_absent_models', {}):
        return
    if not path.is_file():
        # An old engine can use whatever bytes it finds at this filename.
        # Restore true absence if the update adds a different pin there.
        if prior_pin is not None and prior_pin != row['sha256'] and not os.path.lexists(path):
            record.setdefault('activation_absent_models', {})[name] = row['sha256']
            state.write(directory, record)
        return
    # A hash change can reuse a filename. Keep the bytes that the old engine
    # expects before invoking the installer, which may replace that filename.
    saved = directory / record['bundle'] / 'activation-models'
    saved.mkdir(mode=0o700, exist_ok=True)
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    target = saved / digest
    with target.with_suffix('.tmp').open('wb') as stream, path.open('rb') as source:
        shutil.copyfileobj(source, stream)
        stream.flush()
        os.fsync(stream.fileno())
    target.with_suffix('.tmp').replace(target)
    state.sync_directory(saved)
    state.sync_directory(saved.parent)
    record.setdefault('activation_models', {})[name] = digest
    state.write(directory, record)


def activate_catalog(directory, lock, source_version, logger):
    import betautils_catalog

    path = Path(catalog.default_path())
    if source_version == catalog.LATEST_VERSION:
        check_catalog_schema(path)
        return
    # Use the ordinary catalog constructor on a whole copy. This also runs the
    # normal migration-dependent folder seeding. An interrupted copy is rebuilt
    # from the live catalog, which SQLite only replaces in a committed backup.
    workspace = directory / 'activation-catalog'
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(mode=0o700)
    try:
        staged = workspace / catalog.FILE_NAME
        if source_version is not None:
            backup.backup(str(staged), path=str(path), held_lock=lock)
        migrated = betautils_catalog.Catalog(path=str(staged), logger=logger)
        migrated.close()
        backup.describe(str(staged))
        check_catalog_schema(staged)
        if source_version is None:
            # Creating the destination connection would leave an empty file
            # behind if the app died before SQLite's first commit.
            backup.restore_upgrade_snapshot(str(staged), str(path), lock)
        else:
            with closing(sqlite3.connect(staged.as_uri() + '?mode=ro', uri=True)) as source:
                with closing(sqlite3.connect(path)) as destination:
                    source.backup(destination)
        state.sync_directory(path.parent)
    finally:
        shutil.rmtree(workspace)


def check_catalog_schema(path):
    # Integrity checks validate SQLite's structure. A catalog can also be
    # missing a table or column even though its user_version is current.
    with closing(sqlite3.connect(':memory:')) as expected:
        catalog.migrate(expected)
        tables = expected.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as found:
            if catalog.schema_version(found) != catalog.LATEST_VERSION:
                raise ValueError(f'Catalog schema did not reach version {catalog.LATEST_VERSION}')
            for (table,) in tables:
                columns = 'SELECT name FROM pragma_table_info(?)'
                missing = set(expected.execute(columns, (table,))) - set(found.execute(columns, (table,)))
                if missing:
                    raise ValueError(f'Catalog schema {catalog.LATEST_VERSION} is missing {table} columns '
                                     f'{", ".join(sorted(name for (name,) in missing))}')


def regeneration(before, after):
    from betautils_config_store import CACHE_KEYS, moved

    if not isinstance(before, dict) or any(not isinstance(before.get(key), str) for key in CACHE_KEYS):
        return 'unknown'
    changes = moved(before, after)
    if 'detection' in changes:
        return 'redetect'
    if 'censor' in changes:
        return 'rerender'
    if 'encode' in changes:
        return 'reencode'
    return 'neither'


def activate(shell_version, protocol, package_set, consent, logger):
    import betautils_models as models
    from betautils_serve import require_matching_hello

    engine = require_matching_hello(shell_version, protocol)
    target = engine['version']
    directory = state.root()
    path = catalog.default_path()
    if state.read(directory) is None:
        raise ValueError('There is no installed upgrade to activate')
    with state.lock(directory):
        record = state.read(directory)
        if record is None or record.get('target_version') != target or record['phase'] not in ('installed', 'activated'):
            raise ValueError(f'No installed upgrade matching {target}. Finish installation or use offline recovery.')
        if 'recovery_pending' in record:
            raise ValueError('Complete the offline recovery operation before opening BetaSuite')
        reply = {'engine': engine, 'protocol': protocol, 'models': []}
        if record['phase'] == 'activated':
            return {**reply, 'regeneration': record.get('regeneration', 'unknown')}
        manifest = state.activation_manifest(directory, record)
        if manifest['identity'] != {key: record[key] for key in ('kind', 'old_version', 'target_version')}:
            raise ValueError('The recovery bundle is for a different upgrade')
        from betautils_paths import kind_dir
        runtime = Path(kind_dir('data')) / 'runtime'
        setup = json.loads((runtime / 'setup-state.json').read_bytes())
        if type(setup.get('format')) is not int or setup['format'] != 1 or setup.get('package_set') != package_set:
            raise ValueError(f'Unsupported setup-state format {setup.get("format")!r} or package_set '
                             f'{setup.get("package_set")!r}. Expected format 1 and package_set {package_set!r}')
        if not (setup.get('finished') or setup.get('completed_before') is True):
            raise ValueError('Finish first-run setup on the previous release before updating')
        if manifest['runtime'] != str(runtime):
            raise ValueError('The recovery bundle is for a different runtime folder')
        with runlock.acquire_library('upgrade activation', allow_pending=True):
            with catalog.FileLock(backup._lock_path(path), exclusive=True) as lock:
                check_runtime(package_set, logger)
                check_settings(logger)
                source_version = backup.describe(path)['version'] if Path(path).exists() else None
                prior_pins = manifest.get('prior_model_pins', {})
                needed = required_models(models, prior_pins, logger)
                if needed and not {f"{row['id']}:{row['sha256']}" for row in needed} <= set(consent):
                    return {**reply, 'models': [model_offer(row) for row in needed]}
                for row in needed:
                    preserve_model(directory, record, row, Path(models.install_path(row)),
                                   prior_pin=prior_pins.get(row['file']))
                    logger.info('Downloading configured model %s after consent', row['id'])
                    models.install(row['id'])
                activate_catalog(directory, lock, source_version, logger)
                from betautils_config_store import current_keys

                result = regeneration(record.get('keys_before'), current_keys())
                downloads = Path(kind_dir('cache')) / 'setup-downloads'
                try:
                    if downloads.exists():
                        shutil.rmtree(downloads)
                except OSError:
                    logger.warning('Could not remove setup downloads after validation', exc_info=True)
                state.write(directory, {**record, 'phase': 'activated', 'regeneration': result})
                logger.info('Activated target %s after settings, catalog, %s runtime and protocol %s checks',
                            target, package_set, protocol)
                logger.info('Resolved regeneration from detection, censor and encode keys: %s', result)
                return {**reply, 'regeneration': result}


def run(args):
    from betautils_log import tool_logger
    from betautils_serve import isolate_stdio

    source, reply, stray = isolate_stdio()
    directory = state.root()
    logger = tool_logger('upgrade_activation', directory / 'activation.log' if directory.is_dir() else None,
                         file_level='trace', console_stream=sys.stderr, bounded=True)
    stray.attach(logger)
    with source, reply:
        try:
            result = activate(args.shell_version, args.protocol, args.package_set, args.model, logger)
        except Exception as error:
            logger.exception('Activation stopped')
            reply.write(json.dumps({'error': str(error)}).encode())
            return 2
        finally:
            stray.flush()
        reply.write(json.dumps(result).encode())
        return 0
