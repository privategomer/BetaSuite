//! Hand a verified result to the desktop as data. Never execute the file.
use std::path::Path;

#[cfg(target_os = "linux")]
pub(super) fn show(path: &Path) -> Result<(), String> {
    use webkit2gtk::gio::{self, glib::variant::ToVariant, AppInfo, AppLaunchContext, Cancellable};
    let uri = tauri::Url::from_file_path(path).map_err(|_| "invalid file path")?;
    let service = "org.freedesktop.FileManager1";
    let result = gio::bus_get_sync(gio::BusType::Session, None::<&Cancellable>).and_then(|bus| {
        bus.call_sync(
            Some(service),
            "/org/freedesktop/FileManager1",
            service,
            "ShowItems",
            Some(&(vec![uri.as_str()], "").to_variant()),
            None,
            gio::DBusCallFlags::NONE,
            5000,
            None::<&Cancellable>,
        )
    });
    if let Err(err) = result {
        log::debug!("desktop selection unavailable, opening containing folder: {err}");
        let parent = path.parent().ok_or("missing parent")?;
        let folder = tauri::Url::from_directory_path(parent).map_err(|_| "invalid folder")?;
        AppInfo::launch_default_for_uri(folder.as_str(), None::<&AppLaunchContext>)
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[cfg(windows)]
pub(super) fn show(path: &Path) -> Result<(), String> {
    use std::{ffi::c_void, os::windows::ffi::OsStrExt, ptr::null};
    #[link(name = "ole32")]
    extern "system" {
        fn CoInitializeEx(reserved: *const c_void, flags: u32) -> i32;
        fn CoUninitialize();
    }
    #[link(name = "shell32")]
    extern "system" {
        fn ILCreateFromPathW(path: *const u16) -> *mut c_void;
        fn SHOpenFolderAndSelectItems(
            item: *const c_void,
            count: u32,
            children: *const *const c_void,
            flags: u32,
        ) -> i32;
        fn ILFree(item: *mut c_void);
    }
    let wide: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
    // With zero children the absolute item identifies the file to select.
    // Keep the allocation alive through the call and free it on either result.
    unsafe {
        // A blocking worker may have no COM apartment. Balance successful
        // initialization even if the shell cannot resolve the path.
        let initialized = CoInitializeEx(null(), 2);
        if initialized < 0 {
            return Err(format!("COM initialization failed ({initialized})"));
        }
        let item = ILCreateFromPathW(wide.as_ptr());
        if item.is_null() {
            CoUninitialize();
            return Err("invalid shell item".into());
        }
        let status = SHOpenFolderAndSelectItems(item, 0, null(), 0);
        ILFree(item);
        CoUninitialize();
        if status < 0 {
            return Err(format!("shell error {status}"));
        }
    }
    Ok(())
}

#[cfg(target_os = "macos")]
pub(super) fn show(path: &Path) -> Result<(), String> {
    let status = std::process::Command::new("/usr/bin/open")
        .arg("-R")
        .arg(path)
        .status()
        .map_err(|err| err.to_string())?;
    if status.success() {
        Ok(())
    } else {
        Err(status.to_string())
    }
}
