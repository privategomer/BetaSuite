//! The setup runner against a local HTTP server and a fake uv: no network,
//! no real uv or Python, and every folder in a per-test scratch folder, so
//! nothing here can reach a real venv or the app's own data.
//!
//! The fake uv is a shell script inside a .tar.gz the server hands out like
//! the real archive. It logs each call with the uv variables it saw and
//! makes the files the real one would; a file in its control folder makes
//! a step block (for kill tests) or fail. A kill is a real SIGKILL of a
//! child process running the runner: this test binary run again with
//! [`CHILD_ENV`] set.

use super::*;
use std::collections::VecDeque;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::unix::fs::PermissionsExt;
use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex};
use std::time::SystemTime;

const CHILD_ENV: &str = "BETASUITE_SETUP_TEST_CHILD";
const PLATFORM: &str = "test-platform";
const REQUEST: &str = "cpython-3.12.99";
const WAIT: Duration = Duration::from_secs(20);

// ---------------------------------------------------------------------------
// Scratch folders
// ---------------------------------------------------------------------------

struct Scratch(PathBuf);

impl Scratch {
    fn new(name: &str) -> Self {
        static COUNT: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!(
            "betasuite-setup-test-{name}-{}-{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::SeqCst)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("scratch folder");
        Scratch(dir)
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

// ---------------------------------------------------------------------------
// The local server
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
enum Mode {
    Normal,
    /// Send this many body bytes, then close the connection.
    DropAfter(usize),
    /// Send this many body bytes, then reset the connection.
    ResetAfter(usize),
    /// Send this many body bytes, then hold the connection open.
    StallAfter(usize),
    /// Answer every request with the whole file (200), Range or not.
    IgnoreRange,
    /// Answer a Range request with a 206 that starts one byte later.
    ShiftRange,
    Status(u16),
    /// Serve this body instead of the file.
    Body(Vec<u8>),
    /// Send the body this many bytes at a time, with a pause between.
    Slow(usize),
}

#[derive(Default)]
struct Served {
    /// The Range header of each request, in order.
    ranges: Vec<Option<String>>,
    /// One mode per request, then Normal.
    modes: VecDeque<Mode>,
}

struct Server {
    url: String,
    served: Arc<Mutex<Served>>,
}

impl Server {
    fn start(body: Vec<u8>) -> Server {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let url = format!("http://{}/uv.tar.gz", listener.local_addr().unwrap());
        let served = Arc::new(Mutex::new(Served::default()));
        let shared = served.clone();
        thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let served = shared.clone();
                let body = body.clone();
                thread::spawn(move || answer(stream, &body, &served));
            }
        });
        Server { url, served }
    }

    fn then(&self, mode: Mode) {
        self.served.lock().unwrap().modes.push_back(mode);
    }

    fn ranges(&self) -> Vec<Option<String>> {
        self.served.lock().unwrap().ranges.clone()
    }
}

fn answer(mut stream: TcpStream, file: &[u8], served: &Mutex<Served>) {
    let mut request = Vec::new();
    let mut byte = [0u8; 1];
    while !request.ends_with(b"\r\n\r\n") {
        match stream.read(&mut byte) {
            Ok(1) => request.push(byte[0]),
            _ => return,
        }
    }
    let text = String::from_utf8_lossy(&request).to_string();
    let range = text.lines().find_map(|line| {
        let (name, value) = line.split_once(':')?;
        name.trim()
            .eq_ignore_ascii_case("range")
            .then(|| value.trim().to_owned())
    });
    let mode = {
        let mut served = served.lock().unwrap();
        served.ranges.push(range.clone());
        served.modes.pop_front().unwrap_or(Mode::Normal)
    };
    let start: Option<usize> = range
        .as_deref()
        .and_then(|value| value.strip_prefix("bytes="))
        .and_then(|value| value.trim_end_matches('-').parse().ok());
    let (status, mut first, body): (u16, usize, Vec<u8>) = match (&mode, start) {
        (Mode::Status(code), _) => (*code, 0, b"no".to_vec()),
        (Mode::Body(other), _) => (200, 0, other.clone()),
        (Mode::IgnoreRange, _) | (_, None) => (200, 0, file.to_vec()),
        (Mode::ShiftRange, Some(start)) => (206, start + 1, file[start + 1..].to_vec()),
        (_, Some(start)) => (206, start, file[start..].to_vec()),
    };
    if status != 206 {
        first = 0;
    }
    let mut head = format!(
        "HTTP/1.1 {status} X\r\nContent-Length: {}\r\nConnection: close\r\n",
        body.len()
    );
    if status == 206 {
        head.push_str(&format!(
            "Content-Range: bytes {first}-{}/{}\r\n",
            file.len() - 1,
            file.len()
        ));
    }
    head.push_str("\r\n");
    if stream.write_all(head.as_bytes()).is_err() {
        return;
    }
    let cut = match mode {
        Mode::DropAfter(n) | Mode::ResetAfter(n) | Mode::StallAfter(n) => n.min(body.len()),
        _ => body.len(),
    };
    if let Mode::Slow(step) = mode {
        for piece in body.chunks(step) {
            if stream
                .write_all(piece)
                .and_then(|()| stream.flush())
                .is_err()
            {
                return;
            }
            thread::sleep(Duration::from_millis(30));
        }
        return;
    }
    let _ = stream.write_all(&body[..cut]);
    let _ = stream.flush();
    match mode {
        Mode::ResetAfter(_) => reset(&stream),
        Mode::StallAfter(_) => thread::sleep(WAIT),
        _ => {}
    }
}

/// Closes with a TCP reset (SO_LINGER 0) instead of a clean close.
fn reset(stream: &TcpStream) {
    use std::os::unix::io::AsRawFd;
    let linger = libc::linger {
        l_onoff: 1,
        l_linger: 0,
    };
    // SAFETY: a valid socket and a linger struct of the size passed.
    unsafe {
        libc::setsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_LINGER,
            &linger as *const libc::linger as *const libc::c_void,
            std::mem::size_of::<libc::linger>() as libc::socklen_t,
        );
    }
}

// ---------------------------------------------------------------------------
// The fake uv and its archive
// ---------------------------------------------------------------------------

