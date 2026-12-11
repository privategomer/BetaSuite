//! Release notices use public metadata only. Package downloads are a browser
//! action, and the native helper verifies a user-selected recovery package.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Mutex,
};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Manager};

use crate::{engine::Engine, files, setup, VERSION};

const SETTING: &str = "check_updates_on_launch";
const BODY_LIMIT: u64 = 16 * 1024 * 1024;
const METADATA_START: &str = "<!-- betasuite-update-v1\n";

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Package {
    Nsis,
    Deb,
    Rpm,
}

impl Package {
    pub(crate) fn kind(self) -> &'static str {
        match self {
            Self::Nsis => "nsis",
            Self::Deb => "deb",
            Self::Rpm => "rpm",
        }
    }

    fn target(self) -> &'static str {
        match self {
            Self::Nsis => "windows-x86_64-nsis",
            Self::Deb => "linux-x86_64-deb",
            Self::Rpm => "linux-x86_64-rpm",
        }
    }

    fn extension(self) -> &'static str {
        match self {
            Self::Nsis => "exe",
            Self::Deb => "deb",
            Self::Rpm => "rpm",
        }
    }

    pub(crate) fn installed() -> Option<Self> {
        #[cfg(target_os = "windows")]
        {
            Some(Self::Nsis)
        }
        #[cfg(target_os = "linux")]
        {
            // A distribution ID or presence of a package tool cannot identify
            // which package owns this install. Ambiguous ownership fails closed.
            let query = |program, args: &[&str], expected: String| {
                Command::new(program)
                    .args(args)
                    .output()
                    .is_ok_and(|output| {
                        output.status.success()
                            && String::from_utf8_lossy(&output.stdout).trim() == expected
                    })
            };
            let deb = query(
                "/usr/bin/dpkg-query",
                &[
                    "-W",
                    "-f=${db:Status-Status} ${Version} ${Architecture}",
                    "betasuite",
                ],
                format!("installed {VERSION} amd64"),
            );
            let rpm = query(
                "/usr/bin/rpm",
                &[
                    "--noplugins",
                    "-q",
                    "--qf",
                    "%{VERSION} %{ARCH}\\n",
                    "betasuite",
                ],
                format!("{VERSION} x86_64"),
            );
            linux_package(deb, rpm)
        }
        #[cfg(not(any(target_os = "linux", target_os = "windows")))]
        {
            None
        }
    }
}

#[cfg(any(target_os = "linux", test))]
fn linux_package(deb: bool, rpm: bool) -> Option<Package> {
    match (deb, rpm) {
        (true, false) => Some(Package::Deb),
        (false, true) => Some(Package::Rpm),
        _ => None,
    }
}

/// Read the official repository from the shipped public model mirror.
fn repository() -> &'static str {
    use std::sync::OnceLock;
    static REPO: OnceLock<String> = OnceLock::new();
    REPO.get_or_init(|| {
        let catalog: Value =
            serde_json::from_str(include_str!("../../../assets/models/catalog.json"))
                .expect("shipped model catalog");
        catalog["mirrors"]
            .as_array()
            .and_then(|mirrors| {
                mirrors.iter().filter_map(Value::as_str).find_map(|url| {
                    url.strip_prefix("https://github.com/")?
                        .split_once("/releases/download/")
                        .map(|(repo, _)| repo.to_owned())
                })
            })
            .expect("shipped official release mirror")
    })
}

fn version(text: &str) -> Option<[u64; 3]> {
    let parts: Vec<_> = text.split('.').collect();
    let [major, minor, patch] = parts.as_slice() else {
        return None;
    };
    let number = |part: &str| {
        if (part.len() > 1 && part.starts_with('0'))
            || !part.bytes().all(|byte| byte.is_ascii_digit())
        {
            return None;
        }
        part.parse::<u64>().ok()
    };
    let parsed = [number(major)?, number(minor)?, number(patch)?];
    (parsed != [0, 0, 0]).then_some(parsed)
}

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    draft: bool,
    prerelease: bool,
    body: Option<String>,
    assets: Vec<ReleaseAsset>,
}

#[derive(Deserialize)]
struct ReleaseAsset {
    name: String,
    state: String,
    size: u64,
    digest: Option<String>,
}

