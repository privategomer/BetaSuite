#!/usr/bin/env python3
"""Refresh SECURITY.md from published GitHub Releases and open a review PR."""

from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from supported_versions import APP_ASSET_PREFIX, ASSET_SUFFIXES, VERSION_TAG, update_policy


BRANCH = "automation/security-policy-refresh"
TIMEOUT_SECONDS = 20


def request_json(url: str, token: str) -> tuple[object, dict[str, str]]:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BetaSuite-supported-versions-refresh",
    })
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read()), dict(response.headers.items())


def fetch_releases(api_url: str, repository: str, token: str) -> list[dict[str, object]]:
    endpoint = f"{api_url.rstrip('/')}/repos/{repository}/releases?per_page=100"
    origin = urlparse(endpoint)
    releases: list[dict[str, object]] = []
    seen: set[str] = set()
    while endpoint:
        parsed = urlparse(endpoint)
        repo_path = origin.path.rsplit("/releases", 1)[0]
        if (parsed.scheme != origin.scheme or parsed.netloc != origin.netloc
                or not (parsed.path == repo_path or parsed.path.startswith(repo_path + "/"))):
            raise ValueError("GitHub Releases pagination link left the configured API repository")
        if endpoint in seen:
            raise ValueError("GitHub Releases API returned a pagination loop")
        seen.add(endpoint)
        payload, headers = request_json(endpoint, token)
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise ValueError("GitHub Releases API returned an invalid release inventory")
        releases.extend(payload)
        link = next((value for key, value in headers.items() if key.lower() == "link"), "")
        match = re.search(r'<([^>]+)>;\s*rel="next"', link)
        endpoint = match.group(1) if match else ""
    return releases


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], check=check, text=True, capture_output=True)


def write_review_artifacts(default_policy: str, updated_policy: str) -> None:
    patch = "".join(difflib.unified_diff(
        default_policy.splitlines(keepends=True),
        updated_policy.splitlines(keepends=True),
        fromfile="a/SECURITY.md",
        tofile="b/SECURITY.md",
    ))
    Path(os.environ["PATCH_PATH"]).write_text(patch, encoding="utf-8")
    Path(os.environ["POLICY_OUTPUT_PATH"]).write_text(updated_policy, encoding="utf-8")


def update_automation_branch(default_branch: str, updated_policy: str) -> bool:
    """Advance the automation branch without replacing its remote history."""
    branch_ref = f"refs/heads/{BRANCH}"
    branch_exists = git("ls-remote", "--exit-code", "--heads", "origin", branch_ref, check=False).returncode == 0
    if not branch_exists:
        git("checkout", "-b", BRANCH, f"origin/{default_branch}")
    else:
        git("fetch", "origin", f"{branch_ref}:refs/remotes/origin/{BRANCH}")
        git("checkout", "-B", BRANCH, f"origin/{BRANCH}")

    if git("show", "HEAD:SECURITY.md").stdout == updated_policy:
        return False

    if branch_exists:
        default_is_ancestor = git(
            "merge-base", "--is-ancestor", f"origin/{default_branch}", "HEAD", check=False
        ).returncode == 0
        if not default_is_ancestor:
            merged = git(
                "-c", "user.name=Policy refresh automation", "-c", "user.email=noreply@github.com",
                "merge", "--no-commit", "--no-ff", f"origin/{default_branch}", check=False,
            )
            if merged.returncode:
                conflicts = git("diff", "--name-only", "--diff-filter=U").stdout.splitlines()
                if conflicts != ["SECURITY.md"]:
                    git("merge", "--abort", check=False)
                    raise RuntimeError("automation branch has conflicts beyond SECURITY.md")
                # Reporting text always comes from the fetched protected branch.
                git("checkout", f"origin/{default_branch}", "--", "SECURITY.md")
                git("add", "--", "SECURITY.md")

    Path("SECURITY.md").write_text(updated_policy, encoding="utf-8")
    git("add", "--", "SECURITY.md")
    merge_head = git("rev-parse", "--verify", "-q", "MERGE_HEAD", check=False).returncode == 0
    if merge_head:
        git("-c", "user.name=Policy refresh automation", "-c", "user.email=noreply@github.com",
            "commit", "--no-edit")
    elif git("diff", "--cached", "--quiet", check=False).returncode != 0:
        git("-c", "user.name=Policy refresh automation", "-c", "user.email=noreply@github.com",
            "commit", "-m", "Refresh supported versions in security policy")
    return True


def verify_review_head(default_branch: str, head: str = "HEAD") -> None:
    changed_paths = git("diff", "--name-only", f"origin/{default_branch}...{head}").stdout.splitlines()
    unexpected = [path for path in changed_paths if path != "SECURITY.md"]
    if unexpected:
        raise RuntimeError("automation branch changes paths outside SECURITY.md: " + ", ".join(unexpected))


