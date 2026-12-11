import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools' / 'release'))

import ffmpeg_linux_rebuild as rebuild  # noqa: E402


class TestDockerfilePinning(unittest.TestCase):

    def test_podman_compatibility_shim_forces_offline_digest_run(self):
        shim = REPO / 'tools/release/ffmpeg-linux-rebuild-docker'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            (root / 'build' / 'graph').mkdir(parents=True)
            record = root / 'podman-args.txt'
            docker_link = bin_dir / 'docker'
            docker_link.symlink_to(shim)
            fake_podman = bin_dir / 'podman'
            fake_podman.write_text(
                '#!/usr/bin/env bash\n'
                'printf "%s\\n" "$*" >> "$PODMAN_RECORD"\n'
                'for arg in "$@"; do if [[ $arg == info ]]; then printf true; fi; done\n',
                encoding='utf-8',
            )
            fake_podman.chmod(0o755)
            env = os.environ.copy()
            env.update({
                'PATH': f'{bin_dir}:{env["PATH"]}',
                'BETASUITE_PODMAN_GRAPHROOT': 'build/graph',
                'BETASUITE_PODMAN_RUNROOT': str(root / 'run'),
                'PODMAN_RECORD': str(record),
            })
            info = subprocess.run([str(docker_link), 'info', '-f', 'ignored'], env=env,
                                  text=True, capture_output=True, check=True)
            self.assertEqual(info.stdout, 'rootless\n')
            subprocess.run([str(docker_link), 'run', '--rm', 'sha256:abc', '/bin/true'],
                           env=env, text=True, capture_output=True, check=True)
            self.assertIn('--network=none', record.read_text(encoding='utf-8'))
            rejected = subprocess.run(
                [str(docker_link), 'run', '--network=host', 'image', '/bin/true'],
                env=env, text=True, capture_output=True,
            )
            self.assertEqual(rejected.returncode, 2)
            self.assertIn('expected offline execution', rejected.stderr)

    def test_libiconv_uses_the_pinned_builder_automake_series(self):
        source = (
            'ffbuild_dockerbuild() {\n'
            '    # No automake 1.18 packaged anywhere yet.\n'
            "    sed -i 's/-1.18/-1.17/' Makefile.devel libcharset/Makefile.devel\n"
            '}\n'
        )
        result = rebuild.pin_libiconv_automake(source)
        self.assertIn('Pinned builder image provides automake 1.18.1.', result)
        self.assertNotIn("s/-1.18/-1.17/", result)
        with self.assertRaisesRegex(ValueError, 'known automake compatibility'):
            rebuild.pin_libiconv_automake(source.replace('-1.17', '-1.16'))

    def test_rav1e_disables_live_registry_update(self):
        source = (
            '    # The pinned version is broken, and upstream does not react\n'
            '    cargo update cc\n'
            '    cargo cinstall -v "${myconf[@]}"\n'
        )
        result = rebuild.pin_rav1e_cargo(source)
        self.assertIn('cp /rav1e-cargo/Cargo.lock ./Cargo.lock', result)
        self.assertIn('export CARGO_NET_OFFLINE=true', result)
        self.assertIn('cargo cinstall -v --locked', result)
        self.assertNotIn('cargo update', result)

    def test_stage_runner_sets_legacy_cmake_policy_minimum(self):
        source = '#!/bin/bash\nset -xe\necho build\n'
        result = rebuild.pin_cmake_policy(source)
        self.assertIn('export CMAKE_POLICY_VERSION_MINIMUM=3.5', result)
        with self.assertRaisesRegex(ValueError, 'shell setup marker'):
            rebuild.pin_cmake_policy(source.replace('set -xe', 'set -e'))

    def test_libmp3lame_forces_autoreconf_for_stale_support_files(self):
        source = '    autoreconf -i\n'
        self.assertEqual(rebuild.pin_libmp3lame_autoreconf(source), '    autoreconf -fi\n')
        with self.assertRaisesRegex(ValueError, 'one autoreconf command'):
            rebuild.pin_libmp3lame_autoreconf(source + source)

    def test_freetype_uses_source_archive_bootstrap_without_submodule_fetch(self):
        source = 'ffbuild_dockerbuild() {\n    ./autogen.sh\n'
        result = rebuild.pin_freetype_archive_mode(source)
        self.assertIn('tar xzf /dlg-source.tar.gz --strip-components=1 -C subprojects/dlg', result)
        self.assertIn('test -f subprojects/dlg/include/dlg/dlg.h', result)
        self.assertIn('    ./autogen.sh\n', result)
        self.assertEqual(rebuild.pin_freetype_archive_mode(result), result)
        second_stage = 'ffbuild_dockerbuild() {\n    ./autogen.sh\n'
        self.assertIn(
            'tar xzf /dlg-source.tar.gz --strip-components=1 -C subprojects/dlg',
            rebuild.pin_freetype_archive_mode(second_stage),
        )
        with self.assertRaisesRegex(ValueError, 'one autogen bootstrap'):
            rebuild.pin_freetype_archive_mode(source + source)

    def test_both_freetype_recipe_stages_receive_the_pinned_dlg_archive(self):
        stage_sources = {
            '25-freetype': 'ffbuild_dockerbuild() {\n    ./autogen.sh\n\n    local myconf=(\n        --without-harfbuzz\n',
            '50-freetype': 'ffbuild_dockerbuild() {\n    ./autogen.sh\n\n    local myconf=(\n        --disable-shared\n',
        }
        for name, source in stage_sources.items():
            with self.subTest(stage=name):
                result = rebuild.pin_freetype_archive_mode(source)
                self.assertIn('tar xzf /dlg-source.tar.gz --strip-components=1 -C subprojects/dlg', result)
                self.assertIn('test -f subprojects/dlg/src/dlg/dlg.c', result)
                self.assertEqual(rebuild.pin_freetype_archive_mode(result), result)

    def test_mutable_base_and_buildkit_mounts_are_rewritten(self):
        source = '''FROM ghcr.io/btbn/ffmpeg-builds/base-linux64:latest AS base-layer
RUN --mount=src=scripts.d/50-test.sh,dst=/stage.sh --mount=src=.cache/downloads/test.tar.xz,dst=/cache.tar.xz --mount=src=patches/aom,dst=/patches run_stage "/stage.sh"
COPY --link --from=base-layer /opt/ffbuild/. /opt/ffbuild
'''
        result = rebuild.dockerfile_for_podman(source, 'localhost/betasuite-ffmpeg-builder:run')
        self.assertIn('FROM localhost/betasuite-ffmpeg-builder:run AS base-layer', result)
        self.assertNotIn('base-linux64:latest', result)
        self.assertIn('COPY scripts.d/50-test.sh /stage.sh', result)
        self.assertIn('COPY .cache/downloads/test.tar.xz /cache.tar.xz', result)
        self.assertIn('COPY patches/aom /patches', result)
        self.assertIn('run_stage \\"/stage.sh\\"; result=$?', result)
        self.assertIn('rm -rf -- /stage.sh /cache.tar.xz /patches', result)
        self.assertIn('COPY --from=base-layer', result)

    def test_rav1e_stage_receives_pinned_vendor_context(self):
        source = '''FROM ghcr.io/btbn/ffmpeg-builds/base-linux64:latest AS base-layer
FROM base-layer AS rav1e
ENV SELF="scripts.d/50-rav1e.sh" STAGENAME="50-rav1e"
RUN --mount=src=scripts.d/50-rav1e.sh,dst=/stage.sh run_stage "/stage.sh"
'''
        result = rebuild.dockerfile_for_podman(source, 'builder@sha256:' + 'a' * 64)
        self.assertIn('COPY rav1e-cargo/ /rav1e-cargo/', result)

    def test_freetype_stage_receives_the_exact_pinned_dlg_archive(self):
        source = '''FROM ghcr.io/btbn/ffmpeg-builds/base-linux64:latest AS base-layer
FROM base-layer AS fonts
ENV SELF="scripts.d/45-fonts/25-freetype.sh" STAGENAME="25-freetype"
RUN --mount=src=scripts.d/45-fonts/25-freetype.sh,dst=/stage.sh --mount=src=.cache/downloads/25-freetype.tar.xz,dst=/cache.tar.xz run_stage /stage.sh
ENV SELF="scripts.d/45-fonts/50-freetype.sh" STAGENAME="50-freetype"
RUN --mount=src=scripts.d/45-fonts/50-freetype.sh,dst=/stage.sh --mount=src=.cache/downloads/50-freetype.tar.xz,dst=/cache.tar.xz run_stage /stage.sh
'''
        result = rebuild.dockerfile_for_podman(source, 'builder@sha256:' + 'a' * 64)
        self.assertIn(
            'COPY .cache/downloads/25-dlg_395ccad2c1e0daae535c4d20bb0a3f2424648e17.tar.gz /dlg-source.tar.gz',
            result,
        )
        self.assertEqual(result.count('COPY .cache/downloads/25-dlg_'), 1)

    def test_unsafe_or_unknown_mounts_fail_loudly(self):
        source = 'FROM ghcr.io/btbn/ffmpeg-builds/base-linux64:latest AS base-layer\n'
        with self.assertRaisesRegex(ValueError, 'unsafe Dockerfile mount'):
            rebuild.dockerfile_for_podman(
                source + 'RUN --mount=src=../outside,dst=/bad cat /bad\n',
                'localhost/betasuite-ffmpeg-builder:run',
            )

    def test_context_ignore_excludes_staged_and_generated_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = rebuild.write_containerignore(temporary)
            self.assertEqual(path.read_text(encoding='utf-8'),
                             'build/\nsource-inputs/\nffbuild/\nartifacts/\n')

    def test_mount_inventory_requires_existing_files_and_hashes_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'scripts.d').mkdir()
            (root / '.cache' / 'downloads').mkdir(parents=True)
            (root / 'patches' / 'aom').mkdir(parents=True)
            (root / 'scripts.d' / 'stage.sh').write_text('stage\n', encoding='utf-8')
            (root / '.cache' / 'downloads' / 'stage.tar.xz').write_bytes(b'archive')
            (root / 'patches' / 'aom' / 'fix.patch').write_bytes(b'patch')
            dockerfile = root / 'Dockerfile'
            dockerfile.write_text(
                'RUN --mount=src=scripts.d/stage.sh,dst=/stage.sh '
                '--mount=src=.cache/downloads/stage.tar.xz,dst=/cache.tar.xz '
                '--mount=src=patches/aom,dst=/patches run_stage\n',
                encoding='utf-8',
            )
            hashes = rebuild.hash_dockerfile_mounts(dockerfile, root)
            self.assertEqual([source for source, _ in hashes], [
                '.cache/downloads/stage.tar.xz', 'patches/aom', 'scripts.d/stage.sh',
            ])
            self.assertEqual(dict(hashes)['patches/aom'], rebuild.sha256_tree(root / 'patches' / 'aom'))
            (root / '.cache' / 'downloads' / 'stage.tar.xz').unlink()
            with self.assertRaisesRegex(FileNotFoundError, 'stage.tar.xz'):
                rebuild.hash_dockerfile_mounts(dockerfile, root)

    def test_build_date_uses_the_pinned_version_suffix(self):
        source = (
            'FFMPEG_REPO="${FFMPEG_REPO:-https://github.com/FFmpeg/FFmpeg.git}"\n'
            'FFMPEG_REPO="${FFMPEG_REPO_OVERRIDE:-$FFMPEG_REPO}"\n'
            'GIT_BRANCH="${GIT_BRANCH:-master}"\n'
            'GIT_BRANCH="${GIT_BRANCH_OVERRIDE:-$GIT_BRANCH}"\n'
            "    git clone --filter=blob:none --branch='$GIT_BRANCH' '$FFMPEG_REPO' ffmpeg\n"
            '    cd ffmpeg\n'
            'mkdir ffbuild\n'
            'configure --extra-version="\\$(date +%Y%m%d)"\n'
        )
        result = rebuild.pin_build_date(source)
        self.assertNotIn('GIT_BRANCH', result)
        self.assertNotIn('FFMPEG_REPO', result)
        self.assertNotIn('git clone', result)
        self.assertIn('tar xzf /ffbuild/ffmpeg-source.tar.gz --strip-components=1 -C ffmpeg', result)
        self.assertIn("'n8.0.1-66-g27b8d1a017' > VERSION", result)
        self.assertIn('cp "source-inputs/ffmpeg-27b8d1a017de-source.tar.gz" ffbuild/ffmpeg-source.tar.gz', result)
        self.assertIn("87a695bc61e16f4aa8437c2ab6c0bbe1ca572ceccec4a2e86013e36f49899b1e", result)
        self.assertEqual(result.count('    cd ffmpeg\n'), 1)
        self.assertIn('configure --extra-version="20260228"', result)

        pinned_date_source = source.replace(
            'configure --extra-version="\\$(date +%Y%m%d)"',
            'configure --extra-version="20260228"',
        )
        pinned_date_result = rebuild.pin_build_date(pinned_date_source)
        self.assertIn('configure --extra-version="20260228"', pinned_date_result)
        self.assertIn('tar xzf /ffbuild/ffmpeg-source.tar.gz', pinned_date_result)

    def test_build_image_uses_immutable_local_digest_and_unique_archive_name(self):
        source = 'source util/vars.sh\nOUTPUT_FNAME="${BUILD_NAME}.tar.xz"\n'
        result = rebuild.pin_build_image(source)
        self.assertIn('IMAGE="localhost/betasuite-linux64-deps@sha256:057d5c70923a7b95f46948c49bbd9c189ea45aeb4e477bd696c5da9b747892f9"', result)
        self.assertIn('OUTPUT_FNAME="ffmpeg-8.0.1-linux-x64-betasuite-1.tar.xz"', result)
        self.assertNotIn('mutable:latest', result)
        self.assertEqual(rebuild.pin_build_image(result), result)
        with self.assertRaisesRegex(ValueError, 'source util/vars.sh'):
            rebuild.pin_build_image('IMAGE="mutable:latest"\n')
        with self.assertRaisesRegex(ValueError, 'misplaced or duplicated image pin'):
            rebuild.pin_build_image(source + 'IMAGE="mutable:latest"\n')

    def test_build_date_rejects_missing_or_duplicated_mutable_expression(self):
        header = (
            'FFMPEG_REPO="${FFMPEG_REPO:-https://github.com/FFmpeg/FFmpeg.git}"\n'
            'FFMPEG_REPO="${FFMPEG_REPO_OVERRIDE:-$FFMPEG_REPO}"\n'
            'GIT_BRANCH="${GIT_BRANCH:-master}"\n'
            'GIT_BRANCH="${GIT_BRANCH_OVERRIDE:-$GIT_BRANCH}"\n'
            "    git clone --filter=blob:none --branch='$GIT_BRANCH' '$FFMPEG_REPO' ffmpeg\n"
            '    cd ffmpeg\n'
            'mkdir ffbuild\n'
        )
        with self.assertRaisesRegex(ValueError, 'one mutable or exactly pinned'):
            rebuild.pin_build_date(header + 'configure --extra-version=20260228\n')
        with self.assertRaisesRegex(ValueError, 'one mutable or exactly pinned'):
            source = header + (
                'configure --extra-version="\\$(date +%Y%m%d)"\n'
                'configure --extra-version="\\$(date +%Y%m%d)"\n'
            )
            rebuild.pin_build_date(source)
        with self.assertRaisesRegex(ValueError, 'one mutable or exactly pinned'):
            rebuild.pin_build_date(
                header + 'configure --extra-version="\\$(date +%Y%m%d)"\n'
                'configure --extra-version="20260228"\n'
            )


