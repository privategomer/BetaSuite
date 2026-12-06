//! The UI log and engine transcript keep at most two archives. The directory
//! lock also covers any engine streams configured to use the same folder.

use std::collections::VecDeque;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

const FILE_BYTES: usize = 10 * 1024 * 1024;
const ARCHIVES: usize = 2;
const LOCK_NAME: &str = ".betasuite-retention.lock";
static TEMP_SEQUENCE: AtomicUsize = AtomicUsize::new(0);

pub(crate) struct Stream {
    path: PathBuf,
    jsonl: bool,
    failed: bool,
}

impl Stream {
    pub(crate) fn new(path: PathBuf, jsonl: bool) -> Self {
        // A bare filename has an empty parent, which cannot be created.
        let path = if path.parent().is_some_and(|p| p.as_os_str().is_empty()) {
            Path::new(".").join(path)
        } else {
            path
        };
        Self {
            path,
            jsonl,
            failed: false,
        }
    }

    pub(crate) fn prepare(&mut self) -> io::Result<()> {
        let result = self.write(b"", true);
        self.failed = result.is_err();
        result
    }

    /// Return the first failure of an outage. Subsequent records still retry.
    pub(crate) fn append(&mut self, line: &[u8]) -> Option<io::Error> {
        let diagnostic = if self.jsonl {
            &b"{\"event\":\"oversized_record_dropped\",\"limit_bytes\":10485760}\n"[..]
        } else {
            &b"[WARN ] log record dropped: exceeds 10 MiB\n"[..]
        };
        let line = if line.len() > FILE_BYTES {
            diagnostic
        } else {
            line
        };
        let result = self.write(line, false);
        let report = !self.failed;
        self.failed = result.is_err();
        result.err().filter(|_| report)
    }

    fn write(&self, line: &[u8], startup: bool) -> io::Result<()> {
        self.write_with(line.len(), startup, |file| file.write_all(line))
    }

    fn write_with(
        &self,
        bytes: usize,
        startup: bool,
        append: impl FnOnce(&mut File) -> io::Result<()>,
    ) -> io::Result<()> {
        if self.path.file_name().is_some_and(|name| name == LOCK_NAME) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "stream path is reserved for the retention lock",
            ));
        }
        let parent = self.path.parent().unwrap_or_else(|| Path::new("."));
        fs::create_dir_all(parent)?;
        // The file is stable across rotations. Closing releases the OS lock.
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(parent.join(LOCK_NAME))?;
        lock.lock()?;
        let mut active_size = 0;
        for index in (0..=ARCHIVES).rev() {
            let segment = segment(&self.path, index);
            let Some(size) = regular_size(&segment)? else {
                continue;
            };
            if index == 0 || startup || size > FILE_BYTES as u64 {
                let size = normalize(&segment, size, self.jsonl, parent)?;
                if index == 0 {
                    active_size = size;
                }
            }
        }
        if active_size + bytes as u64 > FILE_BYTES as u64 {
            for index in (0..ARCHIVES).rev() {
                let source = segment(&self.path, index);
                if regular_size(&source)?.is_some() {
                    fs::rename(source, segment(&self.path, index + 1))?;
                }
            }
        }
        // An append-only Windows handle lacks the access needed by set_len.
        // The stream lock covers the seek, write, and any rollback.
        let mut file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(false)
            .open(&self.path)?;
        let start = file.seek(SeekFrom::End(0))?;
        if let Err(error) = append(&mut file).and_then(|()| file.flush()) {
            // If rollback itself fails, JSONL tail repair runs before the next append.
            let _ = file.set_len(start);
            return Err(error);
        }
        Ok(())
    }
}

fn segment(path: &Path, index: usize) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    if index != 0 {
        name.push(format!(".{index}"));
    }
    name.into()
}

fn regular_size(path: &Path) -> io::Result<Option<u64>> {
    match fs::symlink_metadata(path) {
        Ok(info) if info.is_file() => Ok(Some(info.len())),
        Ok(_) => Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "retention segment must be a regular file",
        )),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error),
    }
}

fn newest_rows(file: File) -> io::Result<VecDeque<Vec<u8>>> {
    let mut reader = BufReader::new(file);
    let mut rows = VecDeque::<Vec<u8>>::new();
    let mut size = 0;
    let mut skipping = false;
    loop {
        let mut row = Vec::new();
        if (&mut reader)
            .take(FILE_BYTES as u64 + 1)
            .read_until(b'\n', &mut row)?
            == 0
        {
            break;
        }
        if skipping || row.len() > FILE_BYTES {
            skipping = !row.ends_with(b"\n");
            continue;
        }
        if !row.ends_with(b"\n") {
            if row.len() == FILE_BYTES || serde_json::from_slice::<serde_json::Value>(&row).is_err()
            {
                break;
            }
            row.push(b'\n');
        }
        while size + row.len() > FILE_BYTES {
            size -= rows.pop_front().unwrap().len();
        }
        size += row.len();
        rows.push_back(row);
    }
    Ok(rows)
}

