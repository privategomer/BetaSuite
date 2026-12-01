"""File modes in git: a tracked file is executable exactly when it starts with a shebang, and every
shell script has one. Reads the git index, so it checks what is committed, on any OS.
Fix a failure with: git update-index --chmod=+x <file>  (or --chmod=-x)
"""
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tracked_modes():
    """(mode, path) for every regular file in the index; None when git or the index is unavailable."""
    if shutil.which("git") is None:
        return None
    r = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=ROOT, capture_output=True, timeout=60)
    if r.returncode != 0 or not r.stdout:
        return None
    out = []
    for rec in r.stdout.split(b"\0"):
        if not rec:
            continue
        meta, path = rec.split(b"\t", 1)
        mode = meta.split()[0].decode()
        if mode in ("100644", "100755"):
            out.append((mode, path.decode("utf-8", "surrogateescape")))
    return out


def has_shebang(path):
    try:
        with open(os.path.join(ROOT, path), "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return None


def mismatches(entries, shebang=has_shebang):
    """Paths that break the rule, as (problem, path) pairs."""
    bad = []
    for mode, path in entries:
        sb = shebang(path)
        if sb is None:
            continue
        if sb and mode != "100755":
            bad.append(("has a shebang but is not executable", path))
        elif not sb and mode == "100755":
            bad.append(("is executable without a shebang", path))
        if path.endswith(".sh") and not sb:
            bad.append(("is a shell script without a shebang", path))
    return bad


class FileModesTest(unittest.TestCase):
    def test_rule_on_synthetic_entries(self):
        shebangs = {"a.sh": True, "b.py": True, "c.json": False, "d.sh": False, "e.py": False}
        got = mismatches([("100755", "a.sh"), ("100644", "b.py"), ("100755", "c.json"),
                          ("100755", "d.sh"), ("100644", "e.py")], shebangs.get)
        self.assertEqual(sorted(got), sorted([
            ("has a shebang but is not executable", "b.py"),
            ("is executable without a shebang", "c.json"),
            ("is executable without a shebang", "d.sh"),
            ("is a shell script without a shebang", "d.sh"),
        ]))

    def test_tracked_files(self):
        entries = tracked_modes()
        if entries is None:
            self.skipTest("not a git checkout")
        bad = mismatches(entries)
        self.assertEqual(bad, [], "file mode problems (fix with git update-index --chmod=+x or -x):\n"
                         + "\n".join(f"  {p} {why}" for why, p in bad))


if __name__ == "__main__":
    unittest.main()