class TestSourceInventory(unittest.TestCase):

    def test_vendor_rust_checks_archive_checksum_and_builds_directory_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archives = root / 'archives'
            archives.mkdir()
            crate_root = 'example-1.0.0'
            payload = b'[package]\nname="example"\nversion="1.0.0"\n'
            archive = archives / 'example-1.0.0.crate'
            with tarfile.open(archive, 'w:gz') as bundle:
                info = tarfile.TarInfo(crate_root + '/Cargo.toml')
                info.size = len(payload)
                bundle.addfile(info, io.BytesIO(payload))
            checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
            lock = root / 'Cargo.lock'
            lock.write_text(
                'version = 4\n\n[[package]]\nname = "example"\nversion = "1.0.0"\n'
                'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
                f'checksum = "{checksum}"\n', encoding='utf-8',
            )
            output = root / 'vendor-output'
            tree_hash = rebuild.vendor_rust(lock, archives, output)
            self.assertEqual(tree_hash, rebuild.sha256_tree(output))
            self.assertEqual((output / 'Cargo.lock').read_bytes(), lock.read_bytes())
            self.assertIn('directory = "/rav1e-cargo/vendor"',
                          (output / '.cargo' / 'config.toml').read_text(encoding='utf-8'))
            self.assertTrue((output / 'vendor' / crate_root / '.cargo-checksum.json').is_file())
            self.assertEqual(rebuild.vendor_rust(lock, archives, output), tree_hash)

    def item(self, name='input.tar.xz'):
        return {'file': name, 'upstream': 'https://example.org/source',
                'revision': 'a' * 40, 'sha256': 'b' * 64}

    def test_inventory_is_sorted_and_binds_binary_archive(self):
        inventory = rebuild.make_inventory('c' * 64, [self.item('z.tar.xz'), self.item('a.tar.xz')])
        self.assertEqual(inventory['format'], 1)
        self.assertEqual(inventory['binary_archive_sha256'], 'c' * 64)
        self.assertEqual([item['file'] for item in inventory['inputs']], ['a.tar.xz', 'z.tar.xz'])

    def test_inventory_rejects_duplicate_names_and_missing_revisions(self):
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            rebuild.make_inventory('c' * 64, [self.item(), self.item()])
        item = self.item()
        del item['revision']
        with self.assertRaisesRegex(ValueError, 'invalid or duplicate'):
            rebuild.make_inventory('c' * 64, [item])


if __name__ == '__main__':
    unittest.main()
