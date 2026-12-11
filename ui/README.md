# BetaSuite desktop app

The desktop UI: a Tauri 2 shell (Rust, `src-tauri/`) around a React and TypeScript page (`src/`). Not shipped yet. These notes are for building and running it from source.

## Prerequisites

- Node 22.13 or later with npm. The Tauri CLI comes with the npm packages.
- Python 3.12 or later for building Help. The build uses `PYTHON_BIN` if set, `python` on Windows, and `python3` elsewhere.
- Rust 1.94 or later. `src-tauri/rust-toolchain.toml` pins the version CI uses; rustup installs it on its own, and a distro toolchain of the same version works too. `clippy` and `rustfmt` for the checks.
- Linux: the WebKitGTK 4.1 and GTK 3 development packages (`libwebkit2gtk-4.1-dev libgtk-3-dev librsvg2-dev libxdo-dev libssl-dev` on Ubuntu), plus GStreamer with an H.264 decoder (`gstreamer1.0-plugins-bad` for hardware decoding, `gstreamer1.0-libav` for software) to play video, and `libayatana-appindicator3-1` for the tray icon while a job runs in the background (without it the app keeps its window open during a job).
- Windows: the WebView2 runtime (part of Windows 11) and, to build, the MSVC toolchain.

## Build and run

```
cd ui
npm ci
npm run app:build      # release binary in src-tauri/target/release/
npm run app:dev        # debug build, started at once
```

App options go after three `--` in dev (npm, the Tauri CLI and cargo each take one): `npm run app:dev -- -- -- --log-level debug`.

There is no development server. Both commands build the page into `dist/` first, and the app always loads it through its own scheme, so no port is ever opened and video behaves the same in debug and release builds.

The frontend build checks `docs/settings/` and packs the English docs, any translations, and the illustrations into the desktop app. After editing the settings registry or its examples, run `tools/maintenance/generate_settings_reference.py` from the repository root to refresh the checked-in pages. To add a translation, mirror the repository-relative page path under `i18n/<locale>/help/`. Pages without a translation open in English.

Run `npm run help:check` to check tracked Markdown links, heading fragments, image descriptions and the generated Help bundle. CI skips external URLs. Keep editable diagram SVGs in the repository. Put raster diagrams in `docs/images/diagrams/` with a sibling SVG or Mermaid source of the same base name.

## Native packages

After `npm ci` in `ui/`, run `python tools/release/native_packages.py` from the repository root with Python and Git on PATH. An x64 Windows build uses the MSVC toolchain and produces the per-user NSIS installer. An x64 Linux build produces the DEB and RPM and requires the AppIndicator development files (`libayatana-appindicator3-dev` on Ubuntu, `libayatana-appindicator-gtk3-devel` on Fedora). The bundles are under `ui/src-tauri/target/<target>/release/bundle/`, or the equivalent directory under `CARGO_TARGET_DIR`. The build log is in `build/native-packages/build.log`.

The builder stages the engine from the checkout's tracked runtime files, reads `VERSION`, and checks the ffmpeg archive against the platform SHA-256. To use a previously downloaded archive, pass `--ffmpeg-archive PATH`. The first run uses the packaged setup pins and requirements to provision Python, packages and models in the usual app data folders. The desktop entry and the NSIS shortcuts start the same app as the development build. Linux installs the engine under `/usr/lib/betasuite/engine`. Windows installs it in the `engine` folder beside the app executable.

The engine folder carries BetaSuite's license and notices and the desktop dependency license texts. Its `ffmpeg/` folder carries the upstream GPL text and `SOURCE.txt` with the exact binary archive, SHA-256, FFmpeg revision and build recipe revision. Before publishing installers, verify availability of the complete corresponding source for the statically linked FFmpeg build, including the exact linked dependency revisions.

### Installer CI

