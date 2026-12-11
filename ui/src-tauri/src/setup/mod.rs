//! First-run setup: provisions the engine's Python before any Python
//! exists on the machine. The pins are data (`assets/setup/runtime.json`
//! in the engine folder); the steps, in order:
//!
//! | step       | work                                                         |
//! |------------|--------------------------------------------------------------|
//! | `uv`       | download the pinned uv archive (resumable, SHA-256 checked), extract it |
//! | `python`   | `uv python install` the pinned CPython into the runtime folder |
//! | `venv`     | `uv venv` from that Python                                   |
//! | `packages` | `uv pip install -r` the CPU or GPU requirement file, then import-check them |
//!
//! Each step is skipped while the state file says it is done with the
//! current fingerprint and its result is still there, so a run after a
//! kill or a lost network starts at the first step not done, and a run
//! after success does nothing. The model and the what-to-hide choice come
//! next, through the engine; [`finish`] then deletes the download cache.
//!
//! Everything is written under the [`Layout`]: the runtime folder (in the
//! app's data folder) and the download cache (`setup-downloads` in the
//! cache folder, where the Storage view lists it). uv is told so through
//! its environment and never touches its own shared folders, `~/.local/bin`
//! or the Windows registry.
//!
//! Failures are codes (`ui.setup.*`) with parameters, never sentences.

pub mod download;
pub mod probe;
pub mod state;

