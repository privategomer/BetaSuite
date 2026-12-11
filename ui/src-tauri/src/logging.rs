//! The shell's log: five levels (trace, debug, info, warn, error), one file
//! at the file level and the terminal at the console level. Lines look
//! like the engine's log:
//!
//! ```text
//! YYYY-MM-DD hh:mm:ss,mmm [INFO ] app: BetaSuite <version> starting
//! ```
//!
//! The shell's own records (its modules, and the targets in OWN_TARGETS)
//! follow the chosen levels. Other crates (tauri, wry, tao) are held to
//! warn and above unless the file level is trace, so their chatter never
//! drowns the app's own debug output.

use std::io::{self, Write};
use std::path::PathBuf;
use std::sync::Mutex;

use log::{Level, LevelFilter, Log, Metadata, Record};

use crate::cli::Options;
use crate::paths;
use crate::retention::Stream;

const CRATE: &str = "betasuite_lib";

/// Targets the shell logs under on purpose: the page, the engine's stderr,
/// and panics.
const OWN_TARGETS: &[&str] = &["page", "engine", "panic"];

struct Logger {
    file: Mutex<Option<Stream>>,
    file_level: LevelFilter,
    console_level: LevelFilter,
}

fn is_own(target: &str) -> bool {
    target == CRATE || target.starts_with("betasuite_lib::") || OWN_TARGETS.contains(&target)
}

/// The level a record from `target` is held to, given the level chosen for
/// the shell's own records.
fn cap(target: &str, chosen: LevelFilter) -> LevelFilter {
    if is_own(target) || chosen == LevelFilter::Trace {
        chosen
    } else {
        chosen.min(LevelFilter::Warn)
    }
}

fn display_target(target: &str) -> &str {
    match target.strip_prefix("betasuite_lib::") {
        Some(rest) => rest,
        None if target == CRATE => "app",
        None => target,
    }
}

fn level_name(level: Level) -> &'static str {
    match level {
        Level::Trace => "TRACE",
        Level::Debug => "DEBUG",
        Level::Info => "INFO",
        Level::Warn => "WARN",
        Level::Error => "ERROR",
    }
}

fn format_line(record: &Record) -> String {
    format!(
        "{} [{:<5}] {}: {}\n",
        chrono::Local::now().format("%Y-%m-%d %H:%M:%S,%3f"),
        level_name(record.level()),
        display_target(record.target()),
        record.args()
    )
}

impl Log for Logger {
    fn enabled(&self, metadata: &Metadata) -> bool {
        let target = metadata.target();
        metadata.level() <= cap(target, self.file_level).max(cap(target, self.console_level))
    }

    fn log(&self, record: &Record) {
        if !self.enabled(record.metadata()) {
            return;
        }
        let line = format_line(record);
        let target = record.target();
        if record.level() <= cap(target, self.file_level) {
            if let Ok(mut file) = self.file.lock() {
                if let Some(file) = file.as_mut() {
                    if let Some(error) = file.append(line.as_bytes()) {
                        // The file logger cannot report a failure through itself.
                        let _ = writeln!(io::stderr().lock(), "cannot append the UI log: {error}");
                    }
                }
            }
        }
        if record.level() <= cap(target, self.console_level) {
            let _ = io::stdout().lock().write_all(line.as_bytes());
        }
    }

    fn flush(&self) {
        let _ = io::stdout().flush();
    }
}

/// What `init` did about the log file, for the first lines of the log.
pub struct LogFile {
    pub path: Option<PathBuf>,
    pub error: Option<String>,
}

fn open(options: &Options) -> (Option<Stream>, LogFile) {
    let path = match options
        .log_file
        .clone()
        .or_else(|| Some(paths::log_dir()?.join("ui.log")))
    {
        Some(path) => path,
        None => {
            let error = Some("no state folder (HOME or LOCALAPPDATA is not set)".to_owned());
            return (None, LogFile { path: None, error });
        }
    };
    let mut file = Stream::new(path.clone(), false);
    let error = file.prepare().err().map(|error| error.to_string());
    (
        Some(file),
        LogFile {
            path: Some(path),
            error,
        },
    )
}

/// Installs the logger and a panic hook that logs the panic before the
/// default hook runs. Call once, first thing.
pub fn init(options: &Options) -> LogFile {
    let (file, outcome) = open(options);
    let logger = Logger {
        file: Mutex::new(file),
        file_level: options.log_level,
        console_level: options.console_level,
    };
    if log::set_boxed_logger(Box::new(logger)).is_ok() {
        log::set_max_level(options.log_level.max(options.console_level));
    }
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        crate::crash::observe_panic();
        log::error!(target: "panic", "{info}");
        log::logger().flush();
        default_hook(info);
    }));
    outcome
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::retention::tests::{assert_caps, Scratch};
    use std::fs;

    #[test]
    fn actual_log_sink_repairs_legacy_files_and_rotates_while_open() {
        let root = Scratch::new();
        let path = root.0.join("ui.log");
        let legacy = format!("{}\nlegacy\n", "x".repeat(10 * 1024 * 1024));
        for name in ["ui.log", "ui.log.1", "ui.log.2"] {
            fs::write(root.0.join(name), &legacy).unwrap();
        }
        let options = Options {
            log_file: Some(path.clone()),
            console_level: LevelFilter::Off,
            ..Options::default()
        };
        let (file, outcome) = open(&options);
        assert!(outcome.error.is_none());
        assert_caps(&path);
        assert_eq!(fs::read_to_string(&path).unwrap(), "legacy\n");
        let logger = Logger {
            file: Mutex::new(file),
            file_level: options.log_level,
            console_level: options.console_level,
        };
        let padding = "é".repeat(3 * 1024 * 1024);
        for id in 0..4 {
            logger.log(
                &Record::builder()
                    .level(Level::Info)
                    .target(CRATE)
                    .args(format_args!("ui-record-{id} {padding}"))
                    .build(),
            );
            assert_caps(&path);
        }
        for (id, name) in ["ui.log.2", "ui.log.1", "ui.log"].iter().enumerate() {
            let text = fs::read_to_string(root.0.join(name)).unwrap();
            assert!(text.contains(&format!("ui-record-{} ", id + 1)));
            assert!(text.ends_with('\n'));
        }
    }
}