#[derive(Clone, Serialize)]
struct Asset {
    name: String,
    size: u64,
    sha256: Option<String>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
struct Impact {
    runtime: Option<String>,
    models: Option<String>,
    extra_download_bytes: Option<u64>,
    extra_disk_bytes: Option<u64>,
}

#[derive(Clone, Serialize)]
struct Offer {
    version: String,
    notes: String,
    asset: Asset,
    impact: Impact,
}

#[derive(Clone, Serialize)]
pub struct Check {
    package: Package,
    offered: Option<Offer>,
    previous: Option<Asset>,
}

fn checksum(value: &str) -> Option<String> {
    (value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit()))
        .then(|| value.to_ascii_lowercase())
}

fn release_text(body: &str, package: Package) -> (String, Impact) {
    let normalized = body.replace("\r\n", "\n");
    if let Some((notes, block)) = normalized.split_once(METADATA_START) {
        if let Some((metadata, rest)) = block.split_once("-->") {
            let impact = serde_json::from_str::<Value>(metadata)
                .ok()
                .and_then(|value| serde_json::from_value(value[package.target()].clone()).ok())
                .unwrap_or_default();
            return (format!("{notes}{rest}").trim().to_owned(), impact);
        }
        return (notes.trim().to_owned(), Impact::default());
    }
    (normalized.trim().to_owned(), Impact::default())
}

fn select(bytes: &[u8], installed: &str, package: Package) -> Result<Check, String> {
    let installed_version = version(installed).ok_or("Invalid installed app version")?;
    let releases: Vec<Release> = serde_json::from_slice(bytes).map_err(|err| err.to_string())?;
    let mut previous = None;
    let mut best = None;
    for release in releases {
        if release.draft || release.prerelease {
            continue;
        }
        let Some(tag) = release.tag_name.strip_prefix('v') else {
            continue;
        };
        let Some(candidate) = version(tag) else {
            continue;
        };
        if candidate < installed_version {
            continue;
        }
        let name = format!(
            "BetaSuite-{tag}-{}.{}",
            package.target(),
            package.extension()
        );
        let mut assets = release
            .assets
            .into_iter()
            .filter(|asset| asset.name == name);
        let Some(asset) = assets
            .next()
            .filter(|asset| asset.state == "uploaded" && asset.size > 0)
        else {
            continue;
        };
        if assets.next().is_some() {
            continue;
        }
        let asset = Asset {
            name: asset.name,
            size: asset.size,
            sha256: asset
                .digest
                .as_deref()
                .and_then(|digest| digest.strip_prefix("sha256:"))
                .and_then(checksum),
        };
        if candidate == installed_version {
            previous = Some(asset);
        } else if best.as_ref().is_none_or(|(higher, _)| candidate > *higher) {
            let (notes, impact) =
                release_text(release.body.as_deref().unwrap_or_default(), package);
            best = Some((
                candidate,
                Offer {
                    version: tag.to_owned(),
                    notes,
                    asset,
                    impact,
                },
            ));
        }
    }
    Ok(Check {
        package,
        offered: best.map(|(_, offer)| offer),
        previous,
    })
}

fn metadata(url: &str) -> Result<Vec<u8>, String> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .https_only(true)
        .max_redirects(0)
        .user_agent("BetaSuite")
        .timeout_global(Some(Duration::from_secs(15)))
        .build()
        .into();
    let mut response = agent
        .get(url)
        .header("Accept", "application/vnd.github+json")
        .call()
        .map_err(|err| err.to_string())?;
    if response.status().as_u16() != 200 {
        return Err(format!(
            "Release metadata returned HTTP {}",
            response.status()
        ));
    }
    response
        .body_mut()
        .with_config()
        .limit(BODY_LIMIT)
        .read_to_vec()
        .map_err(|err| err.to_string())
}

fn lookup(
    installed: &str,
    package: Package,
    read: impl FnOnce(&str) -> Result<Vec<u8>, String>,
) -> Result<Check, String> {
    let url = format!(
        "https://api.github.com/repos/{}/releases?per_page=100",
        repository()
    );
    select(&read(&url)?, installed, package)
}

#[derive(Default)]
struct CheckGate {
    launched: AtomicBool,
    active: Mutex<()>,
}

impl CheckGate {
    fn run<T>(
        &self,
        launch: bool,
        enabled: impl FnOnce() -> bool,
        read: impl FnOnce() -> Result<T, String>,
    ) -> Result<Option<T>, String> {
        if launch && (self.launched.swap(true, Ordering::SeqCst) || !enabled()) {
            return Ok(None);
        }
        let _active = self
            .active
            .try_lock()
            .map_err(|_| "A release check is already running")?;
        read().map(Some)
    }
}

