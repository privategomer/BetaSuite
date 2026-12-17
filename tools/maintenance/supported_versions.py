"""Render the generated supported-versions table in SECURITY.md."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence


START = "<!-- supported-versions:start -->"
END = "<!-- supported-versions:end -->"
APP_ASSET_PREFIX = "BetaSuite-"
ASSET_SUFFIXES = (
    "-windows-x86_64-nsis.exe",
    "-linux-x86_64-deb.deb",
    "-linux-x86_64-rpm.rpm",
)
VERSION_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
SHA256 = re.compile(r"sha256:[0-9a-f]{64}\Z")
# Set only in a reviewed change after the protected backport path is tested.
BACKPORT_PATH_TESTED_FOR_MAJOR: int | None = None


def _is_app_release(release: Mapping[str, object]) -> tuple[int, int, int] | None:
    """Return a verified app version, ignoring non-app and non-stable releases."""
    if not isinstance(release, Mapping):
        raise ValueError("release inventory entries must be objects")
    if not isinstance(release.get("draft"), bool) or not isinstance(release.get("prerelease"), bool):
        raise ValueError("release inventory entries require boolean draft and prerelease fields")
    if release["draft"] or release["prerelease"]:
        return None

    tag = release.get("tag_name")
    if not isinstance(tag, str):
        raise ValueError("published release is missing a string tag_name")
    match = VERSION_TAG.fullmatch(tag)
    if not match:
        return None
    version = tuple(int(part) for part in match.groups())
    if version == (0, 0, 0) or any(part > 2**64 - 1 for part in version):
        raise ValueError(f"release {tag} is outside the app release metadata contract")

    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError(f"release {tag} is missing its assets list")
    if any(not isinstance(item, Mapping) for item in assets):
        raise ValueError(f"release {tag} contains an invalid asset entry")
    asset_names = [item.get("name") for item in assets]
    if any(not isinstance(name, str) for name in asset_names):
        raise ValueError(f"release {tag} contains an asset without a string name")
    if len(asset_names) != len(set(asset_names)):
        raise ValueError(f"release {tag} contains duplicate asset names")
    expected = {f"{APP_ASSET_PREFIX}{version[0]}.{version[1]}.{version[2]}{suffix}" for suffix in ASSET_SUFFIXES}
    names = set(asset_names)
    looks_like_app_release = any(
        isinstance(name, str) and name.startswith(APP_ASSET_PREFIX) for name in asset_names
    )
    if not names.intersection(expected):
        if looks_like_app_release:
            raise ValueError(f"release {tag} has BetaSuite assets that do not match the app asset contract")
        return None
    if not expected.issubset(names):
        missing = ", ".join(sorted(expected - names))
        raise ValueError(f"release {tag} is missing required app assets: {missing}")
    # prepare_publication appends these optional records to the full installer name.
    companions = {
        package + suffix
        for package in expected
        for suffix in (".provenance.json", ".ffmpeg-source.json")
    }
    aliases = {name for name in names - expected - companions if name.startswith(APP_ASSET_PREFIX)}
    if aliases:
        raise ValueError(f"release {tag} has unexpected BetaSuite asset aliases: {', '.join(sorted(aliases))}")

    by_name = {item.get("name"): item for item in assets if isinstance(item, Mapping)}
    for name in sorted(expected):
        asset = by_name[name]
        size = asset.get("size")
        digest = asset.get("digest")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError(f"release {tag} app asset {name} has an invalid size")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError(f"release {tag} app asset {name} has an invalid SHA-256 digest")
    return version


def latest_app_release(releases: Sequence[Mapping[str, object]]) -> tuple[int, int, int] | None:
    """Select the numerically latest complete published BetaSuite app release."""
    versions = [version for release in releases if (version := _is_app_release(release)) is not None]
    return max(versions) if versions else None


def render_table(
    releases: Sequence[Mapping[str, object]],
    *,
    backport_tested_for_major: int | None = BACKPORT_PATH_TESTED_FOR_MAJOR,
) -> str:
    """Render policy rows without changing reporting or other static text."""
    version = latest_app_release(releases)
    rows = [START, "", "| Version | Support status |", "| ------- | ------------- |"]
    if version is not None and version[0] < 2:
        rows.extend([
            "| Stable BetaSuite app releases | None supported before 2.0 GA |",
            "| 1.x | Unsupported before 2.0 GA; archival afterward |",
            "| Prerelease builds and dependency releases | Unsupported as app releases |",
        ])
    elif version is None:
        rows.extend([
            "| Stable BetaSuite app releases | None published |",
            "| 1.x | Archival and unsupported after 2.0 GA |",
            "| Prerelease builds and dependency releases | Unsupported as app releases |",
        ])
    else:
        major, minor, patch = version
        rows.append(f"| {major}.{minor}.x (latest stable: {major}.{minor}.{patch}) | Supported |")
        rows.append(f"| Other {major}.x minor lines | Unsupported |")
        if major >= 3:
            prior_major = major - 1
            if backport_tested_for_major == major:
                prior_versions = [
                    candidate for release in releases
                    if (candidate := _is_app_release(release)) is not None and candidate[0] == prior_major
                ]
                if prior_versions:
                    prior = max(prior_versions)
                    rows.append(f"| {prior_major}.{prior[1]}.x (latest stable: {prior[1]}.{prior[2]}) | Security fixes only |")
                else:
                    rows.append(f"| {prior_major}.x | No published app release |")
            else:
                rows.append(f"| {prior_major}.x | Unsupported until the protected backport path is tested |")
        if major >= 2:
            rows.append("| 1.x | Archival and unsupported |")
        rows.append("| Prerelease builds and dependency releases | Unsupported as app releases |")
    rows.extend(["", END])
    return "\n".join(rows)


def update_policy(policy: str, releases: Sequence[Mapping[str, object]]) -> str:
    """Replace exactly one marked table and keep all policy prose byte-for-byte."""
    if policy.count(START) != 1 or policy.count(END) != 1:
        raise ValueError("SECURITY.md must contain exactly one supported-versions start and end marker")
    start = policy.index(START)
    end = policy.index(END)
    if end < start:
        raise ValueError("SECURITY.md supported-versions markers are reversed")
    end += len(END)
    replacement = render_table(releases)
    return policy[:start] + replacement + policy[end:]
