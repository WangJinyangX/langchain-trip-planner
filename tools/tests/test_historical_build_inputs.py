"""Read-only history verification: pin the evidence, never copy it into an image."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import risk_acceptance as risk
from tools import verify_historical_build_inputs as helper


class HistoricalInputsTests(unittest.TestCase):
    def fixture(self, root, alter=None):
        entries = []
        image_files = {}
        for name in sorted(helper.FILENAMES):
            source = helper.EVIDENCE + '/evals-results/' + name
            p = root / source
            p.parent.mkdir(parents=True, exist_ok=True)
            raw = ('synthetic historical input: ' + name + '\r\n').encode()
            p.write_bytes(raw)
            image = '/app/evals/results/' + name
            image_files[image] = risk.application_digest(image, raw)
            entries.append({'source': source, 'destination': helper.DESTINATION + '/' + name, 'image_path': image,
                            'bytes': len(raw), 'raw_sha256': risk.digest(raw), 'approved_application_sha256': image_files[image]})
        if alter:
            alter(entries)
        approval = root / helper.APPROVAL
        approval.parent.mkdir()
        approval.write_text(json.dumps({'approved_image': {'application_file_sha256': image_files}}))
        approval_hash = risk.digest(approval.read_bytes())
        manifest = root / helper.MANIFEST
        manifest.write_text(json.dumps({'schema_version': 1, 'historical_only': True, 'fresh_evaluation': False,
            'approved_business_revision': risk.APPROVED_REVISION, 'approved_image_id': risk.APPROVED_IMAGE,
            'approval_sha256': approval_hash, 'application_hash_algorithm': risk.APPLICATION_HASH_ALGORITHM,
            'files': entries}))
        # Local disposable Git repository only. No network, signing or ambient worktree.
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                   GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                   GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
        def git(*args):
            return subprocess.check_output(['git', '-c', 'core.autocrlf=false', '-c', 'commit.gpgsign=false',
                *args], cwd=root, env=env, stderr=subprocess.PIPE)
        git('init', '--quiet'); git('add', '--', '.'); git('commit', '--quiet', '-m', 'synthetic immutable inputs')
        rev = git('rev-parse', 'HEAD').decode().strip()
        stack = ExitStack()
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        for key, val in (('FROZEN_REVISION', rev), ('FROZEN_APPROVAL_SHA256', approval_hash),
                         ('FROZEN_MANIFEST_SHA256', risk.digest(manifest.read_bytes()))):
            stack.enter_context(patch.object(helper, key, val))
        return stack, entries

    def test_reads_twelve_pinned_objects_and_preserves_arbitrary_existing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bindings, entries = self.fixture(root)
            with bindings:
                # Current public copies may be redacted; they cannot redefine history.
                (root / entries[0]['source']).write_bytes(b'public summary, not old bytes')
                result = helper.verify(root)
                self.assertEqual((12, 0, False), (result['files_verified'], result['files_restored'], result['fresh_evaluation']))
                self.assertFalse((root / helper.DESTINATION).exists())
                target = root / entries[0]['destination']; target.parent.mkdir(parents=True)
                target.write_bytes(b'existing user output'); helper.verify(root)
                self.assertEqual([target], list(target.parent.iterdir())); self.assertEqual(b'existing user output', target.read_bytes())

    def test_changed_current_contract_or_changed_pinned_bytes_fails_without_copying(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bindings, entries = self.fixture(root)
            with bindings:
                p = root / helper.APPROVAL; original = p.read_bytes(); p.write_bytes(original + b' ')
                with self.assertRaisesRegex(RuntimeError, 'contract differs'): helper.verify(root)
                p.write_bytes(original); reader = helper.read_frozen
                def altered(folder, rel):
                    raw = reader(folder, rel)
                    return raw + b'!' if rel == entries[0]['source'] else raw
                with patch.object(helper, 'read_frozen', side_effect=altered):
                    with self.assertRaisesRegex(RuntimeError, 'application bytes differ'): helper.verify(root)
                self.assertFalse((root / helper.DESTINATION).exists())

    def test_pinned_manifest_still_rejects_duplicates_redirects_and_rehashed_input(self):
        alterations = (lambda xs: xs.__setitem__(1, dict(xs[0])), lambda xs: xs[0].update(source='unreviewed.json'),
                       lambda xs: xs[0].update(destination='not-the-original-destination'), lambda xs: xs.pop(),
                       lambda xs: xs[0].update(raw_sha256='0' * 64))
        for alter in alterations:
            with self.subTest(alter=alter), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); bindings, _ = self.fixture(root, alter)
                with bindings, self.assertRaises(RuntimeError): helper.verify(root)
                self.assertFalse((root / helper.DESTINATION).exists())

    def test_missing_history_or_unlisted_object_fails_without_falling_back_to_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bindings, entries = self.fixture(root)
            with bindings:
                with self.assertRaisesRegex(RuntimeError, 'not allowlisted'): helper.read_frozen(root, 'unreviewed.json')
                with patch.object(helper, 'FROZEN_REVISION', 'f' * 40):
                    with self.assertRaisesRegex(RuntimeError, 'object unavailable'): helper.verify(root)
                self.assertTrue((root / entries[0]['source']).is_file())
                self.assertFalse((root / helper.DESTINATION).exists())


class HistoricalReceiverTests(unittest.TestCase):
    """Safe synthetic history; no scanner binaries, registry or external access."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.past = {}
        self.review = helper.RECEIVER + 'receiver-review.md'
        self.signing = helper.RECEIVER + 'gate-review/public-signing-fingerprint-review.json'
        self.contract = helper.RECEIVER + 'gate-review/actual-receiver-contract.json'
        scans = {}
        for when in helper.RECEIVER_SCANS:
            name = helper.scan_path(when)
            self.past[name] = json.dumps({'matches': [{'vulnerability': {'severity': 'Low'}}],
                                          'metadata': 'synthetic-local-only'}).encode()
            scans[when] = risk.digest(self.past[name])
        self.past[self.review] = ''.join('(' + helper.scan_path(k).rsplit('/', 1)[1] + ')\n'
                                          for k in scans).encode()
        self.past[self.signing] = b'{"observed":"synthetic original"}'
        self.past[self.contract] = json.dumps({'raw_sha256': scans['after']}).encode()
        self.revision = 'a' * 40
        for when in scans:
            name = helper.scan_path(when)
            self.write(name[:-5] + '-summary.json', (json.dumps({
                'schema_version': 1, 'kind': 'historical_scan_summary', 'original_git_revision': self.revision,
                'original_relative_path': name, 'original_sha256': scans[when],
                'original_bytes': len(self.past[name]), 'finding_count': 1,
                'severity_counts': {'Low': 1}, 'boundary': helper.SUMMARY_BOUNDARY}, indent=2) + '\n').encode())
        self.write(self.review, self.past[self.review].replace(b'-grype.json)', b'-grype-summary.json)'))
        self.write(self.contract, self.past[self.contract])
        self.write(self.signing, json.dumps({'observed': 'synthetic original', 'historical_report_revision': self.revision,
                                            'historical_report_boundary': helper.SIGNING_BOUNDARY}).encode())
        for k, value in (('FROZEN_REVISION', self.revision), ('RECEIVER_SCANS', scans),
                         ('RECEIVER_REVIEWS', {n: risk.digest(self.past[helper.RECEIVER+n])
                                              for n in helper.RECEIVER_REVIEWS})):
            self.enterPatch(patch.object(helper, k, value))
        self.reader = self.enterPatch(patch.object(helper, 'read_frozen', side_effect=lambda root, p: self.past[p]))

    def enterPatch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def write(self, name, data):
        path = self.root/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)

    def test_verifies_five_historical_objects_and_two_canonical_summaries_without_copying(self):
        proof = helper.verify_receiver(self.root)
        self.assertEqual((5, 2, 0, False), (proof['files_verified'], proof['verified_summaries'],
                                           proof['files_restored'], proof['fresh_evaluation']))
        self.assertEqual(5, self.reader.call_count)
        self.assertNotIn('synthetic-local-only', json.dumps(proof))
        for when in helper.RECEIVER_SCANS:
            self.assertFalse((self.root / helper.scan_path(when)).exists())

    def test_byte_change_in_each_old_object_refused_even_if_counts_unchanged(self):
        for path in self.past:
            with self.subTest(historical_kind=path.rsplit('/', 1)[-1]):
                raw = self.past[path]; self.past[path] = raw + b' '
                try:
                    with self.assertRaisesRegex(RuntimeError, 'bytes differ'):
                        helper.verify_receiver(self.root)
                finally:
                    self.past[path] = raw

    def test_wrong_revision_counts_raw_fields_and_noncanonical_current_summaries_rejected(self):
        for when in helper.RECEIVER_SCANS:
            path = helper.scan_path(when)[:-5] + '-summary.json'
            raw = (self.root/path).read_bytes()
            for key, value in [('original_git_revision', 'b'*40), ('severity_counts', {'Medium': 1}),
                               ('finding_count', 2), ('private_metadata', 'do not publish')]:
                changed = json.loads(raw); changed[key] = value
                with self.subTest(when=when, change=key):
                    self.write(path, (json.dumps(changed, indent=2) + '\n').encode())
                    with self.assertRaisesRegex(RuntimeError, 'summary differs'):
                        helper.verify_receiver(self.root)
            self.write(path, raw+b' ')
            with self.assertRaisesRegex(RuntimeError, 'summary differs'):
                helper.verify_receiver(self.root)
            self.write(path, raw)

    def test_replaced_reviews_and_retained_contract_remain_bound(self):
        for path in (self.review, self.signing, self.contract):
            raw = (self.root/path).read_bytes()
            self.write(path, b'{}')
            with self.subTest(path=path.rsplit('/', 1)[-1]), self.assertRaises(RuntimeError):
                helper.verify_receiver(self.root)
            self.write(path,raw)

    def test_missing_history_has_no_fallback_even_if_raw_file_exists_in_worktree(self):
        for name, data in self.past.items(): self.write(name, data)
        self.reader.side_effect = RuntimeError('Historical Git object unavailable')
        with self.assertRaisesRegex(RuntimeError, 'object unavailable'):
            helper.verify_receiver(self.root)


if __name__ == '__main__':
    unittest.main()