fn normalize(path: &Path, size: u64, jsonl: bool, parent: &Path) -> io::Result<u64> {
    if size == 0 || (!jsonl && size <= FILE_BYTES as u64) {
        return Ok(size);
    }
    let mut file = File::open(path)?;
    let permissions = file.metadata()?.permissions();
    let rows = if jsonl {
        if size <= FILE_BYTES as u64 {
            file.seek(SeekFrom::End(-1))?;
            let mut last = [0];
            file.read_exact(&mut last)?;
            if last == [b'\n'] {
                return Ok(size);
            }
            file.rewind()?;
        }
        newest_rows(file)?
    } else {
        file.seek(SeekFrom::End(-(FILE_BYTES as i64) - 1))?;
        let mut data = Vec::with_capacity(FILE_BYTES + 1);
        file.read_to_end(&mut data)?;
        let mut start = 1;
        if data[0] != b'\n' {
            if let Some(end) = data[1..data.len() - 1]
                .iter()
                .position(|&byte| byte == b'\n')
            {
                start += end + 1;
            }
        }
        while start < data.len() && data[start] & 0xC0 == 0x80 {
            start += 1;
        }
        VecDeque::from([data.split_off(start)])
    };

    // Replace only after the repair is written, so a full disk leaves the
    // source available for a later retry. Close both files before Windows rename.
    let (temporary, mut out) = loop {
        let id = TEMP_SEQUENCE.fetch_add(1, Ordering::Relaxed);
        let name = parent.join(format!(".retention-{}-{id}", std::process::id()));
        match File::create_new(&name) {
            Ok(out) => break (name, out),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error),
        }
    };
    let written = rows
        .iter()
        .try_for_each(|row| out.write_all(row))
        .and_then(|()| out.flush())
        .and_then(|()| out.set_permissions(permissions));
    drop(out);
    let result = written.and_then(|()| fs::rename(&temporary, path));
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result.map(|()| rows.iter().map(|row| row.len() as u64).sum())
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub(crate) struct Scratch(pub(crate) PathBuf);

    impl Scratch {
        pub(crate) fn new() -> Self {
            let id = TEMP_SEQUENCE.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "betasuite-retention-test-{}-{id}",
                std::process::id()
            ));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    pub(crate) fn assert_caps(path: &Path) {
        let sizes: Vec<_> = (0..=2)
            .map(|index| fs::metadata(segment(path, index)).unwrap().len())
            .collect();
        assert!(sizes.iter().all(|&size| size <= 10 * 1024 * 1024));
        assert!(sizes.iter().sum::<u64>() <= 30 * 1024 * 1024);
        assert!(!segment(path, 3).exists());
    }

    #[test]
    fn disk_full_after_rotation_rolls_back_partial_transcript_and_retries_next_append() {
        let root = Scratch::new();
        let path = root.0.join("transcript.jsonl");
        let mut stream = Stream::new(path.clone(), true);
        let mut row = b"{\"pad\":\"".to_vec();
        row.resize(FILE_BYTES - 3, b'x');
        row.extend(b"\"}\n");
        assert!(stream.append(&row).is_none());
        let next = b"{\"next\":true}\n";
        let partial = |file: &mut File| {
            file.write_all(&next[..3])?;
            Err(io::Error::from(io::ErrorKind::StorageFull))
        };
        let error = stream.write_with(next.len(), false, partial).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::StorageFull);
        assert_eq!(fs::metadata(&path).unwrap().len(), 0);
        assert_eq!(fs::read(segment(&path, 1)).unwrap(), row);
        assert!(stream.append(next).is_none());
        let error = stream.write_with(next.len(), false, partial).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::StorageFull);
        assert_eq!(fs::read(&path).unwrap(), next);
        assert!(stream.append(next).is_none());
        assert_eq!(fs::read(&path).unwrap(), next.repeat(2));
    }

    #[test]
    fn repair_never_replaces_a_colliding_temporary_path() {
        let root = Scratch::new();
        let path = root.0.join("transcript.jsonl");
        let unrelated = root.0.join(".betasuite-retention.tmp");
        fs::write(&unrelated, b"unrelated").unwrap();
        fs::write(&path, b"{\"kept\":true}\n{\"torn").unwrap();
        Stream::new(path.clone(), true).prepare().unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"{\"kept\":true}\n");
        assert_eq!(fs::read(&unrelated).unwrap(), b"unrelated");
        assert_eq!(fs::read_dir(&root.0).unwrap().count(), 3);
    }
}
