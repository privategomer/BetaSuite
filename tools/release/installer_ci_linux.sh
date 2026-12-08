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
    cp "${packages[0]}" /transfer/
    cp VERSION tools/release/installer_smoke.py /transfer/
    (cd /transfer && sha256sum -- *."$1" > SHA256SUMS)
}

smoke() {
    local packages=(/transfer/*."$1")
    test "${#packages[@]}" -eq 1
    (cd /transfer && sha256sum --check SHA256SUMS && cat SHA256SUMS)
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
            rpm -q betasuite
            rpm -q --whatprovides 'gstreamer1(decoder-video/x-h264)()(64bit)'
            dnf -y install ca-certificates xorg-x11-server-Xvfb xorg-x11-xauth dbus-daemon \
                at-spi2-core python3-gobject-base dejavu-sans-fonts shadow-utils
            ;;
    esac
    test -f /usr/share/applications/betasuite.desktop
    useradd --create-home installer-smoke
    cd /tmp
    # Xvfb has no real DRM device to share WebKit video buffers with.
    export WEBKIT_DISABLE_DMABUF_RENDERER=1
    runuser -u installer-smoke -- dbus-run-session -- xvfb-run -a \
        --server-args='-screen 0 1600x1000x24 -nolisten tcp' \
        /usr/bin/python3 /transfer/installer_smoke.py /usr/bin/betasuite /usr/lib/betasuite/engine "$version"
}

case "${1:-}:${2:-}" in
    build:deb|build:rpm) build "$2" ;;
    smoke:deb|smoke:rpm) smoke "$2" ;;
    *) echo "usage: $0 {build|smoke} {deb|rpm}" >&2; exit 2 ;;
esac
