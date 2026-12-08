//! The first run as the page drives it: whether this start needs setup,
//! the hardware probe for the package-set screen, running the setup steps
//! on a thread (progress as `setup-progress` events, the end as one
//! `setup-result` event), starting the engine once its Python is ready,
//! and finishing (the model and the what-to-hide answer recorded, the
//! download cache deleted).
//!
//! A developer's Python (`PYTHON_BIN`, or a `.venv` in the engine folder)
//! means no first run: the engine starts as it always has.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};

use crate::engine::{self, Engine, ErrorCode};
use crate::setup::{self, probe, state::State, Failure, Layout, Pins, Progress, Runner};
use crate::startup::Startup;

/// Byte progress is sent at most this often (the end always is).
const BYTES_EVERY: Duration = Duration::from_millis(250);

pub struct FirstRun {
    /// None with a developer's Python, or when the engine folder or the
    /// app's folders cannot be found.
    layout: Option<Layout>,
    pins: Result<Pins, Failure>,
    running: AtomicBool,
    stop: Arc<AtomicBool>,
    last_error: Mutex<Option<ErrorCode>>,
}

#[derive(Clone, Serialize)]
pub struct Status {
    /// This start shows the first-run screens.
    pub first_run: bool,
    /// The engine's Python is installed with the current pins.
    pub venv_ready: bool,
    pub running: bool,
    /// "cpu" or "gpu", once chosen.
    pub package_set: Option<String>,
    /// Set once the first run finished: model, hide answer, bytes freed.
    pub finished: Option<setup::state::Finished>,
    /// A first run finished here before (this one redoes steps after an
    /// update): reinstall only, never ask again or change the settings.
    pub completed_before: bool,
    /// Why the last run stopped, when it failed.
    pub error: Option<ErrorCode>,
    /// Where the app's log is, for the failure screen.
    pub log_folder: Option<String>,
}

#[derive(Serialize)]
pub struct ProbeResult {
    pub gpu: Option<probe::Gpu>,
    /// "gpu" when an NVIDIA GPU with a new enough driver is found.
    pub recommended: &'static str,
    pub packages: Value,
    pub free_bytes: Value,
    pub platform: String,
    pub platform_supported: bool,
}

impl FirstRun {
    /// Decides from the machine whether this start needs setup.
    pub fn new(engine_dir: Option<std::path::PathBuf>, installed: bool) -> FirstRun {
        let developer = !installed
            && engine_dir
                .as_deref()
                .and_then(engine::locate_python)
                .is_some();
        let layout = match (&engine_dir, developer) {
            (Some(dir), false) => Layout::for_app(dir.clone()),
            _ => None,
        };
        let pins = match &engine_dir {
            Some(dir) if layout.is_some() => Pins::load(dir),
            _ => Err(Failure::PinsInvalid),
        };
        if developer {
            log::info!("a developer Python is set; no first-run setup");
        } else if let Some(layout) = &layout {
            log::info!(
                "first-run folders: runtime {}, downloads {}",
                layout.runtime.display(),
                layout.cache.display()
            );
        }
        FirstRun {
            layout,
            pins,
            running: AtomicBool::new(false),
            stop: Arc::new(AtomicBool::new(false)),
            last_error: Mutex::new(None),
        }
    }

    /// The venv Python setup installs, for the engine's config.
    pub fn runtime_python(&self) -> Option<std::path::PathBuf> {
        self.layout.as_ref().map(Layout::venv_python)
    }

    fn state(&self) -> Option<State> {
        Some(State::load(&self.layout.as_ref()?.state_file()))
    }

    fn with_runner<T>(&self, set: &str, work: impl FnOnce(&Runner) -> T) -> Option<T> {
        let layout = self.layout.as_ref()?;
        let pins = self.pins.as_ref().ok()?;
        let platform = probe::platform_key();
        let stop = AtomicBool::new(false);
        let runner = Runner {
            layout,
            pins,
            set,
            platform: &platform,
            stop: &stop,
            progress: &|_| {},
        };
        Some(work(&runner))
    }

    fn package_set(&self) -> String {
        self.state()
            .and_then(|state| state.package_set)
            .unwrap_or_else(|| "cpu".to_owned())
    }

