#!/usr/bin/env python3
"""Report VirusTotal results by SHA-256 without uploading files."""

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from release_artifacts import DIGEST, REPO, sha256, write_json
from betautils_log import tool_logger

ENDPOINT = 'https://www.virustotal.com/api/v3/files/'
BASELINE = {'malicious': 3, 'verdicts': 71}
VERDICTS = ('malicious', 'suspicious', 'harmless', 'undetected')
OTHER = ('timeout', 'confirmed-timeout', 'failure', 'type-unsupported')


class NoRedirect(HTTPRedirectHandler):
    # API credentials are scoped to the documented VirusTotal endpoint.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def lookup(digest, api_key, open_url):
    if not DIGEST.fullmatch(digest):
        raise ValueError('SHA-256 must be 64 hexadecimal digits')
    empty = {
        'sha256': digest, 'stats': None, 'verdicts': None, 'analysis_epoch_seconds': None,
        'engines_flagging': None, 'saved_m0c_baseline': BASELINE,
    }
    if not api_key:
        return dict(empty, status='no-credential')
    request = Request(ENDPOINT + digest, headers={'x-apikey': api_key, 'Accept': 'application/json'})
    try:
        with open_url(request, timeout=20) as response:
            data = json.load(response)['data']
        attributes = data['attributes']
        if data['id'] != digest or attributes.get('sha256', digest) != digest:
            return dict(empty, status='digest-mismatch')
        stats = attributes.get('last_analysis_stats')
        if not stats:
            return dict(empty, status='no-scan-result')
        if (not isinstance(stats, dict) or any(type(count) is not int or count < 0 for count in stats.values())
                or not set(VERDICTS) <= stats.keys() or not stats.keys() <= set(VERDICTS + OTHER)):
            return dict(empty, status='invalid-response')
        verdicts = sum(stats[category] for category in VERDICTS)
        return dict(empty, status='reported' if verdicts else 'no-engine-verdicts', stats=stats,
                    verdicts=verdicts, analysis_epoch_seconds=attributes.get('last_analysis_date'),
                    engines_flagging=sorted(
                        name for name, result in attributes.get('last_analysis_results', {}).items()
                        if result.get('category') in ('malicious', 'suspicious')
                    ))
    except HTTPError as error:
        with error:
            if error.code == 404:
                return dict(empty, status='hash-not-found')
            return dict(empty, status='api-error', http_status=error.code)
    except (URLError, TimeoutError):
        return dict(empty, status='network-error')
    except (KeyError, TypeError, ValueError, AttributeError):
        return dict(empty, status='invalid-response')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--file', type=Path)
    inputs.add_argument('--sha256')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--log-level', default='info', choices=('trace', 'debug', 'info', 'warn', 'error'))
    args = parser.parse_args()
    logs = REPO / 'build'
    logs.mkdir(exist_ok=True)
    log = tool_logger('virustotal_report', logs / 'virustotal-report.log', file_level='trace',
                      console_level=args.log_level)
    try:
        digest = sha256(args.file) if args.file else args.sha256.lower()
        report = lookup(digest, os.getenv('VT_API_KEY'), build_opener(NoRedirect()).open)
        write_json(args.output, report)
    except (OSError, ValueError) as error:
        log.error('%s', error)
        return 1
    log.info('VirusTotal %s: %s. Saved M0c baseline: %d malicious / %d verdicts.',
             digest, report['status'], BASELINE['malicious'], BASELINE['verdicts'])
    if report['status'] == 'reported':
        log.info('Current report: %d malicious and %d suspicious / %d verdicts. All counts: %s',
                 report['stats']['malicious'], report['stats']['suspicious'],
                 report['verdicts'], report['stats'])
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
