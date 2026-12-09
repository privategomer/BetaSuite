//! Startup admission for a native update. The engine stays stopped until
//! the selected runtime and the engine's activation handshake both pass.

use std::fs::{self, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::AtomicBool;
use std::sync::Mutex;

use serde::Serialize;
use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager};

use crate::{engine, paths, setup, VERSION};
use setup::{probe, state::State, Layout, Pins, Progress, Runner};

pub struct Upgrade {
    directory: PathBuf,
    engine: PathBuf,
    active: Mutex<()>,
}

#[derive(Serialize)]
#[serde(tag = "stage", rename_all = "snake_case")]
pub enum Step {
    Runtime {
        package_set: String,
        steps: Vec<&'static str>,
        download_bytes: Option<u64>,
    },
    Models {
        models: Value,
    },
    Ready {
        regeneration: Option<Regeneration>,
    },
}

#[derive(Clone, Serialize)]
pub struct Regeneration {
    bundle: String,
    outcome: String,
}

pub fn regeneration() -> Option<Regeneration> {
    let directory = paths::state_dir()?.join("upgrade");
    let record = read(&directory).ok()??;
    if record["phase"] != "activated" || record["target_version"] != VERSION {
        return None;
    }
    let outcome = record["regeneration"]
        .as_str()
        .filter(|value| matches!(*value, "redetect" | "rerender" | "reencode" | "neither"))
        .unwrap_or("unknown");
    Some(Regeneration {
        bundle: record["bundle"].as_str()?.to_owned(),
        outcome: outcome.to_owned(),
    })
}

pub fn read(directory: &Path) -> Result<Option<Value>, String> {
    let record = match fs::read(directory.join("transaction.json")) {
        Ok(bytes) => serde_json::from_slice::<Value>(&bytes).map_err(|err| err.to_string())?,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(err) => return Err(err.to_string()),
    };
    if record["format"].as_u64() != Some(1)
        || !matches!(record["kind"].as_str(), Some("deb" | "rpm" | "nsis"))
    {
        return Err("Unsupported native upgrade transaction".to_owned());
    }
    Ok(Some(record))
}

fn append_activation_failure(path: &Path, error: &str) -> std::io::Result<()> {
    let mut file = OpenOptions::new()
        .create(true)
        .read(true)
        .append(true)
        .open(path)?;
    let end = file.seek(SeekFrom::End(0))?;
    if end > 0 {
        file.seek(SeekFrom::End(-1))?;
        let mut last = [0];
        file.read_exact(&mut last)?;
        if last[0] != b'\n' {
            file.write_all(b"\n")?;
        }
    }
    writeln!(file, "upgrade activation failed: {error}")
}

impl Upgrade {
    pub fn detect(engine: PathBuf) -> Result<(Option<Self>, bool), String> {
        let directory = paths::state_dir()
            .ok_or("Cannot locate the upgrade state folder")?
            .join("upgrade");
        let record = match read(&directory) {
            Ok(Some(record)) => record,
            Ok(None) => return Ok((None, false)),
            Err(err) => {
                log::error!("cannot read the native upgrade transaction: {err}");
                return Ok((
                    Some(Self {
                        directory,
                        engine,
                        active: Mutex::new(()),
                    }),
                    false,
                ));
            }
        };
        if record.get("recovery_pending").is_some() {
            return Ok((
                Some(Self {
                    directory,
                    engine,
                    active: Mutex::new(()),
                }),
                false,
            ));
        }
        match record["phase"].as_str() {
            Some("activated") if record["target_version"].as_str() == Some(VERSION) => {
                Ok((None, true))
            }
            Some("restored") if record["old_version"].as_str() == Some(VERSION) => {
                Ok((None, false))
            }
            // Keep the window available for resume and offline recovery. The
            // blocking command rechecks phase and target under the native lock.
            _ => Ok((
                Some(Self {
                    directory,
                    engine,
                    active: Mutex::new(()),
                }),
                false,
            )),
        }
    }

    pub fn recovery_log(&self) -> String {
        self.directory.join("recovery.log").display().to_string()
    }

    pub fn runtime_python(&self) -> Option<PathBuf> {
        Layout::for_app(self.engine.clone()).map(|layout| layout.venv_python())
    }

