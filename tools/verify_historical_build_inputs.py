"""Verify historical Agent inputs or receiver scan receipts from the immutable release revision.

These records describe an old build. They are not current evaluation results or
runtime inputs. The verifier never writes them to a build context or stdout.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess

try:
    from . import risk_acceptance as risk
except ImportError:
    import risk_acceptance as risk

ROOT = Path(__file__).resolve().parents[1]
FROZEN_REVISION = '0a09701632bca676bfb6be0bc8ed7d149750227b'
FROZEN_MANIFEST_SHA256 = '954a5d66c458a2a11da82ac37089eda632fcf300f60c4a5abfd2e5b67d9f81c6'
FROZEN_APPROVAL_SHA256 = '1882516ae1b258e1019768b1d011b76774f184da905ac3c4b4970697736e260f'
EVIDENCE = 'docs/evidence/optimization-20261026/historical-build-inputs'
MANIFEST = EVIDENCE + '/manifest.json'
APPROVAL = '.github/security-risk-acceptance.json'
DESTINATION = 'backend/evals/results'
RECEIVER = 'docs/evidence/runtime-support-security-20261110/'
RECEIVER_REVIEWS = {
    'receiver-review.md': 'a23bbb2c384b9bb1c7f2937d2ae2749f5cabc51311086839c2e48c76084f73d6',
    'gate-review/public-signing-fingerprint-review.json': '15c5a34a518a51ae1998c5f11e58ddcdabf4e62e164168f0a40ffdcd6b115edc',
    'gate-review/actual-receiver-contract.json': '03e28292eba59f7de2c9cee12f01bf62977cff877339f97d2603384744dd03d2',
}
RECEIVER_SCANS = {
    'before': 'cf7469bc2e2d1b407f0cf7864c3a0c717a958b3da2dd02dfaa84d6d55700ed13',
    'after': '0b49e56f25430cae0eb81c678e127956438fd448bfe72452fc1dac531c6861b4',
}
SUMMARY_BOUNDARY = ('Historical counts only. Local scanner metadata and raw findings are not redistributed. '
                    'No current image or security conclusion is asserted.')
SIGNING_BOUNDARY = ('The report paths and original hashes above identify the raw records at that immutable revision. '
                    'Current-source readers should use the redacted historical summaries cited by receiver-review.md.')


def scan_path(when):
    return RECEIVER + 'receiver-' + when + '-sqlite-removal-grype.json'

FILENAMES = frozenset({
    'business-v5-fixed.json', 'business-v5.json', 'java-api-v5-current.json', 'java-api-v5.json',
    'rag-public-source-regression-2026-09-01.stderr.log', 'rag-public-source-regression-2026-09-01.stdout.log',
    'rag-static-v1-current-2026-09-01.json', 'rag-static-v1-current-2026-09-01.md',
    'rag-static-v1-current-2026-09-01.stderr.log', 'rag-static-v1-current-2026-09-01.stdout.log',
    'travel-rag-static-v1-1-dense-chroma-2026-08-31.json', 'travel-rag-static-v1-1-dense-chroma-2026-08-31.md',
})


def read_frozen(root, relative):
    allowed = {APPROVAL, MANIFEST, *(EVIDENCE + '/evals-results/' + name for name in FILENAMES)}
    allowed.update(RECEIVER + name for name in RECEIVER_REVIEWS)
    allowed.update(scan_path(when) for when in RECEIVER_SCANS)
    if relative not in allowed:
        raise RuntimeError('Historical object path is not allowlisted')
    result = subprocess.run(
        ['git', '--no-replace-objects', 'cat-file', 'blob', FROZEN_REVISION + ':' + relative],
        cwd=root, env={**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_TERMINAL_PROMPT': '0'},
        stdin=subprocess.DEVNULL, capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError('Historical Git object unavailable; use a full checkout containing v0.3.3')
    return result.stdout


def checked_current(root, relative):
    target = root / relative
    if (not target.resolve().is_relative_to(root) or not target.is_file()
            or any(p.is_symlink() for p in (target, *target.parents) if p.is_relative_to(root))):
        raise RuntimeError('Current historical contract is missing or not a regular repository file')
    return target.read_bytes()


def verify(root):
    root = Path(root).resolve()
    manifest = {}
    for path, expected in ((APPROVAL, FROZEN_APPROVAL_SHA256), (MANIFEST, FROZEN_MANIFEST_SHA256)):
        raw = read_frozen(root, path)
        if risk.digest(raw) != expected or checked_current(root, path) != raw:
            raise RuntimeError('Frozen historical contract differs; never rebaseline it')
        if path == APPROVAL:
            approval = json.loads(raw)
        else:
            manifest = json.loads(raw)
    if (manifest.get('schema_version') != 1 or manifest.get('historical_only') is not True
            or manifest.get('fresh_evaluation') is not False or manifest.get('approved_business_revision') != risk.APPROVED_REVISION
            or manifest.get('approved_image_id') != risk.APPROVED_IMAGE or manifest.get('approval_sha256') != FROZEN_APPROVAL_SHA256
            or manifest.get('application_hash_algorithm') != risk.APPLICATION_HASH_ALGORITHM):
        raise RuntimeError('Historical manifest scope differs')
    entries = manifest.get('files')
    if not isinstance(entries, list) or len(entries) != len(FILENAMES):
        raise RuntimeError('Exactly twelve historical inputs are required')
    seen = set()
    total = 0
    for entry in entries:
        destination = entry.get('destination', '')
        name = destination.rsplit('/', 1)[-1]
        source = EVIDENCE + '/evals-results/' + name
        image_path = '/app/evals/results/' + name
        if (name not in FILENAMES or name in seen or destination != DESTINATION + '/' + name
                or entry.get('source') != source or entry.get('image_path') != image_path):
            raise RuntimeError('Historical input list differs from exact reviewed paths')
        raw = read_frozen(root, source)
        expected = approval['approved_image']['application_file_sha256'].get(image_path)
        if (len(raw) != entry.get('bytes') or risk.digest(raw) != entry.get('raw_sha256')
                or not expected or expected != entry.get('approved_application_sha256')
                or risk.application_digest(image_path, raw) != expected):
            raise RuntimeError('Historical raw/approved application bytes differ')
        total += len(raw)
        seen.add(name)
    return {'status': 'verified_frozen_git_objects_without_staging', 'historical_only': True,
            'fresh_evaluation': False, 'revision': FROZEN_REVISION, 'files_verified': len(seen),
            'verified_bytes': total, 'files_restored': 0, 'approval_sha256': FROZEN_APPROVAL_SHA256,
            'manifest_sha256': FROZEN_MANIFEST_SHA256}


def verify_receiver(root):
    root = Path(root).resolve()
    documents = {}
    for name, digest in RECEIVER_REVIEWS.items():
        raw = read_frozen(root, RECEIVER + name)
        if risk.digest(raw) != digest:
            raise RuntimeError('Historical receiver review bytes differ')
        documents[name] = raw
    name = 'gate-review/actual-receiver-contract.json'
    if (checked_current(root, RECEIVER + name) != documents[name]
            or json.loads(documents[name])['raw_sha256'] != RECEIVER_SCANS['after']):
        raise RuntimeError('Retained historical receiver contract differs')
    name = 'gate-review/public-signing-fingerprint-review.json'
    previous_signing = json.loads(documents[name])
    current_signing = json.loads(checked_current(root, RECEIVER + name))
    if current_signing != {**previous_signing, 'historical_report_revision': FROZEN_REVISION,
                           'historical_report_boundary': SIGNING_BOUNDARY}:
        raise RuntimeError('Historical signing observations differ')
    current_review = checked_current(root, RECEIVER + 'receiver-review.md')
    counts = {}
    for when, expected in RECEIVER_SCANS.items():
        path = scan_path(when)
        raw = read_frozen(root, path)
        if risk.digest(raw) != expected:
            raise RuntimeError('Historical receiver report bytes differ')
        matches = json.loads(raw)['matches']
        levels = Counter(hit['vulnerability']['severity'] for hit in matches)
        summary = {'schema_version': 1, 'kind': 'historical_scan_summary',
                   'original_git_revision': FROZEN_REVISION, 'original_relative_path': path,
                   'original_sha256': expected, 'original_bytes': len(raw),
                   'finding_count': len(matches), 'severity_counts': dict(sorted(levels.items())),
                   'boundary': SUMMARY_BOUNDARY}
        relative = path[:-5] + '-summary.json'
        canonical = (json.dumps(summary, indent=2, ensure_ascii=False) + '\n').encode()
        if checked_current(root, relative) != canonical:
            raise RuntimeError('Public receiver summary differs from historical Git object')
        # Both the original evidence chain and its public summary links are retained.
        if (('(' + path.rsplit('/', 1)[1] + ')').encode() not in documents['receiver-review.md']
                or ('(' + relative.rsplit('/', 1)[1] + ')').encode() not in current_review):
            raise RuntimeError('Historical receiver evidence cross-reference differs')
        counts[when] = len(matches)
    return {'status': 'verified_historical_receiver_summaries', 'revision': FROZEN_REVISION,
            'historical_only': True, 'fresh_evaluation': False, 'files_verified': 5,
            'verified_summaries': 2, 'historical_counts': counts, 'files_restored': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope', choices=('agent', 'receiver'), default='agent')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    try:
        result = verify_receiver(ROOT) if args.scope == 'receiver' else verify(ROOT)
    except (OSError, RuntimeError, KeyError, ValueError) as error:
        result = {'status': 'blocked', 'error_type': type(error).__name__, 'fresh_evaluation': False}
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result))
    return int(result['status'] == 'blocked')


if __name__ == '__main__':
    raise SystemExit(main())