#[cfg(all(test, unix))]
mod tests;

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs;
use std::io::{self, BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::engine::ErrorCode;
use download::{DownloadError, Remote};
use state::{Finished, State};

pub const STEPS: [&str; 4] = ["uv", "python", "venv", "packages"];

/// The download cache's folder name in the cache folder (betautils_storage
/// `DOWNLOAD_CACHE`).
pub const CACHE_NAME: &str = "setup-downloads";

/// Where the pins live inside the engine folder.
pub const PINS_PATH: &[&str] = &["assets", "setup", "runtime.json"];

/// How often a running uv is checked for a stop request and its cache
/// measured for progress.
const POLL: Duration = Duration::from_millis(250);
const MEASURE_EVERY: Duration = Duration::from_secs(1);

/// Lines of a failed uv's stderr kept for the log.
const STDERR_TAIL: usize = 40;

// ---------------------------------------------------------------------------
// Pins
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Deserialize)]
pub struct FilePin {
    pub name: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct UvPin {
    pub version: String,
    pub files: BTreeMap<String, FilePin>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct PythonPin {
    pub version: String,
    /// What uv is asked for: `cpython-<version>`.
    pub request: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct PackagePin {
    pub requirements: String,
    pub download_bytes: u64,
    pub disk_bytes: u64,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Pins {
    pub format: u32,
    pub uv: UvPin,
    pub python: PythonPin,
    pub packages: BTreeMap<String, PackagePin>,
}

impl Pins {
    pub fn load(engine_dir: &Path) -> Result<Pins, Failure> {
        let mut path = engine_dir.to_path_buf();
        path.extend(PINS_PATH);
        let text = fs::read_to_string(&path).map_err(|error| {
            log::error!("cannot read {}: {error}", path.display());
            Failure::PinsInvalid
        })?;
        let pins: Pins = serde_json::from_str(&text).map_err(|error| {
            log::error!("{} is not valid: {error}", path.display());
            Failure::PinsInvalid
        })?;
        if pins.format != 1 || !pins.packages.contains_key("cpu") {
            log::error!("{} has an unknown format or no cpu set", path.display());
            return Err(Failure::PinsInvalid);
        }
        Ok(pins)
    }

    /// The uv archive for `platform`, or the failure that says it has none.
    pub fn uv_file(&self, platform: &str) -> Result<&FilePin, Failure> {
        self.uv
            .files
            .get(platform)
            .ok_or_else(|| Failure::Unsupported {
                platform: platform.to_owned(),
            })
    }
}

// ---------------------------------------------------------------------------
// Layout
// ---------------------------------------------------------------------------

/// The folders setup writes to, and the engine folder it reads.
#[derive(Clone, Debug)]
pub struct Layout {
    /// `<data>/runtime`: uv, Python, the venv and the state file.
    pub runtime: PathBuf,
    /// `<cache>/setup-downloads`: the uv archive and uv's own cache.
    pub cache: PathBuf,
    /// The folder holding betaengine.py and the requirement files.
    pub engine: PathBuf,
}

impl Layout {
    /// The layout under the app's own data and cache folders.
    pub fn for_app(engine: PathBuf) -> Option<Layout> {
        let runtime = crate::paths::data_dir()?.join("runtime");
        let cache = crate::paths::cache_dir()?.join(CACHE_NAME);
        Layout::new(runtime, cache, engine).ok()
    }

    /// Refuses a layout whose folders are relative, overlap the engine
    /// folder (where a developer's own `.venv` lives), or whose cache is
    /// not a `setup-downloads` folder, since [`finish`] deletes it whole.
    pub fn new(runtime: PathBuf, cache: PathBuf, engine: PathBuf) -> Result<Layout, String> {
        for (name, path) in [
            ("runtime", &runtime),
            ("cache", &cache),
            ("engine", &engine),
        ] {
            if !path.is_absolute() {
                return Err(format!(
                    "the {name} folder {} is not absolute",
                    path.display()
                ));
            }
        }
        for (name, path) in [("runtime", &runtime), ("cache", &cache)] {
            if path.starts_with(&engine) || engine.starts_with(path) {
                return Err(format!(
                    "the {name} folder {} overlaps the engine folder {}",
                    path.display(),
                    engine.display()
                ));
            }
        }
        if runtime.starts_with(&cache) || cache.starts_with(&runtime) {
            return Err("the runtime and cache folders overlap".to_owned());
        }
        if cache.file_name().is_none_or(|name| name != CACHE_NAME) {
            return Err(format!(
                "the cache folder {} is not {CACHE_NAME}",
                cache.display()
            ));
        }
        Ok(Layout {
            runtime,
            cache,
            engine,
        })
    }

    pub fn state_file(&self) -> PathBuf {
        self.runtime.join("setup-state.json")
    }

    pub fn uv_exe(&self) -> PathBuf {
        self.runtime.join("uv").join(exe_name("uv"))
    }

    pub fn python_dir(&self) -> PathBuf {
        self.runtime.join("python")
    }

    pub fn venv(&self) -> PathBuf {
        self.runtime.join("venv")
    }

    pub fn venv_python(&self) -> PathBuf {
        venv_python(&self.venv())
    }

    pub fn uv_cache(&self) -> PathBuf {
        self.cache.join("uv")
    }

    pub fn archives(&self) -> PathBuf {
        self.cache.join("archives")
    }

    /// Deletes `path`, which must be inside the runtime or cache folder.
    fn remove(&self, path: &Path) -> io::Result<()> {
        if !(path.starts_with(&self.runtime) || path.starts_with(&self.cache)) {
            return Err(io::Error::other(format!(
                "refusing to delete {} outside the setup folders",
                path.display()
            )));
        }
        match fs::remove_dir_all(path) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
            Err(error) if error.kind() == io::ErrorKind::NotADirectory => fs::remove_file(path),
            other => other,
        }
    }
}

fn exe_name(name: &str) -> String {
    if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_owned()
    }
}

pub fn venv_python(venv: &Path) -> PathBuf {
    if cfg!(windows) {
        venv.join("Scripts").join("python.exe")
    } else {
        venv.join("bin").join("python")
    }
}

// ---------------------------------------------------------------------------
// Failures and progress
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq)]
pub enum Failure {
    /// network, http or not_a_file
    Download {
        step: String,
        reason: &'static str,
    },
    HashMismatch {
        step: String,
    },
    DiskFull {
        free_bytes: u64,
        needed_bytes: u64,
    },
    /// uv (or the import check) failed; `exit_code` is None when a signal ended it.
    Tool {
        step: String,
        exit_code: Option<i32>,
    },
    Extract {
        step: String,
    },
    Unsupported {
        platform: String,
    },
    /// A folder or file could not be written.
    Io {
        step: String,
        os_error: String,
    },
    PinsInvalid,
    /// The caller asked to stop; not shown as a failure.
    Stopped,
}