def push_automation_branch(default_branch: str, updated_policy: str) -> None:
    try:
        git("push", "origin", f"HEAD:{BRANCH}")
    except subprocess.CalledProcessError:
        # Concurrent identical refreshes can race to create the same branch.
        # Accept the winner only when its full policy matches this output.
        git("fetch", "origin", f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        if git("show", f"origin/{BRANCH}:SECURITY.md").stdout != updated_policy:
            raise
        verify_review_head(default_branch, f"origin/{BRANCH}")


def write_summary(message: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(message.rstrip() + "\n")
    print(message)


def api_call(api_url: str, path: str, token: str, method: str, payload: dict[str, object] | None = None) -> object:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(
        f"{api_url.rstrip('/')}{path}",
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "BetaSuite-supported-versions-refresh",
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read()) if response.status != 204 else {}


def publish_review_pr(api_url: str, repository: str, default_branch: str, token: str) -> str:
    owner = repository.split("/", 1)[0]
    query = urlencode({"state": "open", "head": f"{owner}:{BRANCH}", "base": default_branch})
    existing = api_call(api_url, f"/repos/{repository}/pulls?{query}", token, "GET")
    if isinstance(existing, list) and existing:
        return str(existing[0]["html_url"])
    created = api_call(api_url, f"/repos/{repository}/pulls", token, "POST", {
        "title": "Refresh supported versions in security policy",
        "head": BRANCH,
        "base": default_branch,
        "body": (
            "This review updates only the marked supported-versions table in `SECURITY.md` "
            "from complete, published stable BetaSuite app releases. Please review and merge "
            "through the repository's normal protected-branch process."
        ),
        "draft": False,
    })
    if not isinstance(created, dict) or not isinstance(created.get("html_url"), str):
        raise ValueError("GitHub did not return the created review pull request URL")
    return created["html_url"]


def validate_event(event_name: str, ref: str, default_branch: str, release_action: str) -> None:
    if event_name == "workflow_dispatch" and ref != f"refs/heads/{default_branch}":
        raise ValueError("manual refresh must run from the protected default branch")
    if event_name == "release" and release_action != "published":
        raise ValueError("release refresh requires the published event action")
    if event_name not in {"release", "workflow_dispatch"}:
        raise ValueError(f"unsupported workflow event: {event_name}")


def is_app_release_event(payload: object) -> bool:
    if not isinstance(payload, dict) or not isinstance(payload.get("release"), dict):
        return False
    release = payload["release"]
    tag = release.get("tag_name")
    if not isinstance(tag, str) or VERSION_TAG.fullmatch(tag) is None:
        return False
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return False
    version = tag[1:]
    expected = {f"{APP_ASSET_PREFIX}{version}{suffix}" for suffix in ASSET_SUFFIXES}
    assets = release.get("assets")
    if not isinstance(assets, list) or any(not isinstance(asset, dict) for asset in assets):
        return False
    names = {asset.get("name") for asset in assets if isinstance(asset.get("name"), str)}
    return expected.issubset(names)


def submit_with_fallback(push, open_pr, patch_path: Path, policy_path: Path) -> str:
    try:
        push()
        return f"Supported-version update opened for review: {open_pr()}"
    except (subprocess.CalledProcessError, HTTPError, URLError, TimeoutError, ValueError) as error:
        # Keep the generated patch available when scoped workflow permissions or
        # repository policy prevent the ordinary review PR path.
        detail = f"{type(error).__name__}: {error}"
        return (
            "## Review PR needs owner action\n\n"
            f"The refresh patch `{patch_path.name}` and updated `{policy_path.name}` are available as workflow artifacts. "
            "Apply the patch on a branch from the protected default branch and open a normal PR. "
            f"\n\nPR automation result: `{detail}`"
        )


def summarize_branch_failure(error: BaseException) -> str:
    detail = f"{type(error).__name__}: {error}"
    return (
        "## Review PR needs owner action\n\n"
        "The patch and updated SECURITY.md were generated from the fetched protected default branch "
        "before automation branch operations. Apply the security-policy.patch artifact on a branch "
        "from the protected default branch and open a normal PR. "
        f"\n\nBranch automation result: `{detail}`"
    )


def main() -> int:
    repository = os.environ["GITHUB_REPOSITORY"]
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    token = os.environ["GITHUB_TOKEN"]
    default_branch = os.environ["DEFAULT_BRANCH"]
    event_name = os.environ["GITHUB_EVENT_NAME"]
    ref = os.environ["GITHUB_REF"]
    validate_event(event_name, ref, default_branch, os.environ.get("RELEASE_ACTION", ""))

    if event_name == "release":
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        if not is_app_release_event(payload):
            write_summary(
                "Skipped: this published event is not a complete stable BetaSuite app release. "
                "Use Run workflow on the protected default branch for an inventory refresh."
            )
            return 0

    # Save the complete fallback from protected default before touching the
    # automation branch, whose history can be stale or conflicted.
    git("fetch", "origin", f"refs/heads/{default_branch}:refs/remotes/origin/{default_branch}")
    default_policy = git("show", f"origin/{default_branch}:SECURITY.md").stdout
    releases = fetch_releases(api_url, repository, token)
    updated = update_policy(default_policy, releases)
    write_review_artifacts(default_policy, updated)
    if default_policy == updated:
        write_summary("No supported-version table change is needed. No commit or pull request was created.")
        return 0

    patch_path = Path(os.environ["PATCH_PATH"])
    policy_output_path = Path(os.environ["POLICY_OUTPUT_PATH"])
    try:
        needs_push = update_automation_branch(default_branch, updated)
        verify_review_head(default_branch)
        if needs_push:
            push_automation_branch(default_branch, updated)
    except (subprocess.CalledProcessError, RuntimeError) as error:
        write_summary(summarize_branch_failure(error))
        return 0

    message = submit_with_fallback(
        lambda: None,
        lambda: publish_review_pr(api_url, repository, default_branch, token),
        patch_path,
        policy_output_path,
    )
    write_summary(message)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyError, OSError, ValueError, RuntimeError, URLError, HTTPError) as error:
        write_summary(f"Supported-version refresh failed before PR creation: `{error}`")
        raise SystemExit(1)
