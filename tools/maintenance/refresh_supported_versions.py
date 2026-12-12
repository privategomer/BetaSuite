#!/usr/bin/env python3
"""Refresh SECURITY.md from published GitHub Releases and open a review PR."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from supported_versions import update_policy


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


def main() -> int:
    repository = os.environ["GITHUB_REPOSITORY"]
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    token = os.environ["GITHUB_TOKEN"]
    default_branch = os.environ["DEFAULT_BRANCH"]
    event_name = os.environ["GITHUB_EVENT_NAME"]
    ref = os.environ["GITHUB_REF"]
    validate_event(event_name, ref, default_branch, os.environ.get("RELEASE_ACTION", ""))

    releases = fetch_releases(api_url, repository, token)
    base_policy = Path("SECURITY.md").read_text(encoding="utf-8")
    updated = update_policy(base_policy, releases)

    git("fetch", "origin", f"refs/heads/{default_branch}:refs/remotes/origin/{default_branch}")
    branch_ref = f"refs/heads/{BRANCH}"
    branch_exists = git("ls-remote", "--exit-code", "--heads", "origin", branch_ref, check=False).returncode == 0
    if branch_exists:
        git("fetch", "origin", f"{branch_ref}:refs/remotes/origin/{BRANCH}")
        git("checkout", "-B", BRANCH, f"origin/{BRANCH}")
        merged = git("merge", "--no-edit", f"origin/{default_branch}", check=False)
        if merged.returncode:
            git("merge", "--abort", check=False)
            raise RuntimeError("automation branch could not merge the latest default branch cleanly")
    else:
        git("checkout", "-b", BRANCH, f"origin/{default_branch}")

    policy_path = Path("SECURITY.md")
    current = policy_path.read_text(encoding="utf-8")
    updated = update_policy(current, releases)
    if current == updated:
        pending_diff = git("diff", f"origin/{default_branch}", "--", "SECURITY.md").stdout
        if not pending_diff:
            Path(os.environ["PATCH_PATH"]).write_text("", encoding="utf-8")
            write_summary("No supported-version table change is needed. No commit or pull request was created.")
            return 0
        Path(os.environ["PATCH_PATH"]).write_text(pending_diff, encoding="utf-8")
        Path(os.environ["POLICY_OUTPUT_PATH"]).write_text(current, encoding="utf-8")
        message = submit_with_fallback(
            lambda: None,
            lambda: publish_review_pr(api_url, repository, default_branch, token),
            Path(os.environ["PATCH_PATH"]),
            Path(os.environ["POLICY_OUTPUT_PATH"]),
        )
        write_summary(message)
        return 0

    policy_path.write_text(updated, encoding="utf-8")
    git("add", "--", "SECURITY.md")
    git("-c", "user.name=Policy refresh automation", "-c", "user.email=noreply@github.com",
        "commit", "-m", "Refresh supported versions in security policy")
    patch_path = Path(os.environ["PATCH_PATH"])
    policy_output_path = Path(os.environ["POLICY_OUTPUT_PATH"])
    patch_path.write_text(git("diff", f"origin/{default_branch}", "--", "SECURITY.md").stdout, encoding="utf-8")
    policy_output_path.write_text(updated, encoding="utf-8")

    message = submit_with_fallback(
        lambda: git("push", "origin", f"HEAD:{branch_ref.removeprefix('refs/heads/')}") or None,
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
