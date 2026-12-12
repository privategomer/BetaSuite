"""Route installer CI around actual packaging and install-lifecycle inputs.

The decision uses explicit runtime and packaging inputs. For pull requests,
the workflow supplies the synthetic merge checkout and this script compares
its first parent with the merged tree, including both sides of renames.
"""
import os
import subprocess
import sys


EXACT_PATHS = {
    ".github/workflows/installers.yml",
    ".python-version",
    "VERSION",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "requirements.txt",
    "requirements-cpu.txt",
    "requirements-gpu.txt",
    "gpu-requirements.txt",
    "setup.sh",
    "setup.cmd",
    "setup.ps1",
    "ui/index.html",
    "ui/package.json",
    "ui/package-lock.json",
    "ui/vite.config.ts",
    "ui/src-tauri/build.rs",
    "ui/src-tauri/tauri.conf.json",
    "ui/src-tauri/Cargo.toml",
    "ui/src-tauri/Cargo.lock",
    "ui/src-tauri/rust-toolchain.toml",
    "ui/src-tauri/installer.conf.json",
    "ui/src-tauri/installer.desktop",
    "ui/src-tauri/capabilities/default.json",
    "ui/src-tauri/src/firstrun.rs",
    "ui/src-tauri/src/releases.rs",
    "ui/src-tauri/src/upgrade.rs",
    "ui/src-tauri/src/uninstall.rs",
    "ui/src/about/UninstallChoice.tsx",
    "ui/src/releases/Updates.tsx",
    "tools/lib/data_root.sh",
    "tools/lib/python_env.sh",
    "tools/lib/where.py",
    "tools/lib/ffmpeg_pin.json",
    "tools/lib/ffmpeg_pin.py",
    "betautils_upgrade_activation.py",
    "betautils_upgrade_state.py",
}

PATH_PREFIXES = (
    "assets/art/",
    "assets/icons/",
    "assets/models/",
    "assets/notices/",
    "assets/setup/",
    "tools/setup/",
    "tools/release/",
    "ui/public/",
    "ui/src-tauri/icons/",
    "ui/src-tauri/installer-licenses/",
    "ui/src-tauri/src/setup/",
    "ui/src/firstrun/",
)

def is_package_input(path):
    """Return whether one changed path can affect the packaged application."""
    if path in EXACT_PATHS:
        return True
    if path.endswith(".md"):
        return False
    if path.startswith(PATH_PREFIXES):
        return True
    return False


def routing_decision(event_name, base_ref, default_branch, changed_paths=()):
    """Return whether to run the matrix and the rule that decided it."""
    if event_name not in {"pull_request", "push", "workflow_dispatch"}:
        raise ValueError("unsupported event_name %r; expected pull_request, push or workflow_dispatch" % event_name)
    if event_name in {"push", "workflow_dispatch"}:
        return True, "release/manual event"
    if not base_ref or not default_branch:
        raise ValueError("pull_request routing requires both base_ref and default_branch")
    if base_ref == default_branch:
        return True, "default branch"
    if any(is_package_input(path) for path in changed_paths):
        return True, "package input"
    return False, "no package input"


def should_run_matrix(event_name, base_ref, default_branch, changed_paths=()):
    """Return whether supported Actions events need the installer matrix."""
    return routing_decision(event_name, base_ref, default_branch, changed_paths)[0]


def changed_paths_from_git(repository="."):
    """Read changed paths from the synthetic merge commit, failing on ambiguity."""
    result = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", "HEAD^1", "HEAD"],
        cwd=repository,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError("cannot determine changed paths: git diff failed%s" % (": " + detail if detail else ""))
    output = result.stdout.decode("utf-8", errors="strict")
    if output and not output.endswith("\0"):
        raise ValueError("cannot determine changed paths: git diff returned an incomplete NUL-delimited list")
    return [path for path in output.split("\0") if path]


def main():
    event_name = os.environ.get("EVENT_NAME", "")
    base_ref = os.environ.get("PR_BASE_REF", "")
    default_branch = os.environ.get("DEFAULT_BRANCH", "")
    try:
        paths = changed_paths_from_git() if event_name == "pull_request" else ()
        run_matrix, reason = routing_decision(event_name, base_ref, default_branch, paths)
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError) as error:
        print("::error::Installer routing failed: %s" % error, file=sys.stderr)
        return 1

    decision = "true" if run_matrix else "false"
    print("Installer matrix: %s (reason: %s)" % ("run" if run_matrix else "skip", reason))
    if event_name == "pull_request":
        print("Changed paths: %d" % len(paths))
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        print("::error::GITHUB_OUTPUT is unset", file=sys.stderr)
        return 1
    with open(output_path, "a", encoding="utf-8") as output:
        output.write("run_matrix=%s\n" % decision)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
