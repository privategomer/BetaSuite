//! Where the shell keeps its own files, by the same rules as the engine's
//! betautils_paths.py, so both find the same folders:
//!
//! | kind   | Linux                                   | Windows                          | macOS                                          |
//! |--------|-----------------------------------------|----------------------------------|------------------------------------------------|
//! | state  | `$XDG_STATE_HOME/betasuite`             | `%LOCALAPPDATA%\BetaSuite\state`  | `~/Library/Application Support/BetaSuite/state` |
//! | config | `$XDG_CONFIG_HOME/betasuite`            | `%LOCALAPPDATA%\BetaSuite\config` | `~/Library/Application Support/BetaSuite/config` |
//! | data   | `$XDG_DATA_HOME/betasuite/data`         | `%LOCALAPPDATA%\BetaSuite\data`   | `~/Library/Application Support/BetaSuite/data`  |
//! | cache  | `$XDG_CACHE_HOME/betasuite`             | `%LOCALAPPDATA%\BetaSuite\cache`  | `~/Library/Caches/BetaSuite`                   |
//!
//! The cache folder is `BETASUITE_CACHE_DIR` when set (absolute), else the
//! local config's `cache_dir`, else the default above. The state folder is
//! the one the engine uses for its logs, so both logs end up side by side.
//!
//! An environment variable that is empty or relative is ignored, as the
//! XDG base directory rules ask.

use std::env;
use std::ffi::OsString;
use std::fs;
use std::path::PathBuf;

/// Reads one environment variable; the real environment, or a test's.
pub type EnvFn<'a> = &'a dyn Fn(&str) -> Option<OsString>;

fn real_env(name: &str) -> Option<OsString> {
    env::var_os(name)
}

fn absolute(env: EnvFn, name: &str) -> Option<PathBuf> {
    let value = PathBuf::from(env(name)?);
    value.is_absolute().then_some(value)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    State,
    Config,
    Data,
    Cache,
}

#[cfg(windows)]
fn default_dir(kind: Kind, env: EnvFn) -> Option<PathBuf> {
    let local = absolute(env, "LOCALAPPDATA")
        .or_else(|| Some(absolute(env, "USERPROFILE")?.join("AppData").join("Local")))?;
    let name = match kind {
        Kind::State => "state",
        Kind::Config => "config",
        Kind::Data => "data",
        Kind::Cache => "cache",
    };
    Some(local.join("BetaSuite").join(name))
}

#[cfg(target_os = "macos")]
fn default_dir(kind: Kind, env: EnvFn) -> Option<PathBuf> {
    let home = absolute(env, "HOME")?;
    if kind == Kind::Cache {
        return Some(home.join("Library").join("Caches").join("BetaSuite"));
    }
    let name = match kind {
        Kind::State => "state",
        Kind::Config => "config",
        _ => "data",
    };
    Some(
        home.join("Library")
            .join("Application Support")
            .join("BetaSuite")
            .join(name),
    )
}

#[cfg(all(unix, not(target_os = "macos")))]
fn default_dir(kind: Kind, env: EnvFn) -> Option<PathBuf> {
    let (variable, default): (&str, &[&str]) = match kind {
        Kind::State => ("XDG_STATE_HOME", &[".local", "state"]),
        Kind::Config => ("XDG_CONFIG_HOME", &[".config"]),
        Kind::Data => ("XDG_DATA_HOME", &[".local", "share"]),
        Kind::Cache => ("XDG_CACHE_HOME", &[".cache"]),
    };
    let base = absolute(env, variable).or_else(|| {
        let mut home = absolute(env, "HOME")?;
        home.extend(default);
        Some(home)
    })?;
    let app = base.join("betasuite");
    Some(if kind == Kind::Data {
        app.join("data")
    } else {
        app
    })
}

/// The local config file the engine reads: `BETASUITE_LOCAL_CONFIG`
/// (`none`, `off` or empty for none), else betaconfig_local.py in the
/// config folder.
fn local_config_file(env: EnvFn) -> Option<PathBuf> {
    if let Some(value) = env("BETASUITE_LOCAL_CONFIG") {
        let text = value.to_string_lossy().trim().to_lowercase();
        if text.is_empty() || text == "none" || text == "off" {
            return None;
        }
        return Some(PathBuf::from(value));
    }
    Some(default_dir(Kind::Config, env)?.join("betaconfig_local.py"))
}

/// A Python string literal at the start of `text` (plain or `r`-prefixed,
/// either quote; escapes limited to a backslash or quote), and the rest.
fn string_literal(text: &str) -> Option<(String, &str)> {
    let (raw, text) = match text.strip_prefix(['r', 'R']) {
        Some(rest) => (true, rest),
        None => (false, text),
    };
    let quote = text.chars().next().filter(|c| *c == '\'' || *c == '"')?;
    let body = &text[1..];
    let mut value = String::new();
    let mut chars = body.char_indices();
    while let Some((at, c)) = chars.next() {
        if c == quote {
            return Some((value, &body[at + 1..]));
        }
        if c == '\\' && !raw {
            match chars.next()? {
                (_, escaped @ ('\\' | '\'' | '"')) => value.push(escaped),
                _ => return None,
            }
        } else {
            value.push(c);
        }
    }
    None
}

