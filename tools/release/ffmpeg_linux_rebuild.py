"""Pin generated FFmpeg Dockerfiles and validate source inventory records."""

import argparse
import hashlib
import json
import re
import shlex
import shutil
import tarfile
import tempfile
from pathlib import Path
import tomllib


REPO = Path(__file__).resolve().parents[2]
PINS = REPO / 'tools/release/ffmpeg-linux-rebuild-pins.json'
SOURCE_INVENTORY = 'SOURCE-INPUTS.json'
CONTAINER_IGNORE = 'build/\nsource-inputs/\nffbuild/\nartifacts/\n'
DIGEST = re.compile(r'^[0-9a-f]{64}$')
MOUNT = re.compile(r'--mount=src=([^, ]+),dst=([^ ]+)')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def sha256_tree(path):
    """Hash a file or directory mount, including stable relative paths."""
    path = Path(path)
    if path.is_file():
        return sha256(path)
    if not path.is_dir() or path.is_symlink():
        raise ValueError(f'mount source is not a regular file or directory: {path}')
    digest = hashlib.sha256()
    for entry in sorted(path.rglob('*'), key=lambda item: item.relative_to(path).as_posix()):
        if entry.is_symlink():
            raise ValueError(f'mount directory contains a symlink: {entry}')
        relative = entry.relative_to(path).as_posix().encode('utf-8')
        if entry.is_dir():
            digest.update(b'D\0' + relative + b'\n')
        elif entry.is_file():
            digest.update(b'F\0' + relative + b'\0')
            digest.update(bytes.fromhex(sha256(entry)))
            digest.update(b'\n')
        else:
            raise ValueError(f'mount directory contains an unsupported entry: {entry}')
    return digest.hexdigest()


def dockerfile_for_podman(text, builder_image):
    """Convert BuildKit bind mounts into explicit copies for local builders."""
    pins = read_json(PINS)
    upstream = pins['builder_image']['generated_dockerfile_base']
    expected = f"FROM {upstream}:latest AS base-layer"
    if text.count(expected) != 1 or f"FROM {upstream}@sha256:" in text:
        raise ValueError('generated Dockerfile must contain one upstream mutable base reference')
    text = text.replace(expected, f'FROM {builder_image} AS base-layer', 1)
    lines = []
    for line in text.splitlines():
        if '--mount=' not in line:
            lines.append(line.replace('COPY --link ', 'COPY '))
            continue
        if not line.startswith('RUN '):
            raise ValueError('BuildKit mounts are only supported on RUN instructions')
        mounts = MOUNT.findall(line)
        if not mounts:
            raise ValueError('unsupported BuildKit mount syntax')
        command = MOUNT.sub('', line[4:]).strip()
        destinations = []
        for source, destination in mounts:
            if (source.startswith('/') or '..' in Path(source).parts
                    or not re.fullmatch(r'/[A-Za-z0-9_./-]+', destination)
                    or destination == '/' or '..' in Path(destination).parts):
                raise ValueError(f'unsafe Dockerfile mount: {source} -> {destination}')
            lines.append(f'COPY {source} {destination}')
            destinations.append(destination)
        script = f"{command}; result=$?; rm -rf -- {' '.join(destinations)}; exit \"$result\""
        lines.append(f'RUN {json.dumps(["/bin/bash", "-c", script], separators=(",", ":"))}')
    rendered = '\n'.join(lines) + '\n'
    rav1e_marker = (
        'ENV SELF="scripts.d/50-rav1e.sh" STAGENAME="50-rav1e"\n'
        'COPY scripts.d/50-rav1e.sh /stage.sh\n'
    )
    if ' AS rav1e\n' in rendered:
        if rendered.count(rav1e_marker) != 1:
            raise ValueError('generated Dockerfile must contain one rav1e stage')
        rendered = rendered.replace(
            rav1e_marker, rav1e_marker + 'COPY rav1e-cargo/ /rav1e-cargo/\n', 1,
        )
    freetype_marker = 'COPY scripts.d/45-fonts/25-freetype.sh /stage.sh\n'
    freetype = pins['freetype_dlg']
    freetype_archive = freetype['context_path']
    if (Path(freetype_archive).is_absolute() or '..' in Path(freetype_archive).parts
            or Path(freetype_archive).name != freetype['archive']
            or not DIGEST.fullmatch(freetype['sha256'])):
        raise ValueError('FreeType dlg source archive must have a safe pinned context path and SHA-256')
    if freetype_marker in rendered:
        if rendered.count(freetype_marker) != 1:
            raise ValueError('generated Dockerfile must contain one FreeType stage')
        rendered = rendered.replace(
            freetype_marker,
            freetype_marker + f'COPY {freetype_archive} /dlg-source.tar.gz\n',
            1,
        )
    return rendered