    pub fn venv_ready(&self) -> bool {
        self.with_runner(&self.package_set(), setup::venv_ready)
            .unwrap_or(false)
    }

    pub fn status(&self) -> Status {
        let state = self.state();
        let finished = state.as_ref().and_then(|state| state.finished.clone());
        let venv_ready = self.venv_ready();
        let completed_before = state.as_ref().is_some_and(|state| state.completed_before);
        Status {
            first_run: shows_first_run(self.layout.is_some(), venv_ready, finished.is_some()),
            venv_ready,
            running: self.running.load(Ordering::SeqCst),
            package_set: state.and_then(|state| state.package_set),
            finished,
            completed_before,
            error: self.last_error.lock().ok().and_then(|error| error.clone()),
            log_folder: crate::paths::log_dir().map(|dir| dir.display().to_string()),
        }
    }
}

/// The first-run screens show on an app install (setup folders found) until
/// its Python is ready with the current pins and a first run has finished.
pub fn shows_first_run(app_install: bool, venv_ready: bool, finished: bool) -> bool {
    app_install && !(venv_ready && finished)
}

/// The what-to-hide answers `setup_finish` records: the user chose, skipped,
/// or (a setup redone after an update) the settings were kept as they were.
pub fn is_hide_answer(hide: &str) -> bool {
    matches!(hide, "chosen" | "skipped" | "kept")
}

#[cfg(test)]
mod unit {
    use super::*;

    #[test]
    fn first_run_shows_until_ready_and_finished() {
        assert!(shows_first_run(true, false, false));
        assert!(
            shows_first_run(true, true, false),
            "model or hide answer left"
        );
        assert!(
            shows_first_run(true, false, true),
            "steps to redo after an update"
        );
        assert!(!shows_first_run(true, true, true));
        assert!(
            !shows_first_run(false, false, false),
            "a developer's Python"
        );
    }

    #[test]
    fn hide_answers_are_the_three_known_ones() {
        for answer in ["chosen", "skipped", "kept"] {
            assert!(is_hide_answer(answer), "{answer}");
        }
        for answer in ["", "Chosen", "none", "skip"] {
            assert!(!is_hide_answer(answer), "{answer}");
        }
    }
}

#[tauri::command]
pub fn setup_status(first_run: tauri::State<'_, FirstRun>) -> Status {
    first_run.status()
}

#[tauri::command]
pub async fn setup_probe(app: AppHandle) -> Result<ProbeResult, ErrorCode> {
    tauri::async_runtime::spawn_blocking(move || {
        let first_run = app.state::<FirstRun>();
        let platform = probe::platform_key();
        let gpu = probe::nvidia_gpu();
        let recommended = if gpu.as_ref().is_some_and(|gpu| gpu.supported) {
            "gpu"
        } else {
            "cpu"
        };
        let (packages, supported) = match &first_run.pins {
            Ok(pins) => (
                serde_json::to_value(&pins.packages).unwrap_or(Value::Null),
                pins.uv_file(&platform).is_ok(),
            ),
            Err(_) => (Value::Null, false),
        };
        let free = |path: Option<&std::path::Path>| path.and_then(probe::free_bytes);
        let layout = first_run.layout.as_ref();
        log::info!(
            "setup probe: {platform}, GPU {:?}, recommended {recommended}",
            gpu.as_ref().map(|gpu| (&gpu.name, &gpu.driver))
        );
        ProbeResult {
            gpu,
            recommended,
            packages,
            free_bytes: json!({
                "runtime": free(layout.map(|layout| layout.runtime.as_path())),
                "cache": free(layout.map(|layout| layout.cache.as_path())),
            }),
            platform,
            platform_supported: supported,
        }
    })
    .await
    .map_err(|_| {
        ErrorCode::new(
            "ui.setup.io_failed",
            json!({ "step": "probe", "os_error": "thread" }),
        )
    })
}