impl Failure {
    pub fn to_code(&self) -> ErrorCode {
        match self {
            Failure::Download { step, reason } => ErrorCode::new(
                "ui.setup.download_failed",
                json!({ "step": step, "reason": reason }),
            ),
            Failure::HashMismatch { step } => {
                ErrorCode::new("ui.setup.hash_mismatch", json!({ "step": step }))
            }
            Failure::DiskFull {
                free_bytes,
                needed_bytes,
            } => ErrorCode::new(
                "ui.setup.disk_full",
                json!({
                    "free_bytes": free_bytes,
                    "needed_bytes": needed_bytes,
                    // Rounded to a tenth for the message; the bytes stay exact.
                    "free_gb": gigabytes(*free_bytes),
                    "needed_gb": gigabytes(*needed_bytes),
                }),
            ),
            Failure::Tool { step, exit_code } => ErrorCode::new(
                "ui.setup.tool_failed",
                json!({ "step": step, "exit_code": exit_code.map_or(Value::Null, Value::from) }),
            ),
            Failure::Extract { step } => {
                ErrorCode::new("ui.setup.extract_failed", json!({ "step": step }))
            }
            Failure::Unsupported { platform } => ErrorCode::new(
                "ui.setup.unsupported_platform",
                json!({ "platform": platform }),
            ),
            Failure::Io { step, os_error } => ErrorCode::new(
                "ui.setup.io_failed",
                json!({ "step": step, "os_error": os_error }),
            ),
            Failure::PinsInvalid => ErrorCode::new("ui.setup.pins_invalid", json!({})),
            Failure::Stopped => ErrorCode::new("ui.setup.stopped", json!({})),
        }
    }

    fn io(step: &str, error: &io::Error) -> Failure {
        log::error!("setup step {step}: {error}");
        Failure::Io {
            step: step.to_owned(),
            os_error: error.kind().to_string(),
        }
    }

    fn from_download(step: &str, error: DownloadError) -> Failure {
        let step = step.to_owned();
        match error {
            DownloadError::Network => Failure::Download {
                step,
                reason: "network",
            },
            DownloadError::Http => Failure::Download {
                step,
                reason: "http",
            },
            DownloadError::NotAFile => Failure::Download {
                step,
                reason: "not_a_file",
            },
            DownloadError::HashMismatch => Failure::HashMismatch { step },
            DownloadError::Stopped => Failure::Stopped,
            DownloadError::Io(error) => Failure::io(&step, &error),
        }
    }
}

/// Bytes as gigabytes (10^9), rounded up to a tenth.
fn gigabytes(bytes: u64) -> f64 {
    (bytes as f64 / 100_000_000.0).ceil() / 10.0
}

/// What the page is told while setup runs.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Progress {
    /// A step began (`running`), was already done (`skipped`) or finished (`done`).
    Step { step: String, state: &'static str },
    /// Bytes so far. `estimate` is true when the total is the pins' expected
    /// download size rather than an exact file size.
    Bytes {
        step: String,
        bytes: u64,
        total: u64,
        estimate: bool,
    },
}

pub type ProgressFn<'a> = &'a (dyn Fn(&Progress) + Sync);

// ---------------------------------------------------------------------------
// Child processes
// ---------------------------------------------------------------------------

/// No console window for a child of the GUI app on Windows.
pub fn no_window(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(windows))]
    let _ = command;
}

/// On Linux a child ends with the app: a killed app must not leave a uv
/// still installing into the folder the next run repairs.
pub(crate) fn die_with_parent(command: &mut Command) {
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::process::CommandExt;
        // SAFETY: prctl is async-signal-safe and touches no Rust state.
        unsafe {
            command.pre_exec(|| {
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL) != 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
    }
    #[cfg(not(target_os = "linux"))]
    let _ = command;
}

/// On Windows, the same guarantee through a job object: every setup child is
/// put in one job that is set to kill its processes when its last handle
/// closes, and only this process holds that handle, so a closed or killed
/// app ends the child and anything the child started after joining.
#[cfg(windows)]
mod job {
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use std::sync::OnceLock;

    use windows_sys::Win32::Foundation::HANDLE;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    /// The job's handle as an address, so it can sit in a static.
    static JOB: OnceLock<Option<usize>> = OnceLock::new();

    fn create() -> Option<usize> {
        // SAFETY: null attributes and name are allowed; info is a zeroed
        // struct of the size passed, with one flag set.
        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if job.is_null() {
                log::warn!("could not create a job object; setup's children may outlive the app");
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                &info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION as *const core::ffi::c_void,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                log::warn!("could not set the job object to end its processes with the app");
                return None;
            }
            Some(job as usize)
        }
    }

    pub fn adopt(child: &Child) {
        let Some(job) = *JOB.get_or_init(create) else {
            return;
        };
        // SAFETY: both handles are valid for the call; the child's is owned
        // by `child`, which outlives it.
        let ok =
            unsafe { AssignProcessToJobObject(job as HANDLE, child.as_raw_handle() as HANDLE) };
        if ok == 0 {
            log::warn!(
                "could not put setup's child process {} in the app's job",
                child.id()
            );
        }
    }
}

