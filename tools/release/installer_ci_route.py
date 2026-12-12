"""Route installer CI without making docs and Help edits build packages.

The decision uses explicit runtime and packaging inputs. For pull requests,
the workflow supplies the synthetic merge checkout and this script compares
its first parent with the merged tree, including both sides of renames.
"""
import fnmatch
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
    "setup.sh",
    "setup.cmd",
    "setup.ps1",
    "ui/index.html",
    "ui/package.json",
    "ui/package-lock.json",
    "ui/vite.config.ts",
    "ui/src-tauri/Cargo.toml",
    "ui/src-tauri/Cargo.lock",
    "ui/src-tauri/rust-toolchain.toml",
    "tools/lib/data_root.sh",
    "tools/lib/python_env.sh",
    "tools/lib/where.py",
}

PATH_PREFIXES = (
    "detectors/",
    "segmenters/",
    "protocol/",
    "i18n/",
    "assets/",
    "tools/setup/",
    "tools/release/",
    "ui/public/",
    "ui/src-tauri/",
    "ui/src/",
)

ROOT_FILE_PATTERNS = (
    "beta*.py",
    "betautils*.py",
    "requirements*.txt",
    "gpu-requirements.txt",
)

FILE_PATTERNS = (
    "tools/lib/ffmpeg_pin.*",
)


def is_package_input(path):
    """Return whether one changed path can affect the packaged application."""
    if path in EXACT_PATHS:
        return True
    if path.endswith(".md"):
        return False
    if path.startswith("ui/src/help/"):
        return False
    if path.startswith(PATH_PREFIXES):
        return True
    if "/" not in path and any(fnmatch.fnmatchcase(path, pattern) for pattern in ROOT_FILE_PATTERNS):
        return True
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in FILE_PATTERNS)


def should_run_matrix(event_name, base_ref, default_branch, changed_paths=()):
    """Decide the installer matrix for supported Actions events."""
    if event_name != "pull_request":
        return True
    if not base_ref or not default_branch:
        raise ValueError("pull_request routing requires both base_ref and default_branch")
    if base_ref == default_branch:
        return True
    return any(is_package_input(path) for path in changed_paths)


def changed_paths_from_git(repository="."):
    """Read changed paths from the synthetic merge commit, failing on ambiguity."""
    result = subprocess.run(
        ["git", "diff", "--name-status", "-z", "--find-renames", "HEAD^1", "HEAD"],
        cwd=repository,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError("cannot determine changed paths: git diff failed%s" % (": " + detail if detail else ""))
    fields = result.stdout.decode("utf-8", errors="strict").split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    paths = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if status.startswith(("R", "C")) and status[1:].isdigit():
            needed = 2
        elif status in {"A", "D", "M", "T", "U"}:
            needed = 1
        else:
            raise ValueError("cannot determine changed paths: unexpected git status %r" % status)
        if index + needed > len(fields):
            raise ValueError("cannot determine changed paths: incomplete git status %r" % status)
        paths.extend(fields[index:index + needed])
        index += needed
    return paths


def main():
    event_name = os.environ.get("EVENT_NAME", "")
    base_ref = os.environ.get("PR_BASE_REF", "")
    default_branch = os.environ.get("DEFAULT_BRANCH", "")
    try:
        paths = changed_paths_from_git() if event_name == "pull_request" else ()
        run_matrix = should_run_matrix(event_name, base_ref, default_branch, paths)
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError) as error:
        print("::error::Installer routing failed: %s" % error, file=sys.stderr)
        return 1

    decision = "true" if run_matrix else "false"
    print("Installer matrix: %s" % ("run" if run_matrix else "skip"))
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