fn fake_uv(log: &Path, control: &Path) -> String {
    format!(
        r#"#!/bin/sh
log='{log}'
control='{control}'
{{
  printf 'call'; for a in "$@"; do printf ' %s' "$a"; done; printf '\n'
  printf 'env UV_CACHE_DIR=%s\n' "$UV_CACHE_DIR"
  printf 'env UV_PYTHON_INSTALL_DIR=%s\n' "$UV_PYTHON_INSTALL_DIR"
  printf 'env UV_PYTHON_PREFERENCE=%s\n' "$UV_PYTHON_PREFERENCE"
  printf 'env UV_NO_CONFIG=%s\n' "$UV_NO_CONFIG"
  printf 'env VIRTUAL_ENV=%s\n' "${{VIRTUAL_ENV-unset}}"
}} >> "$log"
block() {{ if [ -e "$control/block-$1" ]; then echo $$ > "$control/started-$1"; exec sleep 30; fi; }}
fail() {{ if [ -e "$control/fail-$1" ]; then echo "fake failure" >&2; exit 3; fi; }}
case "$1" in
python)
  block python; fail python
  dir="$UV_PYTHON_INSTALL_DIR/$3-linux-x86_64-gnu/bin"
  mkdir -p "$dir"
  printf '#!/bin/sh\nexit 0\n' > "$dir/python3"; chmod +x "$dir/python3" ;;
venv)
  block venv; fail venv
  for last; do :; done
  mkdir -p "$last/bin"
  cat > "$last/bin/python" <<EOF
#!/bin/sh
case "\$*" in
  *importlib.metadata*)
    if [ -e "$control/legacy-opencv" ]; then echo True; else echo False; fi
    exit 0 ;;
esac
[ -e "$control/broken-imports" ] && exit 1
exit 0
EOF
  chmod +x "$last/bin/python" ;;
pip)
  if [ "$2" = install ]; then
    mkdir -p "$UV_CACHE_DIR/wheels"
    head -c 5000 /dev/zero > "$UV_CACHE_DIR/wheels/w-$$"
    block packages; fail packages
  elif [ "$2" = uninstall ]; then
    for last; do :; done
    if [ "$last" = opencv-python ]; then rm -f "$control/legacy-opencv"; fi
  fi ;;
esac
exit 0
"#,
        log = log.display(),
        control = control.display()
    )
}

/// A .tar.gz holding `uv-test/uv`, the fake.
fn fake_archive(scratch: &Path, log: &Path, control: &Path) -> Vec<u8> {
    let package = scratch.join("package");
    let inner = package.join("uv-test");
    fs::create_dir_all(&inner).unwrap();
    let uv = inner.join("uv");
    fs::write(&uv, fake_uv(log, control)).unwrap();
    fs::set_permissions(&uv, fs::Permissions::from_mode(0o755)).unwrap();
    let archive = scratch.join("uv.tar.gz");
    let status = Command::new("tar")
        .arg("-czf")
        .arg(&archive)
        .arg("-C")
        .arg(&package)
        .arg("uv-test")
        .status()
        .expect("tar");
    assert!(status.success());
    fs::read(&archive).unwrap()
}

fn sha256_hex(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn pins(url: &str, archive: &[u8]) -> Pins {
    let mut files = BTreeMap::new();
    files.insert(
        PLATFORM.to_owned(),
        FilePin {
            name: "uv-test.tar.gz".to_owned(),
            url: url.to_owned(),
            size: archive.len() as u64,
            sha256: sha256_hex(archive),
        },
    );
    let mut packages = BTreeMap::new();
    for (set, file) in [
        ("cpu", "requirements-cpu.txt"),
        ("gpu", "requirements-gpu.txt"),
    ] {
        packages.insert(
            set.to_owned(),
            PackagePin {
                requirements: file.to_owned(),
                download_bytes: 10_000,
                disk_bytes: 20_000,
            },
        );
    }
    Pins {
        format: 1,
        uv: UvPin {
            version: "0.0.1".to_owned(),
            files,
        },
        python: PythonPin {
            version: "3.12.99".to_owned(),
            request: REQUEST.to_owned(),
        },
        packages,
    }
}

// ---------------------------------------------------------------------------
// One test's world
// ---------------------------------------------------------------------------

struct World {
    scratch: Scratch,
    layout: Layout,
    log: PathBuf,
    control: PathBuf,
    archive: Vec<u8>,
    server: Server,
    pins: Pins,
}

impl World {
    fn new(name: &str) -> World {
        let scratch = Scratch::new(name);
        let root = scratch.0.clone();
        let engine = root.join("engine");
        fs::create_dir_all(&engine).unwrap();
        fs::write(engine.join("requirements.txt"), "numpy==2\n").unwrap();
        fs::write(
            engine.join("requirements-cpu.txt"),
            "-r requirements.txt\nonnxruntime\n",
        )
        .unwrap();
        fs::write(
            engine.join("requirements-gpu.txt"),
            "-r requirements.txt\nonnxruntime-gpu\n",
        )
        .unwrap();
        let control = root.join("control");
        fs::create_dir_all(&control).unwrap();
        let log = root.join("uv-calls.log");
        let archive = fake_archive(&root, &log, &control);
        let server = Server::start(archive.clone());
        let pins = pins(&server.url, &archive);
        let layout = Layout::new(
            root.join("data").join("runtime"),
            root.join("cache").join(CACHE_NAME),
            engine,
        )
        .unwrap();
        World {
            scratch,
            layout,
            log,
            control,
            archive,
            server,
            pins,
        }
    }

    fn run_with(&self, set: &str, stop: &AtomicBool) -> (Result<(), Failure>, Vec<Progress>) {
        let seen = Mutex::new(Vec::new());
        let record = |progress: &Progress| seen.lock().unwrap().push(progress.clone());
        let runner = Runner {
            layout: &self.layout,
            pins: &self.pins,
            set,
            platform: PLATFORM,
            stop,
            progress: &record,
        };
        let result = runner.run();
        (result, seen.into_inner().unwrap())
    }

    fn run(&self) -> Result<(), Failure> {
        self.run_with("cpu", &AtomicBool::new(false)).0
    }

    fn runner<'a>(&'a self, stop: &'a AtomicBool, progress: ProgressFn<'a>) -> Runner<'a> {
        Runner {
            layout: &self.layout,
            pins: &self.pins,
            set: "cpu",
            platform: PLATFORM,
            stop,
            progress,
        }
    }

    /// The uv subcommands called so far: "python install", "venv", ...
    fn calls(&self) -> Vec<String> {
        fs::read_to_string(&self.log)
            .unwrap_or_default()
            .lines()
            .filter_map(|line| line.strip_prefix("call "))
            .map(|line| line.split(' ').take(2).collect::<Vec<_>>().join(" "))
            .map(|call| {
                if call.starts_with("venv") {
                    "venv".to_owned()
                } else {
                    call
                }
            })
            .collect()
    }

    fn part(&self) -> PathBuf {
        download::part_path(&self.layout.archives().join("uv-test.tar.gz"))
    }

    fn control(&self, name: &str) -> PathBuf {
        self.control.join(name)
    }

    /// Runs the runner in a child process (this test binary again).
    fn spawn_child(&self) -> Child {
        let config = json!({
            "runtime": self.layout.runtime,
            "cache": self.layout.cache,
            "engine": self.layout.engine,
            "url": self.server.url,
            "archive_size": self.archive.len(),
            "archive_sha256": sha256_hex(&self.archive),
        });
        Command::new(std::env::current_exe().unwrap())
            .args([
                "setup::tests::child_process_entry",
                "--exact",
                "--nocapture",
                "--test-threads",
                "1",
            ])
            .env(CHILD_ENV, config.to_string())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("child test process")
    }
}