The installers workflow runs on PRs that affect the package, manual dispatch and app version tags. It builds one bundle per target using `native_packages.py --bundle`. It passes the package and its SHA-256 through runner-local storage. CI does not upload the installers. Complete corresponding source for the statically linked FFmpeg dependencies is still unverified.

Ubuntu and Fedora install into fresh distro containers using APT and DNF. Fedora uses rootless Podman for GTK's nested image-loader sandbox. The RPM requires the OpenH264 GStreamer plugin explicitly because DNF can satisfy the generic decoder capability on a machine without a usable hardware decoder. The Windows Server x64 runner removes the build checkout before running the exact NSIS installer and checks the per-user installation record. The Windows install shares the runner OS image with the build, with a fresh application and WebView2 profile for smoke testing.

The installed desktop provisions the CPU runtime and models through first run, relaunches, renders a synthetic clip, and checks H.264 playback of the input and output. The driver checks both process exits and the engine shutdown reply and reports the stage and bounded log tails on failure. The virtual displays and silent NSIS run cover repeatable install checks. The clean-system VM walk covers Wayland, Windows client behavior, and visible installer prompts.

### Clean-system checks for the packaging CI and VM walk

- On a clean Ubuntu or Kubuntu amd64 desktop, install the DEB with APT. On a clean Fedora x86_64 desktop, install the RPM with DNF. Record the package-manager dependency resolution from the default repositories, including the H.264 decoder, and launch from the app menu. Check the desktop and taskbar icon on Wayland, play both a synthetic H.264 input and the tiny job's H.264 output, and record the first-frame and shutdown results
- On clean Windows 10 and 11 x64 with default Defender settings, record the NSIS and WebView2 install, SmartScreen publisher prompt, install and Start Menu icons, and first-run success. Note Defender results for the installer, installed shell, uv, Python, ffmpeg and ffprobe. Verify normal shutdown without the watchdog. Compare the installer scan with the existing VirusTotal baseline
- On every platform, use an empty scratch profile and test media. Record the installed package version, engine hello, setup result, bundled ffmpeg and ffprobe versions, and the tiny job's result. Check that first-run writes stay in the profile and repeat launch without setup. Capture package metadata, logs and the relevant screenshots as clean-system evidence

## Checks

```
npm run check                                                    # lint, types, catalogs, settings, contrast and Help
cd src-tauri && cargo fmt --check && cargo clippy --all-targets -- -D warnings
```

CI runs the same, and builds a Windows release binary kept as an artifact for a week.

## The engine

The shell starts the engine as a child process, `python betaengine.py serve`, and speaks the protocol in `protocol/README.md` with it (`src-tauri/src/engine.rs`). It looks for the engine in `BETASUITE_ENGINE_DIR` when set, then in the app's installed resources, then beside the executable or in one of its parent folders. Python is `PYTHON_BIN` when set, else the engine folder's `.venv` for development, else the one first-run setup installed. Serve mode needs only the standard library. The engine inherits the app's environment, `BETASUITE_DATA_ROOT` included, and the package prepends its own ffmpeg directory to the engine process's PATH.

Closing the window closes it at once; the app then sends the engine `shutdown`, waits up to 5 s, kills the engine if it is still running, then exits. Exit codes: 0 after a normal close, 1 when the app failed to start, 2 when the window's event loop had not finished 3 s after the close and the process was ended (logged as a warning). If the engine ends on its own, the page is told (`exited`, with the exit code or signal) and can restart it. Every message to and from the engine is recorded in `engine-transcript.jsonl` beside the log (the previous run's copy is kept as `.1`), and the engine's stderr goes into the log at debug.

`cargo test` (in `src-tauri/`) runs the supervisor against the real engine and a fake one: handshake, concurrent requests, rejected lines, the line limit, a stderr flood, kills, shutdown, a stuck engine, a missing engine or Python, and restart.

### First-run setup

