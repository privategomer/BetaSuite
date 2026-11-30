//! A resumable download of one pinned file, by the same rules as the
//! engine's model installer (betautils_models.py `_fetch` and `_place`):
//!
//! * the partial file is `<name>.part`; a later attempt asks for the rest
//!   with `Range: bytes=<kept>-`
//! * a 206 whose Content-Range starts at the kept length is appended; a 200
//!   (a server that ignores Range) starts over; a 206 at another offset
//!   deletes the part, since it cannot be trusted to line up
//! * a body that ends early or a lost connection keeps the part for a resume
//! * a body that grows past the pinned size, or a first chunk that looks
//!   like an HTML page, deletes the part
//! * the file is moved into place only once its SHA-256 is the pinned one;
//!   a wrong hash deletes it

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use sha2::{Digest, Sha256};

const CHUNK_BYTES: usize = 64 * 1024;

/// Sent with every request: the app's name, nothing about the user.
const USER_AGENT: &str = "BetaSuite-setup";

/// Connecting, and waiting for the answer's headers.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(30);

/// The body budget: a base plus the file at a slow but working rate. ureq
/// has no per-read timeout, so a stalled connection ends here as a lost
/// one and keeps its part.
const BODY_BASE: Duration = Duration::from_secs(120);
const SLOWEST_BYTES_PER_SECOND: u64 = 25_000;

/// One pinned file.
#[derive(Clone, Debug)]
pub struct Remote {
    pub url: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Debug)]
pub enum DownloadError {
    /// No connection, a reset, a timeout, or a body cut short. The part stays.
    Network,
    /// An HTTP status other than 200 or the 206 asked for.
    Http,
    /// The server sent a page instead of the file. The part is deleted.
    NotAFile,
    /// Too long, or not the pinned file. The part is deleted.
    HashMismatch,
    /// The caller asked to stop. The part stays.
    Stopped,
    /// The part or the final file could not be written.
    Io(io::Error),
}

impl From<io::Error> for DownloadError {
    fn from(error: io::Error) -> Self {
        DownloadError::Io(error)
    }
}

pub fn part_path(dest: &Path) -> PathBuf {
    let mut name = dest.file_name().unwrap_or_default().to_os_string();
    name.push(".part");
    dest.with_file_name(name)
}

fn size_of(path: &Path) -> Option<u64> {
    fs::metadata(path).ok().map(|meta| meta.len())
}

fn discard(path: &Path) {
    if let Err(error) = fs::remove_file(path) {
        if error.kind() != io::ErrorKind::NotFound {
            log::warn!("could not delete {}: {error}", path.display());
        }
    }
}

fn looks_like_html(chunk: &[u8]) -> bool {
    chunk
        .iter()
        .find(|byte| !byte.is_ascii_whitespace())
        .is_some_and(|byte| *byte == b'<')
}

/// The first byte a `Content-Range: bytes A-B/N` answer starts at.
fn range_start(value: Option<&str>) -> Option<u64> {
    let (unit, rest) = value?.trim().split_once(' ')?;
    if unit.trim() != "bytes" {
        return None;
    }
    rest.split_once('-')?.0.trim().parse().ok()
}

pub fn agent(size: u64) -> ureq::Agent {
    let body = BODY_BASE + Duration::from_secs(size / SLOWEST_BYTES_PER_SECOND);
    ureq::Agent::config_builder()
        .http_status_as_error(false)
        .user_agent(USER_AGENT)
        .timeout_connect(Some(CONNECT_TIMEOUT))
        .timeout_recv_response(Some(CONNECT_TIMEOUT))
        .timeout_recv_body(Some(body))
        .build()
        .into()
}