fn wait_until(what: &str, ready: impl Fn() -> bool) {
    let started = Instant::now();
    while !ready() {
        assert!(started.elapsed() < WAIT, "timed out waiting for {what}");
        thread::sleep(Duration::from_millis(20));
    }
}

fn kill(child: &mut Child) {
    child.kill().expect("SIGKILL");
    child.wait().expect("reaped");
}

fn alive(pid: i32) -> bool {
    // SAFETY: signal 0 only checks that the process exists.
    unsafe { libc::kill(pid, 0) == 0 }
}

/// Run by [`World::spawn_child`] in the child; a no-op in a normal run.
#[test]
fn child_process_entry() {
    let Some(config) = std::env::var_os(CHILD_ENV) else {
        return;
    };
    let config: Value = serde_json::from_str(&config.to_string_lossy()).unwrap();
    let path = |key: &str| PathBuf::from(config[key].as_str().unwrap());
    let layout = Layout::new(path("runtime"), path("cache"), path("engine")).unwrap();
    let mut pins = pins(config["url"].as_str().unwrap(), &[]);
    let file = pins.uv.files.get_mut(PLATFORM).unwrap();
    file.size = config["archive_size"].as_u64().unwrap();
    file.sha256 = config["archive_sha256"].as_str().unwrap().to_owned();
    let stop = AtomicBool::new(false);
    let runner = Runner {
        layout: &layout,
        pins: &pins,
        set: "cpu",
        platform: PLATFORM,
        stop: &stop,
        progress: &|_| {},
    };
    let code = if runner.run().is_ok() { 0 } else { 1 };
    std::process::exit(code);
}

/// Every file under the setup folders with its size and modification time.
fn snapshot(layout: &Layout) -> Vec<(PathBuf, u64, SystemTime)> {
    fn walk(dir: &Path, out: &mut Vec<(PathBuf, u64, SystemTime)>) {
        let Ok(entries) = fs::read_dir(dir) else {
            return;
        };
        for entry in entries.flatten() {
            let meta = entry.metadata().unwrap();
            if meta.is_dir() {
                walk(&entry.path(), out);
            }
            out.push((entry.path(), meta.len(), meta.modified().unwrap()));
        }
    }
    let mut out = Vec::new();
    walk(&layout.runtime, &mut out);
    walk(&layout.cache, &mut out);
    out.sort();
    out
}

// ---------------------------------------------------------------------------
// A full run, and a second one
// ---------------------------------------------------------------------------

#[test]
fn a_fresh_run_does_every_step_in_order() {
    let world = World::new("fresh");
    let (result, progress) = world.run_with("cpu", &AtomicBool::new(false));
    assert_eq!(result, Ok(()));
    assert_eq!(
        world.calls(),
        ["python install", "venv", "pip install"],
        "uv's own calls, after the uv step downloaded it"
    );
    assert!(world.layout.uv_exe().is_file());
    assert!(world.layout.venv_python().is_file());
    let steps: Vec<(String, &str)> = progress
        .iter()
        .filter_map(|p| match p {
            Progress::Step { step, state } => Some((step.clone(), *state)),
            _ => None,
        })
        .collect();
    let expected: Vec<(String, &str)> = STEPS
        .iter()
        .flat_map(|step| [(step.to_string(), "running"), (step.to_string(), "done")])
        .collect();
    assert_eq!(steps, expected);
    assert!(progress.iter().any(|p| matches!(p,
        Progress::Bytes { step, bytes, total, estimate: false }
            if step == "uv" && bytes == total && *total == world.archive.len() as u64)));
    let state = State::load(&world.layout.state_file());
    assert_eq!(state.package_set.as_deref(), Some("cpu"));
    assert_eq!(state.steps.len(), 4);
    assert!(!world.part().exists());
}

#[test]
fn a_second_run_after_success_changes_nothing() {
    let world = World::new("second");
    world.run().unwrap();
    let calls = world.calls();
    let requests = world.server.ranges().len();
    let before = snapshot(&world.layout);
    // Modification times have a coarse grain on some file systems.
    thread::sleep(Duration::from_millis(20));
    let (result, progress) = world.run_with("cpu", &AtomicBool::new(false));
    assert_eq!(result, Ok(()));
    assert_eq!(world.calls(), calls, "no uv call");
    assert_eq!(world.server.ranges().len(), requests, "no download");
    assert_eq!(snapshot(&world.layout), before, "no file written");
    assert!(progress.iter().all(|p| matches!(
        p,
        Progress::Step {
            state: "skipped",
            ..
        }
    )));
}

