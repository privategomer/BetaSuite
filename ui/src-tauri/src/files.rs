//! Files for the library and the player: choosing files and folders,
//! saving a result under a name the person picks, opening a library video
//! for playback, and reading a scrub strip the engine made.
//!
//! The shell opens every file picker, so the page holds no file-system
//! permission of its own. The strip reader hands over only what the
//! engine could have written: a canonical path in a `strips` folder whose
//! name is 32 lowercase hex digits and `.jpg` (betautils_catalog_strip).

use std::path::{Path, PathBuf};
use std::sync::mpsc;

use serde_json::json;
use tauri::ipc::Response;
use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{DialogExt, FileDialogBuilder};

use crate::engine::{Engine, ErrorCode};
use crate::video::{self, PlayableVideo};

mod copy;
mod results;
mod reveal;

/// The engine's cache folder for strips (betautils_catalog_strip.FOLDER_NAME).
const STRIP_FOLDER: &str = "strips";
/// A strip of 600 small tiles is a few hundred KiB.
const STRIP_MAX_BYTES: u64 = 16 * 1024 * 1024;

fn is_strip_name(name: &str) -> bool {
    match name.strip_suffix(".jpg") {
        Some(stem) => {
            stem.len() == 32
                && stem
                    .bytes()
                    .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        }
        None => false,
    }
}

/// The canonical path, when it names a strip image the engine wrote.
pub fn checked_strip(path: &Path) -> Option<PathBuf> {
    let path = path.canonicalize().ok()?;
    let name = path.file_name()?.to_str()?;
    let folder = path.parent()?.file_name()?.to_str()?;
    if folder != STRIP_FOLDER || !is_strip_name(name) {
        return None;
    }
    let meta = path.metadata().ok()?;
    if !meta.is_file() || meta.len() > STRIP_MAX_BYTES {
        return None;
    }
    Some(path)
}

/// The bytes of one scrub strip, for the page to show from a `data:` URL.
#[tauri::command]
pub fn strip_image(path: String) -> Result<Response, ErrorCode> {
    let Some(path) = checked_strip(Path::new(&path)) else {
        log::warn!("refused a strip path: {path}");
        return Err(ErrorCode::new("ui.strip.unreadable", json!({})));
    };
    match std::fs::read(&path) {
        Ok(bytes) => {
            log::trace!("strip {} ({} bytes)", path.display(), bytes.len());
            Ok(Response::new(bytes))
        }
        Err(error) => {
            log::warn!("cannot read strip {}: {error}", path.display());
            Err(ErrorCode::new("ui.strip.unreadable", json!({})))
        }
    }
}

fn parented(
    app: &AppHandle,
    dialog: FileDialogBuilder<tauri::Wry>,
) -> FileDialogBuilder<tauri::Wry> {
    match app.get_webview_window("main") {
        Some(window) => dialog.set_parent(&window),
        None => dialog,
    }
}

/// Waits for a dialog's answer off the async runtime's threads.
async fn answer<T: Send + 'static>(receiver: mpsc::Receiver<T>) -> Result<T, ErrorCode> {
    tauri::async_runtime::spawn_blocking(move || receiver.recv())
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorCode::new("ui.video.dialog_failed", json!({})))
}

fn strings(paths: Vec<tauri_plugin_dialog::FilePath>) -> Vec<String> {
    paths
        .into_iter()
        .filter_map(|path| path.into_path().ok())
        .map(|path| path.to_string_lossy().into_owned())
        .collect()
}

pub(crate) async fn pick_local_file(
    app: &AppHandle,
    title: String,
    filter: String,
    extension: &str,
) -> Result<Option<PathBuf>, String> {
    let (sender, receiver) = mpsc::channel();
    let dialog = parented(
        app,
        app.dialog()
            .file()
            .set_title(title)
            .add_filter(filter, &[extension]),
    );
    dialog.pick_file(move |picked| {
        let _ = sender.send(picked);
    });
    answer(receiver)
        .await
        .map_err(|error| format!("{error:?}"))?
        .map(|path| path.into_path().map_err(|error| error.to_string()))
        .transpose()
}

/// The native dialog for adding videos to the library: one or more files.
/// An empty list when cancelled.
#[tauri::command]
pub async fn pick_files(
    app: AppHandle,
    title: String,
    filter_name: String,
    extensions: Vec<String>,
) -> Result<Vec<String>, ErrorCode> {
    let (sender, receiver) = mpsc::channel();
    let extensions: Vec<&str> = extensions.iter().map(String::as_str).collect();
    let dialog = parented(
        &app,
        app.dialog()
            .file()
            .set_title(title)
            .add_filter(filter_name, &extensions),
    );
    dialog.pick_files(move |picked| {
        let _ = sender.send(picked.unwrap_or_default());
    });
    let picked = strings(answer(receiver).await?);
    log::info!("{} file(s) chosen to add", picked.len());
    Ok(picked)
}

/// The native dialog for a folder to watch. None when cancelled.
#[tauri::command]
pub async fn pick_folder(app: AppHandle, title: String) -> Result<Option<String>, ErrorCode> {
    let (sender, receiver) = mpsc::channel();
    let dialog = parented(&app, app.dialog().file().set_title(title));
    dialog.pick_folder(move |picked| {
        let _ = sender.send(picked);
    });
    let picked = answer(receiver)
        .await?
        .and_then(|path| path.into_path().ok())
        .map(|path| path.to_string_lossy().into_owned());
    log::info!("folder chosen: {}", picked.is_some());
    Ok(picked)
}

