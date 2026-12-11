FROM ghcr.io/btbn/ffmpeg-builds/base@sha256:61b8aef6878ee3f87b7054e6aea12caaf742e9fe7fc5e3f08c77320bff0b9b1a

COPY crosstool-ng-403899e544855d5afc1856a1b87ae5b4a50bf761.tar.gz /tmp/crosstool-ng.tar.gz
COPY ct-ng-config /tmp/ct-ng-config
COPY Implib.so-ae294daac027700835e1fc17e675b4a21bf7d76d.tar.gz /tmp/implib.tar.gz
COPY crosstool-sources/ /opt/crosstool-sources/

RUN printf '%s  %s\n' \
      '6925dd60f62ab111c4e82214d1487c3b12d988791cbf4f97cd6de02538ffc88c' /tmp/crosstool-ng.tar.gz \
      '51b98a5031d051ce7627de8174b030f95d2c7d7961cba38317994c91ea38ff0b' /tmp/ct-ng-config \
      '5daeeb662bf5b56b8a35ab581236567480d8e284cf3193c1f9a5a9f037cfe5f9' /tmp/implib.tar.gz | sha256sum -c - && \
    mkdir /tmp/ct-ng && \
    tar xzf /tmp/crosstool-ng.tar.gz -C /tmp/ct-ng --strip-components=1 && \
    cd /tmp/ct-ng && \
    ./bootstrap && \
    ./configure --enable-local && \
    make -j2 && \
    cp /tmp/ct-ng-config .config && \
    sed -i 's|^CT_LOCAL_TARBALLS_DIR=.*|CT_LOCAL_TARBALLS_DIR="/opt/crosstool-sources"|' .config && \
    sed -i 's|^# CT_SAVE_TARBALLS is not set|CT_SAVE_TARBALLS=y|' .config && \
    sed -i 's|^CT_PARALLEL_JOBS=0|CT_PARALLEL_JOBS=2|' .config && \
    grep -Fx 'CT_PARALLEL_JOBS=2' .config && \
    cp .config /opt/crosstool-sources/ct-ng-effective-config && \
    cd /opt/crosstool-sources && sha256sum -c SHA256SUMS && \
    cd /tmp/ct-ng && \
    mkdir -p /opt/crosstool-sources && \
    rm -rf /opt/ct-ng && \
    ./ct-ng build

ENV PATH="/opt/ct-ng/bin:${PATH}"

RUN rm -rf /opt/implib && \
    mkdir /opt/implib && \
    tar xzf /tmp/implib.tar.gz -C /opt/implib --strip-components=1 && \
    test -f /opt/implib/implib-gen.py && \
    mkdir -p /opt/rustup/tmp && \
    rustup toolchain install nightly-2026-01-24 --profile minimal --component rust-src --target x86_64-unknown-linux-gnu --no-self-update && \
    rustup default nightly-2026-01-24 && \
    rustc --version --verbose | grep -F 'commit-hash: d222ddc4d90743dfc1e53b610be8fc9d95893d2c' && \
    cargo cinstall --version | grep -F 'cargo-c 0.10.26+cargo-0.100.0' && \
    x86_64-ffbuild-linux-gnu-gcc --version | grep -F '15.2.0' && \
    x86_64-ffbuild-linux-gnu-gcc -v 2>&1 | grep -F 'crosstool-NG 1.28.0.1_403899e'