/// Ties a started child to the app's lifetime where the platform needs it
/// after the start (Windows); Linux does it before the start.
pub(crate) fn adopt(child: &Child) {
    #[cfg(windows)]
    job::adopt(child);
    #[cfg(not(windows))]
    let _ = child;
}

/// Inherited variables that would change what uv or Python do: uv's own
/// settings (so the pins and folders here are the only ones), an active
/// virtual environment or conda prefix, and Python's path variables.
fn is_steering(name: &str) -> bool {
    name.starts_with("UV_")
        || matches!(
            name,
            "VIRTUAL_ENV" | "CONDA_PREFIX" | "PYTHONHOME" | "PYTHONPATH" | "PYTHONSTARTUP"
        )
}

/// A uv command confined to the layout. `inherited` is the environment the
/// app was started with (a parameter so tests can check the confinement).
pub fn uv_command(
    layout: &Layout,
    inherited: impl Iterator<Item = (OsString, OsString)>,
) -> Command {
    let mut command = Command::new(layout.uv_exe());
    for (name, _) in inherited {
        if name.to_str().is_some_and(is_steering) {
            command.env_remove(&name);
        }
    }
    command
        .env("UV_CACHE_DIR", layout.uv_cache())
        .env("UV_PYTHON_INSTALL_DIR", layout.python_dir())
        .env("UV_PYTHON_PREFERENCE", "only-managed")
        .env("UV_NO_CONFIG", "1")
        .env("UV_NO_PROGRESS", "1")
        .current_dir(&layout.runtime)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    no_window(&mut command);
    die_with_parent(&mut command);
    command
}

/// Total size of the files under `path` (0 when it is missing).
pub fn tree_bytes(path: &Path) -> u64 {
    let Ok(entries) = fs::read_dir(path) else {
        return fs::symlink_metadata(path)
            .map_or(0, |meta| if meta.is_file() { meta.len() } else { 0 });
    };
    entries
        .flatten()
        .map(|entry| match entry.file_type() {
            Ok(kind) if kind.is_dir() => tree_bytes(&entry.path()),
            Ok(kind) if kind.is_file() => entry.metadata().map_or(0, |meta| meta.len()),
            _ => 0,
        })
        .sum()
}

// ---------------------------------------------------------------------------
// The runner
// ---------------------------------------------------------------------------

pub struct Runner<'a> {
    pub layout: &'a Layout,
    pub pins: &'a Pins,
    /// "cpu" or "gpu".
    pub set: &'a str,
    /// A key of the pins' uv files: [`probe::platform_key`] outside tests.
    pub platform: &'a str,
    pub stop: &'a AtomicBool,
    pub progress: ProgressFn<'a>,
}

/// The step's fingerprints. Python, venv and packages each include the one
/// before it, so a change to the Python pin redoes the venv and the packages.
/// uv's own version is not part of them: a newer uv installs the same Python
/// and the same packages, so it redoes only its own step.
pub struct Fingerprints {
    pub uv: String,
    pub python: String,
    pub venv: String,
    pub packages: String,
}

