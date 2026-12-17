#!/usr/bin/env bash
# Run inside a disposable build or install container.
set -euo pipefail

build() {
    case "$1" in
        deb)
            apt-get update -qq
            DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
                build-essential ca-certificates curl git python3 pkg-config xz-utils \
                libwebkit2gtk-4.1-dev libgtk-3-dev librsvg2-dev libxdo-dev libssl-dev \
                libayatana-appindicator3-dev
            ;;
        rpm)
            dnf -y install gcc gcc-c++ make ca-certificates curl git python3 pkgconf-pkg-config xz \
                webkit2gtk4.1-devel gtk3-devel librsvg2-devel libxdo-devel openssl-devel \
                libayatana-appindicator-gtk3-devel
            ;;
    esac
    mkdir /src
    cp -a --no-preserve=ownership /checkout/. /src/
    cd /src
    # The runner supplies Node and the rustup launcher. The toolchain and
    # packages live inside the build container.
    export PATH="/node/bin:$HOME/.cargo/bin:$PATH"
    mkdir -p "$HOME/.cargo/bin"
    cp /rustup "$HOME/.cargo/bin/rustup"
    for tool in cargo rustc rustdoc; do
        ln -s rustup "$HOME/.cargo/bin/$tool"
    done
    (cd ui/src-tauri && rustup toolchain install)
    npm --prefix ui ci
    CARGO_TARGET_DIR=/tmp/installer-target python3 tools/release/native_packages.py --bundle "$1"
    local packages=(/tmp/installer-target/x86_64-unknown-linux-gnu/release/bundle/"$1"/*."$1")
    test "${#packages[@]}" -eq 1
    local archive_name
    archive_name="$(python3 - <<'PY'
from tools.lib.ffmpeg_pin import load_pin

print(load_pin()['builds']['linux64']['url'].rsplit('/', 1)[-1])
PY
    )"
    python3 tools/release/release_artifacts.py stage "$1" "${packages[0]}" /transfer/release \
        --ffmpeg-archive "build/native-packages/downloads/$archive_name"
    # The host runner writes the source record after smoke.
    chown --reference=/transfer /transfer/release
    cp VERSION tools/release/installer_smoke.py tools/release/upgrade/native_fixture.py /transfer/
    # Reuse the release build's dependency cache and keep the actual release
    # package as the upgrade target.
    mkdir /transfer/previous
    rm -- "${packages[0]}"
    printf '%s\n' 0.0.1 > VERSION
    CARGO_TARGET_DIR=/tmp/installer-target python3 tools/release/native_packages.py --bundle "$1"
    cp /tmp/installer-target/x86_64-unknown-linux-gnu/release/bundle/"$1"/*."$1" /transfer/previous/
}

smoke() {
    local packages=(/transfer/release/*."$1")
    test "${#packages[@]}" -eq 1
    (cd /transfer/release && sha256sum --check SHA256SUMS && cat SHA256SUMS)
    local package="${packages[0]}"
    local version
    version="$(cat /transfer/VERSION)"
    echo "packaging: install $1 and resolve its dependencies from the target repositories"
    case "$1" in
        deb)
            test "$(dpkg --print-architecture)" = amd64
            test "$(dpkg-deb -f "$package" Architecture)" = amd64
            test "$(dpkg-deb -f "$package" Version)" = "$version"
            dpkg-deb -f "$package" Package Version Architecture Depends
            apt-get update -qq
            DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$package"
            dpkg-query -W -f='${Package} ${Version}\n' betasuite gstreamer1.0-libav
            DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
                ca-certificates xvfb xauth dbus-daemon at-spi2-core gir1.2-atspi-2.0 python3-gi fonts-dejavu-core
            ;;
        rpm)
            test "$(uname -m)" = x86_64
            test "$(rpm -qp --qf '%{ARCH}' "$package")" = x86_64
            test "$(rpm -qp --qf '%{VERSION}' "$package")" = "$version"
            rpm -qp --qf '%{NAME} %{VERSION}-%{RELEASE}.%{ARCH}\n' "$package"
            rpm -qpR "$package"
            dnf repolist
            dnf -y install "$package"
            rpm -q betasuite gstreamer1-plugin-openh264 openh264
            rpm -q --whatprovides 'gstreamer1(decoder-video/x-h264)()(64bit)'
            dnf -y install ca-certificates xorg-x11-server-Xvfb xorg-x11-xauth dbus-daemon \
                at-spi2-core python3-gobject-base gobject-introspection dejavu-sans-fonts shadow-utils
            ;;
    esac
    test -f /usr/share/applications/betasuite.desktop
    useradd --create-home installer-smoke
    cd /tmp
    runuser -u installer-smoke -- dbus-run-session -- xvfb-run -a \
        --server-args='-screen 0 1600x1000x24 -nolisten tcp' \
        /usr/bin/python3 /transfer/installer_smoke.py /usr/bin/betasuite /usr/lib/betasuite/engine "$version" --upgrade-kind "$1"
    upgrade "$1" "$package" "$version"
    uninstall_fixture "$1" "$package"
}

upgrade() {
    local kind=$1 target=$2 version=$3
    local previous=(/transfer/previous/*."$kind")
    local engine=/usr/lib/betasuite/engine bundle checksum
    test "${#previous[@]}" -eq 1
    case "$kind" in
        deb) dpkg -P betasuite; dpkg -i "${previous[0]}" ;;
        rpm) rpm -e betasuite; rpm -i "${previous[0]}" ;;
    esac
    runuser -u installer-smoke -- /usr/bin/python3 /transfer/native_fixture.py seed "$engine"
    checksum=$(sha256sum "${previous[0]}")
    runuser -u installer-smoke -- /usr/bin/python3 -I "$engine/upgrade.pyz" \
        stage "$kind" --artifact "${previous[0]}" --sha256 "${checksum%% *}"
    test "$(runuser -u installer-smoke -- /usr/bin/python3 -I "$engine/uninstall.pyz" stage "$kind")" = remove
    case "$kind" in
        deb) dpkg -i "$target" ;;
        rpm) rpm -U "$target" ;;
    esac
    test "$(cat "$engine/VERSION")" = "$version"
    test "$(runuser -u installer-smoke -- /usr/bin/python3 -I "$engine/uninstall.pyz" status "$kind")" = keep
    echo "uninstall: $kind upgrade retained app data and invalidated the earlier choice"
    bundle=$(runuser -u installer-smoke -- /usr/bin/python3 /transfer/native_fixture.py installed "$engine")
    runuser -u installer-smoke -- /usr/bin/python3 /transfer/native_fixture.py damage "$engine"
    if runuser -u installer-smoke -- /usr/bin/python3 -I "$bundle/helper" restore "$kind"; then
        echo 'Recovery completed before the old package was restored' >&2
        exit 1
    fi
    case "$kind" in
        deb) dpkg -i "$bundle/previous.deb" ;;
        rpm) rpm -U --oldpackage "$bundle/previous.rpm" ;;
    esac
    test "$(cat "$engine/VERSION")" = 0.0.1
    runuser -u installer-smoke -- /usr/bin/python3 -I "$bundle/helper" restore "$kind"
    runuser -u installer-smoke -- /usr/bin/python3 -I "$bundle/helper" restore "$kind"
    runuser -u installer-smoke -- /usr/bin/python3 /transfer/native_fixture.py restored "$engine"
}

uninstall_fixture() {
    local kind=$1 target=$2
    local owner=uninstall-smoke peer=uninstall-peer
    local helper=/usr/lib/betasuite/engine/uninstall.pyz
    local root=/home/$owner other=/home/$peer
    useradd --create-home "$owner"
    useradd --create-home "$peer"
    for account in "$owner" "$peer"; do
        runuser -u "$account" -- /bin/sh -c '
            umask 077
            cd "$HOME"
            mkdir -p .config/betasuite .local/share/betasuite/data .local/share/betasuite/library \
                .local/state/betasuite/logs relocated/thumbnails legacy/resources legacy/output \
                .local/share/org.betasuite.desktop/WebKitCache
            runtime=.local/share/betasuite/data/runtime
            mkdir -p "$runtime/python/bin" "$runtime/venv/bin"
            touch "$runtime/python/bin/python"
            ln -s ../../python/bin/python "$runtime/venv/bin/python"
            printf "cache_dir = %s\n" "\"$HOME/relocated\"" > .config/betasuite/betaconfig_local.py
            touch .local/share/betasuite/data/catalog.sqlite .local/share/betasuite/library/source.mp4 \
                .local/share/betasuite/library/result.mp4 .local/state/betasuite/logs/ui.log \
                relocated/thumbnails/0123456789abcdef.png relocated/thumbnails/photo.png \
                relocated/unowned legacy/output/result.mp4 \
                .local/share/org.betasuite.desktop/WebKitCache/salt .local/share/org.betasuite.desktop/keep
        '
    done
    case "$kind" in
        deb) apt-get -y remove betasuite; apt-get -y install "$target" ;;
        rpm) dnf -y remove betasuite; dnf -y install "$target" ;;
    esac
    test -f "$root/.local/share/betasuite/data/catalog.sqlite"
    test -f "$root/relocated/thumbnails/0123456789abcdef.png"
    echo "uninstall: $kind default removal retained app data"
    test "$(runuser -u "$owner" -- /usr/bin/python3 -I "$helper" stage "$kind")" = remove
    test "$(runuser -u "$owner" -- /usr/bin/python3 -I "$helper" keep "$kind")" = keep
    test "$(runuser -u "$owner" -- /usr/bin/python3 -I "$helper" status "$kind")" = keep
    test "$(runuser -u "$owner" -- /usr/bin/python3 -I "$helper" stage "$kind")" = remove
    case "$kind" in
        deb) apt-get -y remove betasuite ;;
        rpm) dnf -y remove betasuite ;;
    esac
    test ! -f "$helper"
    test ! -f "$root/.config/betasuite/betaconfig_local.py"
    test ! -f "$root/.local/share/betasuite/data/catalog.sqlite"
    test ! -d "$root/.local/share/betasuite/data/runtime"
    test ! -f "$root/.local/state/betasuite/logs/ui.log"
    test ! -f "$root/.local/share/org.betasuite.desktop/WebKitCache/salt"
    test ! -f "$root/relocated/thumbnails/0123456789abcdef.png"
    for path in .local/share/betasuite/library/source.mp4 .local/share/betasuite/library/result.mp4 \
                relocated/thumbnails/photo.png relocated/unowned legacy/output/result.mp4 \
                .local/share/org.betasuite.desktop/keep; do
        test -f "$root/$path"
    done
    test -f "$other/.local/share/betasuite/data/catalog.sqlite"
    test -f "$other/relocated/thumbnails/0123456789abcdef.png"
    test ! -e "$root/.local/state/betasuite-uninstall/transaction.json"
    cat "$root/.local/state/betasuite-uninstall/removal.log"
    echo "uninstall: $kind removed the selected account's app data and retained media, relocated sentinels and peer data"
}

case "${1:-}:${2:-}" in
    build:deb|build:rpm) build "$2" ;;
    smoke:deb|smoke:rpm) smoke "$2" ;;
    *) echo "usage: $0 {build|smoke} {deb|rpm}" >&2; exit 2 ;;
esac