    fn pending(&self) -> Result<Value, String> {
        let record = read(&self.directory)?.ok_or("The upgrade record is missing")?;
        if record.get("recovery_pending").is_some() {
            return Err(
                "Complete the offline recovery operation before opening BetaSuite".to_owned(),
            );
        }
        if record["target_version"].as_str() != Some(VERSION) {
            return Err(format!(
                "The installed target {} does not match BetaSuite {VERSION}",
                record["target_version"]
            ));
        }
        if !matches!(record["phase"].as_str(), Some("installed" | "activated")) {
            return Err(format!(
                "The upgrade phase is {}. Finish installation or run offline recovery",
                record["phase"]
            ));
        }
        let installed =
            fs::read_to_string(self.engine.join("VERSION")).map_err(|err| err.to_string())?;
        if installed.trim() != VERSION {
            return Err(format!(
                "The engine version {} does not match the shell {VERSION}",
                installed.trim()
            ));
        }
        Ok(record)
    }

    fn run(&self, app: &AppHandle, runtime: bool, models: &[String]) -> Result<Step, String> {
        let _active = self
            .active
            .try_lock()
            .map_err(|_| "Activation is already running")?;
        self.pending()?;
        let layout =
            Layout::for_app(self.engine.clone()).ok_or("Cannot locate the managed runtime")?;
        let pins = Pins::load(&self.engine).map_err(|err| format!("{err:?}"))?;
        let state = State::load_for_upgrade(&layout.state_file()).map_err(|err| err.to_string())?;
        let set = state
            .package_set
            .clone()
            .ok_or("The setup package set is missing")?;
        let platform = probe::platform_key();
        let stop = AtomicBool::new(false);
        let progress = |progress: &Progress| {
            if let Progress::Step { .. } = progress {
                if let Err(err) = app.emit("setup-progress", progress) {
                    log::warn!("cannot send upgrade setup progress: {err}");
                }
            }
        };
        let runner = Runner {
            layout: &layout,
            pins: &pins,
            set: &set,
            platform: &platform,
            stop: &stop,
            progress: &progress,
        };
        {
            let lock = OpenOptions::new()
                .read(true)
                .write(true)
                .open(self.directory.join("upgrade.lock"))
                .map_err(|err| err.to_string())?;
            lock.try_lock()
                .map_err(|_| "The installer or offline recovery is still running")?;
            let record = self.pending()?;
            if record["phase"] == "installed" {
                // Re-read under the same lock that excludes native recovery.
                let state =
                    State::load_for_upgrade(&layout.state_file()).map_err(|err| err.to_string())?;
                if state.package_set.as_deref() != Some(&set) {
                    return Err("The setup package set changed during activation".to_owned());
                }
                let steps = runner
                    .upgrade_steps(&state)
                    .map_err(|err| format!("{err:?}"))?;
                if !steps.is_empty() {
                    self.check_runtime_backup(&record, &steps)?;
                    if !runtime {
                        let download_bytes = if steps.contains(&"python") {
                            None
                        } else {
                            let uv = pins.uv_file(&platform).map_err(|err| format!("{err:?}"))?;
                            let uv_bytes = if steps.contains(&"uv") { uv.size } else { 0 };
                            let wheel_bytes = if steps.contains(&"packages") {
                                pins.packages[&set].download_bytes
                            } else {
                                0
                            };
                            Some(uv_bytes.saturating_add(wheel_bytes))
                        };
                        return Ok(Step::Runtime {
                            package_set: set.clone(),
                            steps,
                            download_bytes,
                        });
                    }
                    log::info!("upgrade runtime {set}: running {steps:?} after download consent");
                    runner
                        .run_upgrade(state)
                        .map_err(|err| format!("{err:?}"))?;
                }
            }
        }
        let reply = self.activate(&layout, &set, models)?;
        let models = reply["models"]
            .as_array()
            .ok_or("Invalid model plan from the engine")?;
        if !models.is_empty() {
            return Ok(Step::Models {
                models: Value::Array(models.clone()),
            });
        }
        app.state::<engine::Engine>().start();
        Ok(Step::Ready {
            regeneration: regeneration(),
        })
    }

