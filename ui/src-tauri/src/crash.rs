//! Local reports contain only shell-owned metadata. The marker's OS lock
//! lasts for the session, including teardown, and is released on process death.

use std::fs::{self, File, OpenOptions, TryLockError};
use std::io::{self, Read, Seek, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;

use crate::VERSION;

const MAX_REPORTS: usize = 10;
const MAX_REPORT_BYTES: u64 = 16 * 1024;
const MAX_MARKER_BYTES: u64 = 129;
const SESSION_PREFIX: &str = "session-";
const REPORT_PREFIX: &str = "crash-";
const PENDING_PREFIX: &str = ".pending-";
static NEXT_ID: AtomicU64 = AtomicU64::new(0);
static SHELL_SESSION: Mutex<Option<Marker>> = Mutex::new(None);

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Component {
    Engine,
    Shell,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Reason {
    UnexpectedExit,
    UncleanSession,
    Panic,
    Watchdog,
}

#[derive(Serialize)]
struct Report<'a> {
    component: Component,
    app_version: &'a str,
    reason: Reason,
    #[serde(skip_serializing_if = "Option::is_none")]
    exit_code: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    signal: Option<i32>,
}

#[derive(Clone, Debug)]
pub(crate) struct Store(PathBuf);

impl Store {
    pub(crate) fn beside(log: &Path) -> io::Result<Self> {
        let log = std::path::absolute(log)?;
        let parent = log.parent().ok_or(io::ErrorKind::InvalidInput)?;
        Ok(Self(parent.join("crash-reports")))
    }

    fn lock_directory(&self) -> io::Result<File> {
        fs::create_dir_all(&self.0)?;
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(self.0.join(".crash-reports.lock"))?;
        lock.lock()?;
        Ok(lock)
    }

    fn entries(&self, prefix: &str, suffix: &str) -> io::Result<Vec<(String, PathBuf, u64)>> {
        let mut entries = Vec::new();
        for entry in fs::read_dir(&self.0)? {
            let entry = entry?;
            let name = entry.file_name();
            let Some(id) = name.to_str().and_then(|name| {
                name.strip_prefix(prefix)
                    .and_then(|name| name.strip_suffix(suffix))
                    .filter(|id| is_id(id))
            }) else {
                continue;
            };
            if entry.file_type()?.is_file() {
                entries.push((id.to_owned(), entry.path(), entry.metadata()?.len()));
            }
        }
        entries.sort_unstable_by(|a, b| a.0.cmp(&b.0));
        Ok(entries)
    }

    fn report_path(&self, id: &str) -> PathBuf {
        self.0.join(format!("{REPORT_PREFIX}{id}.json"))
    }

    fn prune(&self, keep: usize) -> io::Result<()> {
        let mut reports = self.entries(REPORT_PREFIX, ".json")?;
        // At most ten individually capped files implies the 160 KiB total cap.
        for (_, path, size) in &reports {
            if *size > MAX_REPORT_BYTES {
                fs::remove_file(path)?;
            }
        }
        reports.retain(|(_, _, size)| *size <= MAX_REPORT_BYTES);
        for (_, path, _) in reports.iter().take(reports.len().saturating_sub(keep)) {
            fs::remove_file(path)?;
        }
        Ok(())
    }

    // The caller holds the directory lock through publication and marker cleanup.
    fn write(&self, id: &str, report: Report<'_>) -> io::Result<()> {
        let target = self.report_path(id);
        match fs::symlink_metadata(&target) {
            Ok(info) if info.is_file() && info.len() <= MAX_REPORT_BYTES => return Ok(()),
            Ok(_) => return Err(io::ErrorKind::AlreadyExists.into()),
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error),
        }
        let bytes = serde_json::to_vec(&report)?;
        if bytes.len() as u64 > MAX_REPORT_BYTES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "crash report exceeds 16 KiB",
            ));
        }

        self.prune(MAX_REPORTS - 1)?;
        let pending = self.0.join(format!("{PENDING_PREFIX}{id}.tmp"));
        let mut file = File::create_new(&pending)?;
        let written = file.write_all(&bytes).and_then(|()| file.flush());
        drop(file);
        let result = written.and_then(|()| fs::rename(&pending, target));
        if result.is_err() {
            let _ = fs::remove_file(&pending);
        }
        result
    }

    pub(crate) fn engine_exit(
        &self,
        exit_code: Option<i32>,
        signal: Option<i32>,
    ) -> Option<String> {
        let result = self.lock_directory().and_then(|_lock| {
            self.write(
                &new_id(),
                Report {
                    component: Component::Engine,
                    app_version: VERSION,
                    reason: Reason::UnexpectedExit,
                    exit_code,
                    signal,
                },
            )
        });
        match result {
            Ok(()) => Some(self.0.display().to_string()),
            Err(error) => {
                log::warn!("cannot write engine crash report: {error}");
                None
            }
        }
    }

    fn start_session(&self) -> io::Result<(Marker, bool)> {
        let _directory = self.lock_directory()?;
        let id = new_id();
        let path = self.0.join(format!("{SESSION_PREFIX}{id}.marker"));
        let mut file = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(&path)?;
        file.lock()?;
        file.write_all(format!("U{VERSION}").as_bytes())?;
        let marker = Marker {
            store: self.clone(),
            path,
            file,
        };

        // A previous process may have died before atomically publishing a
        // report. Its pending file cannot have a live writer under this lock.
        let recovered = self.recover_sessions(&id).unwrap_or_else(|error| {
            log::warn!("cannot scan for interrupted shell sessions: {error}");
            false
        });
        Ok((marker, recovered))
    }

    fn recover_sessions(&self, current_id: &str) -> io::Result<bool> {
        for (_, path, _) in self.entries(PENDING_PREFIX, ".tmp")? {
            fs::remove_file(path)?;
        }
        self.prune(MAX_REPORTS)?;
        let mut recovered = false;
        for (id, path, _) in self.entries(SESSION_PREFIX, ".marker")? {
            if id == current_id {
                continue;
            }
            match self.recover(&id, &path) {
                Ok(wrote) => recovered |= wrote,
                Err(error) => log::warn!("cannot recover interrupted shell session: {error}"),
            }
        }
        Ok(recovered)
    }

    fn recover(&self, id: &str, path: &Path) -> io::Result<bool> {
        let mut file = OpenOptions::new().read(true).write(true).open(path)?;
        match file.try_lock() {
            Ok(()) => {}
            Err(TryLockError::WouldBlock) => return Ok(false),
            Err(TryLockError::Error(error)) => return Err(error),
        }
        let mut bytes = Vec::new();
        (&mut file).take(MAX_MARKER_BYTES).read_to_end(&mut bytes)?;
        let version = bytes
            .get(1..)
            .and_then(|version| std::str::from_utf8(version).ok())
            .filter(|version| is_version(version));
        let clean = version.is_some() && bytes.first() == Some(&b'C');
        if !clean {
            let (reason, exit_code) = match (version, bytes.first()) {
                (Some(_), Some(b'P')) => (Reason::Panic, None),
                (Some(_), Some(b'W')) => (Reason::Watchdog, Some(crate::EXIT_FORCED)),
                _ => (Reason::UncleanSession, None),
            };
            self.write(
                id,
                Report {
                    component: Component::Shell,
                    app_version: version.unwrap_or(VERSION),
                    reason,
                    exit_code,
                    signal: None,
                },
            )?;
            log::info!("recovered shell session from a marker with no live owner");
        }
        drop(file); // Windows cannot remove every kind of open file.
        if let Err(error) = fs::remove_file(path) {
            log::warn!("cannot clear recovered shell session marker: {error}");
        }
        Ok(!clean)
    }
}