pub struct Releases {
    engine: PathBuf,
    normal_launch: bool,
    package: std::sync::OnceLock<Option<Package>>,
    gate: CheckGate,
    selection: Mutex<Option<Check>>,
}

impl Releases {
    pub fn new(engine: PathBuf, normal_launch: bool) -> Self {
        Self {
            engine,
            normal_launch,
            package: Default::default(),
            gate: CheckGate::default(),
            selection: Mutex::new(None),
        }
    }

    fn package(&self) -> Result<Package, String> {
        self.package
            .get_or_init(Package::installed)
            .ok_or_else(|| "Unsupported installed package".to_owned())
    }

    fn stage(&self, package: Package, path: &Path, checksum: &str) -> Result<(), String> {
        let python = if package == Package::Nsis {
            setup::Layout::for_app(self.engine.clone())
                .ok_or("Cannot locate the managed runtime")?
                .venv_python()
        } else {
            PathBuf::from("/usr/bin/python3")
        };
        let mut command = Command::new(python);
        command
            .arg("-I")
            .arg(self.engine.join("upgrade.pyz"))
            .args(["stage", package.kind(), "--artifact"])
            .arg(path)
            .args(["--sha256", checksum])
            .stdin(Stdio::null());
        setup::no_window(&mut command);
        let output = command.output().map_err(|err| err.to_string())?;
        if !output.status.success() {
            return Err(String::from_utf8_lossy(&output.stderr).trim().to_owned());
        }
        Ok(())
    }
}

fn launch_enabled(engine: &Engine) -> bool {
    match engine.request("config.get", json!({ "paths": [SETTING] })) {
        Ok(value) => value["settings"].as_array().is_some_and(|rows| {
            rows.iter()
                .any(|row| row["path"] == SETTING && row["value"] == true)
        }),
        Err(error) => {
            log::warn!("could not resolve the launch update setting: {error:?}");
            false
        }
    }
}

#[tauri::command]
pub async fn check_releases(app: AppHandle, launch: bool) -> Result<Option<Check>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let releases = app
            .try_state::<Releases>()
            .ok_or("Release checks require a native install")?;
        let result = releases.gate.run(
            launch,
            || releases.normal_launch && launch_enabled(&app.state::<Engine>()),
            || {
                let package = releases.package()?;
                let check = lookup(VERSION, package, metadata)?;
                log::info!(
                    "release check for {}: {:?}",
                    package.target(),
                    check.offered.as_ref().map(|offer| &offer.version)
                );
                *releases.selection.lock().map_err(|err| err.to_string())? = Some(check.clone());
                Ok(check)
            },
        );
        if let Err(err) = &result {
            log::warn!("release check: {err}");
        }
        result
    })
    .await
    .map_err(|err| err.to_string())?
}

#[tauri::command]
pub async fn stage_previous(
    app: AppHandle,
    title: String,
    filter: String,
    sha256: String,
) -> Result<bool, String> {
    let releases = app
        .try_state::<Releases>()
        .ok_or("Staging requires a native install")?;
    let package = releases.package()?;
    let known = releases
        .selection
        .lock()
        .map_err(|err| err.to_string())?
        .as_ref()
        .and_then(|check| check.previous.as_ref())
        .and_then(|asset| asset.sha256.clone());
    let digest = known
        .or_else(|| checksum(sha256.trim()))
        .ok_or("Expected a published SHA-256 digest")?;
    let Some(path) = files::pick_local_file(&app, title, filter, package.extension()).await? else {
        return Ok(false);
    };
    tauri::async_runtime::spawn_blocking(move || {
        app.state::<Releases>().stage(package, &path, &digest)?;
        log::info!(
            "staged verified previous {} package for BetaSuite {VERSION}",
            package.kind()
        );
        Ok(true)
    })
    .await
    .map_err(|err| err.to_string())?
}

