//! App-side consent for native Linux removal and admission for profile writers.

#[cfg(any(target_os = "linux", windows))]
pub fn admit() -> Result<std::fs::File, String> {
    use std::fs::{DirBuilder, OpenOptions};

    let directory = crate::paths::uninstall_dir().ok_or("Cannot locate the profile")?;
    let mut builder = DirBuilder::new();
    builder.recursive(true);
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
        builder.mode(0o700);
        options.mode(0o600);
    }
    builder.create(&directory).map_err(|err| err.to_string())?;
    let file = options
        .open(directory.join("profile.lock"))
        .map_err(|err| err.to_string())?;
    file.try_lock_shared().map_err(|err| err.to_string())?;
    Ok(file)
}

#[tauri::command]
pub async fn uninstall_choice(action: String) -> Result<bool, String> {
    #[cfg(target_os = "linux")]
    {
        use crate::releases::Package;
        use std::process::{Command, Stdio};

        if !matches!(action.as_str(), "status" | "stage" | "keep") {
            return Err("Unknown app data choice".to_owned());
        }
        tauri::async_runtime::spawn_blocking(move || {
            let package = Package::installed()
                .filter(|package| matches!(package, Package::Deb | Package::Rpm))
                .ok_or("App data choice requires an installed DEB or RPM")?;
            let output = Command::new("/usr/bin/python3")
                .args([
                    "-I",
                    "-B",
                    "/usr/lib/betasuite/engine/uninstall.pyz",
                    &action,
                    package.kind(),
                ])
                .stdin(Stdio::null())
                .output()
                .map_err(|err| err.to_string())?;
            if !output.status.success() {
                return Err(String::from_utf8_lossy(&output.stderr).trim().to_owned());
            }
            match String::from_utf8_lossy(&output.stdout).trim() {
                "remove" => Ok(true),
                "keep" => Ok(false),
                _ => Err("Unexpected app data choice result".to_owned()),
            }
        })
        .await
        .map_err(|err| err.to_string())?
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = action;
        Err("Use the native uninstaller for the app data choice".to_owned())
    }
}
