"""Local release desktop benchmark. Run ui_perf.sh --help for options."""

import argparse
import contextlib
from contextlib import contextmanager
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from betautils_labels import FIRST_RUN_ITEMS  # noqa: E402
import betautils_log as logs  # noqa: E402
import betautils_paths as paths  # noqa: E402

LOG = logs.silent_logger("ui_perf")
STARTUP_COUNT = 20
SCROLL_COUNT = 10
SCRUB_COUNT = 10
PAIR_COUNT = 5
TERMINAL = {"completed", "cancelled", "stopped"}
POLL_SECONDS = 0.1
SHA256 = re.compile(r"[a-fA-F0-9]{64}")
CONFIG = """move_completed_sources = False
storage_delete_permanently = False
reverse = {'enabled': False}
preview_mode_enabled = False
log_level = 'trace'
console_level = 'error'
"""


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "ui/src-tauri/target/release/betasuite",
                        help="release app binary, including an installed copy")
    parser.add_argument("--output-dir", type=Path, help="parent for a new private run directory")
    parser.add_argument("--console-level", choices=logs.LEVEL_NAMES, default="info")
    parser.add_argument("--scroll", action="store_true", help="include the 1,000-row Library scroll")
    parser.add_argument("--refresh-hz", type=float, help="active display refresh rate for scroll")
    parser.add_argument("--real-manifest", type=Path,
                        help="local JSON object with full SHA-256 values; prompts before using real clips")
    args = parser.parse_args()
    if args.refresh_hz is not None and not 10 <= args.refresh_hz <= 1000:
        parser.error(f"--refresh-hz received {args.refresh_hz!r}; expected 10 to 1000 Hz")
    if args.scroll and args.refresh_hz is None:
        parser.error("--scroll requires --refresh-hz with the active display's refresh rate")
    return args


def dump(path, data):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    pending.replace(path)


def append(path, data):
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(data, allow_nan=False) + "\n")


def digest(path, algorithm="sha256"):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def capture(*command, required=True, env=None, timeout=15):
    LOG.trace("run %s", command)
    try:
        response = subprocess.run(command, cwd=ROOT, env=env, check=True, capture_output=True,
                                  text=True, errors="replace", timeout=timeout)
        return response.stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        if required:
            raise RuntimeError(f"{command[0]} failed: {error}; {getattr(error, 'stderr', '')}") from error
        LOG.debug("%s unavailable: %s", command[0], error)
        return None


def real_sources(manifest, data_root):
    if not sys.stdin.isatty() or input("Include local real footage? Type yes to proceed [no] ").strip().lower() != "yes":
        raise RuntimeError("real footage requires explicit confirmation in a terminal; omit --real-manifest for synthetic inputs")
    entries = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(entries, dict) or not entries or not all(
            isinstance(value, str) and SHA256.fullmatch(value) for value in entries.values()):
        raise ValueError("--real-manifest must be a nonempty JSON object with full SHA-256 string values")
    wanted = [value.lower() for value in entries.values()]
    if len(set(wanted)) != len(wanted):
        raise ValueError("--real-manifest contains duplicate SHA-256 values")
    from betautils_catalog_index import is_video_name

    found = {}
    for folder, directories, names in os.walk(data_root):
        directories.sort()
        for name in sorted(names):
            candidate = Path(folder) / name
            if not is_video_name(name) or candidate.is_symlink() or not candidate.is_file():
                continue
            identity = digest(candidate)
            if identity in wanted:
                found.setdefault(identity, candidate)
        if len(found) == len(wanted):
            break
    missing = set(wanted) - found.keys()
    if missing:
        raise ValueError(f"{len(missing)} manifest SHA-256 value(s) were not found under the app data folder {data_root}")
    return [found[key] for key in wanted]