/// Starts the setup steps on a thread with the chosen package set. Returns
/// at once; the steps report as `setup-progress` and end with `setup-result`.
#[tauri::command]
pub fn setup_start(app: AppHandle, set: String) -> Result<(), ErrorCode> {
    if app.try_state::<crate::upgrade::Upgrade>().is_some() {
        return Err(ErrorCode::new("ui.setup.pins_invalid", json!({})));
    }
    let first_run = app.state::<FirstRun>();
    if set != "cpu" && set != "gpu" {
        return Err(ErrorCode::new("ui.setup.pins_invalid", json!({})));
    }
    if let Err(failure) = &first_run.pins {
        return Err(failure.to_code());
    }
    if first_run.layout.is_none() {
        return Err(ErrorCode::new("ui.setup.pins_invalid", json!({})));
    }
    if first_run.running.swap(true, Ordering::SeqCst) {
        log::info!("setup is already running");
        return Ok(());
    }
    first_run.stop.store(false, Ordering::SeqCst);
    if let Ok(mut error) = first_run.last_error.lock() {
        *error = None;
    }
    app.state::<Startup>().wait_for_setup();
    log::info!("first-run setup starting with the {set} package set");
    let app = app.clone();
    std::thread::spawn(move || run_setup(&app, &set));
    Ok(())
}

fn run_setup(app: &AppHandle, set: &str) {
    let first_run = app.state::<FirstRun>();
    let (Some(layout), Ok(pins)) = (first_run.layout.as_ref(), first_run.pins.as_ref()) else {
        return;
    };
    let platform = probe::platform_key();
    let last_bytes = Mutex::new(Instant::now() - BYTES_EVERY);
    let emit = |progress: &Progress| {
        match progress {
            Progress::Bytes { bytes, total, .. } if bytes < total => {
                let Ok(mut last) = last_bytes.lock() else {
                    return;
                };
                if last.elapsed() < BYTES_EVERY {
                    return;
                }
                *last = Instant::now();
            }
            Progress::Step {
                step,
                state: "done",
            } => {
                crate::mark(app, &format!("setup_{step}"));
            }
            _ => {}
        }
        if let Err(error) = app.emit("setup-progress", progress) {
            log::warn!("cannot send setup progress to the page: {error}");
        }
    };
    let runner = Runner {
        layout,
        pins,
        set,
        platform: &platform,
        stop: &first_run.stop,
        progress: &emit,
    };
    let started = Instant::now();
    let result = runner.run();
    first_run.running.store(false, Ordering::SeqCst);
    let payload = match &result {
        Ok(()) => {
            log::info!(
                "first-run setup: the engine's Python is ready after {:.1} s",
                started.elapsed().as_secs_f64()
            );
            app.state::<Engine>().start();
            json!({ "ok": true })
        }
        Err(Failure::Stopped) => {
            log::info!("first-run setup stopped on request");
            json!({ "ok": false, "stopped": true })
        }
        Err(failure) => {
            let code = failure.to_code();
            log::error!("first-run setup failed: {} {:?}", code.code, code.params);
            if let Ok(mut error) = first_run.last_error.lock() {
                *error = Some(code.clone());
            }
            json!({ "ok": false, "error": code })
        }
    };
    if let Err(error) = app.emit("setup-result", payload) {
        log::warn!("cannot send the setup result to the page: {error}");
    }
}

#[tauri::command]
pub fn setup_cancel(first_run: tauri::State<'_, FirstRun>) {
    log::info!("setup stop requested");
    first_run.stop.store(true, Ordering::SeqCst);
}

/// Ends the first run: the page has installed the model and has the
/// what-to-hide answer ("chosen" or "skipped"). Deletes the download cache
/// and returns the bytes freed.
#[tauri::command]
pub fn setup_finish(app: AppHandle, model: String, hide: String) -> Result<u64, ErrorCode> {
    if app.try_state::<crate::upgrade::Upgrade>().is_some() {
        return Err(ErrorCode::new("ui.setup.pins_invalid", json!({})));
    }
    if !is_hide_answer(&hide) {
        return Err(ErrorCode::new("ui.setup.pins_invalid", json!({})));
    }
    let first_run = app.state::<FirstRun>();
    let set = first_run.package_set();
    let freed = first_run
        .with_runner(&set, |runner| setup::finish(runner, &model, &hide))
        .unwrap_or(Err(Failure::PinsInvalid))
        .map_err(|failure| failure.to_code())?;
    crate::mark(&app, "setup_finished");
    Ok(freed)
}
