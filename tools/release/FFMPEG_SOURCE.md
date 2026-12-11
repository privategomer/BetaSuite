# Bundled FFmpeg source audit

## Active installer and CI pins

Native Linux x86-64 packages and Linux CI use the [BetaSuite rebuild](https://github.com/privategomer/BetaSuite/releases/download/ffmpeg-8.0.1-betasuite-1/ffmpeg-8.0.1-linux-x64-betasuite-1.tar.xz). The [rebuild guide](FFMPEG_LINUX_REBUILD.md) records the pinned generation and build inputs, including the Implib.so revision. Windows x64 retains the historical FFmpeg-Builds binary.

| App package | Matching source | Source ZIP SHA-256 |
| --- | --- | --- |
| Ubuntu/Kubuntu amd64 DEB and Fedora x86_64 RPM | [Linux x86-64 corresponding source](https://github.com/privategomer/BetaSuite/releases/download/ffmpeg-8.0.1-betasuite-1/ffmpeg-8.0.1-linux-x64-betasuite-1-source.zip) | `0655faae967d39c4a25ef4da6dd59eef3d9cd11d930ea6bd6c3f8d4801a9bab3` |
| Windows x64 NSIS | [Windows x64 corresponding source](https://github.com/privategomer/BetaSuite/releases/download/ffmpeg-8.0.1-betasuite-1/ffmpeg-8.0.1-windows-x64-corresponding-source.zip) | `66b0481c973cac0e2dc18befdd66e400a65cbc659249e0e3eb4253db219e954b` |

The [review record](ffmpeg-source-review.json) binds each source ZIP to its binary archive SHA-256. The CI fetcher refreshes legacy `version.txt` stamps once, then reuses the installation when the recorded version, platform and archive SHA-256 match the pin.

## Historical FFmpeg-Builds audit

The pin packages separate FFmpeg and ffprobe executables with GPLv3 text. The exact FFmpeg source revision is `27b8d1a017de62b51c0f3a039327b5cc2d7ea13f`. The upstream recipe revision is `c482a075076c29edf6dd9c5a7c9d3113d0babed6`. The checked FFmpeg source archive SHA-256 is `87a695bc61e16f4aa8437c2ab6c0bbe1ca572ceccec4a2e86013e36f49899b1e`. The checked recipe archive SHA-256 is `11bede33d19409e80d042c140cba430f8b7e967a9a795f0f8dcf630d29d9df4a`. Upstream used mutable base images and cached layers, disabled OCI provenance and pruned untagged images. The historical run's artifact API returned no downloadable artifacts. The current registry's latest images do not establish historical input identity.

| Input | Windows x64 | Linux x86-64 |
| --- | --- | --- |
| Binary archive SHA-256 | `e1f9fc491ef1969e666cfe36ec1d6c02b53baf49df800d5256eda10c942b1251` | `26d2ecd0cefba99f9d1ea92252a3a4f743a58df4c1c3cf9f8bbaaa40b1fca5b0` |
| Extracted ffmpeg SHA-256 | `6d1169549f6a67de04dfc1d1868b514d594e365a1104fd384cbe851ded7108f8` | `68e8029938caeda052e9c5ecdd13e5dbe0cd424e90c6a1b3efe1bf79a40e9d51` |
| Recipe variant | `win64/gpl/8.0` | `linux64/gpl/8.0` |
| Generated configure flags present in binary | 81 | 80 |
| Generated stages | 92 | 112 |
| Rust runtime revision | `254b59607d4417e9dffbc307138ae5c86280fe4c` | `d222ddc4d90743dfc1e53b610be8fc9d95893d2c` |
| Official rust-src SHA-256 | `0e7b9acd5debfeffef3741dc8f6edf137d70426a0027d6b190cc8cfb0a1ac23c` | `a5fcd97389d4fcec236cf4156a2713f5cf4041128b572a8ffaa1af73c902cd8b` |

The exact Rust repository snapshots were also checked. Windows SHA-256 is `8bec14ed0ac21dc68cc397ba7ec757d44a54e87c6806c9ce76e079c2ddb8abde`; Linux SHA-256 is `8916370a1e670d1a288e6040727f909a5cb8887594552e039d7670d1cf59d8f5`.

Both binaries identify GCC 15.2.0 and crosstool-NG `403899e544855d5afc1856a1b87ae5b4a50bf761`. Windows PE imports are Windows system libraries, so the non-system dependencies linked into the executable still need source coverage. Preserve the exact MinGW runtime inputs, including v13.0.0 used by crosstool and the separate MinGW dependency stage at `3fedac28018c447ccdd9519c9d556340dfa1c87e`. The Windows flags include `-lgomp`; include GCC runtime sources and the crosstool patches. Linux crosstool pins include binutils 2.45, GCC 15.2.0, glibc 2.28 and Linux 4.18.20. All four archive hashes match the pinned crosstool declarations.

The source collections contain all 68 exact GitHub stage snapshots plus the GitLab, VideoLAN, Gitiles, Bitbucket, Savannah and SourceForge Git inputs, LAME SVN 6531, Xvid SVN 2202, the exact libiconv GNUlib input, 21 initialized stage Gitlinks and six nested Gitlinks. The recipe initializes only highway in the JPEG XL stage. The 270 rav1e registry source archives match the pinned lock, including all 12 crate versions visible in the binaries. The five plausible historical `cc` versions produced identical archives on representative ELF and COFF inputs. In this recipe those build scripts use `cc` to archive already assembled NASM objects. The exact historical tool resolution remains unknown.

Linux links generated Implib.so wrappers from an unpinned cached clone in the base image. The plausible source range `ecf7bb51a92a0fb16834c5b698570ab25f9f1d21` through `ae294daac027700835e1fc17e675b4a21bf7d76d` has matching templates and generated identical C and assembly on representative copies of the 11 libraries named in the shipped binary. The exact generator inputs and generated files from the historical build remain unproven. Windows doesn't use this generator and can clear its own gate once its collection is complete.

The historical Linux wrapper input uncertainty led to the controlled Linux rebuild described above. The Windows source bundle includes the build recipe and reviewed dependency inputs for the unchanged Windows binary. Matching archive inputs, scripts and preferred source can establish corresponding source without establishing a byte-identical historical build.

[Exact upstream recipe](https://github.com/FFmpeg-Builds/FFmpeg-Builds/tree/c482a075076c29edf6dd9c5a7c9d3113d0babed6) · [Exact FFmpeg source](https://github.com/FFmpeg/FFmpeg/tree/27b8d1a017de62b51c0f3a039327b5cc2d7ea13f) · [Crosstool revision](https://github.com/crosstool-ng/crosstool-ng/tree/403899e544855d5afc1856a1b87ae5b4a50bf761)
