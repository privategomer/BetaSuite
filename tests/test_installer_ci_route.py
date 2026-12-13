from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.release import installer_ci_route as route


class InstallerRoutingDecisionTest(unittest.TestCase):
    def route_child(self, paths):
        return route.should_run_matrix("pull_request", "worktree-md-docs-followup", "main", paths)

    def test_main_pr_runs_for_docs_only(self):
        self.assertTrue(route.should_run_matrix("pull_request", "main", "main", ["docs/README.md"]))

    def test_documentation_and_help_only_paths_skip_early_matrix(self):
        paths = [
            "docs/guides/example.md",
            "tools/release/upgrade/README.md",
            "ui/scripts/help.test.mjs",
            "ui/src/help/HelpPanel.tsx",
        ]
        self.assertFalse(self.route_child(paths))

    def test_ordinary_engine_and_app_changes_skip_early_matrix_with_docs(self):
        paths = [
            "docs/guides/example.md",
            "betautils_track.py",
            "ui/src/App.tsx",
            "protocol/server.py",
            "i18n/en.json",
        ]
        self.assertFalse(self.route_child(paths))

    def test_docs_mixed_with_installer_config_runs_matrix(self):
        self.assertTrue(self.route_child(["docs/guides/example.md", "ui/src-tauri/installer.conf.json"]))

    def test_native_dependency_lock_runs_matrix(self):
        self.assertTrue(self.route_child(["ui/src-tauri/Cargo.lock"]))

    def test_runtime_and_model_pins_run_matrix(self):
        for path in (
            ".python-version",
            "requirements-cpu.txt",
            "assets/setup/runtime.json",
            "assets/models/catalog.json",
            "tools/lib/ffmpeg_pin.json",
        ):
            with self.subTest(path=path):
                self.assertTrue(self.route_child([path]))

    def test_install_setup_upgrade_uninstall_and_release_tooling_run_matrix(self):
        for path in (
            "setup.ps1",
            "tools/setup/migrate_1x.py",
            "ui/src-tauri/src/setup/mod.rs",
            "ui/src-tauri/src/firstrun.rs",
            "ui/src-tauri/src/releases.rs",
            "ui/src-tauri/src/upgrade.rs",
            "ui/src-tauri/src/uninstall.rs",
            "betautils_upgrade_activation.py",
            "betautils_upgrade_state.py",
            "tools/release/installer_ci_windows_build.ps1",
        ):
            with self.subTest(path=path):
                self.assertTrue(self.route_child([path]))

    def test_real_merge_diff_reports_deleted_and_renamed_installer_inputs(self):
        with tempfile.TemporaryDirectory(prefix="installer-route-git-") as folder:
            repo = Path(folder)

            def git(*arguments):
                subprocess.run(["git", *arguments], cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            git("init", "-b", "main", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            for name in ("tools/release/installer_ci_linux.sh", "ui/src-tauri/installer.conf.json"):
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture\n", encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "base")
            git("checkout", "-b", "pull-request")
            (repo / "docs").mkdir()
            git("mv", "tools/release/installer_ci_linux.sh", "docs/installer-ci.md")
            (repo / "ui/src-tauri/installer.conf.json").unlink()
            git("commit", "-am", "rename and delete installer inputs")
            git("checkout", "main")
            git("merge", "--no-ff", "-m", "synthetic merge", "pull-request")

            paths = route.changed_paths_from_git(repo)
            self.assertEqual(
                set(paths),
                {
                    "tools/release/installer_ci_linux.sh",
                    "docs/installer-ci.md",
                    "ui/src-tauri/installer.conf.json",
                },
            )
            self.assertTrue(self.route_child(paths))

    def test_release_tag_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("push", "", "main"))

    def test_protected_candidate_push_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("push", "", "main"))

    def test_plain_manual_dispatch_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("workflow_dispatch", "", "main"))

    def test_staged_manual_dispatch_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("workflow_dispatch", "", "main"))

    def test_unknown_event_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "unsupported event_name"):
            route.should_run_matrix("schedule", "", "main", [])

    def test_missing_pull_request_base_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "requires both base_ref and default_branch"):
            route.should_run_matrix("pull_request", "", "main", [])

    def test_main_logs_the_rule_for_every_routing_result(self):
        cases = (
            ("pull_request", "main", ["docs/example.md"], "default branch"),
            ("pull_request", "worktree-md-docs-followup", ["ui/src-tauri/installer.conf.json"], "package input"),
            ("pull_request", "worktree-md-docs-followup", ["docs/example.md"], "no package input"),
            ("push", "", [], "release/manual event"),
            ("workflow_dispatch", "", [], "release/manual event"),
        )
        for event_name, base_ref, paths, expected_reason in cases:
            with self.subTest(event=event_name, reason=expected_reason), tempfile.TemporaryDirectory(prefix="installer-route-output-") as folder:
                output_path = os.path.join(folder, "github-output")
                env = {
                    "EVENT_NAME": event_name,
                    "PR_BASE_REF": base_ref,
                    "DEFAULT_BRANCH": "main",
                    "GITHUB_OUTPUT": output_path,
                }
                stream = StringIO()
                with patch.dict(os.environ, env), patch.object(route, "changed_paths_from_git", return_value=paths), redirect_stdout(stream):
                    self.assertEqual(route.main(), 0)
                self.assertIn("reason: " + expected_reason, stream.getvalue())


class InstallerRoutingWorkflowContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".github", "workflows", "installers.yml"), encoding="utf-8") as file:
            cls.installers = file.read()
        with open(os.path.join(root, ".github", "workflows", "tests.yml"), encoding="utf-8") as file:
            cls.tests = file.read()

    def test_matrix_waits_for_router_and_preserves_release_gate(self):
        self.assertIn("run_matrix: ${{ steps.route.outputs.run_matrix }}", self.installers)
        self.assertEqual(self.installers.count("needs: [route, release-ref]"), 2)
        self.assertEqual(self.installers.count("needs.route.outputs.run_matrix == 'true'"), 2)
        self.assertIn("fetch-depth: 2", self.installers)
        self.assertIn("if: github.event_name == 'push' || inputs.stage_release", self.installers)
        self.assertIn("stage_release:", self.installers)
        self.assertIn("tags: ['v[0-9]+.[0-9]+.[0-9]+*']", self.installers)
        self.assertIn("name: installer (${{ matrix.target }})", self.installers)
        self.assertIn("name: installer (Windows x64 NSIS)", self.installers)
        self.assertIn("name: Verify all three packages before attesting", self.installers)
        self.assertIn("needs.release-ref.outputs.mode == 'candidate'", self.installers)
        self.assertIn("needs.release-ref.outputs.mode == 'release'", self.installers)
        self.assertIn("permissions:\n  contents: read", self.installers)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", self.installers)
        self.assertNotIn("pull_request_target:", self.installers)

    def test_only_the_two_protected_milestones_trigger_candidate_pushes(self):
        # Review needs the same sealed transfer as the installer milestone.
        # An exact list keeps other branches out of the export workflow.
        push = self.installers.split("\n  push:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(push.splitlines(), [
            "    branches: ['worktree-m16b-installer-release', 'worktree-mr-release-review']",
            "    tags: ['v[0-9]+.[0-9]+.[0-9]+*']",
        ])

    def test_candidate_uploads_are_ciphertext_and_attestation_is_release_only(self):
        for name, filename in (("Linux verification", "candidate.cms"),
                               ("Windows client", "windows-candidate.cms")):
            with self.subTest(platform=name):
                upload = self.installers.split(f"Stage only the sealed {name} candidate\n", 1)[1]
                upload = upload.split("\n\n", 1)[0]
                self.assertIn("          if-no-files-found: error", upload)
                self.assertIn("        if: needs.release-ref.outputs.mode == 'candidate'", upload)
                self.assertEqual([line.strip() for line in upload.splitlines() if "path:" in line],
                                 [f"path: ${{{{ runner.temp }}}}/{filename}"])
        attest = self.installers.split("\n  attest:\n", 1)[1].split("\n    steps:", 1)[0]
        self.assertIn("    if: needs.release-ref.outputs.mode == 'release'", attest)

    def test_required_tests_gate_still_checks_help_and_linux_windows_ui_builds(self):
        self.assertIn("name: tests", self.tests)
        self.assertIn("name: Documentation contract and offline Help tests", self.tests)
        self.assertIn("run: npm run help:check", self.tests)
        self.assertIn("name: Build the desktop with the tested page", self.tests)
        self.assertIn("name: Build the app (release, no installer)", self.tests)
        self.assertIn("name: Every test job passed", self.tests)
        self.assertIn("needs: [ linux, windows, ui-linux, ui-windows ]", self.tests)


