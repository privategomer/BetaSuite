"""Drive the Linux Library, queue and Player in the built desktop."""

import base64
from contextlib import ExitStack
import ctypes as c
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import gi

from driver import CATALOG, Child, LOG, second_instance, wait
from tools.release.installer_smoke import require

gi.require_version('Atspi', '2.0')
from gi.repository import Atspi, GLib

TRANSCRIPT = Path('engine-transcript.jsonl')


class Input:
    """XTEST delivers real hover, drag and GTK dialog keyboard input."""

    def __init__(self):
        x11 = c.CDLL('libX11.so.6')
        xtest = c.CDLL('libXtst.so.6')
        x11.XOpenDisplay.argtypes = [c.c_char_p]
        x11.XOpenDisplay.restype = c.c_void_p
        self.display = x11.XOpenDisplay(None)
        require(self.display, 'the desktop case needs its own X display')
        x11.XSync.argtypes = [c.c_void_p, c.c_int]
        x11.XDefaultRootWindow.argtypes = [c.c_void_p]
        x11.XDefaultRootWindow.restype = c.c_ulong
        x11.XGetImage.argtypes = [c.c_void_p, c.c_ulong, c.c_int, c.c_int, c.c_uint, c.c_uint,
                                 c.c_ulong, c.c_int]
        x11.XGetImage.restype = c.c_void_p
        x11.XGetPixel.argtypes = [c.c_void_p, c.c_int, c.c_int]
        x11.XGetPixel.restype = c.c_ulong
        x11.XDestroyImage.argtypes = [c.c_void_p]
        x11.XStringToKeysym.argtypes = [c.c_char_p]
        x11.XStringToKeysym.restype = c.c_ulong
        x11.XKeysymToKeycode.argtypes = [c.c_void_p, c.c_ulong]
        x11.XKeysymToKeycode.restype = c.c_uint
        xtest.XTestFakeKeyEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
        x11.XCloseDisplay.argtypes = [c.c_void_p]
        xtest.XTestFakeMotionEvent.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_ulong]
        xtest.XTestFakeButtonEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
        self.x11, self.xtest = x11, xtest

    def resize(self, title, width, height):
        window_id = c.c_ulong
        root = self.x11.XDefaultRootWindow(self.display)
        root_id, parent, children, count = window_id(), window_id(), c.POINTER(window_id)(), c.c_uint()
        self.x11.XQueryTree.argtypes = [c.c_void_p, window_id, c.POINTER(window_id), c.POINTER(window_id),
                                       c.POINTER(c.POINTER(window_id)), c.POINTER(c.c_uint)]
        self.x11.XFetchName.argtypes = [c.c_void_p, window_id, c.POINTER(c.c_char_p)]
        self.x11.XResizeWindow.argtypes = [c.c_void_p, window_id, c.c_uint, c.c_uint]
        self.x11.XFree.argtypes = [c.c_void_p]
        require(self.x11.XQueryTree(self.display, root, c.byref(root_id), c.byref(parent),
                                    c.byref(children), c.byref(count)), 'could not list X windows')
        try:
            for window in children[:count.value]:
                name = c.c_char_p()
                if self.x11.XFetchName(self.display, window, c.byref(name)):
                    try:
                        if name.value == title.encode():
                            self.x11.XResizeWindow(self.display, window, width, height)
                            self.x11.XSync(self.display, 0)
                            return
                    finally:
                        self.x11.XFree(name)
        finally:
            self.x11.XFree(children)
        raise RuntimeError(f'no X window named {title!r}')

    def close(self):
        self.x11.XCloseDisplay(self.display)

    def move(self, x, y):
        self.xtest.XTestFakeMotionEvent(self.display, -1, x, y, 0)
        self.x11.XSync(self.display, 0)

    def key(self, name):
        code = self.x11.XKeysymToKeycode(self.display, self.x11.XStringToKeysym(name.encode('ascii')))
        require(code, f'unknown X key {name!r}')
        for down in (True, False):
            self.xtest.XTestFakeKeyEvent(self.display, code, down, 0)
        self.x11.XSync(self.display, 0)

    def picture(self, bounds):
        # Sample the center of the thumbnail to exclude button hover
        # styling. XGetImage reads the displayed pixels without the cursor.
        x, y = bounds.x + bounds.width // 4, bounds.y + bounds.height // 4
        width, height = bounds.width // 2, bounds.height // 2
        root = self.x11.XDefaultRootWindow(self.display)
        image = self.x11.XGetImage(self.display, root, x, y, width, height, c.c_ulong(-1), 2)
        require(image, 'could not read the thumbnail pixels')
        try:
            return tuple(self.x11.XGetPixel(image, px, py)
                         for px in range(0, width, 3) for py in range(0, height, 3))
        finally:
            self.x11.XDestroyImage(image)

    def button(self, down):
        self.xtest.XTestFakeButtonEvent(self.display, 1, down, 0)
        self.x11.XSync(self.display, 0)