#[test]
fn a_changed_requirement_file_reruns_only_the_packages_step() {
    let world = World::new("requirements");
    world.run().unwrap();
    fs::write(world.layout.engine.join("requirements.txt"), "numpy==3\n").unwrap();
    world.run().unwrap();
    assert_eq!(
        world.calls(),
        ["python install", "venv", "pip install", "pip install"]
    );
}

#[test]
fn a_new_uv_pin_redoes_only_uv() {
    let mut world = World::new("new-pin");
    world.run().unwrap();
    world.pins.uv.version = "0.0.2".to_owned();
    let (result, seen) = world.run_with("cpu", &AtomicBool::new(false));
    result.unwrap();
    assert_eq!(
        world.calls(),
        ["python install", "venv", "pip install"],
        "nothing the old uv installed is redone"
    );
    let step = |name: &str| {
        seen.iter().find_map(|progress| match progress {
            Progress::Step { step, state } if step == name && *state != "running" => Some(*state),
            _ => None,
        })
    };
    assert_eq!(step("uv"), Some("done"), "the new uv is set up");
    for name in ["python", "venv", "packages"] {
        assert_eq!(step(name), Some("skipped"), "{name}");
    }
    let stop = AtomicBool::new(false);
    let fingerprints = world.runner(&stop, &|_| {}).fingerprints().unwrap();
    let state = State::load(&world.layout.state_file());
    assert!(state.is_done("uv", &fingerprints.uv));
    assert!(state.is_done("packages", &fingerprints.packages));
}

#[test]
fn a_new_python_pin_redoes_python_the_venv_and_the_packages() {
    let mut world = World::new("new-python");
    world.run().unwrap();
    world.pins.python.request = "3.12.99".to_owned();
    world.run().unwrap();
    assert_eq!(
        world.calls(),
        [
            "python install",
            "venv",
            "pip install",
            "python install",
            "venv",
            "pip install"
        ]
    );
}

#[test]
fn activation_plans_only_the_affected_runtime_steps_and_preserves_onboarding() {
    let mut world = World::new("activation-pins");
    world.run().unwrap();
    let stop = AtomicBool::new(false);
    finish(&world.runner(&stop, &|_| {}), "nudenet-320n", "chosen").unwrap();
    let state_file = world.layout.state_file();
    let state = State::load_for_upgrade(&state_file).unwrap();
    let original = world.pins.clone();
    let before = snapshot(&world.layout);
    let requests = world.server.ranges().len();
    let calls = world.calls();
    assert_eq!(
        world.runner(&stop, &|_| {}).upgrade_steps(&state).unwrap(),
        Vec::<&str>::new()
    );
    assert_eq!(snapshot(&world.layout), before);
    assert_eq!(world.server.ranges().len(), requests);
    assert_eq!(world.calls(), calls);

    world.pins.uv.version = "0.0.2".to_owned();
    assert_eq!(
        world.runner(&stop, &|_| {}).upgrade_steps(&state).unwrap(),
        ["uv"]
    );
    assert_eq!(
        world.server.ranges().len(),
        requests,
        "planning does not fetch"
    );
    world.pins = original.clone();
    world.pins.python.request = "3.12.99".to_owned();
    assert_eq!(
        world.runner(&stop, &|_| {}).upgrade_steps(&state).unwrap(),
        ["python", "venv", "packages"]
    );
    world.pins = original;
    fs::write(world.layout.engine.join("requirements.txt"), "numpy==3\n").unwrap();
    let progress = |_: &Progress| {};
    let runner = world.runner(&stop, &progress);
    assert_eq!(runner.upgrade_steps(&state).unwrap(), ["packages"]);
    runner.run_upgrade(state.clone()).unwrap();
    let finished = State::load_for_upgrade(&state_file).unwrap();
    assert_eq!(finished.finished, state.finished);
    assert_eq!(finished.package_set, state.package_set);
    assert!(finished.completed_before);
    assert!(runner.upgrade_steps(&finished).unwrap().is_empty());
    assert_eq!(
        world.calls(),
        ["python install", "venv", "pip install", "pip install"]
    );
}

#[test]
fn activation_refuses_an_unknown_setup_format_without_rewriting_it() {
    let world = World::new("activation-format");
    let path = world.layout.state_file();
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let future = br#"{"format":2,"package_set":"gpu","completed_before":true,"future":[1]}"#;
    fs::write(&path, future).unwrap();
    assert!(State::load_for_upgrade(&path)
        .unwrap_err()
        .to_string()
        .contains("format 2"));
    assert_eq!(fs::read(&path).unwrap(), future);
    assert!(world.calls().is_empty());
}

#[test]
fn a_missing_result_redoes_its_step_and_the_ones_after() {
    let world = World::new("missing");
    world.run().unwrap();
    fs::remove_dir_all(world.layout.venv()).unwrap();
    world.run().unwrap();
    assert_eq!(
        world.calls(),
        [
            "python install",
            "venv",
            "pip install",
            "venv",
            "pip install"
        ]
    );
}

#[test]
fn another_python_in_the_folder_is_not_the_pinned_one() {
    let world = World::new("other-python");
    world.run().unwrap();
    let python_dir = world.layout.python_dir();
    for entry in fs::read_dir(&python_dir).unwrap().flatten() {
        fs::remove_dir_all(entry.path()).unwrap();
    }
    let stray = python_dir
        .join("cpython-3.11.0-linux-x86_64-gnu")
        .join("bin");
    fs::create_dir_all(&stray).unwrap();
    fs::write(stray.join("python3"), "").unwrap();
    world.run().unwrap();
    assert_eq!(
        world.calls(),
        [
            "python install",
            "venv",
            "pip install",
            "python install",
            "venv",
            "pip install"
        ]
    );
}

#[test]
fn switching_the_package_set_removes_the_other_onnxruntime_first() {
    let world = World::new("switch");
    world.run().unwrap();
    let (result, _) = world.run_with("gpu", &AtomicBool::new(false));
    assert_eq!(result, Ok(()));
    assert_eq!(
        world.calls(),
        [
            "python install",
            "venv",
            "pip install",
            "pip uninstall",
            "pip install"
        ]
    );
    let log = fs::read_to_string(&world.log).unwrap();
    assert!(log.contains("requirements-gpu.txt"));
}

