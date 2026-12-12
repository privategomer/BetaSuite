"""Run the built desktop against a synthetic clip in a fresh profile per case."""

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
UI = HERE.parents[1]
sys.path.insert(0, str(UI.parent))
from tools.release.installer_smoke import WINDOWS, profile_environment, require, tail
from tools.lib.ffmpeg_pin import load_pin
from media_fixture import prepare as prepare_media


def profile(root):
    env, _ = profile_environment(root)
    # Start the bus, accessibility driver, desktop and engine with the same
    # isolated profile. Inherited desktop sessions may already have an app.
    keep = {
        'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
        'PROGRAMDATA', 'PATH', 'APPDATA', 'LOCALAPPDATA', 'WEBVIEW2_USER_DATA_FOLDER',
        'HOME', 'GTK_MODULES', 'GDK_BACKEND', 'NO_AT_BRIDGE', 'LIBGL_ALWAYS_SOFTWARE',
        'XDG_RUNTIME_DIR', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
        'BETASUITE_INPUT_DIR', 'BETASUITE_OUTPUT_DIR',
    }
    env = {key: value for key, value in env.items() if key.upper() in keep}
    for folder in ('temp', 'media-cache', 'stub'):
        (root / folder).mkdir()
    for source in (HERE / 'betaengine.py', UI.parent / 'betautils_protocol.py'):
        shutil.copyfile(source, root / 'stub' / source.name)
    temp = str(root / 'temp')
    env.update(TEMP=temp, TMP=temp, TMPDIR=temp, HOME=str(root), PYTHONNOUSERSITE='1',
               PYTHONDONTWRITEBYTECODE='1', PYTHON_BIN=sys.executable,
               BETASUITE_ENGINE_DIR=str(root / 'stub'), BETASUITE_LOCAL_CONFIG='none',
               BETASUITE_CACHE_DIR=str(root / 'media-cache'))
    if WINDOWS:
        # Known Folder lookup can expand paths relative to USERPROFILE and
        # requires those directories to exist before WebView2 starts.
        local = root / 'AppData' / 'Local'
        roaming = root / 'AppData' / 'Roaming'
        for path in (local, roaming, root / 'Documents', Path(env['WEBVIEW2_USER_DATA_FOLDER'])):
            path.mkdir(parents=True)
        env['PATH'] += os.pathsep + str(Path(env['SYSTEMROOT']) / 'System32/WindowsPowerShell/v1.0')
        env.update(USERPROFILE=str(root), LOCALAPPDATA=str(local), APPDATA=str(roaming),
                   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=(
            '--force-renderer-accessibility '
            '--disable-background-networking --disable-component-update --disable-sync '
            '--no-proxy-server --host-resolver-rules="MAP * ~NOTFOUND"'))
    else:
        env.update(LANG='C.UTF-8', GIO_USE_VFS='local', GSETTINGS_BACKEND='memory')
    return env


def retain_failure(root, theme):
    # Save only this synthetic case's diagnostics, never the WebView profile.
    destination = UI / 'build' / 'desktop-failures' / root.name
    destination.mkdir(parents=True)
    for name in ('ui.log', 'console.log', 'engine-transcript.jsonl', 'engine.log'):
        source = root / name
        if source.is_file() and not source.is_symlink():
            shutil.copyfile(source, destination / name)
            print(f'{theme} {name}\n{tail(source)}', file=sys.stderr)
    print(f'Desktop failure diagnostics in {destination}', file=sys.stderr)


