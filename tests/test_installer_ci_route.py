from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import textwrap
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
    root = Path(__file__).resolve().parents[1]
    release_only = "if: needs.release-ref.outputs.mode == 'release'"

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
        self.assertIn("  pull_request:", self.installers)
        self.assertIn("needs.release-ref.outputs.mode == 'release'", self.installers)
        self.assertIn("permissions:\n  contents: read", self.installers)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", self.installers)
        self.assertNotIn("pull_request_target:", self.installers)

    def test_push_trigger_only_matches_version_tags(self):
        events = self.installers.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(re.findall(r"^  ([\w-]+):[ \t]*$", events, re.MULTILINE),
                         ["pull_request", "workflow_dispatch", "push"])
        push = self.section(events, "push")
        self.assertEqual(push.splitlines(), ["    tags: ['v[0-9]+.[0-9]+.[0-9]+*']"])

    @staticmethod
    def section(source, name):
        _, body = source.split(f"\n  {name}:\n", 1)
        return re.split(r"\n  [\w-]+:\n", body, maxsplit=1)[0].rstrip()

    def job(self, name):
        return self.section(self.installers, name)

    def test_release_ref_job_checks_only_push_and_opted_dispatch(self):
        job = self.job("release-ref")
        self.assertEqual(re.findall(r"^    if: (.+)$", job, re.MULTILINE),
                         ["github.event_name == 'push' || inputs.stage_release"])
        self.assertIn("        type: boolean\n        default: false", self.installers)
        self.assertIn("run: bash tools/release/installer_release_ref.sh", job)
        self.assertIn("PROTECTED: ${{ github.ref_protected }}", job)
        self.assertIn("DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}", job)
        self.assertIn("fetch-depth: 0", job)
        self.assertIn("mode: ${{ steps.ref.outputs.mode }}", job)
        for name in ("linux", "windows"):
            with self.subTest(job=name):
                self.assertIn(
                    '    if: "!cancelled() && needs.route.outputs.run_matrix == \'true\' && '
                    "(needs.release-ref.result == 'success' || needs.release-ref.result == 'skipped')\"",
                    self.job(name).splitlines(),
                )

    def test_only_release_mode_verifies_source_and_uploads_tested_packages(self):
        self.assertEqual(self.installers.count("uses: actions/upload-artifact@"), 2)
        self.assertNotRegex(self.installers, r"(?m)^\s*continue-on-error\s*:")
        for name, bundle, python, verify_args in (
            ("linux", "${{ matrix.bundle }}", "python3",
             '"$BUNDLE" "$RUNNER_TEMP/installer-transfer/release" '
             '--commit "$GITHUB_SHA" --ref "$GITHUB_REF"'),
            ("windows", "nsis", "python",
             "nsis (Join-Path $env:RUNNER_TEMP 'installer-transfer/release') "
             "--commit $env:GITHUB_SHA --ref $env:GITHUB_REF"),
        ):
            with self.subTest(job=name):
                steps = self.job(name).split("\n      - ")
                smoke, = [step for step in steps if step.startswith("name: Install and exercise ")]
                verify, = [step for step in steps if "release_artifacts.py verify" in step]
                upload, = [step for step in steps if "uses: actions/upload-artifact@" in step]
                self.assertLess(steps.index(smoke), steps.index(verify))
                self.assertLess(steps.index(verify), steps.index(upload))
                self.assertNotRegex(smoke, r"(?m)^        if\s*:")
                self.assertEqual(verify.splitlines()[1].strip(), self.release_only)
                run = verify.split("        run: |\n", 1)[1]
                commands = re.sub(r" \\\n +", " ", run).strip().splitlines()
                expected = [
                    f"{python} tools/release/release_artifacts.py verify {verify_args} --require-source --record-source",
                ]
                if name == "windows":
                    expected.append("if ($LASTEXITCODE -ne 0) { throw 'NSIS release gate failed' }")
                self.assertEqual([line.strip() for line in commands], expected)
                self.assertEqual(upload.splitlines()[1].strip(), self.release_only)
                self.assertEqual(upload.splitlines()[3:], [
                    "        with:",
                    f"          name: ${{{{ needs.release-ref.outputs.mode }}}}-{bundle}-${{{{ github.run_attempt }}}}",
                    "          path: ${{ runner.temp }}/installer-transfer/release/",
                    "          if-no-files-found: error",
                    "          compression-level: 0",
                ])
        self.assertEqual(re.findall(r"^            bundle: (.+)$", self.job("linux"), re.MULTILINE),
                         ["deb", "rpm"])

    def test_linux_hands_off_only_the_staged_directory_before_read_only_smoke(self):
        script = (self.root / "tools/release/installer_ci_linux.sh").read_text(encoding="utf-8")
        handoff = '    chown --reference=/transfer /transfer/release'
        self.assertEqual(re.findall(r"^\s*chown .+$", script, re.MULTILINE), [handoff])
        self.assertLess(script.index('release_artifacts.py stage'), script.index(handoff))
        self.assertLess(script.index(handoff), script.index('cp VERSION'))
        linux = self.job("linux")
        self.assertIn('--volume "$RUNNER_TEMP/installer-transfer:/transfer"', linux)
        self.assertIn('--volume "$RUNNER_TEMP/installer-transfer:/transfer:ro"', linux)
        self.assertIn('bash /transfer/installer_ci_linux.sh build "$BUNDLE"', linux)
        self.assertIn('bash /transfer/installer_ci_linux.sh smoke "$BUNDLE"', linux)

    def test_fedora_installs_dbus_typelib_only_with_smoke_driver(self):
        script = (self.root / "tools/release/installer_ci_linux.sh").read_text(encoding="utf-8")
        script = script.replace("\\\n", " ")
        smoke = script.split("smoke() {", 1)[1].split("\n}", 1)[0]
        rpm = smoke.split("rpm)", 1)[1].split(";;", 1)[0]
        installs = [shlex.split(line) for line in rpm.splitlines() if line.strip().startswith("dnf -y install ")]
        app, driver = installs
        self.assertEqual(app, ["dnf", "-y", "install", "$package"])
        self.assertIn("python3-gobject-base", driver)
        self.assertIn("at-spi2-core", driver)
        self.assertIn("gobject-introspection", driver)
        self.assertEqual(script.count("gobject-introspection"), 1)

    @unittest.skipUnless(os.name == "posix", "Linux runner shell and permissions")
    def test_linux_ordinary_checks_can_create_source_record_after_smoke(self):
        steps = self.job("linux").split("\n      - ")
        smoke, = [step for step in steps if step.startswith("name: Install and exercise ")]
        probes = [step for step in steps if step.startswith("name: Check runner access ")]
        self.assertEqual(len(probes), 1)
        probe = probes[0]
        self.assertLess(steps.index(smoke), steps.index(probe))
        self.assertEqual(probe.splitlines()[1].strip(), "if: needs.release-ref.outputs.mode != 'release'")
        commands = textwrap.dedent(probe.split("        run: |\n", 1)[1])
        for kind in ("deb", "rpm"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as scratch:
                directory = Path(scratch) / "installer-transfer" / "release"
                directory.mkdir(parents=True)
                record = directory / "ffmpeg-source.json"
                package = directory / f"package.{kind}"
                package.write_bytes(b"staged package")
                env = {**os.environ, "RUNNER_TEMP": scratch, "BUNDLE": kind}

                def run_probe():
                    return subprocess.run(["bash", "-e", "-c", commands], env=env,
                                          capture_output=True, text=True)

                for _ in range(2):
                    result = run_probe()
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(list(directory.iterdir()), [package])
                if os.geteuid() != 0:
                    directory.chmod(0o555)
                    try:
                        result = run_probe()
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("PermissionError", result.stderr)
                        self.assertIn(str(record), result.stderr)
                    finally:
                        directory.chmod(0o755)
                record.write_bytes(b"existing source record")
                self.assertNotEqual(run_probe().returncode, 0)
                self.assertEqual(record.read_bytes(), b"existing source record")
                self.assertEqual(package.read_bytes(), b"staged package")

    def test_attestation_is_limited_to_verified_release_assets(self):
        attest = self.job("attest")
        header, steps = attest.split("\n    steps:\n", 1)
        self.assertIn(f"    {self.release_only}", header.splitlines())
        self.assertIn("needs: [release-ref, linux, windows]", header)
        for permission in ("id-token: write", "attestations: write"):
            self.assertEqual(self.installers.count(permission), 1)
            self.assertIn(permission, header)
        self.assertIn("pattern: release-*-${{ github.run_attempt }}", steps)
        self.assertIn("for kind in nsis deb rpm; do", steps)
        self.assertIn('release_artifacts.py verify "$kind" '
                      '"$RUNNER_TEMP/release/release-$kind-$GITHUB_RUN_ATTEMPT"', steps)
        self.assertIn('--commit "$GITHUB_SHA" --ref "$GITHUB_REF"', steps)
        self.assertIn('test -s "$RUNNER_TEMP/release/release-$kind-$GITHUB_RUN_ATTEMPT/ffmpeg-source.json"', steps)
        self.assertEqual(self.installers.count("uses: actions/attest@"), 1)
        self.assertLess(steps.index("for kind in "), steps.index("uses: actions/attest@"))
        self.assertEqual(steps.split("          subject-path: |\n", 1)[1].splitlines(), [
            "            ${{ runner.temp }}/release/release-*-${{ github.run_attempt }}/BetaSuite-*",
            "            ${{ runner.temp }}/release/release-*-${{ github.run_attempt }}/provenance.json",
            "            ${{ runner.temp }}/release/release-*-${{ github.run_attempt }}/ffmpeg-source.json",
            "            ${{ runner.temp }}/release/release-nsis-${{ github.run_attempt }}/windows-signatures.json",
        ])

    def test_sealed_candidate_export_material_is_retired(self):
        self.assertNotIn("hosted-candidate", self.installers)
        self.assertNotIn("outputs.mode == 'candidate'", self.installers)
        release = self.root / "tools/release"
        self.assertFalse((release / "candidate-recipient.pem").exists())
        review = json.loads((release / "ffmpeg-source-review.json").read_text(encoding="utf-8"))
        self.assertNotIn("sealed_candidate_recipient_sha256", review)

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
        (self.repo / "VERSION").write_text("2.0.0\n", encoding="ascii")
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

    def test_protected_and_unprotected_branch_pushes_cannot_stage(self):
        for ref in (*self.candidate_refs, "refs/heads/main", "refs/heads/worktree-other",
                    "refs/heads/worktree-mr-release-review-extra", "refs/heads/other/worktree-mr-release-review",
                    "refs/heads/sub/worktree-mr-release-review/topic"):
            for protected in ("true", "false"):
                with self.subTest(ref=ref, protected=protected):
                    self.assert_gate_mode("push", "branch", ref, None, protected=protected)

    def test_pull_request_cannot_export_even_with_protected_milestone_ref(self):
        self.assert_gate_mode("pull_request", "branch", self.candidate_refs[1], None)
        self.assert_gate_mode("pull_request", "branch", "refs/pull/1/merge", None)

    def test_only_matching_protected_tag_from_default_history_selects_release(self):
        self.commit("new default branch tip")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "--detach", self.default_sha)
        tag = "refs/tags/v2.0.0"
        self.assert_gate_mode("push", "tag", tag, "release")
        self.assert_gate_mode("push", "tag", tag, None, protected="false")
        self.assert_gate_mode("push", "tag", tag, None, sha="b" * 40)
        self.assert_gate_mode("push", "tag", "refs/tags/v2.0.1", None)
        self.assert_gate_mode("push", "tag", "refs/tags/v2.0.0-rc1", None)
        self.commit("outside default history")
        self.assert_gate_mode("push", "tag", tag, None)

    def test_version_file_controls_tag_and_rejects_invalid_versions(self):
        for version in ("3.4.5", "0.0.0", "02.0.0", "2.0.0-rc1"):
            with self.subTest(version=version):
                (self.repo / "VERSION").write_text(f"{version}\n", encoding="ascii")
                self.git("add", "VERSION")
                self.commit("update version")
                self.git("update-ref", "refs/remotes/origin/main", "HEAD")
                self.assert_gate_mode("push", "tag", "refs/tags/v2.0.0", None)
                mode = "release" if version == "3.4.5" else None
                self.assert_gate_mode("push", "tag", f"refs/tags/v{version}", mode)

    def test_staged_dispatch_only_selects_release_from_protected_default(self):
        self.assert_gate_mode("workflow_dispatch", "branch", "refs/heads/main", "release")
        self.assert_gate_mode("workflow_dispatch", "branch", "refs/heads/main", None, protected="false")
        self.assert_gate_mode("workflow_dispatch", "branch", "refs/heads/main", None, sha="b" * 40)
        self.assert_gate_mode("workflow_dispatch", "tag", "refs/tags/v2.0.0", None)
        for ref in self.candidate_refs:
            with self.subTest(ref=ref):
                self.assert_gate_mode("workflow_dispatch", "branch", ref, None)


if __name__ == "__main__":
    unittest.main()
