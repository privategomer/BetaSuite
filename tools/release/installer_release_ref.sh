#!/usr/bin/env bash
# Decide which exact refs may stage tested native artifacts.
set -euo pipefail

if [[ "${PROTECTED:-}" != true ]]; then
    echo "Ref ${GITHUB_REF:-unknown} is not protected; artifact export is blocked" >&2
    exit 1
fi
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"

case "$GITHUB_EVENT_NAME:${GITHUB_REF_TYPE}" in
    push:tag)
        version="$(cat VERSION)"
        [[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]
        test "$version" != 0.0.0
        test "$GITHUB_REF" = "refs/tags/v$version"
        git merge-base --is-ancestor "$GITHUB_SHA" "refs/remotes/origin/$DEFAULT_BRANCH"
        mode=release
        ;;
    workflow_dispatch:branch)
        test "$GITHUB_REF" = "refs/heads/$DEFAULT_BRANCH"
        mode=release
        ;;
    push:branch)
        [[ "$GITHUB_REF" == refs/heads/worktree-m16b-installer-release ||
           "$GITHUB_REF" == refs/heads/worktree-mr-release-review ]]
        mode=candidate
        ;;
    *)
        echo "Event $GITHUB_EVENT_NAME on $GITHUB_REF cannot export installer artifacts" >&2
        exit 1
        ;;
esac
echo "Trusted artifact staging mode: $mode"
echo "mode=$mode" >> "$GITHUB_OUTPUT"