/// `cache_dir = '<absolute folder>'` from a local config: the last
/// top-level assignment, when it is one string literal. The engine reads
/// the file as Python literals; a value this reading does not understand
/// counts as unset, as an unusable value does there.
pub fn parse_cache_setting(text: &str) -> Option<PathBuf> {
    let mut found = None;
    for line in text.lines() {
        let Some(rest) = line.strip_prefix("cache_dir") else {
            continue;
        };
        let Some(value) = rest.trim_start().strip_prefix('=') else {
            continue;
        };
        found = string_literal(value.trim()).and_then(|(path, after)| {
            let after = after.trim();
            (after.is_empty() || after.starts_with('#')).then(|| PathBuf::from(path))
        });
    }
    found.filter(|path| path.is_absolute())
}

fn cache_dir_with(env: EnvFn) -> Option<PathBuf> {
    if let Some(dir) = absolute(env, "BETASUITE_CACHE_DIR") {
        return Some(dir);
    }
    let setting = local_config_file(env)
        .and_then(|file| fs::read_to_string(file).ok())
        .and_then(|text| parse_cache_setting(&text));
    setting.or_else(|| default_dir(Kind::Cache, env))
}

pub fn state_dir() -> Option<PathBuf> {
    default_dir(Kind::State, &real_env)
}

pub fn log_dir() -> Option<PathBuf> {
    Some(state_dir()?.join("logs"))
}

pub fn data_dir() -> Option<PathBuf> {
    default_dir(Kind::Data, &real_env)
}

// The removal admission lock and progress log survive removal of the profile.
#[cfg(target_os = "linux")]
pub fn uninstall_dir() -> Option<PathBuf> {
    Some(state_dir()?.with_file_name("betasuite-uninstall"))
}

#[cfg(windows)]
pub fn uninstall_dir() -> Option<PathBuf> {
    Some(state_dir()?.parent()?.parent()?.join("BetaSuite-uninstall"))
}

pub fn cache_dir() -> Option<PathBuf> {
    cache_dir_with(&real_env)
}

#[cfg(test)]
mod unit {
    use super::*;
    use std::collections::HashMap;

    fn env_of(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<OsString> {
        let map: HashMap<String, OsString> = pairs
            .iter()
            .map(|(k, v)| ((*k).to_owned(), OsString::from(*v)))
            .collect();
        move |name: &str| map.get(name).cloned()
    }

    #[test]
    fn cache_setting_reads_the_last_plain_absolute_string() {
        let text = "cache_dir = '/first'\nx = 1\ncache_dir = \"/second\"  # moved\n";
        assert_eq!(parse_cache_setting(text), Some(PathBuf::from("/second")));
        assert_eq!(parse_cache_setting("cache_dir = 'relative'"), None);
        assert_eq!(parse_cache_setting("cache_dir = None"), None);
        assert_eq!(parse_cache_setting("cache_dir = '/a' + '/b'"), None);
        assert_eq!(parse_cache_setting("  cache_dir = '/indented'"), None);
        assert_eq!(parse_cache_setting("cache_dirs = '/other'"), None);
        assert_eq!(
            parse_cache_setting("cache_dir = '/x'\ncache_dir = None"),
            None
        );
        assert_eq!(parse_cache_setting(""), None);
        assert_eq!(
            parse_cache_setting(r"cache_dir = '/a\\b\'c'"),
            Some(PathBuf::from("/a\\b'c"))
        );
        assert_eq!(
            parse_cache_setting(r"cache_dir = r'/raw\n'"),
            Some(PathBuf::from(r"/raw\n"))
        );
        assert_eq!(parse_cache_setting(r"cache_dir = '/bad\n'"), None);
        assert_eq!(parse_cache_setting("cache_dir = '/unclosed"), None);
    }

    #[cfg(all(unix, not(target_os = "macos")))]
    #[test]
    fn linux_folders_follow_xdg_and_overrides() {
        let env = env_of(&[
            ("HOME", "/home/u"),
            ("XDG_DATA_HOME", "/x/data"),
            ("XDG_CACHE_HOME", "relative/is/ignored"),
            ("BETASUITE_LOCAL_CONFIG", "none"),
        ]);
        assert_eq!(
            default_dir(Kind::Data, &env),
            Some(PathBuf::from("/x/data/betasuite/data"))
        );
        assert_eq!(
            cache_dir_with(&env),
            Some(PathBuf::from("/home/u/.cache/betasuite"))
        );
        assert_eq!(
            default_dir(Kind::State, &env),
            Some(PathBuf::from("/home/u/.local/state/betasuite"))
        );
        let env = env_of(&[("HOME", "/home/u"), ("BETASUITE_CACHE_DIR", "/big/cache")]);
        assert_eq!(cache_dir_with(&env), Some(PathBuf::from("/big/cache")));
    }

    #[cfg(all(unix, not(target_os = "macos")))]
    #[test]
    fn the_cache_setting_comes_from_the_local_config() {
        let dir = env::temp_dir().join(format!("betasuite-paths-test-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("local.py");
        fs::write(&file, "cache_dir = '/set/by/user'\n").unwrap();
        let env = env_of(&[
            ("HOME", "/home/u"),
            ("BETASUITE_LOCAL_CONFIG", file.to_str().unwrap()),
        ]);
        assert_eq!(cache_dir_with(&env), Some(PathBuf::from("/set/by/user")));
        let env = env_of(&[
            ("HOME", "/home/u"),
            ("BETASUITE_LOCAL_CONFIG", file.to_str().unwrap()),
            ("BETASUITE_CACHE_DIR", "/variable/wins"),
        ]);
        assert_eq!(cache_dir_with(&env), Some(PathBuf::from("/variable/wins")));
        let _ = fs::remove_dir_all(&dir);
    }
}
