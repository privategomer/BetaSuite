"""GitHub Actions rejects a whole workflow file when a workflow-level or job-level env reads the
runner context, which exists only inside steps. Such a file fails on every trigger without running
a job. Reads the workflow files as text (two-space indent, as written here), no YAML library.
"""
import glob
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")

# env at indent 0 is the workflow's, at indent 4 a job's (jobs: / <job>: / env:)
OUTER_ENV_INDENTS = (0, 4)
RUNNER_EXPR = re.compile(r"\$\{\{[^}]*\brunner\.")


def outer_env_runner_uses(text):
    """(line number, line) for every runner context use inside a workflow-level or job-level env."""
    found = []
    env_indent = None
    for no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if env_indent is not None and indent <= env_indent:
            env_indent = None
        m = re.match(r"( *)env:(.*)$", line)
        if m and len(m.group(1)) in OUTER_ENV_INDENTS:
            env_indent = len(m.group(1))
            if RUNNER_EXPR.search(m.group(2)):
                found.append((no, line))
            continue
        if env_indent is not None and RUNNER_EXPR.search(line):
            found.append((no, line))
    return found


class WorkflowContextsTest(unittest.TestCase):
    def test_no_outer_env_reads_the_runner_context(self):
        files = sorted(glob.glob(os.path.join(WORKFLOWS, "*.yml")))
        self.assertTrue(files, "no workflow files found")
        bad = []
        for path in files:
            with open(path, encoding="utf-8") as f:
                for no, line in outer_env_runner_uses(f.read()):
                    bad.append("%s:%d: %s" % (os.path.basename(path), no, line.strip()))
        self.assertEqual(bad, [], "move these into a step's env; the runner context exists only in steps")


class CheckerTest(unittest.TestCase):
    def test_job_env_is_caught(self):
        text = "jobs:\n  a:\n    env:\n      X: ${{ runner.temp }}/x\n    steps:\n      - run: true\n"
        self.assertEqual([n for n, _ in outer_env_runner_uses(text)], [4])

    def test_workflow_env_is_caught(self):
        text = "env:\n  X: ${{ runner.os }}\njobs: {}\n"
        self.assertEqual([n for n, _ in outer_env_runner_uses(text)], [2])

    def test_inline_job_env_is_caught(self):
        text = "jobs:\n  a:\n    env: { X: '${{ runner.temp }}' }\n"
        self.assertEqual([n for n, _ in outer_env_runner_uses(text)], [3])

    def test_step_env_and_later_keys_are_allowed(self):
        text = (
            "jobs:\n  a:\n    env:\n      B: ${{ github.ref }}\n    steps:\n"
            "      - run: true\n        env:\n          X: ${{ runner.temp }}/x\n"
            "      - uses: x/y@v1\n        with:\n          key: ${{ runner.os }}\n"
        )
        self.assertEqual(outer_env_runner_uses(text), [])

    def test_comments_and_blank_lines_do_not_end_the_block(self):
        text = "jobs:\n  a:\n    env:\n\n      # note\n      X: ${{ runner.temp }}\n"
        self.assertEqual([n for n, _ in outer_env_runner_uses(text)], [6])


if __name__ == "__main__":
    unittest.main()
