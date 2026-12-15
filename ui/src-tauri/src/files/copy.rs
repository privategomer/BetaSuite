//! A save dialog authorizes one destination. Pin its parent and any
//! existing file so a changed link or a competing copy cannot inherit it.
use std::fs::{self, File};
use std::io::{self, ErrorKind};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::SystemTime;

use super::ErrorCode;
use serde_json::json;

pub(super) fn changed() -> ErrorCode {
    ErrorCode::new("ui.files.changed", json!({}))
}

fn protected() -> ErrorCode {
    ErrorCode::new("ui.files.protected", json!({}))
}

pub(super) fn failed(error: impl std::fmt::Display) -> ErrorCode {
    log::warn!("result copy failed: {error}");
    ErrorCode::new(
        "ui.files.save_failed",
        json!({"os_error": error.to_string()}),
    )
}

#[derive(Debug, PartialEq)]
struct Identity(u64, u64);

#[cfg(unix)]
fn identity(file: &File) -> io::Result<Identity> {
    use std::os::unix::fs::MetadataExt;
    let meta = file.metadata()?;
    Ok(Identity(meta.dev(), meta.ino()))
}

#[cfg(windows)]
fn identity(file: &File) -> io::Result<Identity> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
    };
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // The live handle and output buffer stay valid throughout the call.
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(Identity(
        info.dwVolumeSerialNumber.into(),
        (u64::from(info.nFileIndexHigh) << 32) | u64::from(info.nFileIndexLow),
    ))
}

fn directory_id(path: &Path) -> io::Result<Identity> {
    let mut options = File::options();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_BACKUP_SEMANTICS;
        options
            .access_mode(0)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS);
    }
    identity(&options.open(path)?)
}

#[derive(Debug, PartialEq)]
pub(super) struct Stamp {
    id: Identity,
    length: u64,
    modified: SystemTime,
}

impl Stamp {
    pub(super) fn of(file: &File) -> io::Result<Self> {
        let meta = file.metadata()?;
        Ok(Self {
            id: identity(file)?,
            length: meta.len(),
            modified: meta.modified()?,
        })
    }
}

#[derive(Debug, PartialEq)]
pub(super) struct Destination {
    pub path: PathBuf,
    directory: Identity,
    existing: Option<Stamp>,
}

impl Destination {
    pub fn inspect(chosen: &Path) -> Result<Self, ErrorCode> {
        let name = chosen.file_name().ok_or_else(protected)?;
        if !chosen.is_absolute() || chosen.to_str().is_none() {
            return Err(protected());
        }
        #[cfg(windows)]
        if name.to_string_lossy().contains(':') || name.to_string_lossy().ends_with([' ', '.']) {
            return Err(protected());
        }
        let parent = chosen
            .parent()
            .ok_or_else(protected)?
            .canonicalize()
            .map_err(failed)?;
        let path = parent.join(name);
        let directory = directory_id(&parent).map_err(failed)?;
        let existing = match path.symlink_metadata() {
            Ok(meta) if meta.is_file() => {
                Some(Stamp::of(&File::open(&path).map_err(failed)?).map_err(failed)?)
            }
            Ok(_) => return Err(protected()),
            Err(error) if error.kind() == ErrorKind::NotFound => None,
            Err(error) => return Err(failed(error)),
        };
        Ok(Self {
            path,
            directory,
            existing,
        })
    }

    pub fn protect(&self, path: &Path) -> Result<(), ErrorCode> {
        if !path.is_absolute() || self.path == path {
            return Err(protected());
        }
        // Check even missing names through directory aliases. An offline
        // original may have a catalog entry but no file identity.
        if let (Some(parent), Some(name)) = (path.parent(), path.file_name()) {
            if let Ok(parent) = parent.canonicalize() {
                let candidate = parent.join(name);
                if self.path == candidate
                    || (cfg!(windows)
                        && self.path.to_string_lossy().to_uppercase()
                            == candidate.to_string_lossy().to_uppercase())
                {
                    return Err(protected());
                }
            }
        }
        if let Some(existing) = &self.existing {
            match File::open(path) {
                Ok(file) if identity(&file).map_err(failed)? == existing.id => {
                    return Err(protected())
                }
                Err(err) if err.kind() != ErrorKind::NotFound => return Err(failed(err)),
                _ => {}
            }
        }
        Ok(())
    }
}