def write_containerignore(context):
    """Keep ignored build outputs and source staging out of container contexts."""
    path = Path(context) / '.containerignore'
    path.write_text(CONTAINER_IGNORE, encoding='utf-8', newline='\n')
    return path


def pin_build_date(text):
    """Use the pinned source archive and version metadata, then pin the suffix."""
    pins = read_json(PINS)
    ffmpeg = pins['ffmpeg']
    date_pin = ffmpeg['extra_version']
    revision = ffmpeg['revision']
    describe = ffmpeg['describe']
    archive = ffmpeg['archive']
    archive_sha256 = ffmpeg['sha256']
    if not re.fullmatch(r'20[0-9]{6}', date_pin):
        raise ValueError(f"ffmpeg.extra_version must be YYYYMMDD, got {date_pin!r}")
    if (not re.fullmatch(r'[0-9a-f]{40}', revision) or not describe
            or not DIGEST.fullmatch(archive_sha256)
            or Path(archive).name != archive or not archive.endswith('.tar.gz')):
        raise ValueError('FFmpeg revision, archive filename, archive digest and version must be pinned')
    repo_lines = (
        'FFMPEG_REPO="${FFMPEG_REPO:-https://github.com/FFmpeg/FFmpeg.git}"\n'
        'FFMPEG_REPO="${FFMPEG_REPO_OVERRIDE:-$FFMPEG_REPO}"\n'
    )
    branch_lines = (
        'GIT_BRANCH="${GIT_BRANCH:-master}"\n'
        'GIT_BRANCH="${GIT_BRANCH_OVERRIDE:-$GIT_BRANCH}"\n'
    )
    clone_block = (
        "    git clone --filter=blob:none --branch='$GIT_BRANCH' '$FFMPEG_REPO' ffmpeg\n"
        '    cd ffmpeg\n'
    )
    if (text.count(repo_lines) != 1 or text.count(branch_lines) != 1
            or text.count(clone_block) != 1):
        raise ValueError('upstream build script must contain one mutable repository checkout block')
    text = text.replace(repo_lines, '', 1)
    text = text.replace(branch_lines, '', 1)
    pinned_checkout = (
        f"    printf '%s  %s\\n' '{archive_sha256}' '/ffbuild/ffmpeg-source.tar.gz' | sha256sum -c -\n"
        '    mkdir ffmpeg\n'
        '    tar xzf /ffbuild/ffmpeg-source.tar.gz --strip-components=1 -C ffmpeg\n'
        '    cd ffmpeg\n'
        f"    printf '%s\\n' '{describe}' > VERSION\n"
    )
    text = text.replace(clone_block, pinned_checkout, 1)
    source_copy = f'cp "source-inputs/{archive}" ffbuild/ffmpeg-source.tar.gz\n'
    if text.count('mkdir ffbuild\n') != 1:
        raise ValueError('upstream build script must create one ffbuild directory')
    text = text.replace('mkdir ffbuild\n', f'mkdir ffbuild\n{source_copy}', 1)
    mutable = '--extra-version="\\$(date +%Y%m%d)"'
    fixed = f'--extra-version="{date_pin}"'
    if text.count(mutable) == 1 and text.count('--extra-version=') == 1:
        return text.replace(mutable, fixed, 1)
    if text.count(fixed) == 1 and text.count('--extra-version=') == 1:
        return text
    raise ValueError('build script must have one mutable or exactly pinned extra-version expression')