/// Brings `part` up to the whole file, resuming from its current length.
/// `progress` gets (bytes so far, total).
pub fn fetch(
    remote: &Remote,
    part: &Path,
    stop: &AtomicBool,
    progress: &mut dyn FnMut(u64, u64),
) -> Result<(), DownloadError> {
    let mut offset = size_of(part).unwrap_or(0);
    if offset > remote.size {
        discard(part);
        offset = 0;
    }
    if offset == remote.size {
        return Ok(());
    }
    let mut request = agent(remote.size).get(&remote.url);
    if offset > 0 {
        request = request.header("Range", format!("bytes={offset}-"));
    }
    let response = request.call().map_err(|error| {
        log::info!("download of {} failed: {error}", remote.url);
        DownloadError::Network
    })?;
    let status = response.status().as_u16();
    let content_range = response
        .headers()
        .get("content-range")
        .and_then(|value| value.to_str().ok())
        .map(str::to_owned);
    let append =
        if offset > 0 && status == 206 && range_start(content_range.as_deref()) == Some(offset) {
            true
        } else if status == 200 {
            offset = 0;
            false
        } else {
            if status == 206 {
                discard(part);
            }
            log::info!("download of {} answered HTTP {status}", remote.url);
            return Err(DownloadError::Http);
        };
    if append {
        log::info!("resuming {} at byte {offset}", remote.url);
    }
    progress(offset, remote.size);
    let mut out = if append {
        OpenOptions::new().append(true).open(part)?
    } else {
        File::create(part)?
    };
    let mut reader = response.into_body().into_reader();
    let mut buffer = vec![0u8; CHUNK_BYTES];
    let mut first = !append;
    loop {
        if stop.load(Ordering::SeqCst) {
            out.flush()?;
            return Err(DownloadError::Stopped);
        }
        let read = match reader.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => read,
            Err(error) => {
                out.flush()?;
                log::info!("download of {} lost at byte {offset}: {error}", remote.url);
                return Err(DownloadError::Network);
            }
        };
        let chunk = &buffer[..read];
        if first {
            first = false;
            if looks_like_html(chunk) {
                drop(out);
                discard(part);
                return Err(DownloadError::NotAFile);
            }
        }
        offset += read as u64;
        if offset > remote.size {
            drop(out);
            discard(part);
            return Err(DownloadError::HashMismatch);
        }
        out.write_all(chunk)?;
        progress(offset, remote.size);
    }
    out.sync_all()?;
    if offset < remote.size {
        log::info!(
            "download of {} ended at byte {offset} of {}",
            remote.url,
            remote.size
        );
        return Err(DownloadError::Network);
    }
    Ok(())
}

pub fn sha256_of(path: &Path) -> io::Result<String> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; CHUNK_BYTES];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

/// Moves a finished part into place once its hash is the pinned one; a
/// wrong file is deleted.
pub fn place(part: &Path, dest: &Path, remote: &Remote) -> Result<(), DownloadError> {
    if sha256_of(part)? != remote.sha256 {
        discard(part);
        return Err(DownloadError::HashMismatch);
    }
    fs::rename(part, dest)?;
    Ok(())
}

/// `dest` holds the pinned file: the right size and hash.
pub fn is_in_place(dest: &Path, remote: &Remote) -> bool {
    size_of(dest) == Some(remote.size) && sha256_of(dest).is_ok_and(|hash| hash == remote.sha256)
}

/// The pinned file at `dest`: already there, or downloaded (resuming any
/// part) and checked.
pub fn ensure(
    remote: &Remote,
    dest: &Path,
    stop: &AtomicBool,
    progress: &mut dyn FnMut(u64, u64),
) -> Result<(), DownloadError> {
    if is_in_place(dest, remote) {
        return Ok(());
    }
    if dest.exists() {
        discard(dest);
    }
    let part = part_path(dest);
    fetch(remote, &part, stop, progress)?;
    place(&part, dest, remote)
}

#[cfg(test)]
mod unit {
    use super::*;

    #[test]
    fn range_start_reads_only_byte_ranges() {
        assert_eq!(range_start(Some("bytes 100-199/200")), Some(100));
        assert_eq!(range_start(Some(" bytes 0-9/10")), Some(0));
        assert_eq!(range_start(Some("items 100-199/200")), None);
        assert_eq!(range_start(Some("bytes x-199/200")), None);
        assert_eq!(range_start(None), None);
    }

    #[test]
    fn html_is_a_page_after_leading_space() {
        assert!(looks_like_html(b"  \n<!doctype html>"));
        assert!(!looks_like_html(b"\x1f\x8b\x08"));
        assert!(!looks_like_html(b"   "));
    }

    #[test]
    fn part_path_appends_part() {
        assert_eq!(
            part_path(Path::new("/a/uv.tar.gz")),
            PathBuf::from("/a/uv.tar.gz.part")
        );
    }
}
