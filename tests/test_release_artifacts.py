"""Native release identities, source gates and hash-only scan contracts."""

from io import BytesIO
import json
from pathlib import Path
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
            for kind, asset in (('nsis', 'win64'), ('deb', 'linux64'), ('rpm', 'linux64')):
                with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, asset):
                    releases.source_review(kind, pinned[asset]['sha256'])

    def test_public_source_refuses_an_unresolved_blocker_even_with_https(self):
        entry = {'binary_archive_sha256': DIGEST, 'source_url': 'https://example.org/source.zip',
                 'blocked': 'wrapper audit required'}
        with self.assertRaisesRegex(ValueError, 'wrapper audit required'):
            releases.delivery_url(entry)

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
            with zipfile.ZipFile(bundle, 'a') as rewrapped:
                rewrapped.comment = b'changed ZIP metadata with the same valid source inputs'
            self.assertNotEqual(releases.verify_bundle(bundle, archive_digest), entry['source_sha256'])
            with self.assertRaisesRegex(ValueError, 'reviewed digest'):
                releases.stage_usb(args)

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
