//! WebKit's DMA-BUF renderer can crash the web process in NVIDIA EGL on
//! Wayland shutdown, even when the shell exits successfully.

use std::ffi::OsString;
use std::path::Path;

const DISABLE_DMABUF: &str = "WEBKIT_DISABLE_DMABUF_RENDERER";

/// GDK tries backends in order. A forced backend wins over session hints.
/// For automatic selection or a fallback list, require Wayland evidence too.
fn prefers_wayland(env: &impl Fn(&str) -> Option<OsString>) -> bool {
    if let Some(backends) = env("GDK_BACKEND") {
        if backends == "wayland" {
            return true;
        }
        let first = backends.to_str().and_then(|list| list.split(',').next());
        if !matches!(first, Some("wayland" | "*")) {
            return false;
        }
    }
    env("WAYLAND_DISPLAY").is_some_and(|name| !name.is_empty())
        || env("WAYLAND_SOCKET").is_some_and(|fd| !fd.is_empty())
        || env("XDG_SESSION_TYPE").is_some_and(|session| session == "wayland")
}

/// Inspect only local sysfs links. Querying a GPU can wake it or stall
/// startup. On hybrid systems even a secondary card can load NVIDIA EGL.
pub fn has_nvidia_card(drm: &Path) -> bool {
    let Ok(mut entries) = drm.read_dir() else {
        return false;
    };
    entries.any(|entry| {
        let Ok(entry) = entry else {
            return false;
        };
        let name = entry.file_name();
        let Some(index) = name.as_encoded_bytes().strip_prefix(b"card") else {
            return false;
        };
        !index.is_empty()
            && index.iter().all(u8::is_ascii_digit)
            && entry
                .path()
                .join("device/driver")
                .read_link()
                .is_ok_and(|driver| driver.ends_with("nvidia"))
    })
}