impl Runner<'_> {
    fn package_pin(&self) -> Result<&PackagePin, Failure> {
        self.pins.packages.get(self.set).ok_or(Failure::PinsInvalid)
    }

    /// The requirement file and every file it includes with `-r`, hashed
    /// together, so an engine update that changes any of them reruns the
    /// packages step.
    fn requirements_hash(&self) -> Result<String, Failure> {
        use sha2::{Digest, Sha256};
        let mut hasher = Sha256::new();
        let mut pending = vec![self.package_pin()?.requirements.clone()];
        let mut seen = Vec::new();
        while let Some(name) = pending.pop() {
            if seen.contains(&name) {
                continue;
            }
            let text = fs::read_to_string(self.layout.engine.join(&name))
                .map_err(|error| Failure::io("packages", &error))?;
            hasher.update(name.as_bytes());
            hasher.update([0]);
            hasher.update(text.as_bytes());
            for line in text.lines() {
                if let Some(included) = line.trim().strip_prefix("-r") {
                    pending.push(included.trim().to_owned());
                }
            }
            seen.push(name);
        }
        Ok(hasher
            .finalize()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect())
    }

    pub fn fingerprints(&self) -> Result<Fingerprints, Failure> {
        let file = self.pins.uv_file(self.platform)?;
        let uv = format!("uv {} {}", self.pins.uv.version, file.sha256);
        let python = format!("python {}", self.pins.python.request);
        let venv = format!("{python} | venv");
        let packages = format!("{venv} | {} {}", self.set, self.requirements_hash()?);
        Ok(Fingerprints {
            uv,
            python,
            venv,
            packages,
        })
    }

    fn steps_for(fingerprints: &Fingerprints) -> [(&'static str, &String); 4] {
        [
            ("uv", &fingerprints.uv),
            ("python", &fingerprints.python),
            ("venv", &fingerprints.venv),
            ("packages", &fingerprints.packages),
        ]
    }

    pub fn upgrade_steps(&self, state: &State) -> Result<Vec<&'static str>, Failure> {
        let fingerprints = self.fingerprints()?;
        let mut downstream = false;
        Ok(Self::steps_for(&fingerprints)
            .into_iter()
            .filter_map(|(step, fingerprint)| {
                let redo =
                    downstream || !state.is_done(step, fingerprint) || !self.is_present(step);
                downstream = redo && step != "uv";
                redo.then_some(step)
            })
            .collect())
    }

    fn emit_step(&self, step: &str, state: &'static str) {
        (self.progress)(&Progress::Step {
            step: step.to_owned(),
            state,
        });
    }

    fn stopped(&self) -> bool {
        self.stop.load(Ordering::SeqCst)
    }

    /// The installed interpreter: `<python dir>/<request>-<platform>/...`.
    pub fn installed_python(&self) -> Option<PathBuf> {
        let prefix = format!("{}-", self.pins.python.request);
        let entries = fs::read_dir(self.layout.python_dir()).ok()?;
        entries.flatten().find_map(|entry| {
            let name = entry.file_name();
            if !name.to_string_lossy().starts_with(&prefix) {
                return None;
            }
            let dir = entry.path();
            let candidates = if cfg!(windows) {
                vec![dir.join("python.exe")]
            } else {
                vec![
                    dir.join("bin").join("python3"),
                    dir.join("bin").join("python"),
                ]
            };
            candidates.into_iter().find(|path| path.is_file())
        })
    }

    fn is_present(&self, step: &str) -> bool {
        match step {
            "uv" => self.layout.uv_exe().is_file(),
            "python" => self.installed_python().is_some(),
            "venv" | "packages" => self.layout.venv_python().is_file(),
            _ => false,
        }
    }

    /// Free space for what is left to do; checked before the packages
    /// step's downloads begin.
    fn check_space(&self) -> Result<(), Failure> {
        let pin = self.package_pin()?;
        let checks = [
            (
                &self.layout.runtime,
                pin.disk_bytes.saturating_sub(pin.download_bytes),
            ),
            (&self.layout.cache, pin.download_bytes),
        ];
        for (folder, needed) in checks {
            if let Some(free) = probe::free_bytes(folder) {
                if free < needed {
                    log::error!(
                        "{} has {free} bytes free; setup needs {needed}",
                        folder.display()
                    );
                    return Err(Failure::DiskFull {
                        free_bytes: free,
                        needed_bytes: needed,
                    });
                }
            }
        }
        Ok(())
    }

    /// Runs every step not yet done. Returns once the venv is ready, on the
    /// first failure, or on a stop request.
    pub fn run(&self) -> Result<(), Failure> {
        self.run_steps(State::load(&self.layout.state_file()), false)
    }

    pub fn run_upgrade(&self, state: State) -> Result<(), Failure> {
        self.run_steps(state, true)
    }

    fn run_steps(&self, mut state: State, preserve_onboarding: bool) -> Result<(), Failure> {
        let fingerprints = self.fingerprints()?;
        let state_file = self.layout.state_file();
        for (step, fingerprint) in Self::steps_for(&fingerprints) {
            if state.is_done(step, fingerprint) && self.is_present(step) {
                self.emit_step(step, "skipped");
                continue;
            }
            if self.stopped() {
                return Err(Failure::Stopped);
            }
            let previous_set = state.package_set.clone();
            // uv is only the tool: redoing it leaves what it installed alone.
            let redone: &[&str] = if step == "uv" { &["uv"] } else { &STEPS };
            let finished = state.finished.clone();
            state.forget_from(step, redone);
            if preserve_onboarding {
                state.finished = finished;
            }
            if step == "packages" {
                state.package_set = Some(self.set.to_owned());
            }
            state
                .save(&state_file)
                .map_err(|error| Failure::io(step, &error))?;
            self.emit_step(step, "running");
            let started = Instant::now();
            log::info!("setup step {step} starting");
            let result = match step {
                "uv" => self.step_uv(),
                "python" => self.step_python(),
                "venv" => self.step_venv(),
                _ => self.step_packages(previous_set.as_deref()),
            };
            if let Err(failure) = result {
                log::warn!(
                    "setup step {step} ended after {:.1} s: {failure:?}",
                    started.elapsed().as_secs_f64()
                );
                return Err(failure);
            }
            state.steps.insert(step.to_owned(), fingerprint.clone());
            state
                .save(&state_file)
                .map_err(|error| Failure::io(step, &error))?;
            log::info!(
                "setup step {step} done in {:.1} s",
                started.elapsed().as_secs_f64()
            );
            self.emit_step(step, "done");
        }
        Ok(())
    }

    fn step_uv(&self) -> Result<(), Failure> {
        let file = self.pins.uv_file(self.platform)?;
        let remote = Remote {
            url: file.url.clone(),
            size: file.size,
            sha256: file.sha256.clone(),
        };
        let archives = self.layout.archives();
        fs::create_dir_all(&archives).map_err(|error| Failure::io("uv", &error))?;
        let archive = archives.join(&file.name);
        let mut on_bytes = |bytes, total| {
            (self.progress)(&Progress::Bytes {
                step: "uv".to_owned(),
                bytes,
                total,
                estimate: false,
            })
        };
        download::ensure(&remote, &archive, self.stop, &mut on_bytes)
            .map_err(|error| Failure::from_download("uv", error))?;
        self.extract_uv(&archive)
    }

    /// Unpacks the archive into a scratch folder, then moves the uv binary
    /// into place. `tar` reads both the Linux .tar.gz and, on Windows (the
    /// system's bsdtar), the .zip.
    fn extract_uv(&self, archive: &Path) -> Result<(), Failure> {
        let failed = || Failure::Extract {
            step: "uv".to_owned(),
        };
        let scratch = self.layout.runtime.join("uv.extract");
        self.layout
            .remove(&scratch)
            .map_err(|error| Failure::io("uv", &error))?;
        fs::create_dir_all(&scratch).map_err(|error| Failure::io("uv", &error))?;
        let mut command = Command::new(tar_program());
        command
            .arg("-xf")
            .arg(archive)
            .arg("-C")
            .arg(&scratch)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped());
        no_window(&mut command);
        let output = command.output().map_err(|error| {
            log::error!("cannot run tar: {error}");
            failed()
        })?;
        if !output.status.success() {
            log::error!(
                "tar failed ({}): {}",
                output.status,
                String::from_utf8_lossy(&output.stderr).trim()
            );
            return Err(failed());
        }
        let found = find_file(&scratch, &exe_name("uv")).ok_or_else(|| {
            log::error!("the uv archive holds no {}", exe_name("uv"));
            failed()
        })?;
        let dest = self.layout.uv_exe();
        if let Some(parent) = dest.parent() {
            fs::create_dir_all(parent).map_err(|error| Failure::io("uv", &error))?;
        }
        fs::rename(&found, &dest).map_err(|error| Failure::io("uv", &error))?;
        self.layout
            .remove(&scratch)
            .map_err(|error| Failure::io("uv", &error))
    }

    fn step_python(&self) -> Result<(), Failure> {
        log::info!("installing Python {}", self.pins.python.version);
        let mut command = uv_command(self.layout, std::env::vars_os());
        // --no-bin: no shims in ~/.local/bin. --no-registry (Windows): no
        // PEP 514 entries. The interpreter stays private to the app.
        command.args([
            "python",
            "install",
            &self.pins.python.request,
            "--no-bin",
            "--no-config",
        ]);
        if cfg!(windows) {
            command.arg("--no-registry");
        }
        self.run_child("python", command, None)?;
        if self.installed_python().is_none() {
            log::error!(
                "uv reported success but no {} is under {}",
                self.pins.python.request,
                self.layout.python_dir().display()
            );
            return Err(Failure::Tool {
                step: "python".to_owned(),
                exit_code: Some(0),
            });
        }
        Ok(())
    }

    fn step_venv(&self) -> Result<(), Failure> {
        let python = self.installed_python().ok_or(Failure::Tool {
            step: "venv".to_owned(),
            exit_code: None,
        })?;
        let venv = self.layout.venv();
        self.layout
            .remove(&venv)
            .map_err(|error| Failure::io("venv", &error))?;
        let mut command = uv_command(self.layout, std::env::vars_os());
        command
            .arg("venv")
            .arg("--python")
            .arg(&python)
            .args(["--no-python-downloads", "--no-project", "--no-config"])
            .arg(&venv);
        self.run_child("venv", command, None)?;
        if !self.layout.venv_python().is_file() {
            return Err(Failure::Tool {
                step: "venv".to_owned(),
                exit_code: Some(0),
            });
        }
        Ok(())
    }

    fn step_packages(&self, previous_set: Option<&str>) -> Result<(), Failure> {
        let pin = self.package_pin()?.clone();
        self.check_space()?;
        let venv_python = self.layout.venv_python();
        // Both wheels write cv2. Clear the shared module before installing
        // the headless wheel, including when both distributions are present.
        let mut probe = Command::new(&venv_python);
        probe.args([
            "-I",
            "-c",
            "from importlib.metadata import distributions; print(any(d.metadata['Name'] == 'opencv-python' for d in distributions()))",
        ]);
        no_window(&mut probe);
        let output = probe
            .output()
            .map_err(|error| Failure::io("packages", &error))?;
        if !output.status.success() {
            log::error!(
                "cannot inspect the existing OpenCV wheel: {}",
                String::from_utf8_lossy(&output.stderr).trim()
            );
            return Err(Failure::Tool {
                step: "packages".to_owned(),
                exit_code: output.status.code(),
            });
        }
        if output.stdout.starts_with(b"True") {
            for wheel in ["opencv-python-headless", "opencv-python"] {
                let mut command = uv_command(self.layout, std::env::vars_os());
                command
                    .args(["pip", "uninstall", "--python"])
                    .arg(&venv_python)
                    .args(["--no-config", wheel]);
                self.run_child("packages", command, None)?;
            }
        }
        if previous_set.is_some_and(|set| set != self.set) {
            // The CPU and GPU builds of onnxruntime install the same
            // module; the other one has to go first (as setup.sh does).
            let mut command = uv_command(self.layout, std::env::vars_os());
            command
                .args(["pip", "uninstall", "--python"])
                .arg(&venv_python)
                .args(["--no-config", "onnxruntime", "onnxruntime-gpu"]);
            self.run_child("packages", command, None)?;
        }
        let mut command = uv_command(self.layout, std::env::vars_os());
        command
            .args(["pip", "install", "--python"])
            .arg(&venv_python)
            .args(["--no-python-downloads", "--no-config", "-r"])
            .arg(self.layout.engine.join(&pin.requirements));
        self.run_child("packages", command, Some(pin.download_bytes))?;
        self.check_imports()
    }

    /// The installed packages import: a broken wheel or a missing system
    /// library fails here, not at the first video.
    fn check_imports(&self) -> Result<(), Failure> {
        let mut command = Command::new(self.layout.venv_python());
        command
            .args(["-I", "-B", "-c", "import numpy, cv2, onnxruntime"])
            .current_dir(&self.layout.runtime)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped());
        for name in ["PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"] {
            command.env_remove(name);
        }
        no_window(&mut command);
        die_with_parent(&mut command);
        self.run_child("packages", command, None)
    }

    /// Runs a child to its end, killing it on a stop request. With
    /// `expected_bytes`, reports the download cache's growth as progress.
    fn run_child(
        &self,
        step: &str,
        mut command: Command,
        expected_bytes: Option<u64>,
    ) -> Result<(), Failure> {
        log::debug!("running {command:?}");
        let mut child = command.spawn().map_err(|error| {
            log::error!("cannot start {:?}: {error}", command.get_program());
            Failure::Tool {
                step: step.to_owned(),
                exit_code: None,
            }
        })?;
        adopt(&child);
        let tail = read_stderr(&mut child, step);
        let base = expected_bytes.map(|_| tree_bytes(&self.layout.uv_cache()));
        let mut measured = Instant::now();
        let status = loop {
            match child.try_wait() {
                Ok(Some(status)) => break status,
                Ok(None) => {}
                Err(error) => return Err(Failure::io(step, &error)),
            }
            if self.stopped() {
                log::info!("setup step {step}: stopping its child process");
                let _ = child.kill();
                let _ = child.wait();
                return Err(Failure::Stopped);
            }
            if let (Some(total), Some(base)) = (expected_bytes, base) {
                if measured.elapsed() >= MEASURE_EVERY {
                    measured = Instant::now();
                    let bytes = tree_bytes(&self.layout.uv_cache()).saturating_sub(base);
                    (self.progress)(&Progress::Bytes {
                        step: step.to_owned(),
                        bytes: bytes.min(total),
                        total,
                        estimate: true,
                    });
                }
            }
            thread::sleep(POLL);
        };
        let tail = tail.join().unwrap_or_default();
        if status.success() {
            return Ok(());
        }
        log::error!(
            "setup step {step}: {:?} ended with {status}",
            command.get_program()
        );
        for line in tail {
            log::error!("  {line}");
        }
        Err(Failure::Tool {
            step: step.to_owned(),
            exit_code: status.code(),
        })
    }
}

