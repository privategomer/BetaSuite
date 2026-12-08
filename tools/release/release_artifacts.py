#!/usr/bin/env python3
"""Stage and verify exact native release assets without publishing them."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from betautils_log import tool_logger

TARGETS = {
    'nsis': ('windows-x86_64-nsis', 'exe', 'win64'),
    'deb': ('linux-x86_64-deb', 'deb', 'linux64'),
    'rpm': ('linux-x86_64-rpm', 'rpm', 'linux64'),
}
STABLE = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
DIGEST = re.compile(r'[a-f0-9]{64}')
SOURCE_REVISION = re.compile(r'[a-f0-9]{40}')
SOURCE_REVIEW = REPO / 'tools/release/ffmpeg-source-review.json'
FFMPEG_PIN = REPO / 'tools/lib/ffmpeg_pin.json'
PROVENANCE = 'provenance.json'
SUMS = 'SHA256SUMS'
UPDATE_MARKER = 'betasuite-update-v1'
SOURCE_RECORD = 'ffmpeg-source.json'
SOURCE_INVENTORY = 'SOURCE-INPUTS.json'
CANDIDATE_CERT = REPO / 'tools/release/candidate-recipient.pem'


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_keys)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def sha256(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def asset_name(kind, version):
    if not STABLE.fullmatch(version) or version == '0.0.0' or any(
        int(part) > 2**64 - 1 for part in version.split('.')
    ):
        raise ValueError(f'VERSION={version!r}; use stable MAJOR.MINOR.PATCH above 0.0.0')
    target, extension, _ = TARGETS[kind]
    return f'BetaSuite-{version}-{target}.{extension}'


def source_review(kind, archive_sha256):
    platform = TARGETS[kind][2]
    entry = read_json(SOURCE_REVIEW).get(platform, {})
    if (entry.get('binary_archive_sha256') != archive_sha256
            or not DIGEST.fullmatch(entry.get('source_sha256', ''))):
        reason = entry.get('blocked', 'no reviewed corresponding-source entry for this archive')
        raise ValueError(f'FFmpeg {platform} ({archive_sha256}): {reason}')
    return entry


def delivery_url(entry):
    location = entry.get('source_url') or ''
    url = urlsplit(location)
    if (entry.get('blocked') or url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or url.fragment):
        reason = entry.get('blocked', 'a stable, unauthenticated HTTPS source URL is required')
        raise ValueError(f"FFmpeg {entry['binary_archive_sha256']}: {reason}")
    return location


def stage(args):
    version = (REPO / 'VERSION').read_text(encoding='ascii').strip()
    name = asset_name(args.kind, version)
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    tree = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], cwd=REPO, text=True).strip()
    if subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=REPO):
        raise ValueError('stage from the clean build checkout before changing VERSION for its fixture')
    media = TARGETS[args.kind][2]
    pin = read_json(FFMPEG_PIN)
    archive_digest = sha256(args.ffmpeg_archive)
    if archive_digest != pin['builds'][media]['sha256']:
        raise ValueError(f'FFmpeg {media} archive SHA-256 does not match the checkout pin')
    evidence = args.output / name
    checksum = sha256(args.package)
    metadata = {
        'format': 1,
        'kind': args.kind,
        'version': version,
        'asset': {'name': name, 'size': args.package.stat().st_size, 'sha256': checksum},
        'source': {'commit': revision, 'tree': tree},
        'ffmpeg': {
            'platform': media,
            'archive': pin['builds'][media]['url'],
            'archive_sha256': archive_digest,
            'source': pin['source_url'],
            'recipe': pin['build_recipe_url'],
        },
        'build': {
            'repository': os.getenv('GITHUB_REPOSITORY'),
            'ref': os.getenv('GITHUB_REF'),
            'event': os.getenv('GITHUB_EVENT_NAME'),
            'run_id': os.getenv('GITHUB_RUN_ID'),
            'run_attempt': os.getenv('GITHUB_RUN_ATTEMPT'),
            'runner_image': os.getenv('ImageVersion'),
            'container': os.getenv('INSTALLER_BUILD_IMAGE'),
            'tool_versions': {
                tool: subprocess.check_output(command, cwd=REPO / 'ui/src-tauri', text=True).strip()
                for tool, command in {
                    'node': ['node', '--version'],
                    'rustc': ['rustc', '-Vv'],
                    'python': [sys.executable, '--version'],
                }.items()
            },
            'input_sha256': {
                path: sha256(REPO / path)
                for path in ('ui/package-lock.json', 'ui/src-tauri/Cargo.lock', 'ui/src-tauri/rust-toolchain.toml')
            },
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        if verify(args.output, args.kind, revision) != metadata:
            raise ValueError(f'{args.output} already contains a different candidate')
        return metadata
    with tempfile.TemporaryDirectory(prefix='.candidate-', dir=args.output.parent) as scratch:
        staging = Path(scratch) / 'release'
        staging.mkdir()
        shutil.copyfile(args.package, staging / evidence.name)
        write_json(staging / PROVENANCE, metadata)
        (staging / SUMS).write_text(f'{checksum}  {name}\n', encoding='ascii', newline='\n')
        verify(staging, args.kind, revision)
        staging.rename(args.output)
    return metadata


def verify(directory, kind, revision, ref=None):
    if not SOURCE_REVISION.fullmatch(revision):
        raise ValueError(f'source commit {revision!r} must be a full Git SHA')
    metadata = read_json(directory / PROVENANCE)
    if metadata['format'] != 1 or metadata['kind'] != kind or metadata['source']['commit'] != revision:
        raise ValueError(f'{directory / PROVENANCE}: expected format 1, target {kind}, source {revision}')
    if ref is not None and metadata['build']['ref'] != ref:
        raise ValueError(f'{directory / PROVENANCE}: expected source ref {ref}')
    name = asset_name(kind, metadata['version'])
    asset = metadata['asset']
    path = directory / name
    if (asset['name'] != name or not DIGEST.fullmatch(asset['sha256'])
            or path.is_symlink() or path.stat().st_size != asset['size'] or sha256(path) != asset['sha256']):
        raise ValueError(f'{path}: expected canonical name, size and SHA-256 from {PROVENANCE}')
    checksum = (directory / SUMS).read_text(encoding='ascii')
    if checksum != f"{asset['sha256']}  {name}\n":
        raise ValueError(f'{directory / SUMS}: digest or asset name differs from {PROVENANCE}')
    return metadata


def check_source(metadata):
    kind = metadata['kind']
    platform = TARGETS[kind][2]
    current = read_json(FFMPEG_PIN)['builds'][platform]['sha256']
    if metadata['ffmpeg']['archive_sha256'] != current or metadata['ffmpeg']['platform'] != platform:
        raise ValueError(f'{kind}: provenance FFmpeg input differs from the reviewed checkout')
    return source_review(kind, current)


def members(inventory):
    if inventory['format'] != 1 or not DIGEST.fullmatch(inventory['binary_archive_sha256']):
        raise ValueError('expected a format 1 inventory with the original binary archive SHA-256')
    by_name = {entry['file']: entry for entry in inventory['inputs']}
    if not by_name or len(by_name) != len(inventory['inputs']):
        raise ValueError('source input file names must be unique')
    for name, entry in by_name.items():
        if (Path(name).name != name or name in ('.', '..', SOURCE_INVENTORY)
                or any(char in name for char in ('/', chr(92), ':'))
                or not DIGEST.fullmatch(entry['sha256'])
                or not entry['upstream'] or not entry['revision']):
            raise ValueError(f'invalid source inventory entry: {name}')
    return by_name


def pack(directory, output):
    manifest = directory / SOURCE_INVENTORY
    expected = members(read_json(manifest))
    for name, entry in expected.items():
        path = directory / name
        if path.is_symlink() or sha256(path) != entry['sha256']:
            raise ValueError(f'{name}: source input differs from its inventory')
    binary_digest = read_json(manifest)['binary_archive_sha256']
    if output.exists():
        with zipfile.ZipFile(output) as bundle:
            if bundle.read(SOURCE_INVENTORY) != manifest.read_bytes():
                raise ValueError(f'{output}: an existing source bundle has a different inventory')
        return verify_bundle(output, binary_digest)
    with tempfile.TemporaryDirectory(prefix='.source-', dir=output.parent) as scratch:
        temporary = Path(scratch) / output.name
        with zipfile.ZipFile(temporary, 'x', compression=zipfile.ZIP_STORED) as bundle:
            bundle.write(manifest, SOURCE_INVENTORY)
            for name in sorted(expected):
                bundle.write(directory / name, name)
        checksum = verify_bundle(temporary, binary_digest)
        temporary.rename(output)
    return checksum


def verify_bundle(path, binary_sha256):
    with zipfile.ZipFile(path) as bundle:
        inventory = json.loads(bundle.read(SOURCE_INVENTORY), object_pairs_hook=unique_keys)
        entries = members(inventory)
        if inventory['binary_archive_sha256'] != binary_sha256:
            raise ValueError(f'{path}: source inventory names a different FFmpeg binary archive')
        if sorted(bundle.namelist()) != sorted([SOURCE_INVENTORY, *entries]):
            raise ValueError(f'{path}: source archive entries differ from the inventory')
        for name, entry in entries.items():
            with bundle.open(name) as contents:
                if hashlib.file_digest(contents, 'sha256').hexdigest() != entry['sha256']:
                    raise ValueError(f'{path}: source archive member failed SHA-256: {name}')
    return sha256(path)


def verify_distribution_source(metadata, local_bundle):
    entry = check_source(metadata)
    expected = entry['source_sha256']
    with tempfile.TemporaryDirectory(prefix='betasuite-source-') as directory:
        bundle = local_bundle
        if bundle is None:
            url = delivery_url(entry)
            bundle = Path(directory) / 'source.zip'
            subprocess.run(
                ['curl', '--disable', '--proto', '=https', '--proto-redir', '=https',
                 '--fail', '--silent', '--show-error', '--location', '--max-time', '900',
                 '--output', str(bundle), url],
                check=True,
            )
        if sha256(bundle) != expected:
            raise ValueError(f"FFmpeg source archive SHA-256 differs from its reviewed digest {expected}")
        verify_bundle(bundle, entry['binary_archive_sha256'])
    return {key: entry.get(key) for key in ('binary_archive_sha256', 'source_sha256', 'source_url')}


def release_body(notes, impact):
    if UPDATE_MARKER in notes:
        raise ValueError(f'notes contain a reserved marker: {UPDATE_MARKER}')
    if impact is None:
        return notes.rstrip() + '\n'
    valid_targets = {target for target, _, _ in TARGETS.values()}
    if not isinstance(impact, dict) or not impact.keys() <= valid_targets:
        raise ValueError(f'upgrade impact targets must be chosen from {sorted(valid_targets)}')
    for target, entry in impact.items():
        if not isinstance(entry, dict) or not entry.keys() <= {
            'runtime', 'models', 'extra_download_bytes', 'extra_disk_bytes'
        }:
            raise ValueError(f'{target}: unknown upgrade impact fields')
        for key, value in entry.items():
            if value is None:
                continue
            if key in ('runtime', 'models'):
                if not isinstance(value, str) or '-->' in value or UPDATE_MARKER in value:
                    raise ValueError(f'{target}.{key}: expected release guidance text')
            elif type(value) is not int or not 0 <= value <= 2**64 - 1:
                raise ValueError(f'{target}.{key}: expected null or an unsigned 64-bit byte count')
    return notes.rstrip() + f'\n\n<!-- {UPDATE_MARKER}\n' + json.dumps(impact, indent=2) + '\n-->\n'


def copy_verified(source, destination):
    checksum = sha256(source)
    if destination.is_symlink():
        raise ValueError(f'{destination} is a symbolic link')
    if destination.exists():
        if sha256(destination) != checksum:
            raise ValueError(f'{destination} already exists with different bytes')
        return
    with tempfile.TemporaryDirectory(prefix='.transfer-', dir=destination.parent) as scratch:
        temporary = Path(scratch) / destination.name
        shutil.copyfile(source, temporary)
        if sha256(temporary) != checksum:
            raise ValueError(f'{destination}: transferred bytes differ')
        temporary.rename(destination)


def stage_usb(args):
    metadata = verify(args.directory, 'nsis', args.commit, args.ref)
    source = verify_distribution_source(metadata, args.source_bundle)
    signatures_path = args.directory / 'windows-signatures.json'
    signatures = read_json(signatures_path)
    asset = metadata['asset']
    if (len(signatures) != 2
            or {item['name'] for item in signatures} != {asset['name'], 'betasuite.exe'}
            or any(item['authenticode'] != 'NotSigned' or not DIGEST.fullmatch(item['sha256'])
                   for item in signatures)
            or not any(item['name'] == asset['name'] and item['sha256'] == asset['sha256']
                       for item in signatures)):
        raise ValueError('Windows smoke signature report differs from the unsigned candidate')
    args.output.mkdir(parents=True, exist_ok=True)
    for name in (asset['name'], PROVENANCE, SUMS, signatures_path.name):
        copy_verified(args.directory / name, args.output / name)
    copy_verified(REPO / 'tools/release/windows_candidate_check.ps1',
                  args.output / 'windows_candidate_check.ps1')
    write_json(args.output / SOURCE_RECORD, source)
    return verify(args.output, 'nsis', args.commit, args.ref)


def stage_hosted_candidate(args):
    metadata = verify(args.directory, args.kind, args.commit, args.ref)
    entry = check_source(metadata)
    if entry.get('source_url') and not entry.get('blocked'):
        write_json(args.directory / SOURCE_RECORD, verify_distribution_source(metadata, None))
        return 'public'

    certificate_digest = read_json(SOURCE_REVIEW).get('sealed_candidate_recipient_sha256', '')
    if not DIGEST.fullmatch(certificate_digest) or not CANDIDATE_CERT.is_file():
        raise ValueError('Candidate needs a reviewed HTTPS source URL or a pinned public recipient certificate')
    certificate_der = subprocess.check_output(
        ['openssl', 'x509', '-in', str(CANDIDATE_CERT), '-outform', 'DER'], timeout=30,
    )
    if hashlib.sha256(certificate_der).hexdigest() != certificate_digest:
        raise ValueError('Candidate public recipient certificate differs from its reviewed SHA-256')
    subprocess.run(['openssl', 'x509', '-in', str(CANDIDATE_CERT), '-checkend', '0', '-noout'],
                   check=True, timeout=30)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.sealed-candidate-', dir=args.output.parent) as scratch:
        scratch = Path(scratch)
        plaintext = scratch / 'candidate.zip'
        with zipfile.ZipFile(plaintext, 'x', compression=zipfile.ZIP_STORED) as bundle:
            for name in (metadata['asset']['name'], PROVENANCE, SUMS):
                bundle.write(args.directory / name, name)
            if args.kind == 'nsis':
                bundle.write(args.directory / 'windows-signatures.json', 'windows-signatures.json')
        ciphertext = scratch / 'candidate.cms'
        subprocess.run(
            ['openssl', 'cms', '-encrypt', '-binary', '-aes-256-gcm', '-outform', 'DER',
             '-in', str(plaintext), '-out', str(ciphertext), '-recip', str(CANDIDATE_CERT),
             '-keyopt', 'rsa_padding_mode:oaep', '-keyopt', 'rsa_oaep_md:sha256'],
            check=True, timeout=120,
        )
        ciphertext.rename(args.output)
    return 'sealed'


def prepare_publication(args):
    expected_ref = f'refs/tags/v{args.version}'
    asset_name('nsis', args.version)
    components = []
    for kind in TARGETS:
        directory = args.directory / f'release-{kind}-{args.attempt}'
        metadata = verify(directory, kind, args.commit, expected_ref)
        if (metadata['version'] != args.version or metadata['build']['repository'] != args.repo
                or metadata['build']['event'] != 'push' or metadata['build']['run_id'] != args.run
                or metadata['build']['run_attempt'] != str(args.attempt)):
            raise ValueError(f'{directory} must come from the requested stable tag run and attempt')
        entry = check_source(metadata)
        expected_source = {'binary_archive_sha256': entry['binary_archive_sha256'],
                           'source_sha256': entry['source_sha256'], 'source_url': delivery_url(entry)}
        if read_json(directory / SOURCE_RECORD) != expected_source:
            raise ValueError(f'{directory}: source record differs from the reviewed source')
        name = metadata['asset']['name']
        for filename in (name, PROVENANCE, SOURCE_RECORD, *(
            ('windows-signatures.json',) if kind == 'nsis' else ()
        )):
            subprocess.run(
                ['gh', 'attestation', 'verify', str(directory / filename), '--repo', args.repo,
                 '--signer-workflow', f'{args.repo}/.github/workflows/installers.yml',
                 '--source-digest', args.commit, '--source-ref', expected_ref,
                 '--deny-self-hosted-runners'],
                check=True, timeout=90,
            )
        components.append((directory, metadata))
    body = release_body(args.notes.read_text(encoding='utf-8'), read_json(args.impact) if args.impact else None)
    args.output.mkdir(parents=True, exist_ok=True)
    sums = []
    for directory, metadata in components:
        asset = metadata['asset']
        name = asset['name']
        copy_verified(directory / name, args.output / name)
        for filename in (PROVENANCE, SOURCE_RECORD):
            copy_verified(directory / filename, args.output / f'{name}.{filename}')
        if metadata['kind'] == 'nsis':
            copy_verified(directory / 'windows-signatures.json', args.output / 'windows-signatures.json')
        sums.append(f"{asset['sha256']}  {name}\n")
    (args.output / SUMS).write_text(''.join(sums), encoding='ascii', newline='\n')
    (args.output / 'release-notes.md').write_text(body, encoding='utf-8', newline='\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log-file', type=Path, default=REPO / 'build/release-artifacts.log')
    parser.add_argument('--log-level', default='info', choices=('trace', 'debug', 'info', 'warn', 'error'))
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('stage')
    build.add_argument('kind', choices=TARGETS)
    build.add_argument('package', type=Path)
    build.add_argument('output', type=Path)
    build.add_argument('--ffmpeg-archive', required=True, type=Path)
    check = commands.add_parser('verify')
    check.add_argument('kind', choices=TARGETS)
    check.add_argument('directory', type=Path)
    check.add_argument('--commit', required=True)
    check.add_argument('--ref')
    check.add_argument('--require-source', action='store_true')
    check.add_argument('--source-bundle', type=Path, help='verify the reviewed archive from disk')
    check.add_argument('--record-source', action='store_true', help='save the verified source location and hash')
    source_pack = commands.add_parser('source-pack')
    source_pack.add_argument('directory', type=Path)
    source_pack.add_argument('bundle', type=Path)
    source_check = commands.add_parser('source-verify')
    source_check.add_argument('bundle', type=Path)
    source_check.add_argument('--binary-sha256', required=True)
    candidate = commands.add_parser('hosted-candidate')
    candidate.add_argument('kind', choices=TARGETS)
    candidate.add_argument('directory', type=Path)
    candidate.add_argument('output', type=Path)
    candidate.add_argument('--commit', required=True)
    candidate.add_argument('--ref', required=True)
    candidate.add_argument('--github-output', type=Path, required=True)
    usb = commands.add_parser('usb')
    usb.add_argument('directory', type=Path)
    usb.add_argument('output', type=Path)
    usb.add_argument('--commit', required=True)
    usb.add_argument('--ref')
    usb.add_argument('--source-bundle', type=Path)
    publication = commands.add_parser('prepare')
    publication.add_argument('directory', type=Path)
    publication.add_argument('output', type=Path)
    publication.add_argument('--repo', required=True)
    publication.add_argument('--version', required=True)
    publication.add_argument('--commit', required=True)
    publication.add_argument('--run', required=True)
    publication.add_argument('--attempt', required=True, type=int)
    publication.add_argument('--notes', required=True, type=Path)
    publication.add_argument('--impact', type=Path)
    body = commands.add_parser('notes')
    body.add_argument('notes', type=Path)
    body.add_argument('output', type=Path)
    body.add_argument('--impact', type=Path)
    args = parser.parse_args()
    args.log_file.parent.mkdir(parents=True, exist_ok=True)
    log = tool_logger('release_artifacts', args.log_file, file_level='trace', console_level=args.log_level)
    try:
        if args.command in ('source-pack', 'source-verify'):
            checksum = (pack(args.directory, args.bundle) if args.command == 'source-pack'
                        else verify_bundle(args.bundle, args.binary_sha256))
            log.info('%s SHA-256 %s', args.bundle, checksum)
            return 0
        if args.command == 'notes':
            args.output.write_text(release_body(args.notes.read_text(encoding='utf-8'),
                                                read_json(args.impact) if args.impact else None),
                                   encoding='utf-8', newline='\n')
            log.info('prepared release body in %s', args.output)
            return 0
        if args.command == 'hosted-candidate':
            mode = stage_hosted_candidate(args)
            with args.github_output.open('a', encoding='utf-8') as outputs:
                outputs.write(f'mode={mode}\n')
            log.info('protected %s candidate staging mode: %s', args.kind, mode)
            return 0
        if args.command == 'prepare':
            prepare_publication(args)
            log.info('verified publication files staged in %s', args.output)
            return 0
        if args.command == 'stage':
            metadata = stage(args)
        elif args.command == 'usb':
            metadata = stage_usb(args)
        else:
            metadata = verify(args.directory, args.kind, args.commit, args.ref)
            if args.require_source or args.source_bundle or args.record_source:
                reviewed = verify_distribution_source(metadata, args.source_bundle)
                if args.record_source:
                    write_json(args.directory / SOURCE_RECORD, reviewed)
                log.info('reviewed FFmpeg source SHA-256 %s at %s', reviewed['source_sha256'],
                         args.source_bundle or reviewed['source_url'])
        asset = metadata['asset']
        log.info('%s, %d bytes, SHA-256 %s, source %s', asset['name'], asset['size'], asset['sha256'],
                 metadata['source']['commit'])
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        log.error('%s', error)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
