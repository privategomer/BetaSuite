import os
import subprocess
import unittest
from unittest.mock import patch

from tools.release import installer_ci_route as route


class InstallerRoutingDecisionTest(unittest.TestCase):
    def route_child(self, paths):
        return route.should_run_matrix("pull_request", "worktree-md-docs-followup", "main", paths)

    def test_main_pr_runs_for_docs_only(self):
        self.assertTrue(route.should_run_matrix("pull_request", "main", "main", ["docs/README.md"]))

    def test_milestone_docs_and_help_test_paths_skip_matrix(self):
        paths = [
            "docs/guides/looks.md",
            "tools/release/upgrade/README.md",
            "ui/scripts/help.test.mjs",
            "ui/src/help/HelpPanel.tsx",
        ]
        self.assertFalse(self.route_child(paths))

    def test_pr_273_actual_path_mix_skips_matrix(self):
        # PR #273 changed documentation, generated art, a reference-data file,
        # and the Help contract test. None changes the packaged runtime inputs.
        paths = [
            "docs/README.md",
            "docs/guides/mask-coverage.md",
            "docs/images/video/matching-pairs.svg",
            "docs/settings/preview_max_seconds.md",
            "tools/art/docs_examples.py",
            "tools/art/docs_tracking.py",
            "tools/maintenance/settings_reference_en_us.json",
            "ui/scripts/help.test.mjs",
        ]
        self.assertFalse(self.route_child(paths))

    def test_mixed_docs_and_packaging_change_runs_matrix(self):
        self.assertTrue(self.route_child(["docs/guides/looks.md", "ui/src/App.tsx"]))

    def test_native_dependency_lock_runs_matrix(self):
        self.assertTrue(self.route_child(["ui/src-tauri/Cargo.lock"]))

    def test_deleted_or_renamed_installer_input_runs_matrix(self):
        deleted_paths = ["tools/release/installer_ci_linux.sh"]
        renamed_paths = ["docs/old-installer-script.txt", "tools/release/installer_ci_linux.sh"]
        self.assertTrue(self.route_child(deleted_paths))
        self.assertTrue(self.route_child(renamed_paths))

    @patch("tools.release.installer_ci_route.subprocess.run")
    def test_git_diff_parser_keeps_deleted_and_both_renamed_paths(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=(b"D\0tools/release/installer_ci_linux.sh\0"
                    b"R100\0docs/old-script.txt\0tools/release/installer_ci_windows_build.ps1\0"),
            stderr=b"",
        )
        self.assertEqual(
            route.changed_paths_from_git(),
            ["tools/release/installer_ci_linux.sh", "docs/old-script.txt", "tools/release/installer_ci_windows_build.ps1"],
        )
        self.assertEqual(run.call_args.args[0][-2:], ["HEAD^1", "HEAD"])

    @patch("tools.release.installer_ci_route.subprocess.run")
    def test_git_diff_parser_rejects_incomplete_change_list(self, run):
        run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"R100\0old\0", stderr=b"")
        with self.assertRaisesRegex(ValueError, "incomplete git status"):
            route.changed_paths_from_git()

    @patch("tools.release.installer_ci_route.subprocess.run")
    def test_git_diff_failure_names_undetermined_change_list(self, run):
        run.return_value = subprocess.CompletedProcess(args=[], returncode=128, stdout=b"", stderr=b"missing parent")
        with self.assertRaisesRegex(ValueError, "cannot determine changed paths: git diff failed: missing parent"):
            route.changed_paths_from_git()

    def test_release_tag_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("push", "", "main"))

    def test_protected_candidate_push_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("push", "", "main"))

    def test_plain_manual_dispatch_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("workflow_dispatch", "", "main"))

    def test_staged_manual_dispatch_runs_matrix(self):
        self.assertTrue(route.should_run_matrix("workflow_dispatch", "", "main"))

    def test_unknown_event_fails_closed(self):
        with self.assertRaises(ValueError):
            route.should_run_matrix("pull_request", "", "main", [])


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
        self.assertIn("branches: ['worktree-m16b-installer-release']", self.installers)
        self.assertIn("tags: ['v[0-9]+.[0-9]+.[0-9]+*']", self.installers)
        self.assertIn("name: installer (${{ matrix.target }})", self.installers)
        self.assertIn("name: installer (Windows x64 NSIS)", self.installers)
        self.assertIn("name: Verify all three packages before attesting", self.installers)
        self.assertIn("needs.release-ref.outputs.mode == 'candidate'", self.installers)
        self.assertIn("needs.release-ref.outputs.mode == 'release'", self.installers)
        self.assertIn("permissions:\n  contents: read", self.installers)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", self.installers)
        self.assertNotIn("pull_request_target:", self.installers)

    def test_required_tests_gate_still_checks_help_and_linux_windows_ui_builds(self):
        self.assertIn("name: tests", self.tests)
        self.assertIn("name: Documentation contract and offline Help tests", self.tests)
        self.assertIn("run: npm run help:check", self.tests)
        self.assertIn("name: Build the desktop with the tested page", self.tests)
        self.assertIn("name: Build the app (release, no installer)", self.tests)
        self.assertIn("name: Every test job passed", self.tests)
        self.assertIn("needs: [ linux, windows, ui-linux, ui-windows ]", self.tests)


if __name__ == "__main__":
    unittest.main()