/// Logs a child's stderr at debug as it arrives and returns the last lines.
fn read_stderr(child: &mut Child, step: &str) -> thread::JoinHandle<Vec<String>> {
    let stderr = child.stderr.take();
    let step = step.to_owned();
    thread::spawn(move || {
        let mut tail = Vec::new();
        if let Some(stderr) = stderr {
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                log::debug!(target: "setup", "{step}: {line}");
                if tail.len() == STDERR_TAIL {
                    tail.remove(0);
                }
                tail.push(line);
            }
        }
        tail
    })
}

fn tar_program() -> PathBuf {
    if cfg!(windows) {
        // The system's bsdtar reads .zip; a GNU tar earlier on PATH would not.
        if let Some(root) = std::env::var_os("SystemRoot") {
            let system = PathBuf::from(root).join("System32").join("tar.exe");
            if system.is_file() {
                return system;
            }
        }
        PathBuf::from("tar.exe")
    } else {
        PathBuf::from("tar")
    }
}

fn find_file(dir: &Path, name: &str) -> Option<PathBuf> {
    for entry in fs::read_dir(dir).ok()?.flatten() {
        let path = entry.path();
        match entry.file_type() {
            Ok(kind) if kind.is_file() && entry.file_name() == name => return Some(path),
            Ok(kind) if kind.is_dir() => {
                if let Some(found) = find_file(&path, name) {
                    return Some(found);
                }
            }
            _ => {}
        }
    }
    None
}

