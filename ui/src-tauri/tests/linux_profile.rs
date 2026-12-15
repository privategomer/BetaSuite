//! Check the first profile write through the desktop entry point.
#![cfg(target_os = "linux")]

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::Command;

#[test]
fn desktop_protects_the_profile_before_the_first_log() {
    let scratch = Command::new("mktemp").arg("-d").output().unwrap();
    assert!(scratch.status.success());
    let root = Path::new(std::str::from_utf8(&scratch.stdout).unwrap().trim_end());
    // Change the mask only in the child. A missing job stops the real desktop
    // after logging but before opening a window or starting setup.
    for (mask, existing, directory, file) in [
        ("0002", false, 0o755, 0o644),
        ("0000", false, 0o755, 0o644),
        ("0022", false, 0o755, 0o644),
        ("0042", false, 0o715, 0o604),
        ("0077", false, 0o700, 0o600),
        ("0002", true, 0o775, 0o644),
    ] {
        let home = root.join(if existing { "existing" } else { mask });
        fs::create_dir(&home).unwrap();
        let state = home.join(".local/state/betasuite");
        if existing {
            fs::create_dir_all(&state).unwrap();
            fs::set_permissions(&state, fs::Permissions::from_mode(0o775)).unwrap();
        }
        let output = Command::new("/bin/sh")
            .args([
                "-c",
                r#"umask "$1" && exec "$2" --measure-job missing.json"#,
                "desktop",
                mask,
            ])
            .arg(env!("CARGO_BIN_EXE_betasuite"))
            .current_dir(&home)
            .env_clear()
            .env("HOME", &home)
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(1), "{output:?}");
        let log = state.join("logs/ui.log");
        assert!(fs::read_to_string(&log)
            .unwrap()
            .contains("cannot read --measure-job"));
        for (path, expected) in [(state, directory), (log, file)] {
            assert_eq!(
                fs::metadata(&path).unwrap().permissions().mode() & 0o777,
                expected,
                "{path:?} under {mask}"
            );
        }
    }
    fs::remove_dir_all(root).unwrap();
}
