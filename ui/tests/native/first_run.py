"""Exercise the Linux wizard, including an interrupted pinned archive and a clean relaunch."""

from contextlib import ExitStack
import gzip
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import threading

from driver import CATALOG, Child, LOG, wait
from editing import text_of
from library import Atspi, Input, app_session, close_session, messages, nodes, start_app
from media_feedback import visible_text
from models_fixture import FIRST_RUN, IMPORT_ID, PORT
from tools.release.installer_smoke import require

ENGINE = Path(os.environ['BETASUITE_ENGINE_DIR'])
DATA = Path(os.environ['XDG_DATA_HOME']) / 'betasuite/data'
CACHE = Path(os.environ['BETASUITE_CACHE_DIR']) / 'setup-downloads'
STATE = DATA / 'runtime/setup-state.json'
LOCAL = Path(os.environ['BETASUITE_LOCAL_CONFIG'])
CALLS = Path('uv-calls')
ARCHIVE = 'uv-test.tar.gz'
SPLIT = 137

# Mirror the runner's filesystem contract without installing any packages.
# Only the engine invocation reaches the isolated fixture interpreter.
UV = br"""#!/bin/sh
set -eu
echo "$1" >> "$HOME/uv-calls"
case "$1" in
python)
    dir="$UV_PYTHON_INSTALL_DIR/$3-linux-x86_64-gnu/bin"
    mkdir -p "$dir"
    touch "$dir/python3" ;;
venv)
    for last; do :; done
    mkdir -p "$last/bin"
    cat > "$last/bin/python" <<'EOF'
#!/bin/sh
case "$*" in
    *importlib.metadata*) echo False ;;
    *"import numpy, cv2, onnxruntime") exit 0 ;;
    *betaengine.py\ serve) exec "$BETASUITE_TEST_PYTHON" "$@" ;;
    *) exit 1 ;;
esac
EOF
    chmod +x "$last/bin/python" ;;
pip)
    [ "$2" = install ]
    mkdir -p "$UV_CACHE_DIR"
    printf 'wheel' > "$UV_CACHE_DIR/wheel" ;;
*) exit 1 ;;
esac
"""


def uv_archive():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as archive:
        entry = tarfile.TarInfo('uv-test/uv')
        entry.mode = 0o755
        entry.size = len(UV)
        archive.addfile(entry, io.BytesIO(UV))
    return gzip.compress(buf.getvalue(), mtime=0)


class Mirror(http.server.BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *_args):
        pass

    def do_GET(self):
        server = self.server
        offset = self.headers.get('Range')
        server.requests.append((self.path, offset))
        data = server.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        if self.path == '/' + ARCHIVE and len(server.requests) == 1 and offset is None:
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data[:SPLIT])
            # Hold the response open until the desktop has rendered progress.
            server.interrupt.wait(15)
            self.close_connection = True
            return
        if self.path == '/' + ARCHIVE and offset == f'bytes={SPLIT}-':
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {SPLIT}-{len(data) - 1}/{len(data)}')
            data = data[SPLIT:]
        elif offset is None and self.path != '/' + ARCHIVE:
            self.send_response(200)
        else:
            self.send_error(416)
            return
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def prepare(stack):
    require(ENGINE == Path.cwd() / 'stub' and Path.home() == Path.cwd(), 'expected the scratch desktop profile')
    require('PYTHON_BIN' not in os.environ and not (ENGINE / '.venv').exists(), 'developer Python bypasses setup')
    require(not any(path.exists() for path in (STATE, LOCAL, CACHE, DATA / 'model')), 'expected a fresh profile')
    probe = ENGINE / 'nvidia-smi'
    probe.write_text('#!/bin/sh\nexit 1\n', encoding='ascii')
    probe.chmod(0o755)
    mirror = stack.enter_context(http.server.HTTPServer(('127.0.0.1', 0), Mirror))
    mirror.requests = []
    mirror.interrupt = threading.Event()
    archive = uv_archive()
    mirror.files = {'/' + name: content for name, content in FIRST_RUN.values()}
    mirror.files['/' + ARCHIVE] = archive
    PORT.write_text(str(mirror.server_port), encoding='ascii')
    pin = {'name': ARCHIVE, 'size': len(archive), 'sha256': hashlib.sha256(archive).hexdigest(),
           'url': f'http://127.0.0.1:{mirror.server_port}/{ARCHIVE}'}
    pins = {'format': 1, 'uv': {'version': '0.0.1', 'files': {'linux-x86_64': pin}},
            'python': {'version': '3.12.99', 'request': 'cpython-3.12.99'}, 'packages': {}}
    for package in ('cpu', 'gpu'):
        filename = f'requirements-{package}.txt'
        (ENGINE / filename).touch()
        pins['packages'][package] = {'requirements': filename, 'download_bytes': 10000, 'disk_bytes': 20000}
    path = ENGINE / 'assets/setup/runtime.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(pins), encoding='utf-8')
    thread = threading.Thread(target=mirror.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join, 5)
    stack.callback(mirror.shutdown)
    stack.callback(mirror.interrupt.set)
    return mirror, archive