/// Return the decision for the shell to record once logging is ready.
pub fn configure(
    env: impl Fn(&str) -> Option<OsString>,
    has_nvidia: impl FnOnce() -> bool,
    set: impl FnOnce(&'static str, &'static str),
) -> &'static str {
    if let Some(value) = env(DISABLE_DMABUF) {
        return match value.to_str() {
            Some("0") => "inherited WEBKIT_DISABLE_DMABUF_RENDERER=0",
            Some("1") => "inherited WEBKIT_DISABLE_DMABUF_RENDERER=1",
            _ => "preserved explicit WEBKIT_DISABLE_DMABUF_RENDERER",
        };
    }
    if !prefers_wayland(&env) {
        return "default (Wayland not selected)";
    }
    if !has_nvidia() {
        return "default (no NVIDIA DRM card detected)";
    }
    set(DISABLE_DMABUF, "1");
    "set WEBKIT_DISABLE_DMABUF_RENDERER=1 (Wayland with NVIDIA DRM, avoids a crash on exit)"
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::{OsStr, OsString};
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::fs::symlink;

    fn check_backend(vars: &[(&str, &str)], expect_workaround: bool) {
        let mut change = None;
        configure(
            |key| {
                vars.iter()
                    .find(|(name, _)| *name == key)
                    .map(|(_, value)| value.into())
            },
            || {
                assert!(expect_workaround, "unnecessary driver lookup for {vars:?}");
                true
            },
            |key, value| change = Some((key, value)),
        );
        assert_eq!(
            change,
            expect_workaround.then_some(("WEBKIT_DISABLE_DMABUF_RENDERER", "1")),
            "{vars:?}"
        );
    }

    #[test]
    fn wayland_with_nvidia_uses_the_process_workaround() {
        check_backend(
            &[
                ("GDK_BACKEND", "wayland"),
                ("XDG_SESSION_TYPE", "wayland"),
                ("WAYLAND_DISPLAY", "nested"),
            ],
            true,
        );
        check_backend(&[("WAYLAND_DISPLAY", "wayland-0"), ("DISPLAY", ":0")], true);
        check_backend(&[("XDG_SESSION_TYPE", "wayland")], true);
        check_backend(&[("WAYLAND_SOCKET", "4")], true);
        check_backend(&[("GDK_BACKEND", "*"), ("WAYLAND_DISPLAY", "nested")], true);
    }

    #[test]
    fn gdk_backend_order_takes_precedence_over_session_hints() {
        for backend in ["x11", "x11,wayland", "broadway,*", "wayland-other"] {
            check_backend(
                &[
                    ("GDK_BACKEND", backend),
                    ("WAYLAND_DISPLAY", "wayland-0"),
                    ("XDG_SESSION_TYPE", "wayland"),
                ],
                false,
            );
        }
        check_backend(
            &[("GDK_BACKEND", "wayland"), ("XDG_SESSION_TYPE", "x11")],
            true,
        );
        check_backend(
            &[
                ("GDK_BACKEND", "wayland,x11"),
                ("WAYLAND_DISPLAY", "nested"),
            ],
            true,
        );
        check_backend(&[("GDK_BACKEND", "wayland,x11"), ("DISPLAY", ":0")], false);
    }

    #[test]
    fn x11_and_missing_or_empty_wayland_hints_keep_the_default() {
        check_backend(&[], false);
        check_backend(&[("DISPLAY", ":0"), ("XDG_SESSION_TYPE", "x11")], false);
        check_backend(&[("WAYLAND_DISPLAY", ""), ("WAYLAND_SOCKET", "")], false);
        check_backend(&[("XDG_SESSION_TYPE", "wayland-other")], false);
    }

    #[test]
    fn explicit_values_win_before_any_driver_lookup() {
        let preserved = "preserved explicit WEBKIT_DISABLE_DMABUF_RENDERER";
        for (value, expected_log) in [
            (
                OsStr::new("0"),
                "inherited WEBKIT_DISABLE_DMABUF_RENDERER=0",
            ),
            (
                OsStr::new("1"),
                "inherited WEBKIT_DISABLE_DMABUF_RENDERER=1",
            ),
            (OsStr::new(""), preserved),
            (OsStr::from_bytes(&[0xff]), preserved),
        ] {
            let decision = configure(
                |key| match key {
                    "WEBKIT_DISABLE_DMABUF_RENDERER" => Some(value.to_owned()),
                    "WAYLAND_DISPLAY" => Some(OsString::from("wayland-0")),
                    _ => None,
                },
                || panic!("probed with an override"),
                |_, _| panic!("overwrote {value:?}"),
            );
            assert_eq!(decision, expected_log);
        }
    }

    #[test]
    fn wayland_without_nvidia_keeps_the_default() {
        configure(
            |key| (key == "XDG_SESSION_TYPE").then(|| "wayland".into()),
            || false,
            |_, _| panic!("disabled the renderer without NVIDIA"),
        );
    }

    #[test]
    fn a_bound_nvidia_card_counts_even_on_hybrid_systems() {
        let drm = std::env::temp_dir().join(format!("betasuite-drm-{}", std::process::id()));
        assert!(!has_nvidia_card(&drm));
        std::fs::create_dir(&drm).unwrap();
        let bind = |card: &str, driver: &str| {
            let device = drm.join(card).join("device");
            std::fs::create_dir_all(&device).unwrap();
            symlink(format!("../../drivers/{driver}"), device.join("driver")).unwrap();
        };
        bind("card0", "amdgpu");
        bind("card1", "nouveau");
        bind("card2", "other-nvidia");
        bind("card", "nvidia");
        bind("card0-DP-1", "nvidia");
        let before = has_nvidia_card(&drm);
        bind("card10", "nvidia");
        let detected = has_nvidia_card(&drm);
        std::fs::remove_dir_all(drm).unwrap();
        assert!(!before);
        assert!(detected);
    }
}