def create_fixture(path, width, height, seconds, gop):
    capture("ffmpeg", "-nostdin", "-v", "error", "-filter_threads", "2", "-f", "lavfi",
            "-i", f"testsrc2=size={width}x{height}:rate=30", "-t", str(seconds), "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "4", "-pix_fmt", "yuv420p",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", str(path), timeout=300)
    probe = json.loads(capture("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams",
                               "-of", "json", str(path)))["streams"][0]
    frames = json.loads(capture("ffprobe", "-v", "error", "-skip_frame", "nokey", "-select_streams",
                                "v:0", "-show_entries", "frame=best_effort_timestamp_time",
                                "-of", "json", str(path), timeout=90))["frames"]
    keyframe_seconds = [float(row["best_effort_timestamp_time"]) for row in frames]
    expected = [frame / 30 for frame in range(0, seconds * 30, gop)]
    if (probe["codec_name"], probe["width"], probe["height"], probe["avg_frame_rate"]) != (
            "h264", width, height, "30/1") or keyframe_seconds != expected:
        raise RuntimeError(f"unexpected fixture stream or keyframe positions in {path.name}")
    return {"codec": "h264", "width": width, "height": height, "fps": 30,
            "gop_frames": gop, "duration_seconds": seconds, "sha256": digest(path)}


def environment(root, models):
    root.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith("BETASUITE_")}
    for kind in ("CONFIG", "DATA", "CACHE", "STATE"):
        directory = root / kind.lower()
        directory.mkdir()
        env[f"XDG_{kind}_HOME"] = str(directory)
    for kind in ("CACHE", "INPUT", "OUTPUT"):
        directory = root / f"engine-{kind.lower()}"
        directory.mkdir()
        env[f"BETASUITE_{kind}_DIR"] = str(directory)
    config = root / "config/betasuite/betaconfig_local.py"
    config.parent.mkdir()
    config.write_text(CONFIG + f"items_to_censor = {list(FIRST_RUN_ITEMS)!r}\n", encoding="utf-8")
    model_dir = root / "data/betasuite/data/model"
    model_dir.mkdir(parents=True)
    for model in models:
        (model_dir / model.name).symlink_to(model)
    scratch_temp = root / "tmp"
    scratch_temp.mkdir()
    env.update(PYTHON_BIN=sys.executable, BETASUITE_ENGINE_DIR=str(ROOT), TMPDIR=str(scratch_temp),
               BETASUITE_LOCAL_CONFIG=str(config), PYTHONDONTWRITEBYTECODE="1")
    return env