def pin_build_image(text):
    """Bind the FFmpeg compile and archive name to this rebuild's reviewed pins."""
    pins = read_json(PINS)
    image_reference = pins.get('dependency_image', {}).get('reference', '')
    output_filename = pins.get('output_archive', {}).get('filename', '')
    if (not re.fullmatch(r'localhost/[A-Za-z0-9._/-]+@sha256:[0-9a-f]{64}', image_reference)
            or Path(output_filename).name != output_filename
            or not re.fullmatch(r'ffmpeg-[A-Za-z0-9._+-]+\.tar\.xz', output_filename)):
        raise ValueError('dependency image reference and Linux output archive filename must be pinned')
    vars_marker = 'source util/vars.sh\n'
    image_line = f'IMAGE="{image_reference}"\n'
    if text.count(vars_marker) != 1:
        raise ValueError('build script must source util/vars.sh exactly once')
    assignments = re.findall(r'^IMAGE=.*$', text, re.MULTILINE)
    if not assignments:
        text = text.replace(vars_marker, vars_marker + image_line, 1)
    elif assignments != [image_line.rstrip('\n')] or text.count(image_line) != 1 or text.index(image_line) < text.index(vars_marker):
        raise ValueError('build script contains a misplaced or duplicated image pin')
    output_default = 'OUTPUT_FNAME="${BUILD_NAME}.tar.xz"'
    output_line = f'OUTPUT_FNAME="{output_filename}"'
    if output_default in text:
        if text.count(output_default) != 1:
            raise ValueError('build script must define one default tar.xz output filename')
        text = text.replace(output_default, output_line, 1)
    elif text.count(output_line) != 1:
        raise ValueError('build script must have one expected output archive filename')
    return text


def pin_libiconv_automake(text):
    """Use the automake series actually present in the pinned builder image."""
    obsolete = (
        '    # No automake 1.18 packaged anywhere yet.\n'
        "    sed -i 's/-1.18/-1.17/' Makefile.devel libcharset/Makefile.devel\n"
    )
    current = '    # Pinned builder image provides automake 1.18.1.\n'
    if text.count(obsolete) != 1:
        raise ValueError('libiconv recipe must contain one known automake compatibility override')
    return text.replace(obsolete, current, 1)


def pin_rav1e_cargo(text):
    """Use the exact, vendored Cargo graph rather than updating from the registry."""
    obsolete = (
        '    # The pinned version is broken, and upstream does not react\n'
        '    cargo update cc\n'
    )
    current = (
        '    # Use reviewed lock and vendor inputs, without registry resolution.\n'
        '    cp /rav1e-cargo/Cargo.lock ./Cargo.lock\n'
        '    cp -a /rav1e-cargo/.cargo ./.cargo\n'
        '    export CARGO_NET_OFFLINE=true\n'
    )
    if text.count(obsolete) != 1:
        raise ValueError('rav1e recipe must contain one known cargo update command')
    text = text.replace(obsolete, current, 1)
    old_install = '    cargo cinstall -v "${myconf[@]}"\n'
    if text.count(old_install) != 1:
        raise ValueError('rav1e recipe must contain one cargo cinstall command')
    return text.replace(old_install, '    cargo cinstall -v --locked "${myconf[@]}"\n', 1)


def pin_cmake_policy(text):
    """Set the documented CMake 4 compatibility floor for all dependency stages."""
    marker = 'set -xe\n'
    replacement = 'set -xe\nexport CMAKE_POLICY_VERSION_MINIMUM=3.5\n'
    if text.count(marker) != 1:
        raise ValueError('stage runner must contain one shell setup marker')
    return text.replace(marker, replacement, 1)