    fn check_runtime_backup(&self, record: &Value, steps: &[&str]) -> Result<(), String> {
        let bundle = record["bundle"]
            .as_str()
            .filter(|name| {
                name.strip_prefix("bundle-").is_some_and(|tail| {
                    !tail.is_empty()
                        && tail
                            .bytes()
                            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_')
                })
            })
            .ok_or("Invalid upgrade bundle name")?;
        let manifest_path = self.directory.join(bundle).join("manifest.json");
        let checksum = setup::download::sha256_of(&manifest_path).map_err(|err| err.to_string())?;
        if record["manifest_sha256"].as_str() != Some(&checksum) {
            return Err("The recovery manifest failed integrity verification".to_owned());
        }
        let manifest = fs::read(manifest_path).map_err(|err| err.to_string())?;
        let manifest: Value = serde_json::from_slice(&manifest).map_err(|err| err.to_string())?;
        let entries = manifest["entries"]
            .as_object()
            .ok_or("Missing recovery manifest entries")?;
        for step in steps {
            let component = if *step == "packages" { "venv" } else { step };
            if !entries.contains_key(component) {
                return Err(format!("Runtime step {step} needs a recovery copy of {component}. Use offline recovery."));
            }
        }
        Ok(())
    }

    fn activate(&self, layout: &Layout, set: &str, models: &[String]) -> Result<Value, String> {
        let protocol = engine::PROTOCOL_VERSION.to_string();
        let mut command = Command::new(layout.venv_python());
        command
            .args(["-B", "-E"])
            .arg(self.engine.join("betaengine.py"))
            .args([
                "activate",
                "--shell-version",
                VERSION,
                "--protocol",
                &protocol,
                "--package-set",
                set,
            ])
            .current_dir(&self.engine)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for id in models {
            command.arg("--model").arg(id);
        }
        setup::no_window(&mut command);
        setup::die_with_parent(&mut command);
        let child = command.spawn().map_err(|err| err.to_string())?;
        setup::adopt(&child);
        let output = child.wait_with_output().map_err(|err| err.to_string())?;
        let detail = String::from_utf8_lossy(&output.stderr);
        for line in detail.lines() {
            log::info!("upgrade engine: {line}");
        }
        let reply: Value = serde_json::from_slice(&output.stdout).map_err(|err| err.to_string())?;
        if !output.status.success() {
            return Err(reply["error"]
                .as_str()
                .unwrap_or("The engine could not validate the update")
                .to_owned());
        }
        if reply["engine"]["version"].as_str() != Some(VERSION)
            || reply["protocol"].as_u64() != Some(engine::PROTOCOL_VERSION)
        {
            return Err("The engine returned an incompatible activation handshake".to_owned());
        }
        Ok(reply)
    }
}

#[tauri::command]
pub async fn upgrade_step(
    app: AppHandle,
    runtime: bool,
    models: Vec<String>,
) -> Result<Step, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let result = app
            .try_state::<Upgrade>()
            .ok_or_else(|| "No update is pending".to_owned())?
            .run(&app, runtime, &models);
        if let Err(err) = &result {
            log::error!("upgrade activation: {err}");
            let recovery_log = app
                .try_state::<Upgrade>()
                .map(|upgrade| upgrade.directory.join("recovery.log"));
            if let Some(path) = recovery_log {
                if let Err(log_error) = append_activation_failure(&path, err) {
                    log::warn!(
                        "cannot append upgrade activation failure to recovery log: {log_error}"
                    );
                }
            }
        }
        result
    })
    .await
    .map_err(|err| err.to_string())?
}

#[cfg(test)]
mod tests {
    use super::append_activation_failure;
    use std::fs;
    use std::sync::atomic::{AtomicU64, Ordering};

    #[test]
    fn activation_failure_appends_without_overwriting_or_joining_prior_content() {
        static COUNT: AtomicU64 = AtomicU64::new(0);
        let directory = std::env::temp_dir().join(format!(
            "betasuite-upgrade-log-test-{}-{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::SeqCst)
        ));
        fs::create_dir_all(&directory).unwrap();
        let path = directory.join("recovery.log");
        fs::write(&path, "existing recovery detail").unwrap();

        append_activation_failure(&path, "OS error 13: permission denied at example path").unwrap();
        append_activation_failure(&path, "second failure").unwrap();

        assert_eq!(
            fs::read_to_string(&path).unwrap(),
            "existing recovery detail\nupgrade activation failed: OS error 13: permission denied at example path\nupgrade activation failed: second failure\n"
        );
        fs::remove_dir_all(directory).unwrap();
    }
}
