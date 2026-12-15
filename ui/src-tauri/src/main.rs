// No console window behind the app in Windows release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(target_os = "linux")]
mod webkit_renderer;

fn main() {
    #[cfg(target_os = "linux")]
    let renderer = webkit_renderer::configure(
        |key| std::env::var_os(key),
        || webkit_renderer::has_nvidia_card(std::path::Path::new("/sys/class/drm")),
        // SAFETY: Still single-threaded at entry, before the shell, Tauri
        // or WebKit can start other threads that read the environment.
        |key, value| unsafe { std::env::set_var(key, value) },
    );
    std::process::exit(betasuite_lib::run(
        #[cfg(target_os = "linux")]
        renderer,
    ));
}