def pin_libmp3lame_autoreconf(text):
    """Force regeneration for the source's stale gettext support file."""
    command = '    autoreconf -i\n'
    if text.count(command) != 1:
        raise ValueError('libmp3lame recipe must contain one autoreconf command')
    return text.replace(command, '    autoreconf -fi\n', 1)


def pin_freetype_archive_mode(text):
    """Populate the exact dlg source before FreeType's upstream bootstrap."""
    command = 'ffbuild_dockerbuild() {\n    ./autogen.sh\n'
    replacement = (
        'ffbuild_dockerbuild() {\n'
        '    # Supply the pinned submodule before autogen checks out Git links.\n'
        '    mkdir -p subprojects/dlg\n'
        '    tar xzf /dlg-source.tar.gz --strip-components=1 -C subprojects/dlg\n'
        '    test -f subprojects/dlg/include/dlg/dlg.h\n'
        '    test -f subprojects/dlg/include/dlg/output.h\n'
        '    test -f subprojects/dlg/src/dlg/dlg.c\n'
        '    ./autogen.sh\n'
    )
    if text.count(command) == 1:
        return text.replace(command, replacement, 1)
    previous_block = (
        '    # Match the pinned source archive\'s non-Git bootstrap behavior.\n'
        '    rm -rf .git\n'
        "    sed -i 's|dlg\\.\\*),)|dlgwrap.c),)|' builds/toplevel.mk\n"
        "    grep -Fq 'src/dlg/dlgwrap.c' builds/toplevel.mk\n"
        '    ./autogen.sh\n'
    )
    if text.count(previous_block) == 1:
        return text.replace(previous_block, replacement.split('ffbuild_dockerbuild() {\n', 1)[1], 1)
    new_block = replacement.split('ffbuild_dockerbuild() {\n', 1)[1]
    if text.count(new_block) == 1:
        return text
    raise ValueError('FreeType recipe must contain one autogen bootstrap command')


def vendor_rust(lockfile, archives_dir, output_dir):
    """Build a Cargo directory source from lockfile-verified .crate archives."""
    lockfile = Path(lockfile)
    archives_dir = Path(archives_dir)
    output_dir = Path(output_dir)
    lock = tomllib.loads(lockfile.read_text(encoding='utf-8'))
    packages = [package for package in lock.get('package', [])
                if package.get('source', '').startswith('registry+')]
    if not packages:
        raise ValueError('Cargo lockfile contains no registry packages')
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=output_dir.name + '.', dir=output_dir.parent))
    vendor = stage / 'vendor'
    vendor.mkdir()
    seen = set()
    for package in packages:
        filename = f"{package['name']}-{package['version']}.crate"
        if filename in seen:
            continue
        seen.add(filename)
        archive = archives_dir / filename
        if not archive.is_file():
            raise ValueError(f'missing locked Cargo source archive: {filename}')
        archive_sha = sha256(archive)
        if archive_sha != package.get('checksum'):
            raise ValueError(f'Cargo archive checksum does not match lockfile: {filename}')
        destination = vendor / f"{package['name']}-{package['version']}"
        with tarfile.open(archive, 'r:gz') as bundle:
            members = bundle.getmembers()
            prefix = destination.name + '/'
            if not members or any(not member.name.startswith(prefix) for member in members):
                raise ValueError(f'Cargo archive has an unexpected root directory: {filename}')
            for member in members:
                target = (stage / 'vendor' / member.name).resolve()
                if (stage / 'vendor').resolve() not in target.parents and target != (stage / 'vendor').resolve():
                    raise ValueError(f'Cargo archive contains an unsafe path: {filename}')
            bundle.extractall(vendor, filter='data')
        file_hashes = {}
        for entry in sorted(destination.rglob('*')):
            if entry.is_symlink():
                raise ValueError(f'Cargo archive contains a symlink: {filename}')
            if entry.is_file() and entry.name != '.cargo-checksum.json':
                file_hashes[entry.relative_to(destination).as_posix()] = sha256(entry)
        (destination / '.cargo-checksum.json').write_text(
            json.dumps({'files': file_hashes, 'package': package['checksum']},
                       sort_keys=True, separators=(',', ':')) + '\n',
            encoding='utf-8',
        )
    cargo_config = stage / '.cargo' / 'config.toml'
    cargo_config.parent.mkdir(parents=True)
    cargo_config.write_text(
        '[source.crates-io]\nreplace-with = "pinned-vendor"\n\n'
        '[source.pinned-vendor]\ndirectory = "/rav1e-cargo/vendor"\n',
        encoding='utf-8',
    )
    (stage / 'Cargo.lock').write_bytes(lockfile.read_bytes())
    result_digest = sha256_tree(stage)
    if output_dir.exists():
        if not output_dir.is_dir() or sha256_tree(output_dir) != result_digest:
            raise ValueError(f'vendor output exists with different contents: {output_dir}')
        shutil.rmtree(stage)
        return result_digest
    stage.replace(output_dir)
    return result_digest


