import unittest

from tools.release import installer_ci_route as route


ROOT_TEXT_PATHS = ("NOTICE", "LICENSE", "THIRD_PARTY_NOTICES.md")
NOTICE_AND_CONFIG_DOCS = ("NOTICE", "CONFIG_REFERENCE.md")
PACKAGE_INPUTS = (
    "assets/notices/third_party.json",
    "assets/notices/NOTICE",
    "assets/notices/LICENSE",
    "ui/package-lock.json",
    "ui/src-tauri/Cargo.lock",
    "setup.sh",
    "tools/release/native_packages.py",
)
CHILD_BASE = "worktree-release"


class InstallerTextRoutingTest(unittest.TestCase):
    def test_each_root_text_path_skips_child_matrix(self):
        for path in ROOT_TEXT_PATHS:
            with self.subTest(path=path):
                self.assertEqual(
                    route.routing_decision("pull_request", CHILD_BASE, "main", [path]),
                    (False, "no package input"),
                )

    def test_notice_and_config_reference_skip_child_matrix(self):
        self.assertEqual(
            route.routing_decision("pull_request", CHILD_BASE, "main", NOTICE_AND_CONFIG_DOCS),
            (False, "no package input"),
        )

    def test_package_input_runs_child_matrix_in_either_order(self):
        for package_input in PACKAGE_INPUTS:
            for text_path in ROOT_TEXT_PATHS:
                for paths in ((text_path, package_input), (package_input, text_path)):
                    with self.subTest(paths=paths):
                        self.assertEqual(
                            route.routing_decision("pull_request", CHILD_BASE, "main", paths),
                            (True, "package input"),
                        )

    def test_final_and_release_routes_run_for_root_text(self):
        for event, base, reason in (
            ("pull_request", "main", "default branch"),
            ("push", "", "release/manual event"),
            ("workflow_dispatch", "", "release/manual event"),
        ):
            with self.subTest(event=event):
                self.assertEqual(
                    route.routing_decision(event, base, "main", ROOT_TEXT_PATHS),
                    (True, reason),
                )