def seed_library(root):
    import betautils_catalog_index as index
    import betautils_catalog_scan as scan
    import betautils_catalog_store as store
    import cv2
    import numpy as np

    photos = root / "photos"
    photos.mkdir()
    catalog = store.Store(root / "data/betasuite/data/catalog.sqlite")
    try:
        library = index.Index(catalog)
        for number in range(1000):
            path = photos / f"pattern-{number:04d}.png"
            image = np.full((32, 48, 3), (number % 256, number // 256, 128), dtype=np.uint8)
            if not cv2.imwrite(str(path), image):
                raise RuntimeError(f"could not write {path}")
            library.record_hash(str(path), index.Stat.of(path.stat()), digest(path, "md5")[:16], kind="photo")
        # Finish pixel facts here so scanner batches do not refresh the Library during timing.
        scan.Scanner(library).decode_all()
    finally:
        catalog.close()


@contextmanager
def process(command, env, root, *, protocol=False):
    LOG.debug("launch %s in %s", command[0], root)
    with (root / "process.log").open("wb") as stream:
        # Each sample owns its process group, including decoder and encoder children.
        spawned_ms = time.time_ns() / 1_000_000
        proc = subprocess.Popen(command, cwd=ROOT, env=env, start_new_session=True,
                                stdout=subprocess.PIPE if protocol else stream,
                                stderr=stream, stdin=subprocess.PIPE if protocol else subprocess.DEVNULL)
        try:
            yield proc, spawned_ms
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            finally:
                proc.wait(timeout=5)
                if protocol:
                    proc.stdin.close()
                    proc.stdout.close()


def log_files(path):
    return [candidate for candidate in (path.with_name(f"{path.name}.2"),
                                         path.with_name(f"{path.name}.1"), path) if candidate.is_file()]


def log_lines(path):
    for file in log_files(path):
        yield from file.read_text(encoding="utf-8", errors="replace").splitlines()


def ui_log(root):
    return root / "logs/ui.log"


def app_exit(proc, root, row):
    code = proc.returncode
    row["exit_code"] = code
    warning = next((line for line in log_lines(ui_log(root))
                    if "the event loop did not exit" in line and "ending the process with code 2" in line), None)
    row["watchdog"] = {"exit_code": code, "warning": warning} if code == 2 and warning else None
    if row["watchdog"]:
        LOG.warning("%s: %s", root.name, warning)
    elif code != 0:
        raise RuntimeError(f"app exited with code {code}; see {ui_log(root)}")


def run_app(binary, args, root, env, row, timeout, poll=None):
    (root / "logs").mkdir()
    command = [str(binary), "--log-file", str(ui_log(root)), "--log-level", "trace",
               "--console-level", "error", *args]
    deadline = time.monotonic() + timeout
    with process(command, env, root) as (proc, spawned_ms):
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"app sample exceeded {timeout}s; see {ui_log(root)}")
            if poll:
                poll(proc.pid)
            time.sleep(POLL_SECONDS)
        app_exit(proc, root, row)
        if poll:
            poll(proc.pid)
    return spawned_ms


def read_probe(root, name):
    matching = [line.partition(name + " ")[2] for line in log_lines(ui_log(root)) if name + " {" in line]
    if len(matching) != 1:
        problem = next((line for line in log_lines(ui_log(root)) if name + " failed:" in line), None)
        if problem:
            raise RuntimeError(problem.partition(name + " failed: ")[2])
        raise RuntimeError(f"expected one {name} result, found {len(matching)}; see {ui_log(root)}")
    return json.loads(matching[0])


def startup(binary, root, env, row):
    report = root / "startup.json"
    spawned = run_app(binary, ["--measure-startup", str(report)], root, env, row, 60)
    marks = json.loads(report.read_text(encoding="utf-8"))["marks"]
    required = {"main", "page_script", "window_shown", "engine_ready"}
    if not required <= marks.keys() or "setup_finished" in marks:
        raise RuntimeError(f"incomplete startup marks: {sorted(marks)}")
    times = {key: stamp - spawned for key, stamp in marks.items()}
    if min(times.values()) < 0:
        raise RuntimeError("startup clock moved backwards")
    row.update(spawn_to_marks_ms=times, startup_ms=max(times["window_shown"], times["engine_ready"]))


def scroll(binary, root, env, row, refresh_hz):
    seed_library(root)
    run_app(binary, ["--measure-library-scroll", str(1000 / refresh_hz)], root, env, row, 90)
    result = read_probe(root, "scroll-measure")
    intervals = result["frame_intervals_ms"]
    if result["rows"] != 1000 or len(intervals) < 2 or not 5000 <= result["wall_ms"] < 6000:
        raise RuntimeError("scroll probe did not complete its five-second, 1,000-row pass")
    row.update(result, p95_frame_interval_ms=distribution(intervals)["p95"])


def scrub(binary, root, env, row, fixture):
    run_app(binary, ["--open", str(fixture), "--measure-scrub-once"], root, env, row, 180)
    result = read_probe(root, "scrub-measure")
    row.update(result)
    if (result["density"] != "even" or result["frames_shown_per_s"] <= 0
            or result["swept_seconds"] != 20 or result["release_to_exact_frame_ms"] < 0):
        raise RuntimeError("scrub probe did not finish the full sweep and exact seek")


def process_tree(pid):
    children = {}
    for folder in Path("/proc").iterdir():
        if not folder.name.isdecimal():
            continue
        try:
            stat = (folder / "stat").read_text().rsplit(")", 1)[1].split()
            children.setdefault(int(stat[1]), []).append(int(folder.name))
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    members = [pid]
    for parent in members:
        members.extend(children.get(parent, []))
    return set(members)


def pss_sample(shell, engine):
    groups = {"shell_and_webkit": [], "engine_and_encoder": []}
    app_pids = process_tree(shell)
    if engine not in app_pids:
        return None
    engine_pids = process_tree(engine)
    has_webkit = False
    for pid in sorted(app_pids):
        try:
            command = Path(f"/proc/{pid}/comm").read_text().strip()
            rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
        except (FileNotFoundError, ProcessLookupError):
            if pid in (shell, engine):
                return None
            continue
        name = "engine_and_encoder" if pid in engine_pids else "shell_and_webkit"
        pss = next((int(line.split()[1]) for line in rollup.splitlines() if line.startswith("Pss:")), None)
        if pss is None:
            raise RuntimeError(f"/proc/{pid}/smaps_rollup did not report PSS")
        has_webkit |= name == "shell_and_webkit" and command.startswith("WebKit")
        groups[name].append({"pid": pid, "command": command, "pss_kib": pss})
    if not has_webkit:
        raise RuntimeError("could not identify a WebKit process in the shell tree")
    return {"processes": groups, **{f"{key}_pss_kib": sum(p["pss_kib"] for p in group)
                                   for key, group in groups.items()}}


class AttachedMemory:
    """Follow only new transcript records while the idle UI is running a job."""

    def __init__(self, root):
        self.root = root
        self.path = root / "logs/engine-transcript.jsonl"
        self.inode = None
        self.offset = 0
        self.engine_pid = None
        self.started = None
        self.ended = None
        self.next_sample = None
        self.samples = []

    def poll(self, pid):
        if self.path.exists():
            with self.path.open("rb") as handle:
                inode = os.fstat(handle.fileno()).st_ino
                if inode != self.inode:
                    self.offset = 0
                    self.inode = inode
                handle.seek(self.offset)
                for line in handle:
                    if not line.endswith(b"\n"):
                        break
                    self.offset += len(line)
                    record = json.loads(line)
                    message = record["message"]
                    if message["name"] == "hello" and message.get("ok"):
                        self.engine_pid = message["data"]["pid"]
                    if message["name"] == "job.state":
                        state = message["data"]["state"]
                        if state == "running" and self.started is None:
                            self.started = time.monotonic()
                            self.next_sample = self.started + 1
                        elif state in TERMINAL:
                            self.ended = time.monotonic()
        now = time.monotonic()
        if self.ended is None and self.next_sample is not None and now >= self.next_sample:
            sample = pss_sample(pid, self.engine_pid)
            if sample is not None:
                sample["seconds_since_running_observed"] = now - self.started
                self.samples.append(sample)
                append(self.root / "pss.jsonl", sample)
            self.next_sample += math.floor(now - self.next_sample) + 1

    def result(self):
        if self.started is None or self.ended is None or not self.samples:
            raise RuntimeError("missing attached job PSS window or samples")
        return {"window_seconds": self.ended - self.started, "poll_seconds": POLL_SECONDS,
                "interval_seconds": 1, "samples": self.samples, "sample_count": len(self.samples)}


def job_result(records, expected, request):
    submits = [record for record in records if record["dir"] == "send" and record["message"]["name"] == "job.submit"]
    if len(submits) != 1:
        raise RuntimeError(f"expected one job.submit record, found {len(submits)}")
    submit = submits[0]
    if submit["message"]["data"] != request:
        raise RuntimeError("observed job.submit differs from the matched workload")
    replies = [record["message"] for record in records if record["dir"] == "recv"
               and record["message"].get("id") == submit["message"]["id"]]
    if len(replies) != 1:
        raise RuntimeError(f"expected one job.submit reply, found {len(replies)}")
    reply = replies[0]
    if not reply["ok"]:
        raise RuntimeError(f"job.submit refused: {reply['error']}")
    job = reply["data"]["job"]
    states = [record for record in records if record["message"]["name"] == "job.state"
              and record["message"]["data"]["job"] == job]
    running = [record for record in states if record["message"]["data"]["state"] == "running"]
    ended = [record for record in states if record["message"]["data"]["state"] in TERMINAL]
    if len(running) != 1 or len(ended) != 1:
        raise RuntimeError("job requires one running event and one terminal event")
    terminal = ended[0]["message"]["data"]
    counts = {"total": expected, "processed": expected, "skipped": 0, "failed": 0}
    if terminal["state"] != "completed" or terminal["counts"] != counts:
        raise RuntimeError(f"incomplete job {terminal}")
    started_ms, running_ms, terminal_ms = submit["ms"], running[0]["ms"], ended[0]["ms"]
    if not started_ms <= running_ms < terminal_ms:
        raise RuntimeError("invalid ordering of submit, running and terminal marks")
    return {"job": job, "counts": counts, "submit_ms": started_ms, "running_ms": running_ms,
            "terminal_ms": terminal_ms, "job_ms": terminal_ms - started_ms}


def headless(root, env, request, row):
    import selectors

    records = []
    with process([sys.executable, str(ROOT / "betaengine.py"), "serve"],
                 env, root, protocol=True) as (proc, _):
        start_ns = time.monotonic_ns()

        def record(direction, message):
            event = {"ms": (time.monotonic_ns() - start_ns) / 1_000_000, "dir": direction, "message": message}
            records.append(event)
            append(root / "engine-transcript.jsonl", event)
            LOG.trace("headless %s %s", direction, message)

        def send(name, data):
            message = {"v": 1, "kind": "cmd", "id": name, "name": name, "data": data}
            proc.stdin.write((json.dumps(message) + "\n").encode())
            proc.stdin.flush()
            record("send", message)

        pending = b""

        def receive_until(done, timeout):
            nonlocal pending
            deadline = time.monotonic() + timeout
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        message = json.loads(line)
                        record("recv", message)
                        if done(message):
                            return message
                    left = deadline - time.monotonic()
                    if left <= 0 or not selector.select(left):
                        raise TimeoutError(f"headless engine timed out after {timeout}s")
                    data = os.read(proc.stdout.fileno(), 65536)
                    if not data:
                        raise RuntimeError(f"headless engine closed stdout (exit {proc.poll()})")
                    pending += data

        def command(name, data):
            send(name, data)
            reply = receive_until(lambda msg: msg.get("id") == name, 60)
            if not reply["ok"]:
                raise RuntimeError(f"{name} refused: {reply['error']}")
            return reply["data"]

        hello = command("hello", {"protocol": [1]})
        job = command("job.submit", request)["job"]
        receive_until(lambda msg: msg["name"] == "job.state" and msg["data"]["job"] == job
                      and msg["data"]["state"] in TERMINAL, 3600)
        command("shutdown", {})
        row["exit_code"] = proc.wait(timeout=15)
        if row["exit_code"] != 0 or hello["protocol"] != 1:
            raise RuntimeError(f"headless engine exited {row['exit_code']} or failed protocol negotiation")
    return records


def attached(binary, root, env, request, row):
    payload = root / "submit.json"
    dump(payload, request)
    memory = AttachedMemory(root)
    run_app(binary, ["--measure-job", str(payload)], root, env, row, 3660, memory.poll)
    read_probe(root, "job-measure")
    records = [json.loads(line) for line in log_lines(memory.path)]
    row["idle_memory"] = memory.result()
    return records


def verify_outputs(root, job, files, real):
    path = root / "data/betasuite/data/catalog.sqlite"
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT path, output, outcome, timing, detection_key, censor_key, encode_key "
                          "FROM runs WHERE job = ? ORDER BY id", (job,)).fetchall()
    if [row[0] for row in rows] != list(map(str, files)):
        raise RuntimeError("catalog run records do not match the submitted files")
    stats_path = root / "state/betasuite/stats/betasuite_stats.jsonl"
    stats = {record["output"]: record for record in map(json.loads, log_lines(stats_path))}
    results = []
    for source, output, outcome, timing, *keys in rows:
        if output is None or outcome != "processed":
            raise RuntimeError("job completed without a processed output")
        output = Path(output).resolve()
        if not output.is_relative_to(root / "engine-output") or not output.is_file() or output.stat().st_size == 0:
            raise RuntimeError(f"missing or out-of-scratch job output: {output}")
        stage = json.loads(timing)
        work = stats[output.name]
        if (stage["detect_cache"] != "fresh" or work["render_chunks_reused"] != 0
                or work["render_frames_written"] <= 0):
            raise RuntimeError("expected fresh detection, tracking and rendered output")
        results.append({"source": source, "output": str(output), "sha256": digest(output),
                        "cache_keys": keys, "timing": stage, "providers": work["execution_providers"],
                        "raw_detections": work["track_raw_detections"], "tracks": work["track_tracks"],
                        "rendered_boxes": work["track_rendered_boxes"],
                        "frames_written": work["render_frames_written"]})
    if len({item["output"] for item in results}) != len(files):
        raise RuntimeError("job outputs were not distinct")
    if real and not any(all(item[key] > 0 for key in ("raw_detections", "tracks", "rendered_boxes", "frames_written"))
                        for item in results):
        raise RuntimeError("real workload did not exercise detection hits, tracks and censor rendering")
    return results