#[test]
fn a_headless_upgrade_clears_the_shared_cv2_module_before_installing() {
    let world = World::new("opencv-upgrade");
    world.run().unwrap();
    fs::write(world.control("legacy-opencv"), "").unwrap();
    fs::write(
        world.layout.engine.join("requirements.txt"),
        "opencv-python-headless\n",
    )
    .unwrap();
    world.run().unwrap();
    assert_eq!(
        &world.calls()[3..],
        ["pip uninstall", "pip uninstall", "pip install"]
    );
    let log = fs::read_to_string(&world.log).unwrap();
    let uninstall: Vec<_> = log
        .lines()
        .filter(|line| line.contains("pip uninstall"))
        .collect();
    assert!(uninstall[0].ends_with("opencv-python-headless"));
    assert!(uninstall[1].ends_with("opencv-python"));
    assert!(!world.control("legacy-opencv").exists());
    world.run().unwrap();
    assert_eq!(world.calls().len(), 6);
}

// ---------------------------------------------------------------------------
// Confinement
// ---------------------------------------------------------------------------

#[test]
fn uv_sees_only_the_layout_folders_and_installs_no_shims() {
    let world = World::new("confined");
    world.run().unwrap();
    let log = fs::read_to_string(&world.log).unwrap();
    let cache = format!("env UV_CACHE_DIR={}", world.layout.uv_cache().display());
    let python = format!(
        "env UV_PYTHON_INSTALL_DIR={}",
        world.layout.python_dir().display()
    );
    for call in log.split("call ").skip(1) {
        assert!(call.contains(&cache), "{call}");
        assert!(call.contains(&python), "{call}");
        assert!(
            call.contains("env UV_PYTHON_PREFERENCE=only-managed"),
            "{call}"
        );
        assert!(call.contains("env UV_NO_CONFIG=1"), "{call}");
        assert!(call.contains("--no-config"), "{call}");
    }
    let install = log
        .lines()
        .find(|line| line.starts_with("call python install"))
        .unwrap();
    assert!(install.contains(&format!(" {REQUEST} ")), "{install}");
    assert!(install.contains("--no-bin"), "{install}");
    let venv = log
        .lines()
        .find(|line| line.starts_with("call venv"))
        .unwrap();
    assert!(venv.contains("--no-python-downloads"), "{venv}");
    assert!(
        venv.contains(&world.layout.python_dir().display().to_string()),
        "{venv}"
    );
    assert!(
        venv.ends_with(&world.layout.venv().display().to_string()),
        "{venv}"
    );
    // Everything written is under the scratch folder.
    for (path, _, _) in snapshot(&world.layout) {
        assert!(path.starts_with(&world.scratch.0), "{}", path.display());
    }
}

#[test]
fn inherited_uv_settings_and_virtual_environments_are_removed() {
    let world = World::new("env");
    let inherited = [
        ("UV_INDEX_URL", "http://elsewhere"),
        ("UV_CACHE_DIR", "/shared/cache"),
        ("VIRTUAL_ENV", "/some/venv"),
        ("CONDA_PREFIX", "/conda"),
        ("PYTHONPATH", "/x"),
        ("PATH", "/usr/bin"),
    ]
    .map(|(k, v)| (OsString::from(k), OsString::from(v)));
    let command = uv_command(&world.layout, inherited.into_iter());
    let envs: BTreeMap<String, Option<String>> = command
        .get_envs()
        .map(|(k, v)| {
            (
                k.to_string_lossy().into_owned(),
                v.map(|v| v.to_string_lossy().into_owned()),
            )
        })
        .collect();
    assert_eq!(envs["UV_INDEX_URL"], None);
    assert_eq!(envs["VIRTUAL_ENV"], None);
    assert_eq!(envs["CONDA_PREFIX"], None);
    assert_eq!(envs["PYTHONPATH"], None);
    assert_eq!(
        envs["UV_CACHE_DIR"].as_deref(),
        Some(world.layout.uv_cache().to_str().unwrap())
    );
    assert!(!envs.contains_key("PATH"), "PATH is inherited untouched");
    assert_eq!(
        command.get_current_dir(),
        Some(world.layout.runtime.as_path())
    );
}

#[test]
fn a_layout_overlapping_the_engine_folder_is_refused() {
    let root = PathBuf::from("/x");
    let engine = root.join("repo");
    let cache = root.join("cache").join(CACHE_NAME);
    assert!(Layout::new(engine.join(".venv"), cache.clone(), engine.clone()).is_err());
    assert!(Layout::new(root.clone(), cache.clone(), engine.clone()).is_err());
    assert!(Layout::new(root.join("rt"), engine.join(CACHE_NAME), engine.clone()).is_err());
    assert!(Layout::new(
        root.join("rt"),
        root.join("cache").join("other"),
        engine.clone()
    )
    .is_err());
    // The runtime folder holding the engine folder, with the cache elsewhere.
    assert!(Layout::new(
        root.clone(),
        PathBuf::from("/y").join(CACHE_NAME),
        engine.clone()
    )
    .is_err());
    assert!(Layout::new(PathBuf::from("rt"), cache.clone(), engine.clone()).is_err());
    assert!(Layout::new(cache.join("rt"), cache.clone(), engine.clone()).is_err());
    assert!(Layout::new(root.join("rt"), cache, engine).is_ok());
}

#[test]
fn removal_outside_the_setup_folders_is_refused() {
    let world = World::new("remove");
    let outside = world.scratch.0.join("keep");
    fs::create_dir_all(&outside).unwrap();
    assert!(world.layout.remove(&outside).is_err());
    assert!(outside.is_dir());
    assert!(world.layout.remove(&world.layout.engine).is_err());
    assert!(world.layout.engine.is_dir());
}

// ---------------------------------------------------------------------------
// Downloads: lost network, kill, tampering
// ---------------------------------------------------------------------------