def nodes(node):
    if node is not None:
        yield node
        for i in range(node.get_child_count()):
            yield from nodes(node.get_child_at_index(i))


def messages():
    if not TRANSCRIPT.exists():
        return []
    content = TRANSCRIPT.read_text(encoding='utf-8')
    # The writer can be in the middle of appending the last record.
    return [json.loads(line)['message'] for line in content.split('\n')[:-1]]


class Desktop:
    def __init__(self, app, pointer):
        self.app, self.pointer = app, pointer
        Atspi.set_timeout(2000, 2000)

    def find(self, predicate, *, showing_only=True):
        try:
            desktop = Atspi.get_desktop(0)
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if app is not None and app.get_process_id() == self.app.pid:
                    for node in nodes(app):
                        if showing_only and not node.get_state_set().contains(Atspi.StateType.SHOWING):
                            continue
                        if predicate(node):
                            return node
        except GLib.Error:
            pass  # The page can replace a node while AT-SPI traverses it.
        return None

    def named(self, name, role=None):
        return wait(self.app, f'visible {name!r}', lambda: self.find(
            lambda node: node.get_name() == name and (role is None or node.get_role() == role)))

    def click(self, name, role=Atspi.Role.PUSH_BUTTON):
        self.activate(self.named(name, role))

    def activate(self, node):
        for index in range(node.get_n_actions()):
            if node.get_action_name(index) in ('click', 'press', 'select', 'toggle', 'activate'):
                name = node.get_name()
                require(node.do_action(index), f'could not activate {name!r}')
                return
        self.press(node)

    def wire(self, name, match=lambda data: True, *, since=0, kind='result'):
        return wait(self.app, f'{kind} {name}', lambda: next((
            msg['data'] for msg in messages()[since:] if msg['name'] == name and msg['kind'] == kind
            and (kind != 'result' or msg.get('ok')) and match(msg['data'])), None))

    def state(self, job, state, since=0):
        return self.wire('job.state', lambda data: data['job'] == job and data['state'] == state,
                         since=since, kind='event')

    def press(self, node, *, double=False):
        bounds = node.get_extents(Atspi.CoordType.SCREEN)
        require(bounds.width > 0 and bounds.height > 0, f'no bounds for {node.get_name()!r}')
        self.pointer.move(bounds.x + bounds.width // 2, bounds.y + bounds.height // 2)
        for _ in range(2 if double else 1):
            self.pointer.button(True)
            self.pointer.button(False)

    def choose_path(self, title, path, *, save=False):
        # GTK's Home bookmark points at this case's scratch profile. Use
        # the chooser's real rows so selection works in multi-file mode.
        dialog = self.named(title, Atspi.Role.FILE_CHOOSER)
        self.press(self.named('Home', Atspi.Role.LABEL))
        root = Path.cwd()
        for parent in path.parent.relative_to(root).parts:
            self.press(self.named(parent, Atspi.Role.TABLE_CELL), double=True)
        if save:
            entry = wait(self.app, f'editable name in {title}', lambda: next((
                node for node in nodes(dialog) if node.get_state_set().contains(Atspi.StateType.SHOWING)
                and 'EditableText' in node.get_interfaces()), None))
            require(entry.set_text_contents(path.name), f'could not fill {title}')
        else:
            self.press(self.named(path.name, Atspi.Role.TABLE_CELL))
        self.click('Save' if save else 'Open')
        wait(self.app, f'{title} closed', lambda: not self.find(
            lambda node: node.get_name() == title and node.get_role() == Atspi.Role.FILE_CHOOSER), seconds=5)

    def close(self):
        subprocess.run(['./close', str(self.app.pid)], check=True, timeout=5)

    def log(self, pattern, since=0):
        return wait(self.app, pattern, lambda: re.search(pattern, LOG.read_text(encoding='utf-8')[since:]))


def start_app(stack, command, console, pointer):
    app = subprocess.Popen(command, stdout=console, stderr=subprocess.STDOUT)
    stack.callback(app.wait, 5)
    stack.callback(lambda: app.kill() if app.poll() is None else None)
    return Desktop(app, pointer)


def app_session(stack, command, console, pointer):
    ui = start_app(stack, command, console, pointer)
    return ui, Child(ui.app, None, stack)


def close_session(ui, child):
    ui.close()
    require(ui.app.wait(timeout=15) == 0 and child.exited(1000), 'desktop or engine failed to close cleanly')


def check_thumbnail(ui, item):
    name = CATALOG['library.thumb_label'].format(name='full.mp4')
    thumb = ui.named(name)
    blurred = ui.wire('catalog.thumbnail', lambda data: data['width'] <= 24)
    bounds = thumb.get_extents(Atspi.CoordType.SCREEN)
    blurred_pixels = ui.pointer.picture(bounds)
    index = len(messages())
    ui.pointer.move(bounds.x + bounds.width // 2, bounds.y + bounds.height // 2)
    reveal = ui.wire('catalog.thumbnail', lambda data: data['width'] > blurred['width'], since=index)
    require(reveal['mime'] != blurred['mime'], 'expected distinct clear and blurred encodings')
    wait(ui.app, 'clear frame shown', lambda: ui.pointer.picture(bounds) != blurred_pixels)
    ui.pointer.move(1, 1)
    wait(ui.app, 'thumbnail blurred after hover', lambda: ui.pointer.picture(bounds) == blurred_pixels)

    # Obtain the expected image in memory from the real decoder. Take a
    # fingerprint from its compressed scan as well as the leading base64
    # text, so a truncated trace or a JPEG inside a cache file fails.
    expected = json.loads(subprocess.check_output(
        [os.environ['PYTHON_BIN'], 'stub/betaengine.py', 'thumbnail', str(item)], timeout=10))
    encoded = expected['data']
    raw = base64.b64decode(encoded)
    require(expected['width'] == reveal['width'] and len(raw) > 1024, 'wrong reveal fixture')
    for path in Path.cwd().rglob('*'):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            continue  # A temporary profile file can be removed between stat and read.
        require(raw[768:1024] not in content and encoded[:256].encode() not in content
                and encoded[1024:1280].encode() not in content, f'clear thumbnail persisted in {path.relative_to(Path.cwd())}')


def final_estimates(trace, filename, modes):
    latest = {}
    results = {}
    for msg in trace:
        if msg['name'] == 'job.probed' and msg['kind'] == 'event':
            latest.clear()
        elif msg['name'] == 'job.estimate':
            if msg['kind'] == 'cmd' and [Path(path).name for path in msg['data']['files']] == [filename]:
                latest[msg['data']['overrides']['preview_mode_enabled']] = msg['id']
            elif msg['kind'] == 'result':
                results[msg['id']] = msg
    replies = [results.get(latest.get(mode)) for mode in modes]
    return all(reply and reply['ok'] and not reply['data']['probing'] for reply in replies)


def submit(ui, filename, *, preview=False, video=True):
    index = len(messages())
    ui.click(CATALOG['library.choose'].format(name=filename), Atspi.Role.CHECK_BOX)
    preview_name = CATALOG['run.preview'].format(seconds=20)
    button_name = preview_name if preview else CATALOG['run.run']
    modes = (False, True) if video else (False,)
    clicks = 0
    retry_at = 0

    def commands():
        sent = [msg for msg in messages()[index:] if msg['kind'] == 'cmd' and msg['name'] == 'job.submit']
        require(len(sent) <= 1, f'duplicate submit commands for {filename}')
        return sent

    def submitted():
        nonlocal clicks, retry_at
        sent = commands()
        if sent:
            return sent[0]
        if clicks == 2 or time.monotonic() < retry_at:
            return None
        if not final_estimates(messages()[index:], filename, modes):
            return None
        if not video and ui.find(lambda node: node.get_name() == preview_name):
            return None
        button = ui.find(lambda node: node.get_name() == button_name
                         and node.get_role() == Atspi.Role.PUSH_BUTTON
                         and node.get_state_set().contains(Atspi.StateType.SENSITIVE))
        # A probe can invalidate the estimates before React commits them.
        # Allow one retry after a silent activation, only before any command.
        if button is not None and not commands():
            ui.activate(button)
            clicks += 1
            retry_at = time.monotonic() + 1
        return None

    request = wait(ui.app, f'submit command for {filename}', submitted)
    data = request['data']
    require([Path(path).name for path in data['files']] == [filename]
            and data['overrides']['preview_mode_enabled'] == preview, f'wrong submit command for {filename}')
    response = wait(ui.app, f'submit response for {filename}', lambda: next((
        msg for msg in messages()[index:] if msg['kind'] == 'result'
        and msg['name'] == 'job.submit' and msg['id'] == request['id']), None))
    require(response['ok'], f'submit refused for {filename}: {response}')
    wait(ui.app, 'submitted selection cleared', lambda: not ui.find(
        lambda node: node.get_name() == CATALOG['run.region']))
    require(len(commands()) == 1, f'expected one submit command for {filename}')
    return response['data']['job']


def play(ui, label, path, *, scrub=False):
    since = len(LOG.read_text(encoding='utf-8'))
    ui.click(label)
    ui.log(r'playing ' + re.escape(path.name), since)
    ui.log(r'video first frame at ', since)
    # Library Play and Play preview both request autoplay. A decoder may
    # present its first frame before emitting the playing event.
    ui.log(r'video playing at ', since)
    if scrub:
        ui.click(CATALOG['player.pause'])
        ui.log(r'scrub strip: .* ready', since)
        ui.wire('catalog.strip', lambda data: data.get('ready') and data['path'] == str(path))
        slider = ui.named(CATALOG['player.position'], Atspi.Role.SLIDER)
        bounds = slider.get_extents(Atspi.CoordType.SCREEN)
        y = bounds.y + bounds.height // 2
        ui.pointer.move(bounds.x + bounds.width // 4, y)
        ui.pointer.button(True)
        try:
            ui.pointer.move(bounds.x + 3 * bounds.width // 4, y)
            wait(ui.app, 'the scrub thumb following the pointer', lambda:
                 ui.named(CATALOG["player.position"], Atspi.Role.SLIDER).get_current_value() > slider.get_maximum_value() / 2)
        finally:
            ui.pointer.button(False)
        ui.log(r'scrub: [1-9]\d* strip frame\(s\)', since)
        ui.log(r'scrub: release to exact frame', since)
    ui.click(CATALOG['nav.library'])


def rescan(ui):
    before = messages()
    since = len(before)
    ui.click(CATALOG['library.rescan'])
    request = wait(ui.app, 'rescan command', lambda: next((
        msg for msg in messages()[since:]
        if msg['kind'] == 'cmd' and msg['name'] == 'catalog.rescan'), None))
    scan_id = request['data'].get('scan_id')
    require(isinstance(scan_id, str) and re.fullmatch(r'[0-9a-f]{32}', scan_id),
            f'invalid rescan scan_id: {scan_id!r}')
    require(not any(msg['kind'] == 'cmd' and msg['name'] == 'catalog.rescan'
                    and msg['data'].get('scan_id') == scan_id for msg in before),
            f'reused rescan scan_id: {scan_id}')

    # The reader can record replies and events before the desktop records the send.
    # Correlate messages within the transcript entries added after the click boundary.
    response = wait(ui.app, f'rescan acknowledgement for {scan_id}', lambda: next((
        msg for msg in messages()[since:] if msg['kind'] == 'result'
        and msg['name'] == 'catalog.rescan' and msg['id'] == request['id']), None))
    require(response.get('ok') is True, f'rescan request failed: {response}')
    require(response['data'].get('scan_id') == scan_id and response['data'].get('accepted') is True,
            f'rescan request {scan_id} was not acknowledged as accepted: {response}')
    finished = wait(ui.app, f'rescan completion for {scan_id}', lambda: next((
        msg['data'] for msg in messages()[since:] if msg['kind'] == 'event'
        and msg['name'] == 'catalog.rescan_finished' and msg['data'].get('scan_id') == scan_id), None))
    require(finished.get('ok') is True, f'rescan did not succeed: {finished}')

    success = CATALOG['library.rescan.complete']
    wait(ui.app, f'visible rescan status {success!r}', lambda: ui.find(
        lambda node: node.get_role() == Atspi.Role.STATUS_BAR and any(
            part.get_name() == success or ('Text' in part.get_interfaces()
                                          and Atspi.Text.get_text(part, 0, -1) == success)
            for part in nodes(node))))


def exercise(ui, binary, child):
    cwd = Path.cwd()
    sources = {name: (cwd / 'input' / name).read_bytes() for name in ('full.mp4', 'waiting.mp4', 'slice.mp4')}
    watch = cwd / 'watch'
    watch.mkdir()
    ui.wire('catalog.list')
    for name in ('full.mp4', 'waiting.mp4'):
        ui.click(CATALOG['library.add_files'])
        ui.choose_path(CATALOG['library.files_dialog'], cwd / 'input' / name)
        ui.named(name, Atspi.Role.PUSH_BUTTON)
    ui.click(CATALOG['library.folders'])
    ui.click(CATALOG['library.add_folder'])
    ui.choose_path(CATALOG['library.folder_dialog'], watch)
    ui.wire('catalog.add_folder')
    ui.click(CATALOG['library.folders'])
    (cwd / 'input/slice.mp4').rename(watch / 'slice.mp4')
    rescan(ui)
    ui.named('slice.mp4', Atspi.Role.PUSH_BUTTON)
    check_thumbnail(ui, cwd / 'input/full.mp4')

    full = submit(ui, 'full.mp4')
    ui.state(full, 'running')
    wait(ui.app, 'full job to reach the gate', lambda: list(cwd.glob('entered-full.mp4-*')))
    waiting = submit(ui, 'waiting.mp4')
    preview = submit(ui, 'slice.mp4', preview=True)
    ui.click(CATALOG['queue.up_label'].format(name='slice.mp4'))
    ui.wire('job.list', lambda data: [row['job'] for row in data['jobs']] == [full, preview, waiting])
    ui.click(CATALOG['queue.pause'])
    ui.state(full, 'paused')
    index = len(messages())
    ui.click(CATALOG['queue.resume'])
    ui.state(full, 'running', index)
    wait(ui.app, 'full job to reach the gate after resume', lambda: len(list(cwd.glob('entered-full.mp4-*'))) == 2)

    # The native close guard must hide the first shell while the same engine
    # keeps working. A second invocation reopens that shell.
    ui.close()
    ui.click(CATALOG['run_close.background'])
    ui.log(r'window hidden; running in the background')
    require(ui.app.poll() is None and not child.exited(), 'background choice stopped the first shell or engine')
    (cwd / 'release-full.mp4').touch()
    ui.state(full, 'completed')
    ui.state(preview, 'running')
    second_instance(ui.app, binary, child)
    ui.named(CATALOG['queue.pause'])
    # The preview is now the first active row. The Cancel button
    # after it belongs to the only waiting job.
    ui.wire('job.list', lambda data: [row['job'] for row in data['jobs']
                                     if row['position'] is not None] == [preview, waiting])

    def cancel_buttons():
        found = []
        def collect(node):
            if node.get_name() == CATALOG['queue.cancel'] and node.get_role() == Atspi.Role.PUSH_BUTTON:
                found.append(node)
            return False
        ui.find(collect)
        return found if len(found) == 2 else None

    _, cancel = wait(ui.app, 'both active queue rows have a Cancel button', cancel_buttons)
    require(cancel.do_action(0), 'could not cancel the waiting job')
    ui.state(waiting, 'cancelled')
    (cwd / 'release-slice.mp4').touch()
    ui.state(preview, 'completed')
    for name in sources:
        path = (watch if name == 'slice.mp4' else cwd / 'input') / name
        require(path.read_bytes() == sources[name], f'source changed: {name}')

    def result(job):
        data = ui.wire('job.file', lambda data: data['job'] == job and data['state'] == 'processed', kind='event')
        path = Path(data['output']).resolve()
        require(path.is_relative_to(cwd / 'output') and path.stat().st_size > 0, 'missing real output in scratch')
        return path

    output, slice_output = result(full), result(preview)
    require(output != slice_output, 'full and preview outputs collided')
    for path, duration in ((output, 4), (slice_output, 20)):
        measured = float(subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
            '-of', 'default=nokey=1:noprint_wrappers=1', str(path),
        ], timeout=10))
        require(abs(measured - duration) < 0.15, f'expected {duration}s output, measured {measured}s')
    ui.wire('catalog.list', lambda data: {row['name']: row['status'] for row in data['items']}
            == {'full.mp4': 'done', 'waiting.mp4': 'new', 'slice.mp4': 'new'})
    ui.click('full.mp4')
    detail = ui.wire('catalog.get', lambda data: data['status'] == 'done' and data['output_files'])
    require(detail['output_files'][0]['path'] == str(output)
            and detail['censors'][0]['label'] == 'exposed_breast' and detail['history'],
            'full output details are incomplete')
    ui.click(CATALOG['library.save_as'])
    saved = cwd / 'copied.mp4'
    ui.choose_path(CATALOG['library.save_title'], saved, save=True)
    wait(ui.app, 'Save as to complete', lambda: saved.exists() and saved.read_bytes() == output.read_bytes())
    play(ui, CATALOG['library.play'], output, scrub=True)
    ui.click(CATALOG['library.close_details'])
    ui.click('3 finished jobs', None)
    play(ui, CATALOG['queue.play_label'].format(name=slice_output.name), slice_output)

    index = len(messages())
    ui.click(CATALOG['library.done_today'], None)
    ui.wire('catalog.list', lambda data: data['filter'] == {'done_today': True}, since=index, kind='cmd')
    ui.wire('catalog.list', lambda data: [row['name'] for row in data['items']] == ['full.mp4'], since=index)
    ui.click(CATALOG['library.done_today'], None)
    index = len(messages())
    ui.click(CATALOG['status.failed'], None)
    ui.wire('catalog.list', lambda data: data['filter'] == {'status': ['failed']}, since=index, kind='cmd')
    ui.wire('catalog.list', lambda data: data['total'] == 0, since=index)
    wait(ui.app, 'full result filtered out', lambda: not ui.find(
        lambda node: node.get_name() == 'full.mp4' and node.get_role() == Atspi.Role.PUSH_BUTTON))
    ui.click(CATALOG['status.failed'], None)

    def filter_position():
        descending = ui.named(CATALOG['library.descending']).get_extents(Atspi.CoordType.SCREEN)
        quick = ui.named(CATALOG['library.done_today']).get_extents(Atspi.CoordType.SCREEN)
        return descending.y - quick.y

    wide_position = filter_position()
    title = CATALOG['app.window_title']
    ui.pointer.resize(title, 720, 680)
    frame = wait(ui.app, 'narrow Library window', lambda: ui.find(
        lambda node: node.get_role() == Atspi.Role.FRAME
        and node.get_extents(Atspi.CoordType.SCREEN).width == 720))
    window = frame.get_extents(Atspi.CoordType.SCREEN)
    for key in ('library.add_files', 'library.rescan', 'library.folders', 'library.previews',
                'library.done_today', 'status.failed', 'library.descending'):
        bounds = ui.named(CATALOG[key]).get_extents(Atspi.CoordType.SCREEN)
        require(window.x <= bounds.x and bounds.x + bounds.width <= window.x + window.width,
                f'clipped Library control {key}')
    require(filter_position() > wide_position + 20, 'Library filters did not wrap at the narrow width')

    (watch / 'slice.mp4').rename(cwd / 'offline-slice.mp4')
    rescan(ui)
    index = len(messages())
    ui.click(CATALOG['library.previews'], None)
    ui.wire('catalog.list', lambda data: data['filter'] == {'previews': True}, since=index, kind='cmd')
    ui.wire('catalog.list', lambda data: len(data['items']) == 1
            and data['items'][0]['name'] == 'slice.mp4'
            and data['items'][0]['availability'] != 'present'
            and data['items'][0]['outputs'] == 0, since=index)
    ui.click(CATALOG['library.view_item_previews'].format(name='slice.mp4'))
    ui.wire('catalog.get', lambda data: data.get('preview_files')
            and data['preview_files'][0]['path'] == str(slice_output), since=index)
    wait(ui.app, 'preview-only result message', lambda: ui.find(
        lambda node: 'Text' in node.get_interfaces()
        and CATALOG['library.no_full_result'] in Atspi.Text.get_text(node, 0, -1)))
    preview_button = CATALOG['library.play_preview'].format(number=1)
    play(ui, preview_button, slice_output)
    ui.named(preview_button)
    ui.click(CATALOG['library.close_details'])
    ui.click(CATALOG['library.previews'], None)
    ui.pointer.resize(title, 1280, 800)
    ui.named('full.mp4')

    (cwd / 'release-full.mp4').unlink()
    held = submit(ui, 'full.mp4')
    ui.state(held, 'running')
    ui.named(CATALOG['queue.pause'])
    ui.close()
    ui.click(CATALOG['run_close.pause'])
    return held


def run(binary):
    command = [binary, '--locale', 'en-US', '--log-level', 'trace', '--log-file', str(LOG.resolve())]
    with ExitStack() as stack:
        pointer = Input()
        stack.callback(pointer.close)
        console = stack.enter_context(Path('console.log').open('wb'))
        for restored in (False, True):
            with ExitStack() as session:
                app = subprocess.Popen(command, stdout=console, stderr=subprocess.STDOUT)
                session.callback(app.wait, 5)
                session.callback(lambda: app.kill() if app.poll() is None else None)
                child = Child(app, None, session)
                ui = Desktop(app, pointer)
                if not restored:
                    held = exercise(ui, binary, child)
                else:
                    ui.wire('job.list', lambda data: any(
                        row['job'] == held and row['state'] == 'paused' and row.get('restored')
                        for row in data['jobs']), since=since)
                    ui.named(CATALOG['queue.resume'])
                    ui.close()
                require(app.wait(timeout=15) == 0, 'desktop did not close cleanly')
                require(child.exited(1000), 'engine survived window close')
                log = LOG.read_text(encoding='utf-8')
                require(f'engine process {child.pid} exited (code Some(0), signal None)' in log,
                        'engine did not acknowledge a clean close')
                since = len(messages())


if __name__ == '__main__':
    run(sys.argv[1])