fn new_id() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let pid = std::process::id();
    let sequence = NEXT_ID.fetch_add(1, Ordering::Relaxed);
    format!("{nanos:032x}-{pid:08x}-{sequence:016x}")
}

fn is_id(id: &str) -> bool {
    let mut fields = id.split('-');
    [32, 8, 16].into_iter().all(|size| {
        fields.next().is_some_and(|field| {
            field.len() == size && field.bytes().all(|byte| byte.is_ascii_hexdigit())
        })
    }) && fields.next().is_none()
}

fn is_version(version: &str) -> bool {
    // Never echo arbitrary text from an interrupted or damaged marker.
    let mut parts = version.split('.');
    version.len() < MAX_MARKER_BYTES as usize - 1
        && (0..3).all(|_| {
            parts.next().is_some_and(|part| {
                !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit())
            })
        })
        && parts.next().is_none()
}

struct Marker {
    store: Store,
    path: PathBuf,
    file: File,
}

impl Marker {
    fn observe(&mut self, kind: u8) -> io::Result<()> {
        self.file.rewind()?;
        self.file.write_all(&[kind])
    }

    fn finish(mut self) -> io::Result<()> {
        // If removal is interrupted, the next launch can still see the clean exit.
        let marked = self.observe(b'C');
        let _directory = self.store.lock_directory()?;
        drop(self.file);
        if let Err(error) = marked {
            log::warn!("cannot mark the shell session clean: {error}");
        }
        fs::remove_file(self.path)
    }
}

