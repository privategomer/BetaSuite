import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "maintenance"))

import refresh_supported_versions as refresh
from supported_versions import ASSET_SUFFIXES, END, START, latest_app_release, render_table, update_policy
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "release"))
import installer_ci_route
import release_artifacts


def app_release(tag, *, draft=False, prerelease=False, assets=None):
    version = tag.removeprefix("v")
    canonical_assets = [
        f"BetaSuite-{version}-windows-x86_64-nsis.exe",
        f"BetaSuite-{version}-linux-x86_64-deb.deb",
        f"BetaSuite-{version}-linux-x86_64-rpm.rpm",
    ]
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [
            {"name": name, "size": 100, "digest": "sha256:" + "a" * 64}
            for name in (assets if assets is not None else canonical_assets)
        ],
    }


def seed_policy(repository, releases):
    template = (Path(__file__).resolve().parents[1] / "SECURITY.md").read_text(encoding="utf-8")
    policy = update_policy(template, releases)
    (repository / "SECURITY.md").write_text(policy, encoding="utf-8")
    return policy


class SupportedVersionsTests(unittest.TestCase):
    def test_asset_names_match_release_helper_and_upgrade_contract(self):
        version = "2.3.4"
        canonical = {
            release_artifacts.asset_name(kind, version)
            for kind in ("nsis", "deb", "rpm")
        }
        generated = {f"BetaSuite-{version}{suffix}" for suffix in ASSET_SUFFIXES}
        self.assertEqual(generated, canonical)
        contract = (Path(__file__).resolve().parents[1] / "tools/release/upgrade/README.md").read_text()
        for asset in canonical:
            self.assertIn(asset, contract.replace("VERSION", version))

    def test_publication_metadata_is_optional_for_each_installer(self):
        packages = [release_artifacts.asset_name(kind, "2.3.4") for kind in release_artifacts.TARGETS]
        companions = [
            f"{package}.{record}"
            for package in packages
            for record in (release_artifacts.PROVENANCE, release_artifacts.SOURCE_RECORD)
        ]
        for metadata in ([], [companions[0]], companions):
            with self.subTest(metadata=metadata):
                release = app_release("v2.3.4", assets=packages + metadata)
                self.assertEqual(latest_app_release([release]), (2, 3, 4))

    def test_metadata_must_match_the_complete_installer_name_and_version(self):
        package = release_artifacts.asset_name("deb", "2.3.4")
        for alias in (
            release_artifacts.asset_name("deb", "2.3.5") + ".provenance.json",
            "BetaSuite-extra.ffmpeg-source.json",
            package + ".other.json",
            package + ".provenance.json.bak",
            package + ".provenance.json.ffmpeg-source.json",
        ):
            release = app_release("v2.3.4")
            release["assets"].append({"name": alias})
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, "unexpected BetaSuite asset aliases"):
                latest_app_release([release])

    def test_metadata_cannot_replace_or_exempt_an_installer(self):
        release = app_release("v2.3.4")
        package = release["assets"][0]
        metadata = {"name": package["name"] + ".provenance.json"}
        release["assets"].extend([metadata, metadata])
        with self.assertRaisesRegex(ValueError, "duplicate asset names"):
            latest_app_release([release])
        release["assets"].pop()
        for key, value, error in (("size", 0, "invalid size"), ("digest", None, "invalid SHA-256")):
            with patch.dict(package, {key: value}), self.assertRaisesRegex(ValueError, error):
                latest_app_release([release])
        release["assets"].remove(package)
        with self.assertRaisesRegex(ValueError, "missing required app assets"):
            latest_app_release([release])

    def test_no_public_app_release_ignores_dependency_and_incomplete_non_app_releases(self):
        releases = [
            {"tag_name": "ffmpeg-8.0.1-betasuite-1", "draft": False, "prerelease": False, "assets": [{"name": "ffmpeg.zip"}]},
            {"tag_name": "models-2026-12", "draft": False, "prerelease": False, "assets": [{"name": "model.onnx"}]},
            app_release("v2.0.0", prerelease=True),
        ]
        self.assertIsNone(latest_app_release(releases))
        table = render_table(releases)
        self.assertIn("Stable BetaSuite app releases | None published", table)
        self.assertIn("1.x | Archival and unsupported after 2.0 GA", table)

    def test_first_2_0_ga_supports_latest_patch_and_archives_1_x(self):
        table = render_table([app_release("v2.0.0"), app_release("v1.9.9")])
        self.assertIn("| 2.0.x (latest stable: 2.0.0) | Supported |", table)
        self.assertIn("| 1.x | Archival and unsupported |", table)

    def test_historical_v1_release_does_not_activate_support_before_ga(self):
        table = render_table([app_release("v1.9.9")])
        self.assertIn("None supported before 2.0 GA", table)
        self.assertIn("| 1.x | Unsupported before 2.0 GA; archival afterward |", table)
        self.assertNotIn("| 1.9.x (latest stable: 1.9.9) | Supported |", table)

    def test_numeric_comparison_handles_out_of_order_and_two_digit_minor(self):
        releases = [app_release("v2.9.12"), app_release("v2.10.1"), app_release("v2.9.99")]
        self.assertEqual(latest_app_release(releases), (2, 10, 1))
        self.assertIn("| 2.10.x (latest stable: 2.10.1) | Supported |", render_table(releases))

    def test_later_patch_and_minor_change_current_supported_line(self):
        releases = [app_release("v2.0.9"), app_release("v2.1.0"), app_release("v2.1.3")]
        self.assertIn("| 2.1.x (latest stable: 2.1.3) | Supported |", render_table(releases))
        self.assertIn("| Other 2.x minor lines | Unsupported |", render_table(releases))

    def test_previous_major_stays_unsupported_until_backport_path_is_tested(self):
        releases = [app_release("v2.6.2"), app_release("v3.0.1")]
        self.assertIn("2.x | Unsupported until the protected backport path is tested", render_table(releases))
        supported = render_table(releases, backport_tested_for_major=3)
        self.assertIn("| 2.6.x (latest stable: 6.2) | Security fixes only |", supported)
        self.assertNotIn("| 2.5.x", supported)
        self.assertIn("| 1.x | Archival and unsupported |", supported)

    def test_draft_and_prerelease_are_excluded(self):
        self.assertIsNone(latest_app_release([
            app_release("v2.0.0", draft=True),
            app_release("v2.1.0", prerelease=True),
        ]))

    def test_strict_numeric_version_tags_only(self):
        self.assertIsNone(latest_app_release([app_release("v02.0.0"), app_release("2.0.0")]))

    def test_incomplete_assets_or_aliases_are_rejected(self):
        release = app_release("v2.0.0", assets=["BetaSuite-2.0.0-windows-x86_64-nsis.exe"])
        with self.assertRaisesRegex(ValueError, "missing required app assets"):
            latest_app_release([release])
        aliases = app_release("v2.0.0", assets=[
            "BetaSuite-2.0.0-windows-x86_64-nsis.exe",
            "BetaSuite-2.0.0-linux-x86_64-deb.deb",
            "BetaSuite-2.0.0-linux-x86_64-rpm.rpm",
            "BetaSuite-2.0.0-windows-x86_64.exe",
        ])
        with self.assertRaisesRegex(ValueError, "unexpected BetaSuite asset aliases"):
            latest_app_release([aliases])
        bad_digest = app_release("v2.0.0")
        bad_digest["assets"][0]["digest"] = None
        with self.assertRaisesRegex(ValueError, "invalid SHA-256"):
            latest_app_release([bad_digest])
        malformed = app_release("v2.0.0")
        malformed["assets"].append(None)
        with self.assertRaisesRegex(ValueError, "invalid asset entry"):
            latest_app_release([malformed])

    def test_malformed_markers_fail_closed(self):
        for policy in ("no markers", f"{START}\nmissing end", f"{END}\n{START}"):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                update_policy(policy, [])

    def test_update_is_idempotent_and_preserves_reporting_text(self):
        policy = (
            "before\n" + START + "\nold table\n" + END
            + "\n## Reporting a Vulnerability\n\nPrivate route stays here.\n"
        )
        once = update_policy(policy, [app_release("v2.0.0")])
        twice = update_policy(once, [app_release("v2.0.0")])
        self.assertEqual(once, twice)
        self.assertTrue(once.endswith("## Reporting a Vulnerability\n\nPrivate route stays here.\n"))

    def test_manual_retry_is_protected_default_branch_only(self):
        refresh.validate_event("workflow_dispatch", "refs/heads/main", "main", "")
        with self.assertRaisesRegex(ValueError, "protected default branch"):
            refresh.validate_event("workflow_dispatch", "refs/heads/topic", "main", "")

    def test_release_event_requires_published_action(self):
        refresh.validate_event("release", "refs/tags/v2.0.0", "main", "published")
        with self.assertRaisesRegex(ValueError, "published event action"):
            refresh.validate_event("release", "refs/tags/v2.0.0", "main", "created")

    def test_release_event_gate_skips_prerelease_and_dependency_publications(self):
        event_release = app_release("v2.0.0")
        event_release["assets"] = [{"name": asset["name"]} for asset in event_release["assets"]]
        self.assertTrue(refresh.is_app_release_event({"release": event_release}))
        self.assertFalse(refresh.is_app_release_event({"release": app_release("v2.0.0", prerelease=True)}))
        self.assertFalse(refresh.is_app_release_event({
            "release": {
                "tag_name": "ffmpeg-8.0.1-betasuite-1",
                "draft": False,
                "prerelease": False,
                "assets": [{"name": "ffmpeg-source.zip"}],
            }
        }))
        self.assertFalse(refresh.is_app_release_event({
            "release": app_release("v2.0.0", assets=["BetaSuite-2.0.0-windows-x86_64-nsis.exe"])
        }))

    def test_release_inventory_follows_all_next_pages(self):
        first = app_release("v2.0.0")
        second = app_release("v2.1.0")
        responses = [
            (json.dumps([first]).encode(), {"Link": '<https://api.github.test/repos/o/r/releases?page=2>; rel="next"'}),
            (json.dumps([second]).encode(), {}),
        ]

        class Response:
            def __init__(self, body, headers):
                self.body = body
                self.headers = headers
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return None
            def read(self):
                return self.body

        def fake_urlopen(request, timeout):
            self.assertEqual(timeout, refresh.TIMEOUT_SECONDS)
            return Response(*responses.pop(0))

        with patch.object(refresh, "urlopen", side_effect=fake_urlopen):
            releases = refresh.fetch_releases("https://api.github.test", "o/r", "fixture-token")
        self.assertEqual(len(releases), 2)
        self.assertEqual(latest_app_release(releases), (2, 1, 0))

    def test_blocked_pr_fallback_keeps_patch_and_updated_policy_available(self):
        with tempfile.TemporaryDirectory() as temp:
            patch_path = Path(temp) / "security-policy.patch"
            policy_path = Path(temp) / "SECURITY.md"
            patch_path.write_text("diff --git a/SECURITY.md b/SECURITY.md\n", encoding="utf-8")
            policy_path.write_text("updated generated policy\n", encoding="utf-8")

            denial = HTTPError("https://api.github.test/pulls", 403, "Resource not accessible", {}, None)

            def denied_pr():
                raise denial

            message = refresh.submit_with_fallback(lambda: None, denied_pr, patch_path, policy_path)
            self.assertIn("Review PR needs owner action", message)
            self.assertIn("security-policy.patch", message)
            self.assertIn("protected default branch", message)
            self.assertTrue(patch_path.is_file())
            self.assertTrue(policy_path.is_file())
            denial.close()

    def test_no_change_workflow_rerun_creates_no_commit_or_remote_branch(self):
        with self.subTest(inventory="empty"):
            self._assert_no_change([], "| Stable BetaSuite app releases | None published |")
        with self.subTest(inventory="v2.0.1"):
            self._assert_no_change([app_release("v2.0.1")], "| 2.0.x (latest stable: 2.0.1) | Supported |")

    def _assert_no_change(self, releases, expected_row):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repository = root / "repo"
            remote = root / "remote.git"
            repository.mkdir()
            subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
            subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
            default_policy = seed_policy(repository, releases)
            self.assertIn(expected_row, default_policy)
            subprocess.run(["git", "-C", str(repository), "config", "user.name", "Fixture"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.email", "fixture@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(repository), "add", "SECURITY.md"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-m", "fixture"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", str(remote)], check=True)
            subprocess.run(["git", "-C", str(repository), "push", "-u", "origin", "main"], check=True, capture_output=True)
            original_head = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            summary = root / "summary.md"
            patch_file = root / "security-policy.patch"
            policy_file = root / "SECURITY-output.md"
            environment = {
                "GITHUB_REPOSITORY": "owner/repository",
                "GITHUB_API_URL": "https://api.github.test",
                "GITHUB_TOKEN": "fixture-token",
                "DEFAULT_BRANCH": "main",
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_REF": "refs/heads/main",
                "RELEASE_ACTION": "",
                "PATCH_PATH": str(patch_file),
                "POLICY_OUTPUT_PATH": str(policy_file),
                "GITHUB_STEP_SUMMARY": str(summary),
            }
            original_cwd = Path.cwd()
            try:
                os.chdir(repository)
                with patch.dict(os.environ, environment), \
                        patch.object(refresh, "fetch_releases", return_value=releases), \
                        patch.object(refresh, "publish_review_pr") as create_pr:
                    self.assertEqual(refresh.main(), 0)
                    create_pr.assert_not_called()
            finally:
                os.chdir(original_cwd)
            current_head = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
            remote_branch = subprocess.run(
                ["git", "--git-dir", str(remote), "show-ref", "--verify", "refs/heads/automation/security-policy-refresh"],
                check=False,
                capture_output=True,
            )
            self.assertEqual(current_head, original_head)
            self.assertNotEqual(remote_branch.returncode, 0)
            self.assertEqual(patch_file.read_text(encoding="utf-8"), "")
            self.assertEqual(policy_file.read_text(encoding="utf-8"), default_policy)

    def test_branch_operation_failure_keeps_patch_based_on_fetched_default(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repository = root / "repo"
            remote = root / "remote.git"
            repository.mkdir()
            subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
            subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
            default_policy = seed_policy(repository, [])
            subprocess.run(["git", "-C", str(repository), "config", "user.name", "Fixture"], check=True)
            subprocess.run(["git", "-C", str(repository), "config", "user.email", "fixture@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(repository), "add", "SECURITY.md"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-m", "fixture"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", str(remote)], check=True)
            subprocess.run(["git", "-C", str(repository), "push", "-u", "origin", "main"], check=True, capture_output=True)
            root.mkdir(exist_ok=True)
            patch_path = root / "security-policy.patch"
            policy_path = root / "SECURITY-output.md"
            summary = root / "summary.md"
            environment = {
                "GITHUB_REPOSITORY": "owner/repository",
                "GITHUB_API_URL": "https://api.github.test",
                "GITHUB_TOKEN": "fixture-token",
                "DEFAULT_BRANCH": "main",
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_REF": "refs/heads/main",
                "RELEASE_ACTION": "",
                "PATCH_PATH": str(patch_path),
                "POLICY_OUTPUT_PATH": str(policy_path),
                "GITHUB_STEP_SUMMARY": str(summary),
            }
            releases = [app_release("v2.0.0")]
            original_cwd = Path.cwd()
            try:
                os.chdir(repository)
                with patch.dict(os.environ, environment), \
                        patch.object(refresh, "fetch_releases", return_value=releases), \
                        patch.object(refresh, "update_automation_branch", side_effect=subprocess.CalledProcessError(1, "git")) as branch_update, \
                        patch.object(refresh, "publish_review_pr") as create_pr:
                    self.assertEqual(refresh.main(), 0)
                    branch_update.assert_called_once()
                    create_pr.assert_not_called()
            finally:
                os.chdir(original_cwd)
            expected = update_policy(default_policy, releases)
            self.assertEqual(policy_path.read_text(encoding="utf-8"), expected)
            self.assertIn("| 2.0.x (latest stable: 2.0.0) | Supported |", patch_path.read_text(encoding="utf-8"))
            self.assertIn("generated from the fetched protected default branch", summary.read_text(encoding="utf-8"))

    def test_refresh_branch_rerun_and_after_squash_conflict_preserve_default_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repository = root / "repo"
            remote = root / "remote.git"
            repository.mkdir()
            subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
            subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
            seed_policy(repository, [])
            subprocess.run(["git", "-C", str(repository), "add", "SECURITY.md"], check=True)
            subprocess.run([
                "git", "-C", str(repository), "-c", "user.name=Fixture",
                "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture",
            ], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", str(remote)], check=True)
            subprocess.run(["git", "-C", str(repository), "push", "-u", "origin", "main"], check=True, capture_output=True)

            patch_path = root / "security-policy.patch"
            policy_path = root / "SECURITY-output.md"
            environment = {"PATCH_PATH": str(patch_path), "POLICY_OUTPUT_PATH": str(policy_path)}
            original_cwd = Path.cwd()
            try:
                os.chdir(repository)
                self.assertNotEqual(refresh.git("config", "--local", "--get", "user.name", check=False).returncode, 0)
                self.assertNotEqual(refresh.git("config", "--local", "--get", "user.email", check=False).returncode, 0)
                refresh.git("fetch", "origin", "refs/heads/main:refs/remotes/origin/main")
                default_policy = refresh.git("show", "origin/main:SECURITY.md").stdout
                version_200 = update_policy(default_policy, [app_release("v2.0.0")])
                with patch.dict(os.environ, environment):
                    refresh.write_review_artifacts(default_policy, version_200)
                    self.assertTrue(refresh.update_automation_branch("main", version_200))
                    refresh.push_automation_branch("main", version_200)
                    first_head = refresh.git("rev-parse", "HEAD").stdout.strip()

                    self.assertFalse(refresh.update_automation_branch("main", version_200))
                    self.assertEqual(refresh.git("rev-parse", "HEAD").stdout.strip(), first_head)

                    # Simulate a conflicting stale branch and a squash merge that
                    # changed protected default reporting text independently.
                    refresh.git("checkout", "automation/security-policy-refresh")
                    stale_policy = version_200.replace(
                        "We aim to acknowledge reports within five business days",
                        "Stale branch wording replaces the acknowledgement target",
                    )
                    (repository / "SECURITY.md").write_text(stale_policy, encoding="utf-8")
                    refresh.git("add", "SECURITY.md")
                    refresh.git(
                        "-c", "user.name=Policy refresh automation", "-c", "user.email=noreply@github.com",
                        "commit", "-m", "Simulate stale policy branch",
                    )

                    refresh.git("checkout", "main")
                    default_squash = version_200.replace(
                        "We aim to acknowledge reports within five business days",
                        "We aim to acknowledge reports within three business days",
                    )
                    (repository / "SECURITY.md").write_text(default_squash, encoding="utf-8")
                    refresh.git("add", "SECURITY.md")
                    refresh.git("-c", "user.name=Policy refresh automation", "-c", "user.email=noreply@github.com",
                                "commit", "-m", "Squash generated policy update")
                    refresh.git("push", "origin", "main")
                    refresh.git("fetch", "origin", "refs/heads/main:refs/remotes/origin/main")

                    latest_default = refresh.git("show", "origin/main:SECURITY.md").stdout
                    version_201 = update_policy(latest_default, [app_release("v2.0.1")])
                    refresh.write_review_artifacts(latest_default, version_201)
                    self.assertTrue(refresh.update_automation_branch("main", version_201))
                    refresh.push_automation_branch("main", version_201)
                    final_policy = refresh.git("show", "HEAD:SECURITY.md").stdout
                    pr_diff = refresh.git("diff", "origin/main...HEAD", "--", "SECURITY.md").stdout
            finally:
                os.chdir(original_cwd)

            self.assertEqual(final_policy, version_201)
            self.assertIn("within three business days", final_policy)
            self.assertNotIn("Stale branch wording", final_policy)
            self.assertIn("2.0.x (latest stable: 2.0.1)", final_policy)
            self.assertNotIn("business days", pr_diff)
            self.assertEqual(policy_path.read_text(encoding="utf-8"), version_201)
            self.assertIn("| 2.0.x (latest stable: 2.0.1) | Supported |", patch_path.read_text(encoding="utf-8"))

    def test_workflow_has_review_only_scoped_permissions_and_serialized_triggers(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/security-policy.yml").read_text()
        self.assertIn("types: [published]", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("group: security-policy-refresh", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("  contents: write\n  pull-requests: write", workflow)
        self.assertNotIn("pull_request_target", workflow)
        self.assertNotIn("gh pr merge", workflow)
        self.assertNotIn("--force", workflow)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", workflow)
        self.assertIn("actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9", workflow)
        refresh_source = (Path(__file__).resolve().parents[1] / "tools/maintenance/refresh_supported_versions.py").read_text()
        self.assertIn("GITHUB_EVENT_PATH", refresh_source)
        self.assertNotIn("GITHUB_EVENT_PATH:", workflow)
        self.assertIn("is_app_release_event(payload)", refresh_source)

    def test_review_head_rejects_non_policy_changes_and_race_winners(self):
        with patch.object(refresh, "git", return_value=subprocess.CompletedProcess(
            ["git"], 0, "README.md\n", ""
        )):
            with self.assertRaisesRegex(RuntimeError, "outside SECURITY.md"):
                refresh.verify_review_head("main")

        responses = [
            subprocess.CalledProcessError(1, ["git", "push"]),
            subprocess.CompletedProcess(["git", "fetch"], 0, "", ""),
            subprocess.CompletedProcess(["git", "show"], 0, "target policy", ""),
            subprocess.CompletedProcess(["git", "diff"], 0, "README.md\n", ""),
        ]
        with patch.object(refresh, "git", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "outside SECURITY.md"):
                refresh.push_automation_branch("main", "target policy")

    def test_child_pr_path_mix_skips_installer_matrix(self):
        changed_paths = [
            ".github/workflows/security-policy.yml",
            "CHANGELOG.md",
            "SECURITY.md",
            "tests/test_supported_versions.py",
            "tools/maintenance/supported_versions.py",
            "tools/maintenance/refresh_supported_versions.py",
            "tools/release/RELEASE_ARTIFACTS.md",
        ]
        decision = installer_ci_route.routing_decision(
            "pull_request", "worktree-md-docs-followup", "main", changed_paths
        )
        self.assertEqual(decision, (False, "no package input"))


if __name__ == "__main__":
    unittest.main()
