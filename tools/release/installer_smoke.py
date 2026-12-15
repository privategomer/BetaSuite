#!/usr/bin/env python3
"""Exercise a native installation from an empty profile, using the installed desktop."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing

WINDOWS = os.name == 'nt'
LOG = None
TAIL_BYTES = 12 * 1024
DRIVER = Path(__file__).resolve().with_name('installer_smoke_windows.ps1')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def tail(path):
    if not path.is_file():
        return ''
    with path.open('rb') as stream:
        stream.seek(max(0, path.stat().st_size - TAIL_BYTES))
        return stream.read(TAIL_BYTES).decode('utf-8', errors='replace')


def profile_environment(root):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('BETASUITE_', 'PYTHON', 'UV_', 'WEBVIEW2_'))
           and key not in ('VIRTUAL_ENV', 'CONDA_PREFIX', '__PYVENV_LAUNCHER__')}
    env['RUST_BACKTRACE'] = '1'
    if WINDOWS:
        system = Path(os.environ['SystemRoot'])
        env.update(PATH=os.pathsep.join(map(str, (system / 'System32', system, system / 'System32' / 'Wbem'))),
                   LOCALAPPDATA=str(root / 'local'), APPDATA=str(root / 'roaming'),
                   WEBVIEW2_USER_DATA_FOLDER=str(root / 'webview'))
        data = root / 'local' / 'BetaSuite' / 'data'
    else:
        for variable in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            folder = root / variable.split('_')[1].lower()
            folder.mkdir(mode=0o700)
            env[variable] = str(folder)
        env.update(HOME=str(root), PATH='/usr/bin:/bin', GDK_BACKEND='x11',
                   GTK_MODULES='atk-bridge', NO_AT_BRIDGE='0', LIBGL_ALWAYS_SOFTWARE='1')
        data = root / 'data' / 'betasuite' / 'data'
    for kind in ('input', 'output'):
        (root / kind).mkdir()
        env[f'BETASUITE_{kind.upper()}_DIR'] = str(root / kind)
    return env, data


def click_linux(proc, label, timeout, radio):
    import gi

    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi, GLib

    def invoke(node):
        states = node.get_state_set()
        role = Atspi.Role.RADIO_BUTTON if radio else Atspi.Role.PUSH_BUTTON
        name = node.get_name()
        matches = name.startswith(label) if radio else name == label
        if (node.get_role() == role and matches
                and states.contains(Atspi.StateType.SENSITIVE)
                and states.contains(Atspi.StateType.SHOWING)):
            for index in range(node.get_n_actions()):
                if node.get_action_name(index) in ('click', 'press', 'select'):
                    return node.do_action(index)
        children = (node.get_child_at_index(index) for index in range(node.get_child_count()))
        return any(invoke(child) for child in children if child is not None)

    Atspi.set_timeout(3000, 3000)
    deadline = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < deadline:
        desktop = Atspi.get_desktop(0)
        for index in range(desktop.get_child_count()):
            try:
                app = desktop.get_child_at_index(index)
                if app is not None and app.get_process_id() == proc.pid and invoke(app):
                    return
            except GLib.Error:
                # WebKit replaces accessibility nodes as the setup page changes.
                continue
        time.sleep(1)
    raise RuntimeError(f'could not activate setup button {label!r}; app exit={proc.poll()}')


def click(proc, label, timeout, *, radio=False, checkbox=False, native=False):
    LOG.info('waiting for setup control %r', label)
    if WINDOWS:
        args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(DRIVER),
                str(proc.pid), label, str(timeout)]
        if radio:
            args.append('-Radio')
        if checkbox:
            args.append('-CheckBox')
        if native:
            args.append('-Native')
            result = subprocess.run(args, capture_output=True, text=True, errors='replace', timeout=timeout + 15)
            require(result.returncode == 0, result.stderr.strip()[:3600] or f'NSIS control {label!r} failed in PID {proc.pid}')
            return
        subprocess.run(args, check=True, timeout=timeout + 15)
    else:
        click_linux(proc, label, timeout, radio)


class Smoke:
    def __init__(self, root, binary, engine, version):
        self.root = root
        self.binary = binary
        self.engine = engine
        self.version = version
        self.env, self.data = profile_environment(root)
        self.setup_state = self.data / 'runtime' / 'setup-state.json'
        self.phase = 'packaging'

    def app(self, name, args, timeout, setup=False):
        log = self.root / f'{name}.log'
        LOG.info('%s: launching installed app', self.phase)
        with (self.root / f'{name}.stdout').open('wb') as stdout, subprocess.Popen(
                [str(self.binary), '--locale', 'en-US', '--log-level', 'debug',
                 '--log-file', str(log), *map(str, args)],
                # Exercise a group-writable desktop default, even on restrictive runners.
                umask=-1 if WINDOWS else 0o002,
                cwd=self.root, env=self.env, stdout=stdout, stderr=subprocess.STDOUT) as proc:
            try:
                if setup:
                    click(proc, 'Processor only', 90, radio=True)
                    click(proc, 'Set up', 90)
                    click(proc, 'Skip: hide exposed breasts and vulvas', 600)
                require(proc.wait(timeout=timeout) == 0, f'app returned {proc.returncode}')
            finally:
                if proc.poll() is None:
                    proc.kill()
        transcript = log.with_name('engine-transcript.jsonl')
        messages = [json.loads(line)['message'] for line in transcript.read_text(encoding='utf-8').splitlines()]
        hello = [msg['data'] for msg in messages if msg['name'] == 'hello' and msg.get('ok')]
        require(len(hello) == 1 and hello[0]['protocol'] == 1
                and hello[0]['engine']['version'] == self.version, f'unexpected engine hello: {hello}')
        require(any(msg['name'] == 'shutdown' and msg.get('ok') for msg in messages),
                'engine did not acknowledge shutdown')
        log_text = log.read_text(encoding='utf-8')
        require(re.search(r'engine process \d+ exited \(code Some\(0\), signal None\)', log_text),
                'engine did not exit cleanly')
        resource = re.search(r'engine resources: (.+)$', log_text, flags=re.MULTILINE)
        require(f'BetaSuite {self.version} starting' in log_text
                and resource and Path(resource[1]).samefile(self.engine),
                'the desktop version or resolved engine path differs from the installation')
        require('using bundled ffmpeg and ffprobe' in log_text, 'engine did not select packaged media tools')
        if setup:
            require(any(msg['name'] == 'preview.look' and msg.get('ok') for msg in messages),
                    'first run did not render the packaged preview art')
        transcript.rename(self.root / f'{name}.jsonl')
        LOG.info('%s: protocol %s, engine %s, Python %s, clean exit',
                 name, hello[0]['protocol'], hello[0]['engine']['version'], hello[0]['engine']['python'])
        return messages

    def media(self, command, *args):
        suffix = '.exe' if WINDOWS else ''
        executable = self.engine / 'ffmpeg' / 'bin' / (command + suffix)
        result = subprocess.run([str(executable), *map(str, args)], cwd=self.root, env=self.env,
                                capture_output=True, check=False, timeout=90)
        require(result.returncode == 0,
                f'{command} returned {result.returncode}: {result.stderr[-4096:].decode(errors="replace")}')
        return result.stdout.decode(encoding='utf-8', errors='replace')

    def startup(self, name, extra=(), *, setup=False):
        report = self.root / f'{name}.json'
        self.app(name, ['--measure-startup', report, *extra], 300 if setup else 60, setup=setup)
        marks = json.loads(report.read_text(encoding='utf-8'))['marks']
        expected = {'page_script', 'window_shown', 'engine_ready'}
        if setup:
            expected |= {'setup_uv', 'setup_python', 'setup_venv', 'setup_packages', 'setup_finished'}
        if extra:
            expected.add('first_frame')
        require(expected <= marks.keys(), f'{name} is missing startup marks: {sorted(expected - marks.keys())}')
        if not setup:
            require(not any(name.startswith('setup_') for name in marks), 'setup ran again on relaunch')
        LOG.info('%s: %s', name, ', '.join(marks))

    def job(self, source):
        request = {'files': [str(source)], 'overrides': {}}
        payload = self.root / 'job.json'
        payload.write_text(json.dumps(request), encoding='utf-8')
        messages = self.app('job', ['--measure-job', payload], 360)
        submissions = [msg for msg in messages if msg['name'] == 'job.submit' and msg['kind'] == 'cmd']
        require(len(submissions) == 1 and submissions[0]['data'] == request, 'unexpected desktop job request')
        replies = [msg for msg in messages if msg['name'] == 'job.submit' and msg.get('ok')
                   and msg.get('id') == submissions[0]['id']]
        require(len(replies) == 1, 'desktop job was not accepted')
        job = replies[0]['data']['job']
        states = [msg['data'] for msg in messages if msg['name'] == 'job.state'
                  and msg['data']['job'] == job]
        counts = {'total': 1, 'processed': 1, 'skipped': 0, 'failed': 0}
        require(any(state['state'] == 'running' for state in states)
                and states[-1]['state'] == 'completed' and states[-1]['counts'] == counts,
                f'job did not process exactly one file: {states[-1:]!r}')
        catalog = self.data / 'catalog.sqlite'
        with closing(sqlite3.connect(catalog.as_uri() + '?mode=ro', uri=True)) as db:
            rows = db.execute('SELECT output, outcome FROM runs WHERE job = ?', (job,)).fetchall()
        require(len(rows) == 1 and rows[0][1] == 'processed' and rows[0][0], 'catalog missing processed output')
        output = Path(rows[0][0]).resolve()
        require(output.is_relative_to(self.root / 'output') and output.is_file() and output.stat().st_size > 0,
                'missing or out-of-profile output')
        probe = json.loads(self.media('ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames',
                                     '-show_entries', 'stream=codec_name,width,height,nb_read_frames',
                                     '-of', 'json', output))
        require(probe['streams'] == [{'codec_name': 'h264', 'width': 320, 'height': 240,
                                     'nb_read_frames': '24'}], f'bad output stream: {probe}')
        self.media('ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', output, '-f', 'null', '-')
        LOG.info('job: %s, %d bytes, %s', counts, output.stat().st_size, probe['streams'][0])
        return output

    def activation(self, kind):
        """Launch the installed shell with a native-format activation handoff."""
        self.phase = 'activation'
        local_state = self.data.parent / 'state' if WINDOWS else Path(self.env['XDG_STATE_HOME']) / 'betasuite'
        directory = local_state / 'upgrade'
        bundle = directory / 'bundle-smoke'
        bundle.mkdir(parents=True, mode=0o700)
        (directory / 'upgrade.lock').touch()
        runtime = self.setup_state.parent
        identity = {'kind': kind, 'old_version': '0.0.1', 'target_version': self.version}
        manifest = json.dumps({'identity': identity, 'runtime': str(runtime), 'entries': {}}).encode()
        (bundle / 'manifest.json').write_bytes(manifest)
        # The synthetic previous keys differ from the installed engine's hashes.
        previous_cache_keys = {'detection': 'previous-detection', 'censor': 'previous-censor',
                               'encode': 'previous-encode'}
        record = {**identity, 'format': 1, 'phase': 'installed', 'bundle': bundle.name,
                  'manifest_sha256': hashlib.sha256(manifest).hexdigest(), 'smoke_extra': [1, 2],
                  'keys_before': previous_cache_keys}
        transaction = directory / 'transaction.json'
        transaction.write_text(json.dumps(record), encoding='utf-8')

        def runtime_tree():
            files = {}
            for path in runtime.rglob('*'):
                info = path.lstat()
                files[path.relative_to(runtime)] = (info.st_size, info.st_mtime_ns, info.st_ino)
            return files

        before = runtime_tree()
        self.startup('activation')
        expected = {**record, 'phase': 'activated', 'regeneration': 'redetect'}
        actual = json.loads(transaction.read_bytes())
        require(actual == expected, f'activation transaction differs: expected {expected!r}, got {actual!r}')
        require(runtime_tree() == before, 'activation with matching pins wrote to the installed runtime')
        self.startup('activated-relaunch')
        require(json.loads(transaction.read_bytes()) == expected, 'activated relaunch changed the transaction')
        require(runtime_tree() == before, 'activated relaunch wrote to the installed runtime')

    def run(self):
        require(self.binary.is_file() and (self.engine / 'betaengine.py').is_file(),
                'installed shell or engine entry point is missing')
        require((self.engine / 'VERSION').read_text(encoding='utf-8').strip() == self.version,
                'packaged engine VERSION differs from the build')
        require(not (self.engine / '.venv').exists() and not self.setup_state.exists(),
                'test must start without a development or provisioned runtime')
        for command in ('ffmpeg', 'ffprobe'):
            LOG.info('%s', self.media(command, '-version').splitlines()[0])
        source = self.root / 'input' / 'synthetic.mp4'
        self.media('ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                   'testsrc2=size=320x240:rate=24', '-frames:v', '24', '-c:v', 'libx264',
                   '-threads', '1', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', source)
        self.phase = 'setup'
        self.startup('first-run', setup=True)
        state = self.setup_state.read_bytes()
        setup = json.loads(state)
        require(setup['package_set'] == 'cpu' and setup['completed_before']
                and setup['finished']['hide'] == 'skipped' and setup['finished']['model'] != 'custom',
                f'CPU provisioning or model setup did not finish: {setup}')
        python = self.data / 'runtime' / 'venv' / ('Scripts/python.exe' if WINDOWS else 'bin/python')
        require(python.is_file(), 'managed Python is missing')
        provisioned = [(path, path.stat().st_mtime_ns) for path in (self.setup_state, python)]
        self.phase = 'relaunch'
        self.startup('relaunch')
        self.phase = 'job'
        output = self.job(source)
        if not WINDOWS:
            # Include files created by the child engine as well as desktop setup.
            config = Path(self.env['XDG_CONFIG_HOME']) / 'betasuite'
            state_dir = Path(self.env['XDG_STATE_HOME']) / 'betasuite'
            for path in (config, config / 'betaconfig_local.py', state_dir, state_dir / 'queue.json',
                         self.data, self.data / 'catalog.sqlite', self.setup_state.parent, self.setup_state):
                mode = path.lstat().st_mode & 0o777
                require(not mode & 0o022, f'recovery would refuse {path} with mode {mode:04o}')
        self.phase = 'playback'
        # Test both clips even if one decoder path fails.
        errors = []
        for name, video in (('input-playback', source), ('output-playback', output)):
            try:
                self.startup(name, ['--open', video])
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                errors.append(f'{name}: {error}')
        require(not errors, '; '.join(errors))
        self.phase = 'relaunch'
        require(self.setup_state.read_bytes() == state
                and all(path.stat().st_mtime_ns == mtime for path, mtime in provisioned),
                'relaunch modified the provisioned runtime')

    def uninstall_windows(self):
        from _winapi import CreateJunction

        self.phase = 'Windows app data removal'
        # Leave the existing setup, job and playback smoke on its isolated
        # profile. NSIS can only remove data from the account's real profile.
        env = dict(self.env, LOCALAPPDATA=os.environ['LOCALAPPDATA'], APPDATA=os.environ['APPDATA'])
        profile = Path(env['LOCALAPPDATA']) / 'BetaSuite'
        kinds = ('config', 'data', 'state', 'cache')
        require(not any((profile / kind).exists() for kind in kinds), 'Windows app data fixture is not empty')
        source_python = self.data / 'runtime' / 'python'
        junctions = {}
        for alias in source_python.iterdir():
            if os.path.isjunction(alias):
                target = alias.resolve(strict=True)
                require(target.parent == source_python, f'Unexpected managed Python junction: {alias} to {target}')
                junctions[alias.name] = target.name
        require(junctions, 'Native setup did not create a managed Python junction')
        for kind in kinds:
            source = self.data.parent / kind
            if source.is_dir():
                shutil.move(source, profile / kind)
        data = profile / 'data'
        # uv stores an absolute junction target. Keep the installed fixture's
        # junction pointed at the same managed interpreter after the move.
        python_root = data / 'runtime' / 'python'
        for alias, target in junctions.items():
            junction = python_root / alias
            junction.rmdir()
            CreateJunction(str(python_root / target), str(junction))
            require(os.path.isjunction(junction) and junction.resolve(strict=True) == python_root / target,
                    f'Could not preserve the managed Python junction: {junction}')
        pin = json.loads((self.engine / 'assets/setup/runtime.json').read_text(encoding='utf-8'))['python']['version']
        major, minor, _ = map(int, pin.split('.'))
        older = f'{major}.{minor - 1}'
        retained_python = python_root / f'cpython-{older}.1-windows-x86_64-none'
        retained_python.mkdir()
        (retained_python / 'LICENSE.txt').write_text('Retained managed Python fixture', encoding='utf-8')
        retained_alias = python_root / f'cpython-{older}-windows-x86_64-none'
        CreateJunction(str(retained_python), str(retained_alias))
        require(retained_alias.is_junction(), 'Could not create the retained minor-version junction')
        setup_state = data / 'runtime' / 'setup-state.json'
        settings = profile / 'config' / 'betaconfig_local.py'
        relocated = self.root / 'relocated'
        (relocated / 'thumbnails').mkdir(parents=True)
        with settings.open('a', encoding='utf-8') as stream:
            stream.write(f'\ncache_dir = {str(relocated)!r}\n')
        known = relocated / 'thumbnails' / '0123456789abcdef.png'
        sentinel = relocated / 'thumbnails' / 'keep.png'
        for path in (known, sentinel):
            path.write_bytes(b'synthetic thumbnail')
        media = {}
        for kind in ('input', 'output'):
            for path in (self.root / kind).rglob('*.mp4'):
                with path.open('rb') as stream:
                    media[path] = hashlib.file_digest(stream, 'sha256').hexdigest()
        require(len(media) >= 2 and setup_state.is_file(), 'provisioned Windows fixture is incomplete')
        exe = self.binary.parent / 'uninstall.exe'
        log = Path(env['LOCALAPPDATA']) / 'BetaSuite-uninstall' / 'removal.log'
        # _?= runs in place so the window is owned by the tracked process.
        with subprocess.Popen(f'"{exe}" _?={exe.parent}', cwd=self.root, env=env) as process:
            try:
                click(process, 'Remove my BetaSuite settings', 40, checkbox=True, native=True)
                click(process, 'Uninstall', 40, native=True)
                click(process, 'Close', 150, native=True)
                require(process.wait(timeout=15) == 0, 'the uninstaller reported failure')
            except (RuntimeError, subprocess.SubprocessError) as error:
                lines = tail(log).splitlines()
                progress = '\n'.join(lines[-6:])[-2100:] if lines else 'The helper produced no removal log.'
                raise RuntimeError(f'{progress}\n{error}') from error
            finally:
                if process.poll() is None:
                    process.kill()
        for path in (settings, setup_state, data / 'catalog.sqlite', python_root, known, self.binary):
            require(not path.exists(), f'owned uninstall fixture still exists: {path}')
        require(sentinel.is_file(), 'uninstall removed an unowned file in relocated cache')
        for path, digest in media.items():
            with path.open('rb') as stream:
                require(hashlib.file_digest(stream, 'sha256').hexdigest() == digest, f'uninstall altered {path}')
        require('App data removal complete' in tail(log), f'cleanup completion is missing from {log}')
        LOG.info('uninstall: selected the NSIS option and verified removal with a retained Python minor version')


def main():
    global LOG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('engine', type=Path)
    parser.add_argument('version')
    parser.add_argument('--upgrade-kind', choices=('deb', 'rpm', 'nsis'))
    parser.add_argument('--windows-uninstall', action='store_true')
    args = parser.parse_args()
    if args.windows_uninstall and (
        not WINDOWS or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
        or any((Path(os.environ['LOCALAPPDATA']) / 'BetaSuite' / kind).exists()
               for kind in ('config', 'data', 'cache', 'state', 'library'))
    ):
        parser.error('Windows uninstall smoke requires an empty profile on a disposable hosted runner')
    engine = args.engine.resolve()
    if not (engine / 'betautils_log.py').is_file():
        parser.error(f'packaging: no installed logger at {engine / "betautils_log.py"}')
    # Use the shipped logger without writing Python cache files to the installation.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(engine))
    from betautils_log import tool_logger

    with tempfile.TemporaryDirectory(prefix='betasuite-smoke-') as temp:
        root = Path(temp).resolve()
        LOG = tool_logger('installer_smoke', root / 'smoke-driver.log', console_stream=sys.stderr)
        smoke = Smoke(root, args.binary.resolve(), engine, args.version)
        try:
            LOG.info('target %s %s, package version %s', platform.system(), platform.machine(), args.version)
            smoke.run()
            if args.upgrade_kind:
                smoke.activation(args.upgrade_kind)
            if args.windows_uninstall:
                smoke.uninstall_windows()
        except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as error:
            if args.windows_uninstall:
                detail = f'{smoke.phase}: {error}'.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
                print(f'::error title=Installed Windows app fixture::{detail}', flush=True)
            LOG.exception('%s failed', smoke.phase)
            for pattern in ('*.log', '*.stdout', '*.jsonl'):
                for path in sorted(root.glob(pattern)):
                    if path.name == 'smoke-driver.log':
                        continue
                    body = tail(path)
                    if body:
                        LOG.error('tail of %s\n  %s', path.name, '\n  '.join(body.splitlines()))
            return 1
        finally:
            # Windows holds the log open until its handler is closed.
            tool_logger('installer_smoke', console_level=None)
    return 0


if __name__ == '__main__':
    sys.exit(main())