def measure_job(binary, root, env, row, files, real, side):
    request = {"files": [str(path) for path in files], "overrides": {}}
    records = (attached(binary, root, env, request, row) if side == "attached"
               else headless(root, env, request, row))
    row.update(job_result(records, len(files), request))
    row["outputs"] = verify_outputs(root, row["job"], files, real)


def distribution(samples):
    ordered = sorted(samples)
    return {"count": len(ordered), "median": statistics.median(ordered),
            "p95": ordered[math.ceil(0.95 * len(ordered)) - 1], "min": ordered[0], "max": ordered[-1]}


def machine_metadata(binary, output, args):
    commands = {
        "cpu": ("lscpu",),
        "gpu_pci": ("lspci", "-nnk"),
        "nvidia_driver": ("nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"),
        "storage": ("lsblk", "-o", "NAME,TYPE,ROTA,SIZE,MODEL"),
        "filesystem": ("findmnt", "-T", str(output), "-no", "SOURCE,FSTYPE,OPTIONS"),
        "xrandr": ("xrandr", "--current"),
        "webkitgtk": ("pkg-config", "--modversion", "webkit2gtk-4.1"),
        "gstreamer": ("gst-inspect-1.0", "--version"),
        "ffmpeg": ("ffmpeg", "-version"),
    }
    stack = {name: capture(*argv, required=False) for name, argv in commands.items()}
    tauri = re.search(r'\[\[package\]\]\nname = "tauri"\nversion = "([^"]+)"',
                      (ROOT / "ui/src-tauri/Cargo.lock").read_text(encoding="utf-8"))
    os_release = Path("/etc/os-release")
    ram = next(line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemTotal:"))
    distributions = {package.metadata["Name"]: package.version for package in importlib.metadata.distributions()}
    return {**stack, "ram": ram, "platform": platform.platform(),
            "os_release": os_release.read_text() if os_release.is_file() else None,
            "session": {key: os.environ.get(key) for key in ("XDG_SESSION_TYPE", "DISPLAY", "WAYLAND_DISPLAY", "GDK_BACKEND")},
            "refresh_hz": args.refresh_hz, "python": sys.version, "python_packages": distributions,
            "tauri_checkout_version": tauri[1] if tauri else None,
            "app": {"release_binary": str(binary), "sha256": digest(binary),
                    "checkout_revision": capture("git", "rev-parse", "HEAD", required=False),
                    "checkout_changes": capture("git", "status", "--porcelain", "-uno", required=False),
                    "version": (ROOT / "VERSION").read_text().strip()},
            "os_cache": {"policy": "left intact, process-fresh launches",
                         "initial_meminfo": Path("/proc/meminfo").read_text()}}


def preflight(args, root, models):
    if sys.platform != "linux" or not Path("/proc/self/smaps_rollup").is_file():
        raise RuntimeError("Linux /proc PSS is required")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise RuntimeError("start from a desktop session with DISPLAY or WAYLAND_DISPLAY")
    if not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        raise RuntimeError(f"release binary is missing or not executable: {args.binary}; build it from ui with npm run app:build")
    help_text = capture(str(args.binary), "--help")
    if any(flag not in help_text for flag in ("--measure-startup", "--measure-scrub-once", "--measure-job", "--measure-library-scroll")):
        raise RuntimeError(f"release binary lacks benchmark probes: {args.binary}; rebuild from the current checkout")
    for executable in ("ffmpeg", "ffprobe"):
        if shutil.which(executable) is None:
            raise RuntimeError(f"{executable} is required on PATH")
    prep = root / "preflight"
    env = environment(prep, models)
    # Resolve settings through the same loader as serve. Missing ONNX files
    # must fail before the benchmark starts, with no attempt to install them.
    code = """
import json
import os
import cv2
import onnxruntime
import betaconfig
from betautils_config_store import ConfigStore
import betautils_detector as detector
import betautils_estimate as estimate
import betautils_paths
ConfigStore().reload()
identity = detector.get_detection_identity()
path = betautils_paths.resolve(identity['model_path'])
if not os.path.isfile(path):
    raise FileNotFoundError(f'model required by the shipped settings: {path}')
print(json.dumps({'detector': identity, 'job': estimate.identity(),
                  'encode': {key: getattr(betaconfig, key) for key in ('encode_video_codec', 'encode_preset', 'encode_crf')},
                  'move_completed_sources': betaconfig.move_completed_sources,
                  'storage_delete_permanently': betaconfig.storage_delete_permanently,
                  'reverse': betaconfig.reverse['enabled'], 'items_to_censor': betaconfig.items_to_censor,
                  'available_providers': onnxruntime.get_available_providers()}))
"""
    resolved = capture(sys.executable, "-B", "-c", code, env=env, timeout=60)
    result = json.loads(resolved.splitlines()[-1])
    model = Path(paths.resolve(result["detector"]["model_path"], environ=env))
    if not model.resolve().is_relative_to(Path(paths.legacy_path("resources", "model")).resolve()):
        raise RuntimeError("selected detector model must resolve to the installed app model folder")
    result["detector"]["model_sha256"] = digest(model)
    result["shipped_settings_sha256"] = digest(ROOT / "betaconfig.py")
    result["source_deletion"] = "retired source-deletion setting; permanent storage deletion off"
    dump(prep / "settings.json", result)
    return result


def verify_pair(attached_row, headless_row):
    fields = ("source", "sha256", "cache_keys", "providers", "raw_detections", "tracks",
              "rendered_boxes", "frames_written")
    left = [[output[key] for key in fields] for output in attached_row["outputs"]]
    right = [[output[key] for key in fields] for output in headless_row["outputs"]]
    if attached_row["counts"] != headless_row["counts"] or left != right:
        raise RuntimeError("attached/headless result counts, output hashes, keys or work differ")


class Benchmark:
    def __init__(self, root, args, models):
        self.root = root
        self.args = args
        self.models = models
        self.summary = {"status": "incomplete", "workloads": {}, "measurements": {},
                        "watchdogs": [], "sample_counts": {}}

    def sample(self, kind, number, action, *args, **labels):
        label = "-".join([kind, *map(str, labels.values()), f"{number:02d}"])
        root = self.root / label
        row = {"kind": kind, "sample": number, "status": "incomplete", "watchdog": None, **labels}
        LOG.info("Running %s", label)
        try:
            env = environment(root, self.models)
            action(self.args.binary, root, env, row, *args)
            row["status"] = "complete"
            counts = self.summary["sample_counts"]
            counts[kind] = counts.get(kind, 0) + 1
        except Exception as error:
            row["error"] = str(error)
            raise RuntimeError(f"{label}: {error}; sample folder {root}") from error
        finally:
            append(self.root / "samples.jsonl", row)
            if row["watchdog"]:
                self.summary["watchdogs"].append({"run": label, **row["watchdog"]})
        return row

    def run_jobs(self, workload, sources):
        real = workload == "real"
        deltas = []
        sizes = {"shell_and_webkit_pss_kib": [], "engine_and_encoder_pss_kib": []}
        for number in range(1, PAIR_COUNT + 1):
            order = ("attached", "headless") if number % 2 else ("headless", "attached")
            pair = {side: self.sample("job", number, measure_job, sources, real, side,
                                      workload=workload, side=side) for side in order}
            attached_row, headless_row = pair["attached"], pair["headless"]
            pair_row = {"kind": "job_pair", "workload": workload, "sample": number, "order": list(order),
                        "status": "incomplete"}
            try:
                verify_pair(attached_row, headless_row)
                delta = attached_row["job_ms"] - headless_row["job_ms"]
                deltas.append(delta)
                pair_row.update(status="complete", attached_minus_headless_ms=delta)
            finally:
                append(self.root / "samples.jsonl", pair_row)
            for sample in attached_row["idle_memory"]["samples"]:
                for key in sizes:
                    sizes[key].append(sample[key])
        measurements = self.summary["measurements"]
        measurements[f"{workload}_attachment_delta_ms"] = distribution(deltas)
        measurements[f"{workload}_idle_memory"] = {key: distribution(samples) for key, samples in sizes.items()}

    def run(self, real):
        args = self.args
        self.summary["machine"] = machine_metadata(args.binary, self.root, args)
        self.summary["settings"] = preflight(args, self.root, self.models)
        fixtures = self.root / "fixtures"
        fixtures.mkdir()
        self.summary["workloads"] = {"startup": {"repetitions": STARTUP_COUNT, "os_cache": "untouched"},
                                     "scroll": {"enabled": args.scroll, "rows": 1000, "duration_ms": 5000,
                                                "repetitions": SCROLL_COUNT},
                                     "jobs": {"pairs_per_workload": PAIR_COUNT, "real_enabled": bool(real)}}
        workload = self.summary["workloads"]
        measurements = self.summary["measurements"]
        LOG.info("Preparing fixed synthetic fixtures. OS caches stay intact")
        job_video = fixtures / "job.mp4"
        workload["jobs"]["synthetic"] = create_fixture(job_video, 1280, 720, 24, 60)
        if real:
            workload["jobs"]["real"] = [{"path": str(source), "sha256": digest(source)} for source in real]
        videos = {}
        for resolution, width, height in (("1080p", 1920, 1080), ("4k", 3840, 2160)):
            video = fixtures / f"scrub-{resolution}.mp4"
            videos[resolution] = video
            workload[f"scrub_{resolution}"] = {**create_fixture(video, width, height, 24, 120),
                                               "repetitions": SCRUB_COUNT}
        starts = [self.sample("startup", number, startup) for number in range(1, STARTUP_COUNT + 1)]
        measurements["startup_ms"] = distribution([row["startup_ms"] for row in starts])
        if args.scroll:
            rows = [self.sample("scroll", number, scroll, args.refresh_hz) for number in range(1, SCROLL_COUNT + 1)]
            measurements["scroll"] = {key: distribution([row[key] for row in rows])
                                      for key in ("p95_frame_interval_ms", "missed_refresh_intervals")}
        for resolution, video in videos.items():
            rows = [self.sample("scrub", number, scrub, video, resolution=resolution)
                    for number in range(1, SCRUB_COUNT + 1)]
            measurements[f"scrub_{resolution}"] = {key: distribution([row[key] for row in rows])
                                                   for key in ("frames_shown_per_s", "draw_updates_per_s", "release_to_exact_frame_ms")}
        self.run_jobs("synthetic", [job_video])
        if real:
            self.run_jobs("real", real)


def main():
    args = arguments()
    args.binary = args.binary.expanduser().resolve()
    parent = (args.output_dir or Path(paths.legacy_path("output", "benchmarks"))).expanduser().resolve()
    if parent.is_relative_to(ROOT):
        print("Choose --output-dir outside the repository for the private results.", file=sys.stderr)
        return 1
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="ui-perf-", dir=parent))
    logs.tool_logger("ui_perf", log_path=root / "benchmark.log", file_level="trace",
                     console_level=args.console_level)
    model_dir = Path(paths.legacy_path("resources", "model")).resolve()
    models = [file for file in sorted(model_dir.glob("*.onnx")) if file.is_file()]
    benchmark = Benchmark(root, args, models)
    LOG.info("Private benchmark results in %s", root)
    try:
        if not models:
            raise RuntimeError(f"no installed ONNX models under {model_dir}; provision the selected model before benchmarking")
        data_root = Path(paths.os_dirs()["data"]).resolve().parent
        real = real_sources(args.real_manifest.expanduser(), data_root) if args.real_manifest else []
        benchmark.run(real)
        benchmark.summary["status"] = "complete"
        return 0
    except (Exception, KeyboardInterrupt) as error:
        benchmark.summary["error"] = str(error) or type(error).__name__
        LOG.error("%s", benchmark.summary["error"])
        LOG.debug("Benchmark failure", exc_info=True)
        return 1
    finally:
        benchmark.summary["watchdog_count"] = len(benchmark.summary["watchdogs"])
        dump(root / "summary.json", benchmark.summary)
        LOG.info("%s. Watchdog occurrences: %d", benchmark.summary["status"], benchmark.summary["watchdog_count"])


if __name__ == "__main__":
    raise SystemExit(main())