def dockerfile_mounts(text):
    mounts = []
    for line in text.splitlines():
        if line.startswith('COPY '):
            tokens = shlex.split(line)
            if any(token.startswith('--from=') for token in tokens[1:]):
                continue
            sources = [token for token in tokens[1:] if not token.startswith('--')]
            if len(sources) < 2:
                raise ValueError('unsupported local COPY syntax')
            mounts.extend(sources[:-1])
            continue
        if '--mount=' not in line:
            continue
        found = MOUNT.findall(line)
        if not found:
            raise ValueError('unsupported BuildKit mount syntax')
        for source, destination in found:
            if source.startswith('/') or '..' in Path(source).parts or not destination.startswith('/'):
                raise ValueError(f'unsafe Dockerfile mount: {source} -> {destination}')
            mounts.append(source)
    if not mounts:
        raise ValueError('generated Dockerfile contains no local build inputs')
    if len(mounts) != len(set(mounts)):
        raise ValueError('generated Dockerfile contains duplicate bind mount sources')
    return sorted(mounts)


def hash_dockerfile_mounts(dockerfile, context):
    dockerfile = Path(dockerfile)
    root = Path(context).resolve(strict=True)
    hashes = []
    for source in dockerfile_mounts(dockerfile.read_text(encoding='utf-8')):
        candidate = root / source
        prefix = root
        for part in Path(source).parts:
            prefix = prefix / part
            if prefix.is_symlink():
                raise ValueError(f'Dockerfile mount source contains a symlink: {source}')
        mounted = candidate.resolve(strict=True)
        if root not in mounted.parents or (not mounted.is_file() and not mounted.is_dir()):
            raise ValueError(f'Dockerfile mount is missing or outside its context: {source}')
        hashes.append((source, sha256_tree(mounted)))
    return hashes


def make_inventory(binary_sha256, inputs):
    if not DIGEST.fullmatch(binary_sha256):
        raise ValueError('binary archive SHA-256 must be 64 lowercase hexadecimal characters')
    if not inputs:
        raise ValueError('source inventory must contain at least one input')
    names = set()
    for item in inputs:
        name = item.get('file', '')
        if (not name or Path(name).name != name or name in ('.', '..', SOURCE_INVENTORY)
                or name in names or not DIGEST.fullmatch(item.get('sha256', ''))
                or not item.get('upstream') or not item.get('revision')):
            raise ValueError(f'invalid or duplicate source inventory entry: {name}')
        names.add(name)
    return {
        'format': 1,
        'binary_archive_sha256': binary_sha256,
        'inputs': sorted(inputs, key=lambda item: item['file']),
    }