class InstallerReleaseRefTest(unittest.TestCase):
    gate = Path(__file__).resolve().parents[1] / "tools/release/installer_release_ref.sh"
    candidate_refs = ("refs/heads/worktree-m16b-installer-release", "refs/heads/worktree-mr-release-review")

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.output = self.repo / "github-output"
        self.git("init", "-b", "main", "-q")
        (self.repo / "VERSION").write_text("2.3.4\n", encoding="ascii")
        self.git("add", "VERSION")
        self.commit("default branch")
        self.default_sha = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.default_sha)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-qm", message)

    def assert_gate_mode(self, event, ref_type, ref, mode, *, protected="true", sha=None):
        self.output.unlink(missing_ok=True)
        env = {**os.environ, "GITHUB_EVENT_NAME": event, "GITHUB_REF_TYPE": ref_type,
               "GITHUB_REF": ref, "GITHUB_SHA": self.git("rev-parse", "HEAD") if sha is None else sha,
               "PROTECTED": protected, "DEFAULT_BRANCH": "main", "GITHUB_OUTPUT": str(self.output)}
        result = subprocess.run(["bash", str(self.gate)], cwd=self.repo, env=env,
                                capture_output=True, text=True)
        if mode is None:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse(self.output.exists())
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.output.read_text(encoding="ascii"), f"mode={mode}\n")

    def test_only_exact_protected_milestone_pushes_select_candidate_mode(self):
        for ref in self.candidate_refs:
            with self.subTest(ref=ref):
                self.assert_gate_mode("push", "branch", ref, "candidate")
                self.assert_gate_mode("push", "branch", ref, None, protected="false")
                self.assert_gate_mode("push", "branch", ref, None, sha="b" * 40)
        for ref in ("refs/heads/main", "refs/heads/worktree-other",
                    "refs/heads/worktree-mr-release-review-extra", "refs/heads/other/worktree-mr-release-review",
                    "refs/heads/sub/worktree-mr-release-review/topic"):
            with self.subTest(ref=ref):
                self.assert_gate_mode("push", "branch", ref, None)

    def test_pull_request_cannot_export_even_with_protected_milestone_ref(self):
        self.assert_gate_mode("pull_request", "branch", self.candidate_refs[1], None)
        self.assert_gate_mode("pull_request", "branch", "refs/pull/1/merge", None)

    def test_only_matching_protected_tag_from_default_history_selects_release(self):
        self.commit("new default branch tip")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "--detach", self.default_sha)
        tag = "refs/tags/v2.3.4"
        self.assert_gate_mode("push", "tag", tag, "release")
        self.assert_gate_mode("push", "tag", tag, None, protected="false")
        self.assert_gate_mode("push", "tag", "refs/tags/v2.3.5", None)
        self.assert_gate_mode("push", "tag", "refs/tags/v2.3.4-rc1", None)
        self.commit("outside default history")
        self.assert_gate_mode("push", "tag", tag, None)

    def test_staged_dispatch_only_selects_release_from_protected_default(self):
        self.assert_gate_mode("workflow_dispatch", "branch", "refs/heads/main", "release")
        self.assert_gate_mode("workflow_dispatch", "branch", "refs/heads/main", None, protected="false")
        for ref in self.candidate_refs:
            with self.subTest(ref=ref):
                self.assert_gate_mode("workflow_dispatch", "branch", ref, None)


if __name__ == "__main__":
    unittest.main()