#[tauri::command]
pub async fn show_result(app: AppHandle, item: String, source: String) -> Result<(), ErrorCode> {
    tauri::async_runtime::spawn_blocking(move || {
        let engine = app.state::<Engine>();
        results::Selection {
            item: &item,
            source: Path::new(&source),
            request: &|name, data| engine.request(name, data),
        }
        .show(reveal::show)
    })
    .await
    .map_err(|_| ErrorCode::new("ui.files.reveal_failed", json!({})))?
}

/// Only this picker can authorize a destination or an overwrite.
/// A warning can answer for this one attempt only.
#[tauri::command]
pub async fn save_as(
    app: AppHandle,
    item: String,
    source: String,
    title: String,
    default_name: String,
    warning: tauri::ipc::Channel<serde_json::Value>,
) -> Result<Option<String>, ErrorCode> {
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::time::Duration;
    use tauri::Listener;
    static NEXT: AtomicU64 = AtomicU64::new(0);
    tauri::async_runtime::spawn_blocking(move || {
        let engine = app.state::<Engine>();
        let selected = results::Selection {
            item: &item,
            source: Path::new(&source),
            request: &|name, data| engine.request(name, data),
        };
        selected.save(
            || {
                let dialog = parented(
                    &app,
                    app.dialog()
                        .file()
                        .set_title(&title)
                        .set_file_name(default_name),
                );
                dialog
                    .blocking_save_file()
                    .map(|picked| picked.into_path().map_err(copy::failed))
                    .transpose()
            },
            |chosen, watch| {
                let reply = format!("copy-decision-{}", NEXT.fetch_add(1, Ordering::Relaxed));
                let (sender, receiver) = mpsc::channel();
                let listener = app.once(reply.clone(), move |event| {
                    let _ = sender.send(event.payload() == "true");
                });
                // A closed or unresponsive page cannot leave a worker and
                // an open result waiting indefinitely for permission.
                let decision = warning
                    .send(json!({"path": chosen, "watch": watch, "reply": reply}))
                    .ok()
                    .and_then(|()| receiver.recv_timeout(Duration::from_secs(300)).ok());
                app.unlisten(listener);
                decision.ok_or_else(copy::changed)
            },
        )
    })
    .await
    .map_err(copy::failed)?
}

/// Opens a library video (a result or a source the engine listed) for the
/// player: the one file is allowed, as a chosen one is.
#[tauri::command]
pub fn open_video(app: AppHandle, path: String) -> Result<PlayableVideo, ErrorCode> {
    video::allow(&app, Path::new(&path))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn copy_into_place(source: &Path, chosen: &Path) -> Result<u64, ErrorCode> {
        let mut file = fs::File::open(source).unwrap();
        let destination = copy::Destination::inspect(chosen)?;
        copy::copy_into_place(&mut file, &destination, chosen, || Ok(()))
    }

    const NAME: &str = "0123456789abcdef0123456789abcdef.jpg";

    fn folder(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("betasuite-files-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join(STRIP_FOLDER)).unwrap();
        fs::create_dir_all(dir.join("elsewhere")).unwrap();
        dir
    }

    #[test]
    fn strip_names() {
        assert!(is_strip_name(NAME));
        assert!(!is_strip_name(&NAME.replace(".jpg", ".json")));
        assert!(!is_strip_name(&NAME.to_uppercase().replace(".JPG", ".jpg")));
        assert!(!is_strip_name(&NAME[1..]));
        assert!(!is_strip_name("../x.jpg"));
    }

    #[test]
    fn accepts_only_strips_in_their_folder() {
        let dir = folder("strips");
        let good = dir.join(STRIP_FOLDER).join(NAME);
        fs::write(&good, b"jpg").unwrap();
        assert!(checked_strip(&good).is_some());
        let elsewhere = dir.join("elsewhere").join(NAME);
        fs::write(&elsewhere, b"jpg").unwrap();
        assert!(checked_strip(&elsewhere).is_none());
        let climbing = dir
            .join(STRIP_FOLDER)
            .join("..")
            .join("elsewhere")
            .join(NAME);
        assert!(checked_strip(&climbing).is_none());
        let missing = dir.join(STRIP_FOLDER).join(NAME.replace('0', "1"));
        assert!(checked_strip(&missing).is_none());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn copy_preserves_existing_stage_and_rejects_source_aliases() {
        let dir = folder("collision");
        let source = dir.join("keyed result.mp4");
        let target = dir.join("copy.mp4");
        let prior = dir.join(format!(".copy.mp4.{}.part", std::process::id()));
        fs::write(&source, b"result").unwrap();
        fs::write(&prior, b"prior").unwrap();
        copy_into_place(&source, &target).unwrap();
        assert_eq!(fs::read(&prior).unwrap(), b"prior");
        assert!(copy_into_place(&source, &source).is_err());
        let alias = dir.join("alias.mp4");
        fs::hard_link(&source, &alias).unwrap();
        assert!(copy_into_place(&source, &alias).is_err());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn copy_into_place_leaves_the_whole_file_or_nothing() {
        let dir = folder("copy");
        let source = dir.join("elsewhere").join("result.mp4");
        fs::write(&source, b"video bytes").unwrap();
        let target = dir.join("saved.mp4");
        assert_eq!(copy_into_place(&source, &target).unwrap(), 11);
        assert_eq!(fs::read(&target).unwrap(), b"video bytes");
        assert!(source.exists(), "the result stays where it is");

        let nowhere = dir.join("no-such-folder").join("saved.mp4");
        assert!(copy_into_place(&source, &nowhere).is_err());
        let leftovers: Vec<_> = fs::read_dir(&dir)
            .unwrap()
            .filter_map(Result::ok)
            .filter(|entry| entry.file_name().to_string_lossy().ends_with(".part"))
            .collect();
        assert!(leftovers.is_empty());
        let _ = fs::remove_dir_all(&dir);
    }
}
