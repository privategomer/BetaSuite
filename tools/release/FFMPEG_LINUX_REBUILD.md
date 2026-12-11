# Rebuilding the Linux FFmpeg archive

The Linux candidate is built for `linux64/gpl/8.0`. Keep its target, configure feature set and Windows pin unchanged. The source revisions, archive hashes, base image digests, toolchain settings, local script adjustments and candidate output name are recorded in [ffmpeg-linux-rebuild-pins.json](ffmpeg-linux-rebuild-pins.json).

## Prepare the build

Start with the Linux corresponding-source collection and verify it against the binary archive digest in the pin file:

```sh
python3 tools/release/release_artifacts.py source-verify linux-source.zip \
  --binary-sha256 BINARY_ARCHIVE_SHA256
```

Materialize the pinned source archives in the recipe and crosstool contexts. Verify the base image, crosstool configuration, Implib.so source, Rust toolchain and local source archives against the pins before building. Use `ffmpeg-linux-rebuild-base.Dockerfile` to build the crosstool image and `ffmpeg-linux-rebuild-env.Dockerfile` to add the verified cross tools and environment. The base image is referenced by its immutable registry digest.

Generate the Podman dependency Dockerfile from the pinned Linux recipe and the environment image digest:

```sh
python3 tools/release/ffmpeg_linux_rebuild.py dockerfile \
  recipe-run/Linux.Dockerfile recipe-run/Dockerfile.podman \
  --builder-image localhost/betasuite-linux64-env@sha256:ENVIRONMENT_IMAGE_DIGEST
```

Apply the recorded adjustments to the generated sources before generating the Dockerfile:

- Run `pin-libiconv-automake` on `scripts.d/20-libiconv.sh`
- Run `pin-rav1e-cargo` on `scripts.d/50-rav1e.sh`, then build the Cargo directory source with `vendor-rust` and the pinned lockfile
- Run `pin-cmake-policy` on `util/run_stage.sh`
- Run `pin-libmp3lame-autoreconf` on the LAME stage script
- Run `pin-freetype-archive-mode` on both FreeType stage scripts and provide the DLG archive at the pinned cache path

Populate the recipe's source cache, then verify every Dockerfile file and directory mount:

```sh
python3 tools/release/ffmpeg_linux_rebuild.py verify-mounts \
  recipe-run/Dockerfile.podman --context recipe-run \
  --output stage-mount-inputs.sha256
```

Build the dependency image with networking disabled and `--no-cache`. Retain the complete build log, the mount hash manifest, image ID and manifest digest, and periodic free-space samples.

## Build and verify FFmpeg

Generate the build script from the pinned recipe template and invoke it with the existing target and add-in:

```sh
python3 tools/release/ffmpeg_linux_rebuild.py pin-build-script \
  recipe-run/build.sh.pinned recipe-run/build.pinned.sh
BETASUITE_PODMAN_GRAPHROOT=build/linux-ffmpeg-rebuild/storage \
BETASUITE_PODMAN_RUNROOT=/absolute/path/to/podman-runroot \
PATH="/path/to/repository/tools/release:$PATH" \
  bash recipe-run/build.pinned.sh linux64 gpl 8.0
```

The generated script uses the exact dependency image digest and the source archive hash. The Podman compatibility command forces `--network=none`. Keep the archive filename from the pin file distinct from the historical upstream archive name.

Compare `ffmpeg -version`, `ffprobe -version`, enabled encoders, enabled decoders and hardware acceleration methods with the recorded current Linux pin. Run the behavior pins, representative render and playback checks, and both CLI render goldens. Use the golden test's local comparison mode outside the recorded CI environment; its strict environment check also requires the recorded Python package versions.

Create the source inventory from the exact source archives and bind it to the new binary archive SHA-256. Pack and verify it with `release_artifacts.py source-pack` and `source-verify`. A matching source digest does not by itself establish source completeness or output parity, so retain the capability and rendering results alongside the source inventory.