#[test]
fn a_lost_connection_keeps_the_part_and_the_next_run_resumes_it() {
    let world = World::new("lost");
    let cut = world.archive.len() / 2;
    world.server.then(Mode::DropAfter(cut));
    assert_eq!(
        world.run(),
        Err(Failure::Download {
            step: "uv".to_owned(),
            reason: "network"
        })
    );
    assert_eq!(fs::metadata(world.part()).unwrap().len(), cut as u64);
    assert!(world.calls().is_empty(), "nothing after a failed step");
    world.run().unwrap();
    assert_eq!(world.server.ranges(), [None, Some(format!("bytes={cut}-"))]);
    assert!(world.layout.uv_exe().is_file());
}

#[test]
fn a_reset_connection_keeps_the_part_and_the_next_run_resumes_it() {
    let world = World::new("reset");
    let cut = world.archive.len() / 3;
    world.server.then(Mode::ResetAfter(cut));
    let failure = world.run().unwrap_err();
    assert!(
        matches!(
            &failure,
            Failure::Download {
                reason: "network",
                ..
            }
        ),
        "{failure:?}"
    );
    let kept = fs::metadata(world.part()).unwrap().len();
    assert!(kept <= cut as u64);
    world.run().unwrap();
    assert_eq!(
        world.server.ranges().last().unwrap().as_deref(),
        (kept > 0).then(|| format!("bytes={kept}-")).as_deref()
    );
    assert!(world.layout.uv_exe().is_file());
}

#[test]
fn a_kill_in_the_middle_of_the_download_resumes_from_the_part() {
    let world = World::new("kill-download");
    let cut = world.archive.len() / 2;
    world.server.then(Mode::StallAfter(cut));
    let mut child = world.spawn_child();
    wait_until("the part to hold the first half", || {
        fs::metadata(world.part()).is_ok_and(|meta| meta.len() == cut as u64)
    });
    kill(&mut child);
    world.run().unwrap();
    assert_eq!(world.server.ranges(), [None, Some(format!("bytes={cut}-"))]);
    assert!(world.layout.uv_exe().is_file());
    assert!(!world.part().exists());
}

#[test]
fn a_server_ignoring_range_starts_the_file_over() {
    let world = World::new("ignore-range");
    let cut = world.archive.len() / 2;
    world.server.then(Mode::DropAfter(cut));
    world.server.then(Mode::IgnoreRange);
    assert!(world.run().is_err());
    world.run().unwrap();
    assert_eq!(world.server.ranges(), [None, Some(format!("bytes={cut}-"))]);
    assert!(world.layout.uv_exe().is_file());
}

#[test]
fn a_range_starting_elsewhere_discards_the_part() {
    let world = World::new("shift");
    world.server.then(Mode::DropAfter(world.archive.len() / 2));
    world.server.then(Mode::ShiftRange);
    assert!(world.run().is_err());
    assert_eq!(
        world.run(),
        Err(Failure::Download {
            step: "uv".to_owned(),
            reason: "http"
        })
    );
    assert!(!world.part().exists());
    world.run().unwrap();
    assert_eq!(world.server.ranges().last().unwrap(), &None);
}

#[test]
fn a_tampered_archive_is_rejected_and_deleted() {
    let world = World::new("tampered");
    let mut other = world.archive.clone();
    let last = other.len() - 1;
    other[last] ^= 0xff;
    world.server.then(Mode::Body(other));
    assert_eq!(
        world.run(),
        Err(Failure::HashMismatch {
            step: "uv".to_owned()
        })
    );
    assert!(!world.part().exists());
    assert!(!world.layout.uv_exe().exists());
    world.run().unwrap();
}

#[test]
fn an_oversized_body_is_rejected_and_deleted() {
    let world = World::new("oversize");
    let mut other = world.archive.clone();
    other.extend(std::iter::repeat_n(0u8, 300_000));
    world.server.then(Mode::Body(other));
    let (result, progress) = world.run_with("cpu", &AtomicBool::new(false));
    assert_eq!(
        result,
        Err(Failure::HashMismatch {
            step: "uv".to_owned()
        })
    );
    assert!(!world.part().exists());
    // Stopped at the pinned size, not read to the end and checked after.
    for event in progress {
        if let Progress::Bytes { bytes, total, .. } = event {
            assert!(bytes <= total, "{bytes} of {total}");
        }
    }
}

#[test]
fn a_part_longer_than_the_file_starts_over() {
    let world = World::new("long-part");
    fs::create_dir_all(world.layout.archives()).unwrap();
    let mut long = world.archive.clone();
    // One byte too long: the smallest part that cannot be the file.
    long.push(0);
    fs::write(world.part(), long).unwrap();
    world.run().unwrap();
    assert_eq!(world.server.ranges(), [None], "no Range past the end");
    assert!(world.layout.uv_exe().is_file());
}

#[test]
fn a_complete_part_is_placed_without_downloading() {
    // A kill after the last byte but before the rename leaves a whole part.
    let world = World::new("whole-part");
    fs::create_dir_all(world.layout.archives()).unwrap();
    fs::write(world.part(), &world.archive).unwrap();
    world.run().unwrap();
    assert!(world.server.ranges().is_empty(), "nothing fetched");
    assert!(world.layout.uv_exe().is_file());
}

#[test]
fn a_body_shorter_than_the_file_keeps_the_part() {
    // A server that ends the body cleanly, early (its own Content-Length).
    let world = World::new("short");
    let half = world.archive[..world.archive.len() / 2].to_vec();
    let kept = half.len() as u64;
    world.server.then(Mode::Body(half));
    assert_eq!(
        world.run(),
        Err(Failure::Download {
            step: "uv".to_owned(),
            reason: "network"
        })
    );
    assert_eq!(fs::metadata(world.part()).unwrap().len(), kept);
    world.run().unwrap();
    assert_eq!(
        world.server.ranges(),
        [None, Some(format!("bytes={kept}-"))]
    );
}

#[test]
fn a_damaged_archive_already_in_place_is_fetched_again() {
    let world = World::new("damaged-archive");
    fs::create_dir_all(world.layout.archives()).unwrap();
    let damaged = vec![0u8; world.archive.len()];
    fs::write(world.layout.archives().join("uv-test.tar.gz"), damaged).unwrap();
    world.run().unwrap();
    assert_eq!(world.server.ranges(), [None]);
    assert!(world.layout.uv_exe().is_file());
}