// A removable drive may support atomic moves without supporting hard links.
// Never fall back to check-then-rename: that loses competing destinations.
#[cfg(unix)]
pub(super) fn publish_new(stage: &Path, target: &Path) -> io::Result<()> {
    use std::{ffi::CString, os::unix::ffi::OsStrExt};
    let from = CString::new(stage.as_os_str().as_bytes())?;
    let to = CString::new(target.as_os_str().as_bytes())?;
    // Both paths are live, NUL-terminated and on the same volume.
    #[cfg(target_os = "linux")]
    let status = unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            from.as_ptr(),
            libc::AT_FDCWD,
            to.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    #[cfg(target_os = "macos")]
    let status = unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), libc::RENAME_EXCL) };
    if status == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

#[cfg(windows)]
pub(super) fn publish_new(stage: &Path, target: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::MoveFileExW;
    let wide = |path: &Path| {
        path.as_os_str()
            .encode_wide()
            .chain([0])
            .collect::<Vec<_>>()
    };
    let (from, to) = (wide(stage), wide(target));
    // Both paths stay valid through the call. Zero forbids replacement
    // and cross-volume copy fallback.
    if unsafe { MoveFileExW(from.as_ptr(), to.as_ptr(), 0) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

struct Stage {
    path: PathBuf,
    published: bool,
    id: Identity,
}

impl Stage {
    fn create(target: &Path, next: &AtomicU64) -> io::Result<(Self, File)> {
        let mut options = File::options();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        // A PID alone collides with other saves and abandoned files.
        for _ in 0..128 {
            let id = next.fetch_add(1, Ordering::Relaxed);
            let path = target.with_file_name(format!(".copy-{}-{id}.part", std::process::id()));
            // Even a destination named like a stage must appear only when complete.
            if path.as_os_str().eq_ignore_ascii_case(target.as_os_str()) {
                continue;
            }
            match options.open(&path) {
                Ok(file) => {
                    let id = identity(&file)?;
                    return Ok((
                        Self {
                            path,
                            id,
                            published: false,
                        },
                        file,
                    ));
                }
                Err(error) if error.kind() == ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(error),
            }
        }
        Err(ErrorKind::AlreadyExists.into())
    }

    fn owns_path(&self) -> bool {
        self.path
            .symlink_metadata()
            .is_ok_and(|meta| meta.is_file())
            && File::open(&self.path)
                .and_then(|file| identity(&file))
                .is_ok_and(|id| self.id == id)
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        if !self.published && self.owns_path() {
            if let Err(err) = fs::remove_file(&self.path) {
                log::warn!("cannot remove result copy stage: {err}");
            }
        }
    }
}

pub(super) fn copy_into_place(
    source: &mut File,
    target: &Destination,
    chosen: &Path,
    recheck: impl FnOnce() -> Result<(), ErrorCode>,
) -> Result<u64, ErrorCode> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    static PUBLISH: Mutex<()> = Mutex::new(());
    let before = Stamp::of(source).map_err(failed)?;
    if target
        .existing
        .as_ref()
        .is_some_and(|old| old.id == before.id)
    {
        return Err(protected());
    }
    let (mut stage, mut file) = Stage::create(&target.path, &NEXT).map_err(failed)?;
    let bytes = io::copy(source, &mut file).map_err(failed)?;
    file.sync_all().map_err(failed)?;
    drop(file);
    recheck()?;
    // Serialize just the final comparison and publish, never the dialog or copy.
    let _publish = PUBLISH.lock().map_err(|_| changed())?;
    if bytes != before.length
        || Stamp::of(source).map_err(failed)? != before
        || Destination::inspect(chosen)? != *target
        || !stage.owns_path()
    {
        return Err(changed());
    }
    if target.existing.is_some() {
        // Only the native overwrite dialog may authorize a replacement.
        fs::rename(&stage.path, &target.path).map_err(failed)?;
    } else {
        // Atomic no-replace even if a new file arrives after inspection.
        publish_new(&stage.path, &target.path).map_err(|err| match err.kind() {
            ErrorKind::AlreadyExists => changed(),
            _ => failed(err),
        })?;
    }
    stage.published = true;
    Ok(bytes)
}

#[test]
fn staging_skips_the_destination_and_abandoned_names() {
    let folder = std::env::temp_dir().join(format!("stages-{}", std::process::id()));
    fs::create_dir(&folder).unwrap();
    let name = |id| folder.join(format!(".copy-{}-{id}.part", std::process::id()));
    let target = name(0);
    fs::write(name(1), b"prior").unwrap();
    let (stage, file) = Stage::create(&target, &AtomicU64::new(0)).unwrap();
    assert!(!target.exists());
    assert_eq!(stage.path, name(2));
    drop(file);
    drop(stage);
    assert!(!name(2).exists());
    assert_eq!(fs::read(name(1)).unwrap(), b"prior");
    fs::remove_dir_all(folder).unwrap();
}
