"""Native release identities, source gates and hash-only scan contracts."""

from io import BytesIO
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from unittest.mock import patch
import zipfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools/release'))
import release_artifacts as releases
import virustotal_report as vt
sys.path.pop(0)

COMMIT = 'a' * 40
DIGEST = 'c' * 64
REF = 'refs/heads/worktree-m16b-installer-release'


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.name = releases.asset_name('nsis', '2.3.4')
        self.package = self.directory / self.name
        self.package.write_bytes(b'installer bytes')
        self.digest = releases.sha256(self.package)
        self.provenance = dict(format=1, kind='nsis', version='2.3.4', source={'commit': COMMIT},
                               asset=dict(name=self.name, size=15, sha256=self.digest),
                               build={'ref': REF})
        releases.write_json(self.directory / releases.PROVENANCE, self.provenance)
        (self.directory / releases.SUMS).write_text(f'{self.digest}  {self.name}\n', encoding='ascii')

    def test_stable_names_match_update_contract(self):
        self.assertEqual(self.name, 'BetaSuite-2.3.4-windows-x86_64-nsis.exe')
        self.assertEqual(releases.asset_name('deb', '2.3.4'), 'BetaSuite-2.3.4-linux-x86_64-deb.deb')
        self.assertEqual(releases.asset_name('rpm', '2.3.4'), 'BetaSuite-2.3.4-linux-x86_64-rpm.rpm')
        for version in ('02.3.4', '2.3.4-beta', 'v2.3.4', '0.0.0', f'{2**64}.0.0'):
            with self.subTest(version=version), self.assertRaises(ValueError):
                releases.asset_name('nsis', version)

    def test_verify_ref_commit_and_exact_bytes(self):
        self.assertEqual(releases.verify(self.directory, 'nsis', COMMIT, REF), self.provenance)
        with self.assertRaisesRegex(ValueError, 'source ref'):
            releases.verify(self.directory, 'nsis', COMMIT, 'refs/heads/main')
        with self.assertRaisesRegex(ValueError, 'source'):
            releases.verify(self.directory, 'nsis', 'b' * 40, REF)
        self.package.write_bytes(b'altered byte!!!')
        self.assertEqual(self.package.stat().st_size, self.provenance['asset']['size'])
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            releases.verify(self.directory, 'nsis', COMMIT, REF)

    def test_hash_list_must_match_package(self):
        (self.directory / releases.SUMS).write_text(f'{DIGEST}  {self.name}\n', encoding='ascii')
        with self.assertRaisesRegex(ValueError, 'differs from provenance'):
            releases.verify(self.directory, 'nsis', COMMIT)

    def test_distribution_source_is_blocked_per_platform(self):
        pinned = releases.read_json(releases.FFMPEG_PIN)['builds']
        review = self.directory / 'review.json'
        releases.write_json(review, {'win64': {'blocked': 'missing Windows source'}})
        with patch.object(releases, 'SOURCE_REVIEW', review):
            for platform in ('win64', 'linux64'):
                with self.subTest(platform=platform), self.assertRaisesRegex(ValueError, platform):
                    releases.source_review(platform, pinned[platform]['sha256'])

    def test_platform_provenance_and_review_match_the_binary_pin(self):
        pin = releases.read_json(releases.FFMPEG_PIN)
        for platform, build in pin['builds'].items():
            with self.subTest(platform=platform):
                provenance = releases.ffmpeg_provenance(pin, platform, build['sha256'])
                self.assertEqual(provenance['archive'], build['url'])
                self.assertEqual(provenance['source'], pin['source_url'])
                if platform == 'linux64':
                    self.assertTrue(provenance['recipe'].endswith('/tools/release/FFMPEG_LINUX_REBUILD.md'))
                else:
                    self.assertEqual(provenance['recipe'], pin['build_recipe_url'])
                if platform in ('linux64', 'win64'):
                    reviewed = releases.source_review(platform, build['sha256'])
                    url = releases.delivery_url(reviewed)
                    self.assertIn('/releases/download/ffmpeg-8.0.1-betasuite-1/', url)
                    self.assertIn('linux-x64' if platform == 'linux64' else 'windows-x64', url)

    def test_public_source_refuses_an_unresolved_blocker_even_with_https(self):
        entry = {'binary_archive_sha256': DIGEST, 'source_url': 'https://example.org/source.zip',
                 'blocked': 'wrapper audit required'}
        with self.assertRaisesRegex(ValueError, 'wrapper audit required'):
            releases.delivery_url(entry)

    def test_source_delivery_requires_stable_unauthenticated_https(self):
        for url in ('', 'http://example.org/source.zip', 'https:///source.zip',
                    'https://token@example.org/source.zip', 'https://example.org/source.zip?token=1',
                    'https://example.org/source.zip#fragment'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'HTTPS source URL'):
                releases.delivery_url({'binary_archive_sha256': DIGEST, 'source_url': url})

    def test_hosted_candidate_refuses_a_different_recipient_before_sealing(self):
        archive_digest = releases.read_json(releases.FFMPEG_PIN)['builds']['win64']['sha256']
        self.provenance['ffmpeg'] = {'platform': 'win64', 'archive_sha256': archive_digest}
        releases.write_json(self.directory / releases.PROVENANCE, self.provenance)
        review = self.directory / 'review.json'
        releases.write_json(review, {
            'win64': {'binary_archive_sha256': archive_digest, 'source_sha256': DIGEST},
            'sealed_candidate_recipient_sha256': DIGEST,
        })
        cert = self.directory / 'recipient.pem'
        cert.write_bytes(b'synthetic certificate')
        output = self.directory / 'candidate.cms'
        args = SimpleNamespace(kind='nsis', directory=self.directory, commit=COMMIT, ref=REF, output=output)
        with patch.object(releases, 'SOURCE_REVIEW', review), patch.object(releases, 'CANDIDATE_CERT', cert), \
                patch.object(releases.subprocess, 'check_output', return_value=b'different DER'):
            with self.assertRaisesRegex(ValueError, 'certificate differs'):
                releases.stage_hosted_candidate(args)
        self.assertFalse(output.exists())

    def test_hosted_candidate_refuses_expired_pinned_recipient_before_sealing(self):
        archive_digest = releases.read_json(releases.FFMPEG_PIN)['builds']['win64']['sha256']
        self.provenance['ffmpeg'] = {'platform': 'win64', 'archive_sha256': archive_digest}
        releases.write_json(self.directory / releases.PROVENANCE, self.provenance)
        (self.directory / 'windows-signatures.json').write_bytes(b'unsigned signature report')
        certificate_der = b'expired pinned DER'
        review = self.directory / 'review.json'
        releases.write_json(review, {
            'win64': {'binary_archive_sha256': archive_digest, 'source_sha256': DIGEST},
            'sealed_candidate_recipient_sha256': hashlib.sha256(certificate_der).hexdigest(),
        })
        cert = self.directory / 'recipient.pem'
        cert.write_bytes(b'synthetic certificate')
        output = self.directory / 'out' / 'candidate.cms'
        args = SimpleNamespace(kind='nsis', directory=self.directory, commit=COMMIT, ref=REF, output=output)

        def expired(command, *, check, timeout):
            self.assertEqual(command, ['openssl', 'x509', '-in', str(cert), '-checkend', '0', '-noout'])
            self.assertTrue(check)
            raise subprocess.CalledProcessError(1, command)

        with patch.object(releases, 'SOURCE_REVIEW', review), patch.object(releases, 'CANDIDATE_CERT', cert), \
                patch.object(releases.subprocess, 'check_output', return_value=certificate_der), \
                patch.object(releases.subprocess, 'run', side_effect=expired) as openssl:
            with self.assertRaises(subprocess.CalledProcessError):
                releases.stage_hosted_candidate(args)
            openssl.assert_called_once()
        self.assertFalse(output.parent.exists())

    def test_reachable_source_still_seals_milestone_candidate(self):
        archive_digest = releases.read_json(releases.FFMPEG_PIN)['builds']['win64']['sha256']
        self.provenance['ffmpeg'] = {'platform': 'win64', 'archive_sha256': archive_digest}
        releases.write_json(self.directory / releases.PROVENANCE, self.provenance)
        signatures = self.directory / 'windows-signatures.json'
        signatures.write_bytes(b'unsigned signature report')
        cert = self.directory / 'recipient.pem'
        cert.write_bytes(b'synthetic certificate')
        certificate_der = b'pinned DER'
        review = self.directory / 'review.json'
        source = {
            'binary_archive_sha256': archive_digest, 'source_sha256': DIGEST,
            'source_url': 'https://example.org/source.zip',
        }
        releases.write_json(review, {
            'win64': source, 'sealed_candidate_recipient_sha256': hashlib.sha256(certificate_der).hexdigest(),
        })
        output = self.directory / 'candidate.cms'
        args = SimpleNamespace(kind='nsis', directory=self.directory, commit=COMMIT, ref=REF, output=output)

        def openssl(command, **options):
            self.assertEqual(command[0], 'openssl')
            if command[1] == 'cms':
                self.assertIn('-aes-256-gcm', command)
                self.assertEqual(command[command.index('-recip') + 1], str(cert))
                with zipfile.ZipFile(command[command.index('-in') + 1]) as archive:
                    self.assertEqual(set(archive.namelist()),
                                     {self.name, releases.PROVENANCE, releases.SUMS, signatures.name})
                    self.assertEqual(archive.read(self.name), self.package.read_bytes())
                Path(command[command.index('-out') + 1]).write_bytes(b'sealed candidate')

        with patch.object(releases, 'SOURCE_REVIEW', review), patch.object(releases, 'CANDIDATE_CERT', cert), \
                patch.object(releases, 'verify_distribution_source', return_value=source) as public_source, \
                patch.object(releases.subprocess, 'check_output', return_value=certificate_der), \
                patch.object(releases.subprocess, 'run', side_effect=openssl):
            releases.stage_hosted_candidate(args)
        self.assertTrue(output.is_file())
        self.assertFalse((self.directory / releases.SOURCE_RECORD).exists())
        public_source.assert_not_called()

    def test_source_bundle_pack_repeat_and_verify(self):
        item = self.directory / 'source.tar.gz'
        item.write_bytes(b'source')
        manifest = {
            'format': 1, 'binary_archive_sha256': DIGEST,
            'inputs': [
                {'file': item.name, 'sha256': releases.sha256(item),
                 'upstream': 'https://example.org/project', 'revision': COMMIT}
            ],
        }
        releases.write_json(self.directory / releases.SOURCE_INVENTORY, manifest)
        destination = self.directory / 'bundle.zip'
        checksum = releases.pack(self.directory, destination)
        self.assertEqual(releases.pack(self.directory, destination), checksum)
        self.assertEqual(releases.verify_bundle(destination, DIGEST), checksum)
        with self.assertRaisesRegex(ValueError, 'different FFmpeg'):
            releases.verify_bundle(destination, 'd' * 64)
        with zipfile.ZipFile(destination, 'w') as bundle:
            bundle.writestr(releases.SOURCE_INVENTORY, json.dumps(manifest))
            bundle.writestr(item.name, b'wrong!')
        with self.assertRaisesRegex(ValueError, 'failed SHA-256'):
            releases.verify_bundle(destination, DIGEST)

    def test_usb_uses_approved_source_and_keeps_candidate_bytes_on_repeat(self):
        archive_digest = releases.read_json(releases.FFMPEG_PIN)['builds']['win64']['sha256']
        self.provenance['ffmpeg'] = {'platform': 'win64', 'archive_sha256': archive_digest}
        releases.write_json(self.directory / releases.PROVENANCE, self.provenance)
        item = self.directory / 'source.tar.gz'
        item.write_bytes(b'exact reviewed source')
        manifest = {
            'format': 1, 'binary_archive_sha256': archive_digest,
            'inputs': [{'file': item.name, 'sha256': releases.sha256(item),
                        'upstream': 'https://example.org/project', 'revision': COMMIT}],
        }
        releases.write_json(self.directory / releases.SOURCE_INVENTORY, manifest)
        bundle = self.directory / 'source.zip'
        review = self.directory / 'review.json'
        entry = {
            'binary_archive_sha256': archive_digest,
            'source_sha256': releases.pack(self.directory, bundle),
        }
        releases.write_json(review, {'win64': entry})
        releases.write_json(self.directory / 'windows-signatures.json', [
            {'name': self.name, 'sha256': self.digest, 'authenticode': 'NotSigned'},
            {'name': 'betasuite.exe', 'sha256': DIGEST, 'authenticode': 'NotSigned'},
        ])
        usb = self.directory / 'usb'
        args = SimpleNamespace(directory=self.directory, commit=COMMIT, ref=REF,
                               source_bundle=bundle, output=usb)
        with patch.object(releases, 'SOURCE_REVIEW', review):
            self.assertEqual(releases.stage_usb(args), self.provenance)
            self.assertEqual(releases.stage_usb(args), self.provenance)
            self.assertEqual((usb / self.name).read_bytes(), self.package.read_bytes())
            self.assertEqual(releases.read_json(usb / releases.SOURCE_RECORD), dict(entry, source_url=None))
            with self.assertRaisesRegex(ValueError, 'HTTPS source URL'):
                releases.verify_distribution_source(self.provenance, None)
            entry['source_url'] = 'https://example.org/source.zip'
            releases.write_json(review, {'win64': entry})

            def download(command, *, check):
                self.assertTrue(check)
                self.assertEqual(command[-1], entry['source_url'])
                self.assertIn('--disable', command)
                self.assertEqual(command[command.index('--proto') + 1], '=https')
                self.assertEqual(command[command.index('--proto-redir') + 1], '=https')
                Path(command[command.index('--output') + 1]).write_bytes(bundle.read_bytes())

            with patch.object(releases.subprocess, 'run', side_effect=download) as fetch:
                self.assertEqual(releases.verify_distribution_source(self.provenance, None), entry)
                self.assertEqual(releases.stage_usb(args), self.provenance)
                fetch.assert_called_once()
            with patch.object(releases.subprocess, 'run', side_effect=subprocess.CalledProcessError(22, 'curl')):
                with self.assertRaises(subprocess.CalledProcessError):
                    releases.verify_distribution_source(self.provenance, None)
            with zipfile.ZipFile(bundle, 'a') as rewrapped:
                rewrapped.comment = b'changed ZIP metadata with the same valid source inputs'
            self.assertNotEqual(releases.verify_bundle(bundle, archive_digest), entry['source_sha256'])
            with self.assertRaisesRegex(ValueError, 'reviewed digest'):
                releases.stage_usb(args)
            with patch.object(releases.subprocess, 'run', side_effect=download):
                with self.assertRaisesRegex(ValueError, 'reviewed digest'):
                    releases.verify_distribution_source(self.provenance, None)

    def test_update_impact_preserves_zero_and_null(self):
        target = 'windows-x86_64-nsis'
        impact = {target: {'extra_disk_bytes': None, 'extra_download_bytes': 0}}
        body = releases.release_body('Human notes', impact)
        self.assertTrue(body.startswith('Human notes\n\n<!-- betasuite-update-v1\n'))
        self.assertEqual(json.loads(body.split('betasuite-update-v1\n')[1].split('-->')[0]), impact)
        for value in (-1, 2**64, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                releases.release_body('Human notes', {target: {'extra_disk_bytes': value}})
        with self.assertRaises(ValueError):
            releases.release_body('Human notes', {target: {'runtime': '-->'}})


class VirusTotalTests(unittest.TestCase):
    def test_request_contains_only_hash_and_reports_verdicts_separately(self):
        def fetch(request, timeout):
            self.assertEqual(request.get_method(), 'GET')
            self.assertEqual(request.full_url, vt.ENDPOINT + DIGEST)
            self.assertIsNone(request.data)
            self.assertEqual(timeout, 20)
            return BytesIO(json.dumps({'data': {'id': DIGEST, 'attributes': {
                'last_analysis_stats': {'malicious': 0, 'suspicious': 0, 'harmless': 0,
                                        'undetected': 71, 'type-unsupported': 4},
            }}}).encode())

        report = vt.lookup(DIGEST, 'test-key', fetch)
        self.assertEqual(report['status'], 'reported')
        self.assertEqual(report['verdicts'], 71)
        self.assertEqual(report['stats']['type-unsupported'], 4)
        self.assertEqual(report['saved_m0c_baseline'], {'malicious': 3, 'verdicts': 71})

    def test_unknown_hash_and_api_error_stay_distinct_from_zero(self):
        def fetch_missing(request, timeout):
            raise HTTPError(request.full_url, 404, 'missing', {}, BytesIO())

        def fetch_limited(request, timeout):
            raise HTTPError(request.full_url, 429, 'limited', {}, BytesIO())

        self.assertEqual(vt.lookup(DIGEST, None, None)['status'], 'no-credential')
        unknown = vt.lookup(DIGEST, 'test-key', fetch_missing)
        self.assertEqual(unknown['status'], 'hash-not-found')
        self.assertIsNone(unknown['stats'])
        self.assertIsNone(unknown['verdicts'])
        limited = vt.lookup(DIGEST, 'test-key', fetch_limited)
        self.assertEqual(limited['status'], 'api-error')
        self.assertEqual(limited['http_status'], 429)

    def test_no_results_and_no_engine_verdicts_are_distinct(self):
        def response(stats):
            return lambda *_args, **_kwargs: BytesIO(json.dumps({
                'data': {'id': DIGEST, 'attributes': {'last_analysis_stats': stats}},
            }).encode())

        missing = vt.lookup(DIGEST, 'test-key', response({}))
        self.assertEqual(missing['status'], 'no-scan-result')
        self.assertIsNone(missing['verdicts'])
        stats = dict.fromkeys(vt.VERDICTS, 0)
        stats['failure'] = 2
        failed = vt.lookup(DIGEST, 'test-key', response(stats))
        self.assertEqual(failed['status'], 'no-engine-verdicts')
        self.assertEqual(failed['stats']['failure'], 2)


if __name__ == '__main__':
    unittest.main()
