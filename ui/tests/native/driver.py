"""One isolated native session. desktop.py supplies the profile and display."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from tools.release import installer_smoke as smoke
from tools.release.installer_smoke import WINDOWS, require

if WINDOWS:
    from win32 import close_window, contain_driver

LOG = Path('ui.log')
CATALOG = json.loads((HERE.parents[2] / 'i18n/en-US/ui.json').read_text(encoding='utf-8'))


def wait(app, description, probe, seconds=20):
    deadline = time.monotonic() + seconds
    while app.poll() is None and time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError(f'waiting for {description} failed, app exit={app.poll()}')


def windows_automation(app, stack):
    # Reuse one provider across the engine restart to avoid a second cold start.
    command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', HERE / 'visible.ps1',
               str(app.pid), CATALOG['status.engine.ready'], CATALOG['status.engine.exited'],
               CATALOG['status.engine.restart']]
    helper = stack.enter_context(subprocess.Popen(command, stdin=subprocess.PIPE, text=True))
    stack.callback(helper.kill)
    return helper


def visible_linux(app, label):
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi, GLib

    def find(node):
        if node is None:
            return False
        if node.get_name() == label and node.get_state_set().contains(Atspi.StateType.SHOWING):
            return True
        return any(find(node.get_child_at_index(i)) for i in range(node.get_child_count()))

    def probe():
        desktop = Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            try:
                window = desktop.get_child_at_index(i)
                if window and window.get_process_id() == app.pid and find(window):
                    return True
            except GLib.Error:
                # WebKit may replace a node between the state and text reads.
                continue
        return False

    Atspi.set_timeout(2000, 2000)
    wait(app, f'visible {label!r}', probe)


def case_log(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except FileNotFoundError:
        return ''


class Child:
    """Hold a stable OS reference across the crash and PID reuse."""

    def __init__(self, app, previous, stack):
        def started():
            # The real engine's first settings responses can push its launch
            # line out of the last 12 KiB before the driver gets scheduled.
            log = case_log(LOG)
            for marker in Path('stub').glob(f'child-{app.pid}-*'):
                pid = int(marker.name.split('-')[-1])
                if pid != previous and f'engine process {pid} started' in log:
                    return pid
            return None

        self.pid = wait(app, 'a fresh owned child', started)
        if WINDOWS:
            import _winapi
            process_terminate = 0x0001
            self.handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | process_terminate, False, self.pid)
            stack.callback(_winapi.CloseHandle, self.handle)
        else:
            self.handle = os.pidfd_open(self.pid)
            stack.callback(os.close, self.handle)
            require(os.getpgid(self.pid) == os.getpgrp(), 'engine outside the test session')
        stack.callback(self.cleanup)

    def exited(self, timeout_ms=0):
        if WINDOWS:
            import _winapi
            return _winapi.WaitForSingleObject(self.handle, timeout_ms) == _winapi.WAIT_OBJECT_0
        return bool(select.select([self.handle], [], [], timeout_ms / 1000)[0])

    def kill(self):
        if WINDOWS:
            import _winapi
            _winapi.TerminateProcess(self.handle, 1)
        else:
            signal.pidfd_send_signal(self.handle, signal.SIGKILL)

    def cleanup(self):
        if not self.exited():
            self.kill()
            require(self.exited(5000), 'child did not exit during cleanup')


def ready(app, child):
    version = f'stub-{child.pid}'
    wait(app, 'the handshake', lambda: f'engine {version} ready in ' in smoke.tail(LOG))
    # The page reads the icon settings once per ready PID. Wait until
    # React has processed that status before querying the accessibility tree.
    wait(app, 'the page to observe the ready PID', Path(f'stub/ready-{child.pid}').exists)
    if not WINDOWS:
        # WebKitGTK can flatten the text inside the status bar.
        visible_linux(app, CATALOG['status.strip_label'])
    return CATALOG['status.engine.version'].format(version=version)


def check_helper(helper):
    require(helper.poll() is None, f'Windows UI Automation exited early with code {helper.returncode}')


def verify_logs(theme, first, second):
    log = LOG.read_text(encoding='utf-8')
    for message in (f'UI locale en-US, theme {theme}', 'ignoring unknown argument',
                    f'engine process {first.pid} ended unexpectedly', 'restart requested from the status strip',
                    'window closed; shutting the engine down', 'the engine accepted shutdown',
                    f'engine process {second.pid} exited (code Some(0), signal None)', 'exiting with code 0'):
        require(message in log, f'missing log record: {message}')
    require('event loop did not exit' not in log, 'exit watchdog intervened')
    require(len(list(Path('stub').glob('child-*'))) == 2, 'unexpected engine launch count')
    require(first.exited() and second.exited(), 'a supervised child survived close')

    def levels(text):
        return set(re.findall(r'\[(TRACE|DEBUG|INFO|WARN|ERROR) *\]', text))

    expected = {'INFO', 'WARN', 'ERROR'}
    if theme == 'dark':
        expected.update(('TRACE', 'DEBUG'))
    require(levels(log) == expected, f'{theme} file levels: {levels(log)}')
    if not WINDOWS:
        console = Path('console.log').read_text(encoding='utf-8', errors='replace')
        require(levels(console) == {'ERROR'}, f'console levels: {levels(console)}')


def second_instance(app, binary, child):
    before = set(Path('stub').glob('child-*'))
    since = len(case_log(LOG))
    second_log = Path('second.log')
    result = subprocess.run([binary, '--log-file', str(second_log.resolve())],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=15)
    require(result.returncode == 0, f'second shell exit code {result.returncode}')
    wait(app, 'first shell to receive the second invocation',
         lambda: 'a second start (' in case_log(LOG)[since:])
    require(app.poll() is None and not child.exited(), 'second launch stopped the first shell or engine')
    require(set(Path('stub').glob('child-*')) == before, 'second shell started another engine')
    require('starting the engine:' not in case_log(second_log), 'second shell reached engine startup')


@contextmanager
def timed_phase(theme, phase):
    started = time.monotonic()
    try:
        yield
    finally:
        print(f'{theme} {phase} elapsed {time.monotonic() - started:.2f} s', flush=True)


def exercise(app, theme, binary):
    # Unwind child handles before the helper even though it now starts later.
    with ExitStack() as automation, ExitStack() as stack:
        with timed_phase(theme, 'initial engine startup'):
            try:
                first = Child(app, None, stack)
            except RuntimeError:
                if WINDOWS:
                    marker = any(Path('stub').glob(f'child-{app.pid}-*'))
                    try:
                        populated = any(Path(os.environ['WEBVIEW2_USER_DATA_FOLDER']).iterdir())
                    except (KeyError, OSError):
                        populated = 'unknown'
                    print(f'WebView folder nonempty={populated}, owned engine marker={marker}', flush=True)
                raise
            version = ready(app, first)
        if WINDOWS:
            with timed_phase(theme, 'Windows UI Automation first version'):
                helper = windows_automation(app, automation)
                helper.stdin.write(version + '\n')
                helper.stdin.flush()

                def visible():
                    check_helper(helper)
                    return Path('ready-visible').exists()

                wait(app, 'Windows UI Automation to confirm the first version', visible, seconds=60)
        # Only requestVideoFrameCallback produces this mark. Loading metadata
        # or opening the synthetic file alone must never satisfy playback.
        wait(app, 'a presented video frame', lambda: 'first_frame at ' in smoke.tail(LOG))
        if theme == 'dark':
            second_instance(app, binary, first)
        require(not first.exited(), 'first child died before the forced crash')
        first.kill()
        wait(app, 'the killed child to exit', first.exited)
        if not WINDOWS:
            smoke.click_linux(app, CATALOG['status.engine.restart'], 20, radio=False)
        second = Child(app, first.pid, stack)
        version = ready(app, second)
        if WINDOWS:
            check_helper(helper)
            helper.communicate(version + '\n', timeout=30)
            require(helper.returncode == 0, f'Windows UI Automation exit code {helper.returncode}')
            require(app.poll() is None, 'app exited before native close')
            close_window(app.pid, int(Path('window-handle').read_text(encoding='ascii')))
        else:
            subprocess.run(['./close', str(app.pid)], check=True, timeout=5)
        require(app.wait(timeout=15) == 0, f'desktop exit code {app.returncode}')
        verify_logs(theme, first, second)


def main(binary, theme):
    if WINDOWS:
        contain_driver()
    command = [binary, '--locale', 'en-US', '--theme', theme, '--open',
               str(Path('input/sample.mp4').resolve()), '--log-file', str(LOG.resolve()),
               '--console-level', 'error', '--unknown-option']
    if theme == 'dark':
        command.extend(['--log-level', 'trace'])
    with Path('console.log').open('wb') as console, subprocess.Popen(
            command, stdout=console, stderr=subprocess.STDOUT) as app:
        try:
            exercise(app, theme, binary)
        except BaseException:
            if app.poll() is None:
                app.kill()
            raise


if __name__ == '__main__':
    main(*sys.argv[1:])
