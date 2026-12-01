//! What the first run needs to know about the machine before any Python
//! exists: the platform, an NVIDIA GPU and its driver (from `nvidia-smi`,
//! the same signal the engine's betautils_hardware uses; whether CUDA
//! actually works is only known once onnxruntime is installed, and the
//! engine checks that when it picks the model), and free disk space.

use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use serde::Serialize;

/// The oldest driver branch the CUDA 12 wheels run on (as setup.sh).
pub const MIN_DRIVER_MAJOR: u32 = 525;

const NVIDIA_SMI_TIMEOUT: Duration = Duration::from_secs(10);

/// The pins' key for this machine: `linux-x86_64`, `windows-x86_64`, ...
pub fn platform_key() -> String {
    format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH)
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Gpu {
    pub name: String,
    pub driver: String,
    /// The driver is new enough for the GPU package set.
    pub supported: bool,
}

/// The first GPU in `nvidia-smi --query-gpu=name,driver_version
/// --format=csv,noheader` output.
pub fn parse_nvidia_smi(output: &str) -> Option<Gpu> {
    let line = output
        .lines()
        .map(str::trim)
        .find(|line| !line.is_empty())?;
    let (name, driver) = line.rsplit_once(',')?;
    let (name, driver) = (name.trim(), driver.trim());
    if name.is_empty() || driver.is_empty() {
        return None;
    }
    let major = driver
        .split('.')
        .next()
        .and_then(|part| part.parse::<u32>().ok());
    Some(Gpu {
        name: name.to_owned(),
        driver: driver.to_owned(),
        supported: major.is_some_and(|major| major >= MIN_DRIVER_MAJOR),
    })
}

/// Runs nvidia-smi, giving up after a timeout (a wedged driver can hang it).
pub fn nvidia_gpu() -> Option<Gpu> {
    let mut command = Command::new("nvidia-smi");
    command
        .args(["--query-gpu=name,driver_version", "--format=csv,noheader"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    super::no_window(&mut command);
    let child = command.spawn().ok()?;
    let (sender, receiver) = mpsc::channel();
    thread::spawn(move || {
        let _ = sender.send(child.wait_with_output());
    });
    match receiver.recv_timeout(NVIDIA_SMI_TIMEOUT) {
        Ok(Ok(output)) if output.status.success() => {
            parse_nvidia_smi(&String::from_utf8_lossy(&output.stdout))
        }
        Ok(_) => None,
        Err(_) => {
            log::warn!(
                "nvidia-smi did not answer within {} s",
                NVIDIA_SMI_TIMEOUT.as_secs()
            );
            None
        }
    }
}

/// Free bytes on the volume holding `path`, or its nearest existing
/// parent (the folders may not exist yet).
pub fn free_bytes(path: &Path) -> Option<u64> {
    let existing = path.ancestors().find(|dir| dir.exists())?;
    free_bytes_at(existing)
}

#[cfg(unix)]
fn free_bytes_at(path: &Path) -> Option<u64> {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;
    let name = CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut stat: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: name is a valid C string and stat a writable statvfs.
    if unsafe { libc::statvfs(name.as_ptr(), &mut stat) } != 0 {
        return None;
    }
    #[allow(clippy::unnecessary_cast)]
    Some(stat.f_bavail as u64 * stat.f_frsize as u64)
}

#[cfg(windows)]
fn free_bytes_at(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut available = 0u64;
    // SAFETY: wide is NUL-terminated; the other outputs may be null.
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            wide.as_ptr(),
            &mut available,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    (ok != 0).then_some(available)
}

#[cfg(test)]
mod unit {
    use super::*;

    #[test]
    fn reads_the_first_gpu_and_checks_the_driver() {
        let gpu = parse_nvidia_smi("NVIDIA GeForce RTX 3070 Laptop GPU, 580.95.05\nOther, 1.0\n")
            .unwrap();
        assert_eq!(gpu.name, "NVIDIA GeForce RTX 3070 Laptop GPU");
        assert_eq!(gpu.driver, "580.95.05");
        assert!(gpu.supported);
        assert!(parse_nvidia_smi("Old card, 524.99").is_some_and(|gpu| !gpu.supported));
        assert!(parse_nvidia_smi("Edge card, 525.00").is_some_and(|gpu| gpu.supported));
        assert!(parse_nvidia_smi("Odd card, unknown").is_some_and(|gpu| !gpu.supported));
    }

    #[test]
    fn no_gpu_lines_is_none() {
        assert_eq!(parse_nvidia_smi(""), None);
        assert_eq!(parse_nvidia_smi("\n  \n"), None);
        assert_eq!(parse_nvidia_smi("no comma here"), None);
        assert_eq!(parse_nvidia_smi(", 580.1"), None);
    }

    #[test]
    fn free_space_of_a_missing_folder_is_its_parents() {
        let missing = std::env::temp_dir()
            .join("betasuite-no-such-folder")
            .join("deeper");
        assert!(free_bytes(&missing).is_some_and(|free| free > 0));
    }
}
