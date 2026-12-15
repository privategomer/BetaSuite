//! The page names a catalog result. Only the native picker supplies a
//! destination, and only the engine supplies protected paths and watches.
use std::fs::File;
use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde_json::{json, Value};

use super::copy::{changed, copy_into_place, failed, Destination, Stamp};
use super::ErrorCode;

#[derive(Deserialize)]
struct Entry {
    path: PathBuf,
}

#[derive(Deserialize)]
struct Output {
    path: PathBuf,
    present: bool,
}

#[derive(Deserialize)]
struct Detail {
    item: String,
    locations: Vec<Entry>,
    output_files: Vec<Output>,
    #[serde(default)]
    preview_files: Vec<Entry>,
}

#[derive(Deserialize)]
struct Folder {
    path: PathBuf,
    available: bool,
}

#[derive(Deserialize)]
struct Folders {
    folders: Vec<Folder>,
}

#[derive(Clone, Copy, Debug, PartialEq, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub(super) enum Watch {
    Outside,
    Watched,
    Uncertain,
}

type Request<'a> = dyn Fn(&str, Value) -> Result<Value, ErrorCode> + 'a;

pub(super) struct Selection<'a> {
    pub item: &'a str,
    pub source: &'a Path,
    pub request: &'a Request<'a>,
}

impl Selection<'_> {
    fn open(&self) -> Result<(Detail, File), ErrorCode> {
        let reply = (self.request)("catalog.get", json!({"item": self.item}))?;
        let detail: Detail = serde_json::from_value(reply).map_err(|_| changed())?;
        if detail.item != self.item
            || !self.source.is_absolute()
            || !detail
                .output_files
                .iter()
                .any(|output| output.present && output.path.as_os_str() == self.source.as_os_str())
            || !self
                .source
                .symlink_metadata()
                .is_ok_and(|meta| meta.is_file())
        {
            return Err(changed());
        }
        let file = File::open(self.source).map_err(|_| changed())?;
        Ok((detail, file))
    }

    pub fn show(&self, reveal: impl FnOnce(&Path) -> Result<(), String>) -> Result<(), ErrorCode> {
        let _selected = self.open()?;
        reveal(self.source).map_err(|error| {
            log::warn!("cannot reveal result: {error}");
            ErrorCode::new("ui.files.reveal_failed", json!({}))
        })
    }

    fn watched(&self, chosen: &Path, target: &Destination) -> Result<Watch, ErrorCode> {
        let reply = (self.request)("catalog.folders", json!({})).map_err(|error| {
            log::warn!("cannot verify watched folders: {}", error.code);
            unknown()
        })?;
        let folders: Folders = serde_json::from_value(reply).map_err(|_| unknown())?;
        let mut status = Watch::Outside;
        for folder in folders.folders {
            if !folder.path.is_absolute() {
                return Err(unknown());
            }
            // A lexical match remains positive even when a link leads out
            // of a watch. Offline roots may hide an alias, so ask separately.
            if within(chosen, &folder.path) {
                return Ok(Watch::Watched);
            }
            if !folder.available || !folder.path.is_dir() {
                status = Watch::Uncertain;
                continue;
            }
            match folder.path.canonicalize() {
                Ok(root) if within(&target.path, &root) => return Ok(Watch::Watched),
                Ok(_) => {}
                Err(_) => status = Watch::Uncertain,
            }
        }
        Ok(status)
    }

    pub fn save(
        &self,
        pick: impl FnOnce() -> Result<Option<PathBuf>, ErrorCode>,
        confirm: impl FnOnce(&Path, Watch) -> Result<bool, ErrorCode>,
    ) -> Result<Option<String>, ErrorCode> {
        let (initial, mut source) = self.open()?;
        let stamp = Stamp::of(&source).map_err(failed)?;
        let Some(chosen) = pick()? else {
            return Ok(None);
        };
        let target = Destination::inspect(&chosen)?;
        initial.protect(&target)?;
        let watched = self.watched(&chosen, &target)?;
        if watched != Watch::Outside && !confirm(&chosen, watched)? {
            log::info!("result copy declined ({watched:?})");
            return Ok(None);
        }
        // The save dialog, warning and a large copy all leave time for a
        // rescan, a watch change or an alias to be redirected.
        let recheck = || {
            let (detail, current) = self.open()?;
            detail.protect(&target)?;
            if Stamp::of(&current).map_err(failed)? != stamp
                || self.watched(&chosen, &target)? != watched
                || Destination::inspect(&chosen)? != target
            {
                return Err(changed());
            }
            Ok(())
        };
        recheck()?;
        let bytes = copy_into_place(&mut source, &target, &chosen, recheck)?;
        log::info!("saved result copy ({bytes} bytes, watch={watched:?})");
        Ok(Some(chosen.to_string_lossy().into_owned()))
    }
}

impl Detail {
    fn protect(&self, target: &Destination) -> Result<(), ErrorCode> {
        for entry in self.locations.iter().chain(&self.preview_files) {
            target.protect(&entry.path)?;
        }
        for output in &self.output_files {
            target.protect(&output.path)?;
        }
        Ok(())
    }
}

fn unknown() -> ErrorCode {
    ErrorCode::new("ui.files.watch_unknown", json!({}))
}

fn within(path: &Path, root: &Path) -> bool {
    path.starts_with(root) || (cfg!(windows) && windows_within(path, root))
}

fn windows_within(path: &Path, root: &Path) -> bool {
    // The picker can return ordinary paths while canonicalization uses
    // verbatim drive or UNC paths. Match whole components in both forms.
    let key = |path: &Path| {
        let text = path.to_string_lossy().replace('/', r"\").to_uppercase();
        if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
            format!(r"\\{rest}")
        } else {
            text.strip_prefix(r"\\?\").unwrap_or(&text).to_owned()
        }
    };
    key(path)
        .strip_prefix(key(root).trim_end_matches('\\'))
        .is_some_and(|tail| tail.is_empty() || tail.starts_with('\\'))
}

#[cfg(test)]
mod tests;