#[test]
fn a_stop_during_the_download_keeps_the_part() {
    let world = World::new("stop-download");
    world.server.then(Mode::Slow(16));
    let stop = AtomicBool::new(false);
    let result = thread::scope(|scope| {
        let run = scope.spawn(|| world.run_with("cpu", &stop).0);
        wait_until("some bytes", || {
            fs::metadata(world.part()).is_ok_and(|meta| meta.len() > 0)
        });
        stop.store(true, Ordering::SeqCst);
        run.join().unwrap()
    });
    assert_eq!(result, Err(Failure::Stopped));
    let kept = fs::metadata(world.part()).unwrap().len();
    assert!(kept > 0 && kept < world.archive.len() as u64, "{kept}");
    world.run().unwrap();
    assert_eq!(
        world.server.ranges().last().unwrap(),
        &Some(format!("bytes={kept}-"))
    );
}

#[test]
fn a_page_instead_of_the_archive_is_not_kept() {
    let world = World::new("html");
    world
        .server
        .then(Mode::Body(b"<!doctype html><p>sign in</p>".to_vec()));
    assert_eq!(
        world.run(),
        Err(Failure::Download {
            step: "uv".to_owned(),
            reason: "not_a_file"
        })
    );
    assert!(!world.part().exists());
}

#[test]
fn an_http_error_keeps_the_part() {
    let world = World::new("http");
    let cut = world.archive.len() / 2;
    world.server.then(Mode::DropAfter(cut));
    world.server.then(Mode::Status(503));
    assert!(world.run().is_err());
    assert_eq!(
        world.run(),
        Err(Failure::Download {
            step: "uv".to_owned(),
            reason: "http"
        })
    );
    assert_eq!(fs::metadata(world.part()).unwrap().len(), cut as u64);
}

#[test]
fn an_unpinned_platform_is_a_code_not_a_download() {
    let world = World::new("platform");
    let stop = AtomicBool::new(false);
    let runner = Runner {
        platform: "plan9-mips",
        ..world.runner(&stop, &|_| {})
    };
    assert_eq!(
        runner.run(),
        Err(Failure::Unsupported {
            platform: "plan9-mips".to_owned()
        })
    );
    assert!(world.server.ranges().is_empty());
}

// ---------------------------------------------------------------------------
// uv steps: kill, failure, stop
// ---------------------------------------------------------------------------

/// Kills the runner while uv works on `step`; the rerun repeats that step
/// only, and the killed runner's uv died with it.
fn kill_during(step: &str, expected_after: &[&str]) {
    let world = World::new(&format!("kill-{step}"));
    fs::write(world.control(&format!("block-{step}")), "").unwrap();
    let mut child = world.spawn_child();
    let started = world.control(&format!("started-{step}"));
    wait_until("the step to start", || {
        fs::read_to_string(&started).is_ok_and(|pid| !pid.trim().is_empty())
    });
    let uv_pid: i32 = fs::read_to_string(&started)
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    kill(&mut child);
    wait_until("the killed runner's uv to end with it", || !alive(uv_pid));
    fs::remove_file(world.control(&format!("block-{step}"))).unwrap();
    let before = world.calls().len();
    world.run().unwrap();
    assert_eq!(&world.calls()[before..], expected_after);
    assert!(world.layout.venv_python().is_file());
}

#[test]
fn a_kill_during_the_python_install_repeats_only_that_step_onwards() {
    kill_during("python", &["python install", "venv", "pip install"]);
}

#[test]
fn a_kill_during_venv_creation_repeats_it() {
    kill_during("venv", &["venv", "pip install"]);
}

#[test]
fn a_kill_during_the_packages_repeats_only_the_packages() {
    kill_during("packages", &["pip install"]);
}

#[test]
fn a_failing_uv_is_a_code_with_its_exit_status() {
    let world = World::new("fail");
    fs::write(world.control("fail-packages"), "").unwrap();
    assert_eq!(
        world.run(),
        Err(Failure::Tool {
            step: "packages".to_owned(),
            exit_code: Some(3)
        })
    );
    let state = State::load(&world.layout.state_file());
    assert!(!state.steps.contains_key("packages"));
    assert!(state.steps.contains_key("venv"));
}

#[test]
fn packages_that_do_not_import_fail_the_step() {
    let world = World::new("imports");
    fs::write(world.control("broken-imports"), "").unwrap();
    assert_eq!(
        world.run(),
        Err(Failure::Tool {
            step: "packages".to_owned(),
            exit_code: Some(1)
        })
    );
    fs::remove_file(world.control("broken-imports")).unwrap();
    world.run().unwrap();
}

#[test]
fn a_stop_request_ends_the_running_uv_and_keeps_progress() {
    let world = World::new("stop");
    fs::write(world.control("block-packages"), "").unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let started = world.control("started-packages");
    let (result, uv_pid) = thread::scope(|scope| {
        let run = scope.spawn(|| world.run_with("cpu", &stop).0);
        wait_until("the packages step", || {
            fs::read_to_string(&started).is_ok_and(|pid| !pid.trim().is_empty())
        });
        let pid: i32 = fs::read_to_string(&started)
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        stop.store(true, Ordering::SeqCst);
        (run.join().unwrap(), pid)
    });
    assert_eq!(result, Err(Failure::Stopped));
    wait_until("uv to be stopped", || !alive(uv_pid));
    let state = State::load(&world.layout.state_file());
    assert!(state.steps.contains_key("venv"));
    assert!(!state.steps.contains_key("packages"));
}

#[test]
fn a_full_disk_stops_before_the_package_downloads() {
    let mut world = World::new("disk");
    for pin in world.pins.packages.values_mut() {
        pin.download_bytes = u64::MAX / 4;
        pin.disk_bytes = u64::MAX / 2;
    }
    let failure = world.run().unwrap_err();
    assert!(matches!(failure, Failure::DiskFull { .. }), "{failure:?}");
    assert!(!world.calls().contains(&"pip install".to_owned()));
}

// ---------------------------------------------------------------------------
// The download cache
// ---------------------------------------------------------------------------

