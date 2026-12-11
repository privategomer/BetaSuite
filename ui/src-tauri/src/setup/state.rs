//! `setup-state.json` in the runtime folder: which steps are done, each
//! with the fingerprint of what it installed, and how the first run
//! finished. A step counts as done only while its fingerprint matches the
//! current pins, so a new uv, Python or requirement file reruns the steps
//! it affects and nothing else.
//!
//! Written whole to a temporary file and renamed, so a kill leaves either
//! the old state or the new one.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::Path;

use serde::{Deserialize, Serialize};

pub const FORMAT: u32 = 1;

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Finished {
    /// The detector model the first run installed.
    pub model: String,
    /// "chosen" or "skipped": the what-to-hide step.
    pub hide: String,
    /// Bytes the deleted download cache held.
    pub cache_freed_bytes: u64,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct State {
    pub format: u32,
    /// Step name to the fingerprint it was done with.
    #[serde(default)]
    pub steps: BTreeMap<String, String>,
    /// "cpu" or "gpu": the package set installed (or being installed).
    #[serde(default)]
    pub package_set: Option<String>,
    #[serde(default)]
    pub finished: Option<Finished>,
    /// A first run finished on this install at least once. Kept when steps
    /// are redone (an update's new pins), so a later setup reinstalls
    /// without asking again or touching the user's settings.
    #[serde(default)]
    pub completed_before: bool,
}

impl State {
    pub fn new() -> Self {
        State {
            format: FORMAT,
            ..State::default()
        }
    }

    pub fn load_for_upgrade(path: &Path) -> io::Result<Self> {
        let state: Self = serde_json::from_slice(&fs::read(path)?)?;
        if state.format != FORMAT {
            return Err(io::Error::other(format!(
                "setup-state format {} is unsupported; expected {FORMAT}",
                state.format
            )));
        }
        if !matches!(state.package_set.as_deref(), Some("cpu" | "gpu")) {
            return Err(io::Error::other(format!(
                "setup-state package_set {:?} is unsupported; expected cpu or gpu",
                state.package_set
            )));
        }
        if state.finished.is_none() && !state.completed_before {
            return Err(io::Error::other(
                "Finish first-run setup on the previous release before updating",
            ));
        }
        Ok(state)
    }

    /// The state in `path`; a missing, unreadable or other-format file is
    /// a fresh start (each step's own check then finds what is there).
    pub fn load(path: &Path) -> Self {
        let text = match fs::read_to_string(path) {
            Ok(text) => text,
            Err(error) => {
                if error.kind() != io::ErrorKind::NotFound {
                    log::warn!("cannot read {}: {error}; starting over", path.display());
                }
                return State::new();
            }
        };
        match serde_json::from_str::<State>(&text) {
            Ok(state) if state.format == FORMAT => state,
            Ok(state) => {
                log::warn!(
                    "{} has format {}, not {FORMAT}; starting over",
                    path.display(),
                    state.format
                );
                State::new()
            }
            Err(error) => {
                log::warn!("{} is not valid: {error}; starting over", path.display());
                State::new()
            }
        }
    }

    pub fn save(&self, path: &Path) -> io::Result<()> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut text = serde_json::to_string_pretty(self).map_err(io::Error::other)?;
        text.push('\n');
        let mut temporary = path.as_os_str().to_os_string();
        temporary.push(".tmp");
        fs::write(&temporary, text)?;
        fs::rename(&temporary, path)
    }

    pub fn is_done(&self, step: &str, fingerprint: &str) -> bool {
        self.steps.get(step).is_some_and(|done| done == fingerprint)
    }

    /// Forgets `step` and every step after it in `order`: their work sat
    /// on what is being redone.
    pub fn forget_from(&mut self, step: &str, order: &[&str]) {
        let Some(at) = order.iter().position(|name| *name == step) else {
            return;
        };
        for name in &order[at..] {
            self.steps.remove(*name);
        }
        self.finished = None;
    }
}