def write_inventory(path, binary_sha256, inputs):
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(make_inventory(binary_sha256, inputs), indent=2, sort_keys=True) + '\n'
    temporary = output.with_suffix(output.suffix + '.tmp')
    temporary.write_text(content, encoding='utf-8')
    temporary.replace(output)
    return sha256(output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    dockerfile = commands.add_parser('dockerfile')
    dockerfile.add_argument('source', type=Path)
    dockerfile.add_argument('destination', type=Path)
    dockerfile.add_argument('--builder-image', required=True)
    build_script = commands.add_parser('pin-build-script')
    build_script.add_argument('source', type=Path)
    build_script.add_argument('destination', type=Path)
    build_image = commands.add_parser('pin-build-image')
    build_image.add_argument('source', type=Path)
    build_image.add_argument('destination', type=Path)
    libiconv = commands.add_parser('pin-libiconv-automake')
    libiconv.add_argument('source', type=Path)
    libiconv.add_argument('destination', type=Path)
    rav1e = commands.add_parser('pin-rav1e-cargo')
    rav1e.add_argument('source', type=Path)
    rav1e.add_argument('destination', type=Path)
    vendor = commands.add_parser('vendor-rust')
    vendor.add_argument('--lockfile', required=True, type=Path)
    vendor.add_argument('--archives-dir', required=True, type=Path)
    vendor.add_argument('--output', required=True, type=Path)
    cmake_policy = commands.add_parser('pin-cmake-policy')
    cmake_policy.add_argument('source', type=Path)
    cmake_policy.add_argument('destination', type=Path)
    lame = commands.add_parser('pin-libmp3lame-autoreconf')
    lame.add_argument('source', type=Path)
    lame.add_argument('destination', type=Path)
    freetype = commands.add_parser('pin-freetype-archive-mode')
    freetype.add_argument('source', type=Path)
    freetype.add_argument('destination', type=Path)
    mounts = commands.add_parser('verify-mounts')
    mounts.add_argument('dockerfile', type=Path)
    mounts.add_argument('--context', required=True, type=Path)
    mounts.add_argument('--output', required=True, type=Path)
    inventory = commands.add_parser('inventory')
    inventory.add_argument('--binary-sha256', required=True)
    inventory.add_argument('--inputs-json', required=True, type=Path)
    inventory.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == 'dockerfile':
        rendered = dockerfile_for_podman(args.source.read_text(encoding='utf-8'), args.builder_image)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        write_containerignore(args.destination.parent)
        print(sha256(args.destination))
        return 0
    if args.command == 'pin-build-script':
        rendered = pin_build_image(pin_build_date(args.source.read_text(encoding='utf-8')))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'pin-build-image':
        rendered = pin_build_image(args.source.read_text(encoding='utf-8'))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'pin-libiconv-automake':
        rendered = pin_libiconv_automake(args.source.read_text(encoding='utf-8'))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'pin-rav1e-cargo':
        rendered = pin_rav1e_cargo(args.source.read_text(encoding='utf-8'))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'vendor-rust':
        print(vendor_rust(args.lockfile, args.archives_dir, args.output))
        return 0
    if args.command == 'pin-cmake-policy':
        rendered = pin_cmake_policy(args.source.read_text(encoding='utf-8'))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'pin-libmp3lame-autoreconf':
        rendered = pin_libmp3lame_autoreconf(args.source.read_text(encoding='utf-8'))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'pin-freetype-archive-mode':
        rendered = pin_freetype_archive_mode(args.source.read_text(encoding='utf-8'))
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(rendered, encoding='utf-8', newline='\n')
        print(sha256(args.destination))
        return 0
    if args.command == 'verify-mounts':
        hashes = hash_dockerfile_mounts(args.dockerfile, args.context)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            ''.join(f'{digest}  {source}\n' for source, digest in hashes),
            encoding='utf-8',
            newline='\n',
        )
        print(f'{len(hashes)} mounts verified; manifest sha256 {sha256(args.output)}')
        return 0
    digest = write_inventory(args.output, args.binary_sha256, read_json(args.inputs_json))
    print(digest)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
