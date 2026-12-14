"""Drive a resumed download and model selection in the Linux desktop."""

from contextlib import ExitStack
import http.server
import os
from pathlib import Path
import sys
import threading

from driver import CATALOG, LOG, wait
from editing import text_of
from library import Atspi, Input, app_session, close_session, messages, nodes
from models_fixture import DOWNLOAD, DOWNLOAD_ID, DOWNLOAD_NAME, IMPORT, IMPORT_ID, IMPORT_NAME, PORT, SPLIT
from tools.release.installer_smoke import require


class Mirror(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        header = self.headers.get('Range')
        self.server.requests.append((self.path, header))
        if self.path != '/' + DOWNLOAD_NAME:
            self.send_error(404)
            return
        if len(self.server.requests) == 1 and header is None:
            # Advertise the full file and close after the same prefix every time.
            self.send_response(200)
            self.send_header('Content-Length', str(len(DOWNLOAD)))
            self.end_headers()
            self.wfile.write(DOWNLOAD[:SPLIT])
            self.close_connection = True
        elif len(self.server.requests) == 2 and header == f'bytes={SPLIT}-':
            self.send_response(206)
            self.send_header('Content-Length', str(len(DOWNLOAD) - SPLIT))
            self.send_header('Content-Range', f'bytes {SPLIT}-{len(DOWNLOAD) - 1}/{len(DOWNLOAD)}')
            self.end_headers()
            self.wfile.write(DOWNLOAD[SPLIT:])
        else:
            self.send_error(416)


def model_row(ui, name):
    return ui.find(lambda node: node.get_role() == Atspi.Role.LIST_ITEM and node.get_name() == name)


def row_button(ui, model, key):
    label = CATALOG[key]

    def probe():
        return next((
            node for node in nodes(model_row(ui, model))
            if node.get_name() == label and node.get_role() == Atspi.Role.PUSH_BUTTON
            and node.get_state_set().contains(Atspi.StateType.SENSITIVE)
        ), None)

    ui.activate(wait(ui.app, f'{label} for {model}', probe))


def row_text(ui, model, label):
    # WebKit folds inline badges and state text into the list item's Text.
    def probe():
        row = model_row(ui, model)
        return row is not None and label in text_of(row).splitlines()

    wait(ui.app, f'{label} for {model}', probe)


def model_state(ui, model_id, state, since):
    return ui.wire('models.state', lambda data: data['id'] == model_id and data['state'] == state,
                   kind='event', since=since)


def model_list(ui, model_id, state, since):
    return ui.wire('models.list', lambda data: any(
        row['id'] == model_id and row['state'] == state for row in data['models']), since=since)


def run(binary):
    root = Path.cwd()
    model_dir = Path(os.environ['XDG_DATA_HOME']) / 'betasuite/data/model'
    installed = model_dir / DOWNLOAD_NAME
    partial = installed.with_suffix('.onnx.part')
    original = root / 'input' / 'fixture.onnx'
    original.write_bytes(IMPORT)
    other = model_dir / IMPORT_NAME
    small = CATALOG['models.name.nudenet_320n']
    large = CATALOG['models.name.nudenet_640m']
    command = [binary, '--locale', 'en-US', '--log-level', 'trace', '--log-file', str(LOG.resolve())]

    with ExitStack() as stack:
        mirror = stack.enter_context(http.server.HTTPServer(('127.0.0.1', 0), Mirror))
        mirror.requests = []
        PORT.write_text(str(mirror.server_port), encoding='ascii')
        thread = threading.Thread(target=mirror.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 5)
        stack.callback(mirror.shutdown)
        pointer = Input()
        stack.callback(pointer.close)
        console = stack.enter_context(Path('console.log').open('wb'))
        with ExitStack() as session:
            ui, child = app_session(session, command, console, pointer)
            ui.click(CATALOG['nav.models'])
            model_list(ui, DOWNLOAD_ID, 'absent', 0)
            row_text(ui, small, CATALOG['models.badge.selected_missing'])
            start = len(messages())
            ui.click(CATALOG['models.recommend.install_and_use'])
            failed = model_state(ui, DOWNLOAD_ID, 'failed', start)
            require(failed['code'] == 'model.download_failed' and failed['params']['reason'] == 'network',
                    'interrupted response did not report a lost connection')
            require(partial.read_bytes() == DOWNLOAD[:SPLIT] and not installed.exists(),
                    'interruption must leave exactly the prefix and no installed file')
            close_session(ui, child)

        start = len(messages())
        with ExitStack() as session:
            ui, restarted = app_session(session, command, console, pointer)
            require(restarted.pid != child.pid, 'resume must start with a new engine')
            ui.click(CATALOG['nav.models'])
            restored = model_list(ui, DOWNLOAD_ID, 'partial', start)
            retained = partial.stat().st_size
            require(next(row for row in restored['models'] if row['id'] == DOWNLOAD_ID)['bytes'] == retained,
                    'the restarted model list did not read the retained size')
            row_text(ui, large, CATALOG['models.state.partial'].replace('{percent, number}', '33'))
            resume = len(messages())
            row_button(ui, large, 'models.action.resume')
            model_state(ui, DOWNLOAD_ID, 'installed', start)
            model_list(ui, DOWNLOAD_ID, 'installed', start)
            require(mirror.requests == [('/' + DOWNLOAD_NAME, None), ('/' + DOWNLOAD_NAME, f'bytes={retained}-')],
                    f'expected one resume at byte {retained}, got {mirror.requests!r}')
            require(installed.read_bytes() == DOWNLOAD and not partial.exists(),
                    'resume did not commit the exact pinned bytes and remove the partial')

            ui.wire('models.use', lambda data: data == {'id': DOWNLOAD_ID, 'gpu': True, 'dry_run': True},
                    kind='cmd', since=resume)
            # The installed state can arrive before the recommendation's cost review finishes.
            label = CATALOG['models.recommend.use']
            button = wait(ui.app, f'sensitive {label!r}', lambda: ui.find(
                lambda node: node.get_name() == label and node.get_role() == Atspi.Role.PUSH_BUTTON
                and node.get_state_set().contains(Atspi.StateType.SENSITIVE)))
            start = len(messages())
            ui.activate(button)
            ui.wire('models.use', lambda data: data == {'id': DOWNLOAD_ID, 'gpu': True, 'dry_run': False},
                    kind='cmd', since=start)
            ui.wire('models.list', lambda data: data['in_use']['detector'] == DOWNLOAD_ID and data['gpu']['enabled'],
                    since=start)
            row_text(ui, large, CATALOG['models.badge.in_use'])
            row_text(ui, large, CATALOG['models.in_use_note'])

            start = len(messages())
            ui.click(CATALOG['models.import.button'])
            ui.choose_path(CATALOG['models.import.dialog_title'], original)
            ui.wire('models.import', lambda data: data['id'] == IMPORT_ID, since=start)
            row_text(ui, small, CATALOG['models.state.installed'])
            require(original.read_bytes() == other.read_bytes() == IMPORT, 'import must copy the pinned file')
            row_button(ui, small, 'models.action.use')
            ui.wire('models.list', lambda data: data['in_use']['detector'] == IMPORT_ID, since=start)
            row_text(ui, small, CATALOG['models.badge.in_use'])
            row_button(ui, large, 'models.action.remove')
            model_state(ui, DOWNLOAD_ID, 'removed', start)
            row_text(ui, large, CATALOG['models.state.absent'])
            require(not installed.exists() and original.read_bytes() == IMPORT,
                    'removal must affect only the downloaded model')
            close_session(ui, restarted)


if __name__ == '__main__':
    run(sys.argv[1])