def check_storage(ui, freed):
    ui.click(CATALOG['nav.storage'])
    usage = ui.wire('storage.usage')
    cache = next(row for row in usage['categories'] if row['id'] == 'download_cache')
    require((cache['bytes'], cache['files']) == (0, 0), 'Storage still counts setup files')
    note = CATALOG['storage.download_cache.deleted'].format(size=f'{freed} B')

    def cleared(row):
        if row.get_role() != Atspi.Role.LIST_ITEM:
            return False
        text = ' '.join(text_of(node) for node in nodes(row))
        return all(label in text for label in (CATALOG['storage.category.download_cache'], '0 B', '0 files', note))

    wait(ui.app, note, lambda: ui.find(cleared))


def setup(ui, session, mirror, archive):
    ui.click(CATALOG['firstrun.hardware.start'])
    ui.named(CATALOG['firstrun.steps.title'])
    ui.named(CATALOG['firstrun.cancel'])
    wait(ui.app, 'visible download progress', lambda: ui.find(
        lambda node: node.get_role() == Atspi.Role.PROGRESS_BAR))
    mirror.interrupt.set()
    ui.named(CATALOG['firstrun.failed.title'])
    visible_text(ui, CATALOG['firstrun.failed.code'].format(code='ui.setup.download_failed'))
    cached = CACHE / 'archives' / ARCHIVE
    part = cached.with_name(ARCHIVE + '.part')
    require(part.read_bytes() == archive[:SPLIT] and not cached.exists(), 'lost partial archive')
    require(not CALLS.exists() and not json.loads(STATE.read_text())['steps'], 'interrupted step recorded as done')
    ui.click(CATALOG['firstrun.failed.retry'])
    child = Child(ui.app, None, session)
    ui.named(CATALOG['firstrun.hide.title'])
    for model, (name, content) in FIRST_RUN.items():
        ui.wire('models.state', lambda data: data['id'] == model and data['state'] == 'installed', kind='event')
        require((DATA / 'model' / name).read_bytes() == content, f'wrong installed bytes for {model}')
    require(cached.read_bytes() == archive and not part.exists(), 'resume did not commit the archive')
    require((CACHE / 'uv/wheel').read_bytes() == b'wheel', 'cache deleted before the hide answer')
    state = json.loads(STATE.read_text())
    require(set(state['steps']) == {'uv', 'python', 'venv', 'packages'} and state['package_set'] == 'cpu',
            'CPU provisioning incomplete')
    require(state['finished'] is None and not state['completed_before'], 'premature completion')
    ui.click(CATALOG['firstrun.hide.skip'])
    ui.named(CATALOG['firstrun.done.title'])
    visible_text(ui, CATALOG['firstrun.done.hide_skipped'])
    freed = len(archive) + len(b'wheel')
    state = json.loads(STATE.read_text())
    require(state['completed_before'] and state['finished'] == {
        'model': IMPORT_ID, 'hide': 'skipped', 'cache_freed_bytes': freed,
    }, f'unexpected completion record: {state}')
    require(not CACHE.exists(), 'setup left its download cache behind')
    ui.click(CATALOG['firstrun.done.start'])
    check_storage(ui, freed)
    return child


def run(binary):
    command = [binary, '--locale', 'en-US', '--log-level', 'trace', '--log-file', str(LOG.resolve())]
    with ExitStack() as stack:
        mirror, archive = prepare(stack)
        pointer = Input()
        stack.callback(pointer.close)
        console = stack.enter_context(Path('console.log').open('wb'))
        with ExitStack() as session:
            ui = start_app(session, command, console, pointer)
            child = setup(ui, session, mirror, archive)
            ready = ui.log(r'engine_ready at \d+ ms')
            finished = ui.log(r'setup_finished at \d+ ms')
            print(f'First run: {ready.group()}, {finished.group()}', flush=True)
            close_session(ui, child)

        # A startup rewrite can leave identical bytes behind.
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (STATE, LOCAL)}
        start = len(messages())
        log_start = len(LOG.read_text(encoding='utf-8'))
        with ExitStack() as session:
            ui, restarted = app_session(session, command, console, pointer)
            require(restarted.pid != child.pid, 'expected a fresh engine')
            ui.named(CATALOG['nav.storage'])
            ui.click(CATALOG['nav.what_to_hide'])
            settings = ui.wire('config.get', lambda data: any(
                row['path'] == 'items_to_censor' for row in data['settings']), since=start)
            items = next(row for row in settings['settings'] if row['path'] == 'items_to_censor')
            require(items['source'] == 'local' and items['default'] == []
                    and sorted(items['value']) == ['exposed_breast', 'exposed_vulva'], f'wrong Skip defaults: {items}')
            ready = ui.log(r'engine_ready at \d+ ms', since=log_start)
            print(f'Relaunch: {ready.group()}', flush=True)
            close_session(ui, restarted)
        require('setup_finished at ' not in LOG.read_text(encoding='utf-8')[log_start:], 'wizard ran twice')
        for path, (content, mtime_ns) in before.items():
            require(path.read_bytes() == content, f'relaunch changed {path.name}')
            require(path.stat().st_mtime_ns == mtime_ns, f'relaunch rewrote {path.name}')
        require(not CACHE.exists(), 'relaunch recreated the download cache')
        require(CALLS.read_text().splitlines() == ['python', 'venv', 'pip'], 'unexpected uv calls')
        expected = [('/' + ARCHIVE, None), ('/' + ARCHIVE, f'bytes={SPLIT}-')]
        expected.extend(('/' + name, None) for name, _ in FIRST_RUN.values())
        require(mirror.requests == expected, f'unexpected setup downloads: {mirror.requests}')


if __name__ == '__main__':
    run(sys.argv[1])