def run_driver(command, root, env):
    with subprocess.Popen(command, cwd=root, env=env, start_new_session=not WINDOWS) as proc:
        try:
            require(proc.wait(timeout=120) == 0, f'desktop driver exit code {proc.returncode}')
        finally:
            if WINDOWS and proc.poll() is None:
                # Closing the driver's job also terminates its descendants.
                proc.kill()
            elif not WINDOWS:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def remove_webview(folder):
    # WebView2 may still hold a file, remove it between scan and unlink,
    # or finish a write in a directory already scanned by rmtree.
    transient = (2, 3, 5, 32, 145)  # file/path gone, access denied, sharing violation, directory not empty
    deadline = time.monotonic() + 10
    while folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError as error:
            if getattr(error, 'winerror', None) not in transient or time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def run_case(app, ffmpeg, theme):
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='ui-case-') as folder:
        root = Path(folder).resolve()
        env = profile(root)
        if WINDOWS:
            require(shutil.which('powershell.exe', path=env['PATH']), 'Windows PowerShell is required for UI Automation')
            command = [sys.executable, str(HERE / 'driver.py'), str(app), theme]
        else:
            for tool in ('cc', 'Xvfb', 'xvfb-run', 'xauth', 'dbus-run-session', 'gst-inspect-1.0'):
                require(shutil.which(tool, path=env['PATH']), f'missing Linux prerequisite: {tool}')
            probe = subprocess.run(['/usr/bin/python3', '-c', "import gi; gi.require_version('Atspi', '2.0')"],
                                   env=env, timeout=10)
            require(probe.returncode == 0, 'AT-SPI needs python3-gi and gir1.2-atspi-2.0')
            for plugin in ('qtdemux', 'h264parse', 'avdec_h264'):
                result = subprocess.run(['gst-inspect-1.0', plugin], env=env, timeout=15,
                                        stdout=subprocess.DEVNULL)
                require(result.returncode == 0, f'missing GStreamer plugin: {plugin}')
            subprocess.run(['cc', HERE / 'close.c', '-lX11', '-o', root / 'close'],
                           env=env, check=True, timeout=15)
            driver = ['driver.py', str(app), theme]
            if theme in ('library', 'editing', 'media_feedback'):
                driver = [f'{theme}.py', str(app)]
                shutil.copyfile(HERE / 'pipeline_engine.py', root / 'stub' / 'betaengine.py')
                env.update(BETASUITE_TEST_REPO=str(UI.parent),
                           PATH=str(ffmpeg.parent) + os.pathsep + env['PATH'])
            if theme in ('models', 'first_run'):
                driver = [f'{theme}.py', str(app)]
                shutil.copyfile(HERE / 'models_engine.py', root / 'stub' / 'betaengine.py')
                shutil.copyfile(HERE / 'models_fixture.py', root / 'stub' / 'models_fixture.py')
                shutil.copyfile(HERE / 'media_fixture.py', root / 'stub' / 'media_fixture.py')
                env['BETASUITE_TEST_REPO'] = str(UI.parent)
            if theme == 'first_run':
                env['BETASUITE_TEST_PYTHON'] = env.pop('PYTHON_BIN')
                env['PATH'] = str(root / 'stub') + os.pathsep + env['PATH']
            if theme in ('editing', 'media_feedback', 'models', 'first_run'):
                env['BETASUITE_LOCAL_CONFIG'] = str(root / 'local.py')
            if theme in ('editing', 'media_feedback', 'first_run'):
                shutil.copytree(UI.parent / 'assets' / 'icons', root / 'stub' / 'assets' / 'icons')
            if theme == 'media_feedback':
                env['BETASUITE_TEST_MEDIA'] = '1'
                shutil.copyfile(HERE / 'media_fixture.py', root / 'stub' / 'media_fixture.py')
                prepare_media(root)
            command = ['xvfb-run', '-a', '-s', '-screen 0 1440x900x24 -nolisten tcp', 'dbus-run-session', '--',
                       '/usr/bin/python3', str(HERE / driver[0]), *driver[1:]]
        clips = [('sample.mp4', 320, 24, 24)]
        if theme == 'library':
            clips = [('full.mp4', 320, 12, 48), ('waiting.mp4', 160, 12, 12), ('slice.mp4', 192, 8, 176)]
        if theme in ('editing', 'models', 'first_run'):
            clips = []
        if theme == 'media_feedback':
            clips = [('motion.mp4', 192, 4, 96)]
        for name, width, rate, frames in clips:
            subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                            f'testsrc2=size={width}x{240 if name == "sample.mp4" else 144}:rate={rate}', '-frames:v', str(frames),
                            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', root / 'input' / name],
                           cwd=root, env=env, check=True, timeout=20)
        try:
            try:
                run_driver(command, root, env)
            finally:
                if WINDOWS:
                    remove_webview(Path(env['WEBVIEW2_USER_DATA_FOLDER']))
        except BaseException:
            retain_failure(root, theme)
            raise
    print(f'PASS {theme} desktop in {time.monotonic() - started:.2f} s', flush=True)


def main():
    started = time.monotonic()
    binary = 'betasuite.exe' if WINDOWS else 'betasuite'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, default=UI / 'src-tauri' / 'target' / 'release' / binary)
    parser.add_argument('--ffmpeg', type=Path, required=True, help='executable from tools/lib/ffmpeg_pin.py')
    args = parser.parse_args()
    for key, path in vars(args).items():
        require(path.is_file() and os.access(path, os.X_OK), f'--{key}={path}: expected an executable')
    pin = load_pin()
    build = 'win64' if WINDOWS else 'linux64'
    stamp = args.ffmpeg.parent.parent / 'version.txt'
    expected = f"{pin['version']} {build} {pin['builds'][build]['sha256']}"
    require(stamp.is_file() and stamp.read_text(encoding='utf-8').strip() == expected,
            f'--ffmpeg={args.ffmpeg}: use tools/lib/ffmpeg_pin.py with --build {build}')
    themes = ('dark',) if WINDOWS else ('dark', 'light', 'library', 'editing', 'media_feedback', 'models', 'first_run')
    for theme in themes:
        run_case(args.app.resolve(), args.ffmpeg.resolve(), theme)
    print(f'Desktop cases passed: {len(themes)} in {time.monotonic() - started:.2f} s')


if __name__ == '__main__':
    main()