#[cfg(target_os = "windows")]
fn open_browser(url: &str) -> Result<(), String> {
    use std::ptr::null;
    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(
            window: isize,
            operation: *const u16,
            file: *const u16,
            parameters: *const u16,
            directory: *const u16,
            show: i32,
        ) -> isize;
    }
    let wide: Vec<_> = url.encode_utf16().chain([0]).collect();
    // The shell receives a fixed HTTPS URL and never invokes a command interpreter.
    let result = unsafe { ShellExecuteW(0, null(), wide.as_ptr(), null(), null(), 1) };
    if result <= 32 {
        return Err(format!("Could not open release page ({result})"));
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn open_browser(url: &str) -> Result<(), String> {
    use webkit2gtk::gio::{AppInfo, AppLaunchContext};
    AppInfo::launch_default_for_uri(url, None::<&AppLaunchContext>).map_err(|err| err.to_string())
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
fn open_browser(_url: &str) -> Result<(), String> {
    Err("Release instructions require a supported native install".to_owned())
}

#[tauri::command]
pub async fn open_release(app: AppHandle, previous: bool) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let releases = app
            .try_state::<Releases>()
            .ok_or("Release instructions require a native install")?;
        let version = if previous {
            VERSION.to_owned()
        } else {
            releases
                .selection
                .lock()
                .map_err(|err| err.to_string())?
                .as_ref()
                .and_then(|check| check.offered.as_ref())
                .map(|offer| offer.version.clone())
                .ok_or("No release has been offered")?
        };
        if self::version(&version).is_none() {
            return Err("Unsupported stable release version".to_owned());
        }
        open_browser(&format!(
            "https://github.com/{}/releases/tag/v{version}",
            repository()
        ))
    })
    .await
    .map_err(|err| err.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    fn asset(version: &str, package: Package, digest: Option<String>) -> Value {
        json!({
            "name": format!("BetaSuite-{version}-{}.{}", package.target(), package.extension()),
            "state": "uploaded",
            "size": 1024,
            "digest": digest,
            "browser_download_url": "https://example.invalid/payload"
        })
    }

    fn release(tag: &str, assets: &[Value]) -> Value {
        json!({ "tag_name": tag, "draft": false, "prerelease": false, "assets": assets })
    }

    fn models_release() -> Value {
        release(
            "models-v1",
            &[json!({"name": "320n.onnx", "state": "uploaded", "size": 1024})],
        )
    }

    fn fixture() -> Vec<u8> {
        let mut draft = release("v9.1.0", &[asset("9.1.0", Package::Deb, None)]);
        draft["draft"] = json!(true);
        let mut prerelease = release("v8.0.0", &[asset("8.0.0", Package::Deb, None)]);
        prerelease["prerelease"] = json!(true);
        let mut newest = release(
            "v2.10.0",
            &[
                asset("2.10.0", Package::Deb, None),
                asset(
                    "2.10.0",
                    Package::Rpm,
                    Some(format!("sha256:{}", "a".repeat(64))),
                ),
                asset("2.10.0", Package::Nsis, None),
            ],
        );
        newest["body"] = json!("Notes\r\n<!-- betasuite-update-v1\r\n{\"linux-x86_64-deb\":{\"runtime\":\"New wheels may be required\",\"extra_download_bytes\":0}}\r\n-->");
        serde_json::to_vec(&[
            draft, prerelease,
            models_release(),
            release("v7.0.0-rc.1", &[asset("7.0.0", Package::Deb, None)]),
            release("v3.0.0", &[json!({"name": "BetaSuite-3.0.0-linux-aarch64-deb.deb", "state": "uploaded", "size": 1})]),
            release("v2.9.0", &[asset("2.9.0", Package::Deb, None)]),
            release("v2.0.0", &[asset("2.0.0", Package::Deb, Some(format!("sha256:{}", "B".repeat(64))))]),
            release("v1.5.0", &[asset("1.5.0", Package::Deb, None)]),
            newest,
        ]).unwrap()
    }

    #[test]
    fn a_models_only_release_page_offers_no_app_package() {
        let bytes = serde_json::to_vec(&[models_release()]).unwrap();
        for package in [Package::Nsis, Package::Deb, Package::Rpm] {
            let selection = select(&bytes, "2.0.0", package).unwrap();
            assert!(selection.offered.is_none());
            assert!(selection.previous.is_none());
        }
    }

    #[test]
    fn selects_numeric_stable_version_across_skips_and_ignores_irrelevant_releases() {
        let selection = select(&fixture(), "2.0.0", Package::Deb).unwrap();
        let offered = selection.offered.unwrap();
        assert_eq!(offered.version, "2.10.0");
        assert_eq!(offered.notes, "Notes");
        assert_eq!(
            offered.impact.runtime.as_deref(),
            Some("New wheels may be required")
        );
        assert_eq!(offered.impact.extra_download_bytes, Some(0));
        assert_eq!(offered.impact.extra_disk_bytes, None);
        assert_eq!(selection.previous.unwrap().sha256, Some("b".repeat(64)));
        assert!(select(&fixture(), "2.10.0", Package::Deb)
            .unwrap()
            .offered
            .is_none());
    }

    #[test]
    fn selects_the_installed_linux_format_and_keeps_missing_metadata_unknown() {
        assert_eq!(linux_package(false, true), Some(Package::Rpm));
        assert_eq!(linux_package(true, false), Some(Package::Deb));
        assert_eq!(linux_package(false, false), None);
        assert_eq!(linux_package(true, true), None);
        let rpm = select(&fixture(), "2.0.0", Package::Rpm)
            .unwrap()
            .offered
            .unwrap();
        assert_eq!(rpm.asset.name, "BetaSuite-2.10.0-linux-x86_64-rpm.rpm");
        assert_eq!(rpm.asset.sha256, Some("a".repeat(64)));
        assert_eq!(rpm.impact.runtime, None);
        assert_eq!(rpm.impact.extra_download_bytes, None);
        let nsis = select(&fixture(), "2.0.0", Package::Nsis)
            .unwrap()
            .offered
            .unwrap();
        assert_eq!(nsis.asset.name, "BetaSuite-2.10.0-windows-x86_64-nsis.exe");
        assert_eq!(nsis.asset.sha256, None);
    }

    #[test]
    fn rejects_wrong_target_duplicate_or_unfinished_assets() {
        let mut pending = asset("2.0.1", Package::Deb, None);
        pending["state"] = json!("starter");
        let assets = [asset("2.0.1", Package::Rpm, None), pending];
        let duplicate = asset("3.0.0", Package::Deb, None);
        let bytes = serde_json::to_vec(&[
            release("v2.0.1", &assets),
            release("v3.0.0", &[duplicate.clone(), duplicate]),
        ])
        .unwrap();
        assert!(select(&bytes, "2.0.0", Package::Deb)
            .unwrap()
            .offered
            .is_none());
    }

    #[test]
    fn disabled_launch_reads_nothing_and_manual_check_reads_only_metadata() {
        let gate = CheckGate::default();
        let count = Cell::new(0);
        let check = || {
            lookup("2.0.0", Package::Deb, |url| {
                assert_eq!(
                    url,
                    format!(
                        "https://api.github.com/repos/{}/releases?per_page=100",
                        repository()
                    )
                );
                count.set(count.get() + 1);
                Ok(fixture())
            })
        };
        assert!(gate.run(true, || false, check).unwrap().is_none());
        assert_eq!(count.get(), 0);
        assert!(gate.run(true, || true, check).unwrap().is_none());
        assert!(gate
            .run(
                false,
                || panic!("Manual check does not read the setting"),
                check
            )
            .unwrap()
            .is_some());
        assert_eq!(count.get(), 1);
    }

    #[test]
    fn opted_in_launch_reads_once_even_when_offline_and_only_manual_retry_reads_again() {
        let gate = CheckGate::default();
        let count = Cell::new(0);
        let offline = || {
            lookup("2.0.0", Package::Rpm, |_| {
                count.set(count.get() + 1);
                Err("offline".to_owned())
            })
        };
        assert!(gate.run(true, || true, offline).is_err());
        assert!(gate.run(true, || true, offline).unwrap().is_none());
        assert_eq!(count.get(), 1);
        assert!(gate.run(false, || false, offline).is_err());
        assert_eq!(count.get(), 2);
    }

    #[test]
    fn metered_launch_and_manual_preview_leave_payload_to_explicit_browser_action() {
        let gate = CheckGate::default();
        let calls = Cell::new(0);
        let metadata_only = || {
            lookup("2.0.0", Package::Nsis, |url| {
                assert!(url.starts_with("https://api.github.com/"));
                assert!(!url.contains("/download/"));
                calls.set(calls.get() + 1);
                Ok(fixture())
            })
        };
        assert!(gate
            .run(true, || true, metadata_only)
            .unwrap()
            .unwrap()
            .offered
            .is_some());
        assert!(gate.run(true, || true, metadata_only).unwrap().is_none());
        assert_eq!(calls.get(), 1);
        assert!(gate
            .run(false, || true, metadata_only)
            .unwrap()
            .unwrap()
            .offered
            .is_some());
        assert_eq!(calls.get(), 2);
    }
}