#[test]
fn the_download_cache_is_kept_while_installing_and_after_a_failure() {
    let world = World::new("cache-kept");
    fs::write(world.control("block-packages"), "").unwrap();
    let mut child = world.spawn_child();
    wait_until("the packages step", || {
        world.control("started-packages").exists()
    });
    assert!(
        world.layout.uv_cache().join("wheels").is_dir(),
        "cache in use"
    );
    assert!(world.layout.archives().is_dir());
    kill(&mut child);
    assert!(
        world.layout.uv_cache().join("wheels").is_dir(),
        "kept after a kill"
    );
    fs::remove_file(world.control("block-packages")).unwrap();
    fs::write(world.control("fail-packages"), "").unwrap();
    assert!(world.run().is_err());
    assert!(world.layout.cache.is_dir(), "kept after a failure");
    fs::remove_file(world.control("fail-packages")).unwrap();
    world.run().unwrap();
    assert!(
        world.layout.cache.is_dir(),
        "kept until the first run finishes"
    );
}

#[test]
fn finishing_deletes_the_cache_and_records_the_first_run() {
    let world = World::new("finish");
    world.run().unwrap();
    let held = tree_bytes(&world.layout.cache);
    assert!(held > 0);
    let stop = AtomicBool::new(false);
    let runner = world.runner(&stop, &|_| {});
    assert_eq!(finish(&runner, "nudenet-320n", "skipped"), Ok(held));
    assert!(!world.layout.cache.exists());
    assert!(world.layout.venv_python().is_file(), "the install stays");
    let state = State::load(&world.layout.state_file());
    assert_eq!(
        state.finished,
        Some(Finished {
            model: "nudenet-320n".to_owned(),
            hide: "skipped".to_owned(),
            cache_freed_bytes: held
        })
    );
    // A run after that changes nothing, and does not bring the cache back.
    world.run().unwrap();
    assert!(!world.layout.cache.exists());
    assert!(State::load(&world.layout.state_file()).finished.is_some());
}

#[test]
fn a_finished_first_run_is_remembered_when_steps_are_redone() {
    let mut world = World::new("remembered");
    world.run().unwrap();
    let stop = AtomicBool::new(false);
    finish(&world.runner(&stop, &|_| {}), "nudenet-320n", "skipped").unwrap();
    // An update with new pins: the steps are redone, and the first run's
    // screens come back (finished is cleared) but know it finished before,
    // so they reinstall without asking again or touching the settings.
    world.pins.python.request = "3.12.99".to_owned();
    assert!(!venv_ready(&world.runner(&stop, &|_| {})));
    world.run().unwrap();
    let state = State::load(&world.layout.state_file());
    assert!(state.finished.is_none());
    assert!(state.completed_before);
    finish(&world.runner(&stop, &|_| {}), "nudenet-320n", "kept").unwrap();
    assert!(State::load(&world.layout.state_file()).completed_before);
}

#[test]
fn a_new_python_pin_means_the_venv_is_not_ready() {
    let mut world = World::new("python-pin-ready");
    world.run().unwrap();
    let stop = AtomicBool::new(false);
    assert!(venv_ready(&world.runner(&stop, &|_| {})));
    world.pins.uv.version = "0.0.2".to_owned();
    assert!(
        venv_ready(&world.runner(&stop, &|_| {})),
        "a new uv alone leaves the installed Python and packages ready"
    );
    world.pins.python.request = "3.12.99".to_owned();
    assert!(!venv_ready(&world.runner(&stop, &|_| {})));
}

/// A uv-driven step that fails (a lost network ends uv with an error), then
/// a rerun: the steps before it are not repeated and the download cache is
/// kept for uv to reuse.
fn fail_then_rerun(step: &str, expected_after: &[&str]) {
    let world = World::new(&format!("fail-{step}"));
    fs::write(world.control(&format!("fail-{step}")), "").unwrap();
    let failure = world.run().unwrap_err();
    assert!(
        matches!(&failure, Failure::Tool { step: failed, exit_code: Some(3) } if failed == step),
        "{failure:?}"
    );
    assert!(world.layout.archives().is_dir(), "downloads kept");
    let before = world.calls().len();
    fs::remove_file(world.control(&format!("fail-{step}"))).unwrap();
    world.run().unwrap();
    assert_eq!(&world.calls()[before..], expected_after);
}

#[test]
fn a_failed_python_install_reruns_from_python() {
    fail_then_rerun("python", &["python install", "venv", "pip install"]);
}

#[test]
fn a_failed_package_install_reruns_only_the_packages() {
    fail_then_rerun("packages", &["pip install"]);
}

#[test]
fn finishing_before_the_packages_are_in_deletes_nothing() {
    let world = World::new("finish-early");
    fs::write(world.control("fail-packages"), "").unwrap();
    assert!(world.run().is_err());
    let stop = AtomicBool::new(false);
    let runner = world.runner(&stop, &|_| {});
    assert!(finish(&runner, "nudenet-320n", "chosen").is_err());
    assert!(world.layout.cache.is_dir());
}

// ---------------------------------------------------------------------------
// State file
// ---------------------------------------------------------------------------

#[test]
fn a_damaged_state_file_starts_over_safely() {
    let world = World::new("damaged");
    world.run().unwrap();
    fs::write(world.layout.state_file(), "{not json").unwrap();
    world.run().unwrap();
    // Each step's result is still there, but without its record it redoes.
    assert_eq!(
        world.calls(),
        [
            "python install",
            "venv",
            "pip install",
            "python install",
            "venv",
            "pip install"
        ]
    );
}

#[test]
fn forget_from_drops_the_step_and_later_ones() {
    let mut state = State::new();
    for step in STEPS {
        state.steps.insert(step.to_owned(), "x".to_owned());
    }
    state.finished = Some(Finished::default());
    state.forget_from("venv", &STEPS);
    assert_eq!(
        state.steps.keys().cloned().collect::<Vec<_>>(),
        ["python", "uv"]
    );
    assert!(state.finished.is_none());
}

#[test]
fn the_shipped_pins_load_and_cover_the_released_platforms() {
    let engine = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
    let pins = Pins::load(&engine).expect("assets/setup/runtime.json");
    for platform in ["linux-x86_64", "windows-x86_64"] {
        assert!(pins.uv_file(platform).is_ok(), "{platform}");
    }
    assert!(pins.packages.contains_key("gpu"));
    assert!(pins.python.request.starts_with("cpython-3.12."));
}