pub(crate) fn start_shell(store: &Store) -> Option<String> {
    match store.start_session() {
        Ok((marker, recovered)) => {
            *SHELL_SESSION
                .lock()
                .unwrap_or_else(|error| error.into_inner()) = Some(marker);
            recovered.then(|| store.0.display().to_string())
        }
        Err(error) => {
            log::warn!("cannot start a shell session marker: {error}");
            None
        }
    }
}

pub(crate) fn finish_shell() {
    let marker = SHELL_SESSION
        .lock()
        .unwrap_or_else(|error| error.into_inner())
        .take();
    if let Some(marker) = marker {
        if let Err(error) = marker.finish() {
            log::warn!("cannot clear the shell session marker: {error}");
        }
    }
}

fn observe(kind: u8) {
    // A panic can run while the marker mutex is held. Never wait on it.
    if let Ok(mut marker) = SHELL_SESSION.try_lock() {
        if let Some(marker) = marker.as_mut() {
            let _ = marker.observe(kind);
        }
    }
}

pub(crate) fn observe_panic() {
    observe(b'P');
}

pub(crate) fn observe_watchdog() {
    observe(b'W');
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::retention::tests::Scratch;
    use serde_json::{json, Value};

    fn contents(path: &Path) -> Value {
        serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
    }

    #[test]
    fn overflow_keeps_the_newest_ten_reports_and_leaves_unrelated_files() {
        let root = Scratch::new();
        let store = Store(root.0.clone());
        let unrelated = root.0.join("crash-user-notes.json");
        fs::write(&unrelated, b"keep this").unwrap();
        let not_a_report = store.report_path(&format!("{:032x}-00000000-0000000000000000", 0));
        fs::create_dir(&not_a_report).unwrap();
        let oversized = store.report_path(&format!("{:032x}-00000000-0000000000000000", 1));
        fs::write(&oversized, vec![0; 16 * 1024 + 1]).unwrap();

        // Fixed identifiers exercise ordering without depending on the clock.
        let _lock = store.lock_directory().unwrap();
        for i in 2..15 {
            store
                .write(
                    &format!("{i:032x}-00000000-0000000000000000"),
                    Report {
                        component: Component::Engine,
                        app_version: VERSION,
                        reason: Reason::UnexpectedExit,
                        exit_code: Some(i),
                        signal: None,
                    },
                )
                .unwrap();
        }
        let reports = store.entries(REPORT_PREFIX, ".json").unwrap();
        assert_eq!(reports.len(), 10);
        assert!(reports.iter().all(|(_, _, size)| *size <= 16 * 1024));
        assert!(reports.iter().map(|(_, _, size)| *size).sum::<u64>() <= 160 * 1024);
        for ((_, path, _), code) in reports.iter().zip(5..15) {
            assert_eq!(
                contents(path),
                json!({
                    "component": "engine", "app_version": VERSION,
                    "reason": "unexpected_exit", "exit_code": code,
                })
            );
        }
        assert!(!oversized.exists());
        assert!(not_a_report.is_dir());
        assert_eq!(fs::read(unrelated).unwrap(), b"keep this");
    }

    #[test]
    fn an_oversized_report_is_rejected_before_publication() {
        let root = Scratch::new();
        let store = Store(root.0.clone());
        let _lock = store.lock_directory().unwrap();
        let report = Report {
            component: Component::Shell,
            app_version: &"0".repeat(16 * 1024),
            reason: Reason::UncleanSession,
            exit_code: None,
            signal: None,
        };
        assert_eq!(
            store.write(&new_id(), report).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert!(store.entries(REPORT_PREFIX, ".json").unwrap().is_empty());
        assert!(store.entries(PENDING_PREFIX, ".tmp").unwrap().is_empty());
    }

    #[test]
    fn live_markers_are_untouched_and_recovery_is_idempotent() {
        let root = Scratch::new();
        let store = Store(root.0.clone());
        let (first, recovered) = store.start_session().unwrap();
        assert!(!recovered);
        let (second, recovered) = store.start_session().unwrap();
        assert!(!recovered);
        let first_path = first.path.clone();
        assert!(first_path.is_file());
        second.finish().unwrap();
        drop(first);

        let (third, recovered) = store.start_session().unwrap();
        assert!(recovered);
        assert!(!first_path.exists());
        let reports = store.entries(REPORT_PREFIX, ".json").unwrap();
        assert_eq!(reports.len(), 1);
        assert_eq!(
            contents(&reports[0].1),
            json!({
                "component": "shell", "app_version": VERSION, "reason": "unclean_session",
            })
        );
        third.finish().unwrap();

        let (fourth, recovered) = store.start_session().unwrap();
        assert!(!recovered);
        assert_eq!(store.entries(REPORT_PREFIX, ".json").unwrap(), reports);
        fourth.finish().unwrap();
        assert!(store.entries(SESSION_PREFIX, ".marker").unwrap().is_empty());
    }

    #[test]
    fn a_completed_session_left_on_disk_is_cleaned_up_without_a_report() {
        let root = Scratch::new();
        let store = Store(root.0.clone());
        let (mut marker, _) = store.start_session().unwrap();
        marker.observe(b'C').unwrap();
        let path = marker.path.clone();
        drop(marker);
        let (session, recovered) = store.start_session().unwrap();
        assert!(!recovered);
        assert!(!path.exists());
        assert!(store.entries(REPORT_PREFIX, ".json").unwrap().is_empty());
        session.finish().unwrap();
    }

    #[test]
    fn recovery_uses_observed_reasons_and_constrains_marker_text() {
        let root = Scratch::new();
        let store = Store(root.0.clone());
        let cases = [
            (
                b"P1.2.3".as_slice(),
                json!({
                    "component": "shell", "app_version": "1.2.3", "reason": "panic",
                }),
            ),
            (
                b"W1.2.3".as_slice(),
                json!({
                    "component": "shell", "app_version": "1.2.3", "reason": "watchdog", "exit_code": 2,
                }),
            ),
            (
                b"P/private/media.mp4".as_slice(),
                json!({
                    "component": "shell", "app_version": VERSION, "reason": "unclean_session",
                }),
            ),
        ];
        for (i, (marker, _)) in cases.iter().enumerate() {
            let path = root
                .0
                .join(format!("session-{i:032x}-00000000-0000000000000000.marker"));
            fs::write(path, marker).unwrap();
        }

        let (session, recovered) = store.start_session().unwrap();
        assert!(recovered);
        let reports = store.entries(REPORT_PREFIX, ".json").unwrap();
        assert_eq!(reports.len(), cases.len());
        for ((_, path, _), (_, expected)) in reports.iter().zip(cases) {
            assert_eq!(contents(path), expected);
        }
        session.finish().unwrap();
    }

    #[test]
    fn a_recovery_retry_reuses_the_report_after_publication() {
        let root = Scratch::new();
        let store = Store(root.0.clone());
        let (mut marker, _) = store.start_session().unwrap();
        marker.observe(b'P').unwrap();
        let marker_path = marker.path.clone();
        drop(marker);
        let data = fs::read(&marker_path).unwrap();
        let (next, recovered) = store.start_session().unwrap();
        assert!(recovered);
        let reports = store.entries(REPORT_PREFIX, ".json").unwrap();
        assert_eq!(contents(&reports[0].1)["reason"], "panic");
        // Recreate the state after publishing but before deleting the marker.
        fs::write(&marker_path, data).unwrap();
        let (last, recovered) = store.start_session().unwrap();
        assert!(recovered);
        assert!(!marker_path.exists());
        assert_eq!(store.entries(REPORT_PREFIX, ".json").unwrap(), reports);
        next.finish().unwrap();
        last.finish().unwrap();
    }
}