Without a developer's Python, the first start sets the engine up itself (`src-tauri/src/setup/`), one resumable step at a time, from the pins in `assets/setup/runtime.json`: a pinned uv (downloaded with resume and checked against its SHA-256), the pinned CPython 3.12 through uv, a venv, and the CPU or GPU requirement file (`nvidia-smi` suggests which). Everything goes to `runtime/` in the app's data folder; downloads go to `setup-downloads` in the cache folder, which is deleted once the model is installed and the first run is finished. uv runs with its cache, Python folder and settings confined there, without `~/.local/bin` shims or Windows registry entries, and ends with the app (a parent-death signal on Linux, a kill-on-close job object on Windows), so a closed or killed app never leaves a uv working in the folder the next start continues in. `setup-state.json` in `runtime/` records each step's fingerprint, so a start after a kill or a lost connection continues at the first step not done, and a changed requirement file reruns only the package step.

`cargo test` runs the steps against a local HTTP server and a fake uv in scratch folders: a kill and a lost or reset connection in the middle of the download, a kill during each uv step, tampered and oversized files, the cache kept until the first run finishes, and a second run that changes nothing.

### Running a CI build on Windows

1. Download `betasuite-windows` from the pull request's checks (Actions run, Artifacts) and the branch's source as a zip.
2. Unzip the source, and in that folder run `py -3.12 -m venv .venv` (no packages needed).
3. Put `betasuite.exe` in that folder and start it.

## Text and the message catalog

Every string the app shows comes from the catalogs in the repository's `i18n/<locale>/` folders: flat JSON files of dotted keys to ICU MessageFormat messages, shared with the engine's settings registry. `ui.json` holds the app's own text and `errors.json` the wording for every error code the engine or the shell can send; the engine and shell send codes and parameters, never sentences. In code, `t('key', values)` or `<Msg id="key" values={...} />`; keys built at run time go through `msgKey('prefix.', part)`.

`npm run catalog:check` enforces this (the rules are listed at the top of `scripts/check-catalog.mjs`): no user-visible text in the source, every key used exists with matching values, every error code has a message, catalogs parse, CSS uses logical properties. A line that must hold text anyway takes `// catalog-ignore: <reason>`. `--locale qps-ploc` starts the pseudo-locale: accented, padded text that shows any string that skipped the catalog and any layout that cannot take longer translations.

## Options

```
betasuite [--log-level LEVEL] [--console-level LEVEL] [--log-file PATH] [--locale TAG]
          [--theme light|dark] [--open VIDEO] [--measure-startup FILE]
```

LEVEL is `trace`, `debug`, `info`, `warn` or `error`; both default to `info`. `--locale` picks the UI language (default: the system's; `qps-ploc` for the pseudo-locale). `--theme` forces the light or dark theme (default: follow the system). `--open` plays a video at once, muted. `--measure-startup` writes the wall-clock times of startup steps (process start, page script, window shown, engine ready, first video frame with `--open`) to FILE as JSON, then closes the app.

## Look and video

Light and dark themes follow the system (`src/theme/tokens.css`). Status colors come from the Okabe-Ito palette and each state also has its own icon shape and words. `npm run contrast:check` checks the theme's text and icon colors against WCAG AA in both themes. Layout uses logical CSS properties, so a right-to-left language mirrors it.

"Open video…" opens a native file dialog from the shell, which then allows that one file and no other. On Linux the video plays from a `file://` URL, since WebKitGTK cannot play the asset protocol; on Windows it uses the asset protocol. Linux needs a GStreamer H.264 decoder (see Prerequisites). Unknown options are logged and ignored.

## Logs

`logs/ui.log` in the app's state folder: `$XDG_STATE_HOME/betasuite` (by default `~/.local/state/betasuite`) on Linux, `%LOCALAPPDATA%\BetaSuite\state` on Windows. A log over 10 MiB moves to `ui.log.1` when the app starts. Page records carry the target `page`; the shell's own carry the module name. Other crates are logged at warn and above unless the level is trace.