// ---------------------------------------------------------------------------
// After the runner
// ---------------------------------------------------------------------------

/// Whether the venv is ready: every step done with the current pins.
pub fn venv_ready(runner: &Runner) -> bool {
    let Ok(fingerprints) = runner.fingerprints() else {
        return false;
    };
    let state = State::load(&runner.layout.state_file());
    state.is_done("packages", &fingerprints.packages)
        && state.is_done("venv", &fingerprints.venv)
        && runner.layout.venv_python().is_file()
}

/// Ends the first run once the model is installed and the what-to-hide
/// step answered: records both and deletes the download cache, which is
/// never touched while an install is in progress. Returns the bytes freed.
pub fn finish(runner: &Runner, model: &str, hide: &str) -> Result<u64, Failure> {
    if !venv_ready(runner) {
        log::error!("finish asked before the packages step is done");
        return Err(Failure::Tool {
            step: "finish".to_owned(),
            exit_code: None,
        });
    }
    let layout = runner.layout;
    let freed = tree_bytes(&layout.cache);
    layout
        .remove(&layout.cache)
        .map_err(|error| Failure::io("finish", &error))?;
    log::info!("first run finished; the download cache ({freed} bytes) is deleted");
    let mut state = State::load(&layout.state_file());
    state.finished = Some(Finished {
        model: model.to_owned(),
        hide: hide.to_owned(),
        cache_freed_bytes: freed,
    });
    state.completed_before = true;
    state
        .save(&layout.state_file())
        .map_err(|error| Failure::io("finish", &error))?;
    Ok(freed)
}
