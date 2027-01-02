"""Distribution calibration must not hide unrelated or still-vulnerable findings."""
from datetime import date
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import tarfile
import unittest
from unittest.mock import patch

from tools import image_policy


class DistributionPolicyTests(unittest.TestCase):
    def test_policy_hashes_recipe_archive_bytes_without_text_normalization(self):
        policy, _, _ = self.bound_sample('not_affected_build_configuration')
        archive = b'\x1f\x8b\x08\r\n'
        policy['source_bindings']['recipe.tar.gz'] = hashlib.sha256(archive).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'review.md').write_bytes(b'reviewed boundary\r\n')
            path = root / 'policy.json'
            path.write_text(json.dumps(policy))
            recipe = root / 'recipe.tar.gz'
            recipe.write_bytes(archive)
            image_policy.load_policy(path, root)
            recipe.write_bytes(archive.replace(b'\r\n', b'\n'))
            with self.assertRaisesRegex(RuntimeError, 'binding changed: recipe.tar.gz'):
                image_policy.load_policy(path, root)

    def bound_sample(self, classification):
        policy, match, evidence = self.sample()
        entry = policy['assessments'][0]
        policy.update(schema_version=2, review_policy='source_and_artifact_bound',
                      source_bindings={'review.md': hashlib.sha256(b'reviewed boundary\n').hexdigest()})
        entry.update(classification=classification, review_record='review.md')
        if classification == 'not_affected_execution_path':
            entry['requires_source_lf_sha256'] = {
                '/app/app/main.py': hashlib.sha256(b'embedded = True\n').hexdigest(),
                '/usr/local/lib/python3.13/site-packages/reviewed/client.py': hashlib.sha256(b'client_only = True\n').hexdigest()}
            evidence['source_lf_sha256'] = dict(entry['requires_source_lf_sha256'])
        else:
            entry.update(file_sha256={'/usr/lib/libc.so.6': hashlib.sha256(b'exact ELF').hexdigest()},
                         requires_architecture='amd64')
            evidence.update(file_sha256=dict(entry['file_sha256']), architecture='amd64')
        return policy, match, evidence

    def sample(self):
        entry = {'distribution': 'debian', 'release': '13', 'artifact_type': 'deb',
                 'artifact_versions': {'libc6': '2.41-12+deb13u4'},
                 'requires_dpkg': {'libc6': '2.41-12+deb13u4'},
                 'ids': ['CVE-2026-5435'], 'classification': 'still_vulnerable_vendor_minor',
                 'vendor_status': 'vulnerable', 'vendor_severity': 'minor_no_dsa', 'references': ['https://security-tracker.debian.org/tracker/CVE-2026-5435'],
                 'reason': 'Exact Debian no-dsa Minor assessment, retaining vulnerable status'}
        match = {'artifact': {'name': 'libc6', 'version': '2.41-12+deb13u4', 'type': 'deb'},
                 'vulnerability': {'id': 'CVE-2026-5435', 'severity': 'High'}}
        evidence = {'distribution': 'debian', 'release': '13', 'packages': {'libc6': '2.41-12+deb13u4'}}
        return {'assessments': [entry]}, match, evidence

    def test_minor_remains_vulnerable_and_unknown_versions_ids_or_release_are_not_allowed(self):
        policy, match, evidence = self.sample()
        self.assertIsNone(image_policy.assess(policy, match, evidence))
        acceptance = {'status': 'effective_temporary_acceptance_still_vulnerable', 'allowed_cve_ids': ['CVE-2026-5435']}
        self.assertEqual('still_vulnerable_vendor_minor', image_policy.assess(policy, match, evidence, acceptance))
        self.assertEqual('vulnerable', policy['assessments'][0]['vendor_status'])
        for key, value in [('id', 'CVE-2099-9999')]:
            modified = json.loads(json.dumps(match)); modified['vulnerability'][key] = value
            self.assertIsNone(image_policy.assess(policy, modified, evidence, acceptance))
        modified = json.loads(json.dumps(match)); modified['artifact']['version'] = '2.41-12+deb13u5'
        self.assertIsNone(image_policy.assess(policy, modified, evidence, acceptance))
        evidence['release'] = '12'
        self.assertIsNone(image_policy.assess(policy, match, evidence, acceptance))
        self.assertIsNone(image_policy.assess(None, match, evidence))

    def test_backport_requires_actual_installed_revision_and_absence_is_not_assumed(self):
        policy, match, evidence = self.sample()
        policy['assessments'][0]['classification'] = 'fixed_by_distribution_backport'
        evidence['packages']['libc6'] = '2.41-12+deb13u3'
        self.assertIsNone(image_policy.assess(policy, match, evidence))
        evidence['packages']['libc6'] = '2.41-12+deb13u4'
        policy['assessments'][0]['classification'] = 'not_affected_component_absent'
        policy['assessments'][0]['absent_paths'] = ['/usr/bin/infocmp']
        self.assertIsNone(image_policy.assess(policy, match, evidence))
        evidence['absent_paths'] = ['/usr/bin/infocmp']
        self.assertEqual('not_affected_component_absent', image_policy.assess(policy, match, evidence))
        policy['assessments'][0]['file_sha256'] = {'/usr/lib/reviewed.so': 'reviewed-bytes'}
        self.assertIsNone(image_policy.assess(policy, match, evidence))
        evidence['file_sha256'] = {'/usr/lib/reviewed.so': 'reviewed-bytes'}
        self.assertEqual('not_affected_component_absent', image_policy.assess(policy, match, evidence))
        evidence['file_sha256']['/usr/lib/reviewed.so'] = 'changed-bytes'
        self.assertIsNone(image_policy.assess(policy, match, evidence))

    def test_expired_changed_source_or_dishonest_minor_status_fails_closed(self):
        policy, _, _ = self.sample()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'Dockerfile').write_bytes(b'FROM reviewed\n')
            policy.update({'schema_version': 1, 'expires_on': '2026-11-09', 'source_bindings': {'Dockerfile': hashlib.sha256(b'FROM reviewed\n').hexdigest()}})
            path = root / 'policy.json'; path.write_text(json.dumps(policy))
            self.assertTrue(image_policy.load_policy(path, root, today=date(2026, 10, 26)))
            with self.assertRaises(RuntimeError): image_policy.load_policy(path, root, today=date(2026, 11, 10))
            policy['assessments'][0]['vendor_status'] = 'fixed'; path.write_text(json.dumps(policy))
            with self.assertRaises(RuntimeError): image_policy.load_policy(path, root, today=date(2026, 10, 26))
            (root / 'Dockerfile').write_bytes(b'FROM changed\n')
            with self.assertRaises(RuntimeError): image_policy.load_policy(path, root, today=date(2026, 10, 26))

    def test_source_bound_review_survives_calendar_but_new_cve_version_or_elf_still_blocks(self):
        policy, match, evidence = self.sample()
        entry = policy['assessments'][0]
        entry.update(classification='fixed_by_pinned_security_upgrade', vendor_status='fixed',
                     file_sha256={'/lib/reviewed.so': hashlib.sha256(b'patched ELF').hexdigest()})
        evidence['file_sha256'] = dict(entry['file_sha256'])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root/'Dockerfile').write_bytes(b'FROM reviewed\n')
            policy.update(schema_version=2, review_policy='source_and_artifact_bound',
                          source_bindings={'Dockerfile': hashlib.sha256(b'FROM reviewed\n').hexdigest()})
            path = root/'policy.json'; path.write_text(json.dumps(policy))
            verified = image_policy.load_policy(path, root, today=date(2040, 1, 1))
            self.assertEqual('fixed_by_pinned_security_upgrade', image_policy.assess(verified, match, evidence))
            for field, value in [('id', 'CVE-2040-NEW'), ('version', 'new-package-version')]:
                changed = json.loads(json.dumps(match))
                changed['vulnerability' if field=='id' else 'artifact'][field] = value
                self.assertIsNone(image_policy.assess(verified, changed, evidence))
            evidence['file_sha256']['/lib/reviewed.so'] = 'different ELF'
            self.assertIsNone(image_policy.assess(verified, match, evidence))
            entry['classification'] = 'still_vulnerable_vendor_minor'; path.write_text(json.dumps(policy))
            with self.assertRaisesRegex(RuntimeError, 'cannot accept an unfixed'):
                image_policy.load_policy(path, root, today=date(2040, 1, 1))
            entry['classification'] = 'fixed_by_pinned_security_upgrade'; path.write_text(json.dumps(policy))
            (root/'Dockerfile').write_bytes(b'FROM changed\n')
            with self.assertRaisesRegex(RuntimeError, 'source binding changed'):
                image_policy.load_policy(path, root, today=date(2040, 1, 1))

    def test_execution_path_requires_frozen_review_and_actual_application_and_dependency_sources(self):
        policy, match, evidence = self.bound_sample('not_affected_execution_path')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root/'review.md').write_bytes(b'reviewed boundary\n')
            path = root/'policy.json'; path.write_text(json.dumps(policy))
            verified = image_policy.load_policy(path, root)
            self.assertEqual('not_affected_execution_path', image_policy.assess(verified, match, evidence))
            for source in evidence['source_lf_sha256']:
                for value in (None, hashlib.sha256(b'changed source').hexdigest()):
                    changed = deepcopy(evidence)
                    if value is None: del changed['source_lf_sha256'][source]
                    else: changed['source_lf_sha256'][source] = value
                    self.assertIsNone(image_policy.assess(verified, match, changed))
            for field in ('review_record', 'requires_source_lf_sha256'):
                invalid = deepcopy(policy); del invalid['assessments'][0][field]
                self.assertIsNone(image_policy.assess(invalid, match, evidence))
                path.write_text(json.dumps(invalid))
                with self.assertRaises(RuntimeError): image_policy.load_policy(path, root)
            invalid = deepcopy(policy); invalid['assessments'][0]['review_record'] = 'unfrozen.md'
            self.assertIsNone(image_policy.assess(invalid, match, evidence))
            invalid = deepcopy(policy)
            del invalid['assessments'][0]['requires_source_lf_sha256']['/app/app/main.py']
            self.assertIsNone(image_policy.assess(invalid, match, evidence))
            (root/'review.md').write_bytes(b'changed review\n'); path.write_text(json.dumps(policy))
            with self.assertRaisesRegex(RuntimeError, 'source binding changed'):
                image_policy.load_policy(path, root)

    def test_agent_cmse_review_is_limited_to_the_amd64_runtime(self):
        root = Path(__file__).resolve().parents[2]
        policy = image_policy.load_policy(root / '.github/security-vendor-remediated.json', root)
        review = json.loads((root / 'docs/evidence/security-v0.5.0/agent-gcc-cmse.json').read_bytes())
        evidence = dict(review['runtime'], distribution='debian', release='13', architecture='amd64')
        versions = {'gcc-14': '14.2.0-19', 'gcc-14-base': '14.2.0-19',
                    'libgcc-s1': '14.2.0-19', 'libstdc++6': '14.2.0-19+trip3'}
        for name, version in versions.items():
            with self.subTest(artifact=name):
                match = {'artifact': {'type': 'deb', 'name': name, 'version': version},
                         'vulnerability': {'id': 'CVE-2026-159686'}}
                self.assertEqual('not_affected_build_configuration', image_policy.assess(policy, match, evidence))
                for change in ({'architecture': 'arm64'}, {'release': '12'}):
                    self.assertIsNone(image_policy.assess(policy, match, {**evidence, **change}))
                for compiler in review['excluded_packages']:
                    packages = {**evidence['packages'], compiler: '14.2.0-19'}
                    self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'packages': packages}))
                for package in evidence['packages']:
                    packages = {**evidence['packages'], package: '14.2.0-20'}
                    self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'packages': packages}))
                for path in evidence['absent_paths']:
                    remaining = [item for item in evidence['absent_paths'] if item != path]
                    self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'absent_paths': remaining}))
                for path in evidence['file_sha256']:
                    hashes = {**evidence['file_sha256'], path: '0' * 64}
                    self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'file_sha256': hashes}))
                for change in ({'version': version + '.1'}, {'name': 'gcc-14-cross'}, {'type': 'binary'}):
                    other = {**match, 'artifact': {**match['artifact'], **change}}
                    self.assertIsNone(image_policy.assess(policy, other, evidence))
                other = {**match, 'vulnerability': {'id': 'CVE-2026-00000'}}
                self.assertIsNone(image_policy.assess(policy, other, evidence))

    def test_agent_openssl_review_requires_complete_runtime_and_exact_advisories(self):
        root = Path(__file__).resolve().parents[2]
        policy = image_policy.load_policy(root / '.github/security-vendor-remediated.json', root)
        reviews = root / 'docs/evidence/security-v0.5.0'
        review = json.loads((reviews / 'agent-openssl-december.json').read_bytes())
        previous = json.loads((reviews / 'agent-openssl-3.5.10.json').read_bytes())
        evidence = dict(review['required_runtime'], distribution='debian', release='13', architecture='amd64')
        old = dict(previous['required_runtime'], distribution='debian', release='13', architecture='amd64')
        self.assertEqual(set(evidence['packages']), {'libssl3t64', 'openssl', 'openssl-provider-legacy'})
        for package, version in evidence['packages'].items():
            match = {'artifact': {'type': 'deb', 'name': package, 'version': version},
                     'vulnerability': {'id': 'CVE-2026-107496'}}
            self.assertIsNone(image_policy.assess(policy, match, evidence))
            for advisory in ('CVE-2026-121481', 'CVE-2026-95690', 'CVE-2026-120664',
                             'CVE-2026-133887', 'CVE-2026-72896', 'CVE-2026-107495', 'CVE-2026-136763'):
                match['vulnerability']['id'] = advisory
                self.assertEqual('fixed_by_distribution_backport', image_policy.assess(policy, match, evidence))
                old_match = dict(match, artifact=dict(match['artifact'], version=old['packages'][package]))
                self.assertIsNone(image_policy.assess(policy, old_match, old))
            changed = dict(evidence, packages={**evidence['packages'], package: '3.5.9-1~deb13u1+trip7'})
            self.assertIsNone(image_policy.assess(policy, match, changed))
            for path in evidence['file_sha256']:
                changed = dict(evidence, file_sha256={**evidence['file_sha256'], path: '0' * 64})
                self.assertIsNone(image_policy.assess(policy, match, changed), path)
            for path in evidence['absent_paths']:
                changed = dict(evidence, absent_paths=set(evidence['absent_paths']) - {path})
                self.assertIsNone(image_policy.assess(policy, match, changed), path)

    def test_agent_perl_yaml_requires_absent_modules_and_providers(self):
        root = Path(__file__).resolve().parents[2]
        policy = image_policy.load_policy(root / '.github/security-vendor-remediated.json', root)
        version = '5.40.1-6+deb13u1'
        paths = ['/usr/bin/perl', '/usr/bin/perl5.40.1']
        for directory in ('/usr/lib/x86_64-linux-gnu/perl-base', '/usr/share/perl/5.40.1',
                          '/usr/share/perl/5.40', '/usr/share/perl5'):
            paths.extend([directory + '/CPAN/Meta/YAML.pm', directory + '/YAML/Tiny.pm'])
        for cve in ('CVE-2026-147836', 'CVE-2026-147837'):
            entry, = [item for item in policy['assessments'] if cve in item['ids']]
            match = {'artifact': {'type': 'deb', 'name': 'perl-base', 'version': version},
                     'vulnerability': {'id': cve}}
            evidence = {'distribution': 'debian', 'release': '13', 'architecture': 'amd64',
                        'packages': {'perl-base': version}, 'absent_paths': paths, 'file_sha256': entry['file_sha256']}
            self.assertEqual('not_affected_component_absent', image_policy.assess(policy, match, evidence))
            for path in paths:
                changed = dict(evidence, absent_paths=set(paths) - {path})
                self.assertIsNone(image_policy.assess(policy, match, changed), path)
            for provider in ('perl', 'perl-modules-5.40', 'libcpan-meta-yaml-perl', 'libyaml-tiny-perl'):
                changed = dict(evidence, packages={'perl-base': version, provider: 'installed'})
                self.assertIsNone(image_policy.assess(policy, match, changed), provider)
            for path in ('/var/lib/dpkg/info/perl-base.list', '/usr/local/share/tripplanner/restricted-runtime-tools.json'):
                changed = dict(evidence, file_sha256={**evidence['file_sha256'], path: '0' * 64})
                self.assertIsNone(image_policy.assess(policy, match, changed), path)
            for field in ('file_sha256', 'architecture', 'packages'):
                changed = evidence.copy()
                del changed[field]
                self.assertIsNone(image_policy.assess(policy, match, changed), field)

    def test_agent_perl_advisories_require_all_seven_modules_and_providers_absent(self):
        root = Path(__file__).resolve().parents[2]
        policy = image_policy.load_policy(root / '.github/security-vendor-remediated.json', root)
        version = '5.40.1-6+deb13u1'
        paths = ['/usr/bin/perl', '/usr/bin/perl5.40.1']
        for directory in ('/usr/lib/x86_64-linux-gnu/perl-base', '/usr/share/perl/5.40.1',
                          '/usr/share/perl/5.40', '/usr/share/perl5', '/usr/lib/x86_64-linux-gnu/perl/5.40.1'):
            paths.extend(f'{directory}/{module}.pm' for module in (
                'JSON/PP', 'Net/Cmd', 'Net/Config', 'Net/FTP', 'Net/NNTP', 'Net/SMTP', 'Time/Local'))
        for number in (118860, 118861, 118862, 118863, 118864, 140091, 160808,
                       160809, 160810, 160812, 160813, 161207, 162488, 93469):
            cve = f'CVE-2026-{number}'
            entry, = [item for item in policy['assessments'] if cve in item['ids']]
            match = {'artifact': {'type': 'deb', 'name': 'perl-base', 'version': version},
                     'vulnerability': {'id': cve}}
            evidence = {'distribution': 'debian', 'release': '13', 'architecture': 'amd64',
                        'packages': {'perl-base': version}, 'absent_paths': paths, 'file_sha256': entry['file_sha256']}
            self.assertEqual('not_affected_component_absent', image_policy.assess(policy, match, evidence))
            for path in paths:
                incomplete = dict(evidence, absent_paths=[p for p in paths if p != path])
                self.assertIsNone(image_policy.assess(policy, match, incomplete), (cve, path))
            for package in ('perl', 'perl-modules-5.40', 'libjson-pp-perl', 'libnet-perl', 'libtime-local-perl'):
                installed = dict(evidence, packages={'perl-base': version, package: 'installed'})
                self.assertIsNone(image_policy.assess(policy, match, installed), (cve, package))
            for field in ('architecture', 'packages', 'file_sha256'):
                partial = evidence.copy()
                del partial[field]
                self.assertIsNone(image_policy.assess(policy, match, partial), (cve, field))
            for path in ('/var/lib/dpkg/info/perl-base.list', '/usr/local/share/tripplanner/restricted-runtime-tools.json'):
                changed = dict(evidence, file_sha256={**entry['file_sha256'], path: '0' * 64})
                self.assertIsNone(image_policy.assess(policy, match, changed), (cve, path))

    def test_agent_resolver_review_requires_positive_image_evidence_for_both_packages(self):
        root = Path(__file__).resolve().parents[2]
        policy = image_policy.load_policy(root / '.github/security-vendor-remediated.json', root)
        cve = 'CVE-2026-148716'
        entry, = [item for item in policy['assessments'] if cve in item['ids']]
        evidence = {'distribution': 'debian', 'release': '13', 'architecture': 'amd64',
                    'packages': entry['requires_dpkg'], 'file_sha256': entry['file_sha256'],
                    'source_lf_sha256': entry['requires_source_lf_sha256'], 'environment_names': ['RES_OPTIONS']}
        for name in ('libc6', 'libc-bin'):
            match = {'artifact': {'type': 'deb', 'name': name, 'version': '2.41-12+deb13u6+trip6'},
                     'vulnerability': {'id': cve}}
            self.assertIsNone(image_policy.assess(policy, match, evidence))
            self.assertIsNone(image_policy.assess(policy, match, dict(evidence, res_noaaaa_cleared=False)))
            actual = dict(evidence, res_noaaaa_cleared=True)
            self.assertEqual('not_affected_execution_path', image_policy.assess(policy, match, actual))
            for field in ('file_sha256', 'source_lf_sha256', 'architecture', 'packages'):
                changed = actual.copy()
                del changed[field]
                self.assertIsNone(image_policy.assess(policy, match, changed))

    def test_configuration_requires_elf_architecture_and_exact_artifact_version(self):
        policy, match, evidence = self.bound_sample('not_affected_build_configuration')
        self.assertEqual('not_affected_build_configuration', image_policy.assess(policy, match, evidence))
        for field, value in [('architecture', 'ppc64le'), ('architecture', None),
                             ('file_sha256', {}), ('packages', {'libc6': 'different revision'})]:
            changed = deepcopy(evidence); changed[field] = value
            self.assertIsNone(image_policy.assess(policy, match, changed))
        for field, value in [('name', 'unrelated-package'), ('version', 'different revision'), ('type', 'python')]:
            changed = deepcopy(match); changed['artifact'][field] = value
            self.assertIsNone(image_policy.assess(policy, changed, evidence))
        changed = deepcopy(match); changed['vulnerability']['id'] = 'raw-unknown-CVE'
        self.assertIsNone(image_policy.assess(policy, changed, evidence))
        for field in ('review_record', 'file_sha256', 'requires_architecture'):
            invalid = deepcopy(policy); del invalid['assessments'][0][field]
            self.assertIsNone(image_policy.assess(invalid, match, evidence))

    def test_empty_btmp_hash_does_not_replace_mode_uid_gid_configuration_evidence(self):
        policy, match, evidence = self.bound_sample('not_affected_build_configuration')
        entry = policy['assessments'][0]
        del entry['requires_architecture']
        entry['file_sha256'] = {'/var/log/btmp': hashlib.sha256(b'').hexdigest(),
                                '/etc/login.defs': hashlib.sha256(b'LOG_UNKFAIL_ENAB no\n').hexdigest()}
        entry['requires_file_metadata'] = {'/var/log/btmp': {'mode': 0o660, 'uid': 0, 'gid': 43}}
        evidence.update(file_sha256=dict(entry['file_sha256']), file_metadata=deepcopy(entry['requires_file_metadata']))
        self.assertEqual('not_affected_build_configuration', image_policy.assess(policy, match, evidence))
        for field, value in [('mode', 0o666), ('uid', 1000), ('gid', 0)]:
            changed = deepcopy(evidence); changed['file_metadata']['/var/log/btmp'][field] = value
            self.assertIsNone(image_policy.assess(policy, match, changed))
            changed = deepcopy(evidence); del changed['file_metadata']['/var/log/btmp'][field]
            self.assertIsNone(image_policy.assess(policy, match, changed))
            invalid = deepcopy(policy); del invalid['assessments'][0]['requires_file_metadata']['/var/log/btmp'][field]
            self.assertIsNone(image_policy.assess(invalid, match, evidence))
        invalid = deepcopy(policy); del invalid['assessments'][0]['file_sha256']['/var/log/btmp']
        self.assertIsNone(image_policy.assess(invalid, match, evidence))
        changed = deepcopy(evidence); changed['file_sha256']['/etc/login.defs'] = hashlib.sha256(b'LOG_UNKFAIL_ENAB yes\n').hexdigest()
        self.assertIsNone(image_policy.assess(policy, match, changed))

    def test_new_classifications_require_schema_two_and_cannot_become_vulnerable_acceptance(self):
        for classification in image_policy.BOUND_NOT_AFFECTED:
            policy, match, evidence = self.bound_sample(classification)
            policy['schema_version'] = 1
            self.assertIsNone(image_policy.assess(policy, match, evidence))
        policy, match, evidence = self.sample()
        acceptance = {'status': 'effective_temporary_acceptance_still_vulnerable', 'allowed_cve_ids': []}
        self.assertIsNone(image_policy.assess(policy, match, evidence, acceptance))

    def test_stopped_inventory_retains_raw_lf_metadata_and_architecture_without_environment_values(self):
        paths = {
            '/var/lib/dpkg/status': b'Package: libc6\nVersion: reviewed\nStatus: install ok installed\n',
            '/usr/lib/os-release': b'ID=debian\nVERSION_ID="13"\n',
            '/app/app/main.py': b'first = 1\r\nsecond = 2\r\n',
            '/var/log/btmp': b''}
        calls = []
        def docker(command, **kwargs):
            calls.append(command)
            if command[1] == 'rm':
                self.assertEqual(['docker', 'rm', '--volumes', 'a' * 64], command)
                return type('Result', (), {'returncode': 0})()
            if command[1] == 'create':
                return type('Result', (), {'returncode': 0, 'stdout': 'a' * 64 + '\n'})()
            if command[1] == 'cp':
                path = command[-2].split(':', 1)[1]
                payload = io.BytesIO()
                with tarfile.open(fileobj=payload, mode='w') as archive:
                    member = tarfile.TarInfo(Path(path).name)
                    member.size = len(paths[path]); member.mode = 0o660; member.uid = 0; member.gid = 43
                    archive.addfile(member, io.BytesIO(paths[path]))
                return type('Result', (), {'returncode': 0, 'stdout': payload.getvalue()})()
            field = command[-2]
            if field == '{{json .Config.Env}}': value = '["PRIVATE_KEY=never-persist-this-secret"]'
            elif field == '{{json .Architecture}}': value = '"amd64"'
            else: self.fail('Unexpected Docker operation')
            return type('Result', (), {'returncode': 0, 'stdout': value})()
        policy = {'assessments': [{'requires_source_lf_sha256': {'/app/app/main.py': 'requested'},
                                   'requires_file_metadata': {'/var/log/btmp': {}}}]}
        with tempfile.TemporaryDirectory() as folder, patch.object(image_policy.subprocess, 'run', side_effect=docker):
            evidence = image_policy.inventory('sha256:fixture', policy, Path(folder))
            self.assertEqual(hashlib.sha256(paths['/app/app/main.py']).hexdigest(), evidence['file_sha256']['/app/app/main.py'])
            self.assertEqual(hashlib.sha256(b'first = 1\nsecond = 2\n').hexdigest(), evidence['source_lf_sha256']['/app/app/main.py'])
            self.assertEqual({'mode': 0o660, 'uid': 0, 'gid': 43}, evidence['file_metadata']['/var/log/btmp'])
            self.assertEqual('amd64', evidence['architecture'])
            self.assertEqual(['PRIVATE_KEY'], evidence['environment_names'])
            self.assertNotIn('never-persist-this-secret', (Path(folder)/'distribution-inventory.json').read_text())
            self.assertFalse(any(command[1] in ('start', 'run', 'exec') for command in calls))
            self.assertEqual(1, sum(c[1] == 'rm' for c in calls))

    def test_export_resolves_parent_and_soname_links_without_host_extraction(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rootfs.tar'
            with tarfile.open(path, 'w') as archive:
                for name, target in [('lib', 'usr/lib'),
                                     ('usr/lib/libreviewed.so.1', 'libreviewed.so.1.2')]:
                    member = tarfile.TarInfo(name)
                    member.type = tarfile.SYMTYPE; member.linkname = target
                    archive.addfile(member)
                member = tarfile.TarInfo('usr/lib/libreviewed.so.1.2')
                member.size = 8; member.mode = 0o640; member.uid = 7; member.gid = 8
                archive.addfile(member, io.BytesIO(b'ELFbytes'))
            result = image_policy.exported_requested_files(path, ['/lib/libreviewed.so.1', '/usr/bin/removed'])
            self.assertEqual((b'ELFbytes', {'mode': 0o640, 'uid': 7, 'gid': 8}), result['/lib/libreviewed.so.1'])
            self.assertIsNone(result['/usr/bin/removed'])
            self.assertEqual(['rootfs.tar'], [p.name for p in Path(folder).iterdir()])

    def test_docker_cp_not_found_needs_stopped_export_confirmation(self):
        paths = {'/var/lib/dpkg/status': b'Package: fixture\nVersion: 1\nStatus: install ok installed\n',
                 '/usr/lib/os-release': b'ID=debian\nVERSION_ID="13"\n'}
        calls = []
        def docker(command, **kwargs):
            calls.append(command)
            if command[1] == 'rm':
                self.assertEqual(['docker', 'rm', '--volumes', 'a' * 64], command)
                return type('Result', (), {'returncode': 0})()
            if command[1] == 'create':
                return type('Result', (), {'returncode': 0, 'stdout': 'a' * 64 + '\n'})()
            if command[1] == 'cp':
                requested = command[-2].split(':', 1)[1]
                if requested not in paths:
                    return type('Result', (), {'returncode': 1, 'stderr': b'Could not find the file'})()
                payload = io.BytesIO()
                with tarfile.open(fileobj=payload, mode='w') as archive:
                    member = tarfile.TarInfo(Path(requested).name); member.size = len(paths[requested])
                    archive.addfile(member, io.BytesIO(paths[requested]))
                return type('Result', (), {'returncode': 0, 'stdout': payload.getvalue()})()
            if command[1] == 'export':
                with tarfile.open(command[3], 'w') as archive:
                    member = tarfile.TarInfo('usr/lib/present.so'); member.size = 7
                    archive.addfile(member, io.BytesIO(b'present'))
                    member = tarfile.TarInfo('usr/lib/alias.so'); member.type = tarfile.SYMTYPE
                    member.linkname = 'present.so'; archive.addfile(member)
                return type('Result', (), {'returncode': 0})()
            value = '[]' if command[-2] == '{{json .Config.Env}}' else '"amd64"'
            return type('Result', (), {'returncode': 0, 'stdout': value})()
        policy = {'assessments': [{'absent_paths': ['/usr/lib/alias.so', '/usr/bin/removed']}]}
        with tempfile.TemporaryDirectory() as folder, patch.object(image_policy.subprocess, 'run', side_effect=docker):
            evidence = image_policy.inventory('sha256:fixture', policy, Path(folder))
            self.assertEqual(['/usr/bin/removed'], evidence['absent_paths'])
            self.assertEqual(hashlib.sha256(b'present').hexdigest(), evidence['file_sha256']['/usr/lib/alias.so'])
            self.assertEqual(1, sum(command[1] == 'export' for command in calls))
            self.assertFalse(any(command[1] in ('start', 'run', 'exec') for command in calls))
            self.assertEqual(1, sum(c[1] == 'rm' for c in calls))

    def test_expanding_image_link_is_not_misreported_as_absent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rootfs.tar'
            with tarfile.open(path, 'w') as archive:
                member = tarfile.TarInfo('loop'); member.type = tarfile.SYMTYPE
                member.linkname = 'loop/child'; archive.addfile(member)
            with self.assertRaisesRegex(RuntimeError, 'Too many image export link traversals'):
                image_policy.exported_requested_files(path, ['/loop/file'])


class AlpineOpenSslTests(unittest.TestCase):
    def test_only_reviewed_openssl_matches_with_exact_installed_bytes_apply(self):
        root = Path(__file__).resolve().parents[2]
        policy = image_policy.load_policy(root / '.github/security-vendor-policy-alpine-openssl.json', root)
        openssl = [e for e in policy['assessments'] if e['classification'] == 'fixed_by_distribution_backport']
        self.assertCountEqual([list(e['artifact_versions']) for e in openssl],
                              [['openssl'], ['libssl3'], ['libcrypto3']])
        for entry in openssl:
            name, = entry['artifact_versions']
            version = entry['artifact_versions'][name]
            upstream = '' if name == 'openssl' else '&upstream=openssl'
            match = {'artifact': {'name': name, 'version': version, 'type': 'apk',
                                  'purl': f'pkg:apk/alpine/{name}@{version}?arch=x86_64&distro=alpine-3.24.4{upstream}',
                                  'locations': [{'path': '/lib/apk/db/installed', 'accessPath': '/lib/apk/db/installed',
                                                 'annotations': {'evidence': 'primary'}}]},
                     'vulnerability': {'id': 'CVE-2026-124709'}}
            evidence = {'distribution': 'alpine', 'release': '3.24.4', 'architecture': 'amd64',
                        'package_manager': 'apk', 'apk_architecture': 'x86_64',
                        'packages': {**entry['requires_apk'], 'unrelated': '1.0-r0'},
                        'apk_package_architectures': {**entry['requires_apk_architectures'], 'unrelated': 'noarch'},
                        'elf_paths': entry['requires_elf_paths'], 'file_sha256': entry['file_sha256']}
            with self.subTest(package=name):
                self.assertEqual('fixed_by_distribution_backport', image_policy.assess(policy, match, evidence))
                for repaired in ('CVE-2026-107494', 'CVE-2026-84786', 'CVE-2026-95690', 'CVE-2026-120664'):
                    self.assertEqual('fixed_by_distribution_backport', image_policy.assess(
                        policy, {**match, 'vulnerability': {'id': repaired}}, evidence))
                unseen = {**match, 'vulnerability': {'id': 'CVE-unreviewed'}}
                self.assertIsNone(image_policy.assess(policy, unseen, evidence))
                self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'packages': {}}))
                self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'apk_architecture': 'aarch64'}))
                for path in entry['file_sha256']:
                    corrupted = {**evidence, 'file_sha256': {**evidence['file_sha256'], path: '0' * 64}}
                    self.assertIsNone(image_policy.assess(policy, match, corrupted))
                spoofed = {**match, 'artifact': {**match['artifact'], 'locations': []}}
                self.assertIsNone(image_policy.assess(policy, spoofed, evidence))


class BusyBoxConfigurationTests(unittest.TestCase):
    def test_only_dynamic_runtime_with_reviewed_build_and_applet_list(self):
        root = Path(__file__).resolve().parents[2]
        for filename in ('security-vendor-policy-alpine-openssl.json', 'security-vendor-policy-receiver.json'):
            policy = image_policy.load_policy(root / '.github' / filename, root)
            entry, = [e for e in policy['assessments'] if 'busybox' in e['artifact_versions']]
            for name, arch, origin in (('busybox', 'x86_64', ''), ('busybox-binsh', 'noarch', '&upstream=busybox'),
                                       ('ssl_client', 'x86_64', '&upstream=busybox')):
                version = '1.37.0_p20261230-r0'
                location = {'path': '/lib/apk/db/installed', 'accessPath': '/lib/apk/db/installed',
                            'annotations': {'evidence': 'primary'}}
                artifact = {'name': name, 'version': version, 'type': 'apk', 'locations': [location],
                            'purl': f'pkg:apk/alpine/{name}@{version}?arch={arch}&distro=alpine-3.24.4{origin}'}
                packages = dict.fromkeys(('busybox', 'busybox-binsh', 'ssl_client'), version)
                evidence = {'distribution': 'alpine', 'release': '3.24.4', 'architecture': 'amd64',
                            'package_manager': 'apk', 'apk_architecture': 'x86_64', 'packages': packages,
                            'apk_package_architectures': {'busybox': 'x86_64', 'busybox-binsh': 'noarch',
                                                          'ssl_client': 'x86_64'},
                            'elf_paths': ['/bin/busybox', '/bin/sh', '/usr/bin/ssl_client'],
                            'file_sha256': entry['file_sha256']}
                for cve in ('CVE-2026-157324', 'CVE-2026-157325'):
                    with self.subTest(policy=filename, package=name, advisory=cve):
                        match = {'artifact': artifact, 'vulnerability': {'id': cve}}
                        self.assertEqual('not_affected_build_configuration', image_policy.assess(policy, match, evidence))
                        for delta in ({'packages': {**packages, 'busybox-extras': version}},
                                      {'packages': {**packages, 'busybox': '1.37.0-r35'}},
                                      {'apk_package_architectures': {}}, {'elf_paths': []}):
                            self.assertIsNone(image_policy.assess(policy, match, {**evidence, **delta}))
                        for path in entry['file_sha256']:
                            hashes = {**entry['file_sha256'], path: '0' * 64}
                            self.assertIsNone(image_policy.assess(policy, match, {**evidence, 'file_sha256': hashes}))
                        for change in ({'locations': []}, {'purl': artifact['purl'] + '&origin=other'}):
                            spoofed = {**match, 'artifact': {**artifact, **change}}
                            self.assertIsNone(image_policy.assess(policy, spoofed, evidence))
                        unknown = {**match, 'vulnerability': {'id': 'CVE-unreviewed'}}
                        self.assertIsNone(image_policy.assess(policy, unknown, evidence))
            bindings = dict(policy['source_bindings'])
            del bindings['deploy/docker/busybox-backport/build.sh']
            self.assertTrue(image_policy.apk_assessment_error({**policy, 'source_bindings': bindings}, entry))


class AlpineBackportTests(unittest.TestCase):
    APK = ('C:Q1example\nP:musl\nV:1.2.6-r3\nA:x86_64\nT:libc\n'
           'F:lib\nR:libc.musl-x86_64.so.1\na:0:0:755\nR:ld-musl-x86_64.so.1\n\n'
           'P:ca-certificates-bundle\nV:20261109-r0\nA:noarch\nF:etc/ssl\nR:cert.pem\n')

    def sample(self):
        path = '/usr/local/bin/python3.13'
        library = '/usr/local/lib/libpython3.13.so.1.0'
        entry = {'distribution': 'alpine', 'release': '3.24.4', 'artifact_type': 'binary',
                 'artifact_versions': {'python': '3.13.18'},
                 'requires_apk': {'musl': '1.2.6-r3', 'ca-certificates-bundle': '20261109-r0'},
                 'requires_apk_architectures': {'musl': 'x86_64', 'ca-certificates-bundle': 'noarch'},
                 'requires_architecture': 'amd64', 'ids': ['CVE-fixture'],
                 'classification': 'fixed_by_pinned_security_upgrade',
                 'references': ['https://github.com/python/cpython'], 'reason': 'Complete reviewed backport',
                 'review_record': 'review.md', 'file_sha256': {path: hashlib.sha256(b'\x7fELFreviewed').hexdigest(),
                                                             library: hashlib.sha256(b'\x7fELFlibrary').hexdigest()},
                 'requires_elf_paths': [path, library],
                 'requires_artifact_paths': deepcopy(image_policy.APK_RECEIVER_ARTIFACT_PATHS),
                 'requires_image_configuration': deepcopy(image_policy.APK_RECEIVER_CONFIGURATION)}
        entry['file_sha256'].update({
            image_policy.APK_RECEIVER_SOCKET: hashlib.sha256(b'\x7fELFsocket').hexdigest(),
            '/usr/local/lib/python3.13/http/client.py': hashlib.sha256(b'# reviewed HTTP\n').hexdigest(),
            '/usr/local/lib/python3.13/poplib.py': hashlib.sha256(b'# reviewed POP3\n').hexdigest()})
        entry['requires_elf_paths'].append(image_policy.APK_RECEIVER_SOCKET)
        policy = {'schema_version': 2, 'review_policy': 'source_and_artifact_bound',
                  'source_bindings': {'review.md': hashlib.sha256(b'reviewed\n').hexdigest()}, 'assessments': [entry]}
        match = {'artifact': {'type': 'binary', 'name': 'python', 'version': '3.13.18'},
                 'vulnerability': {'id': 'CVE-fixture'}}
        match['artifact']['locations'] = [dict(path=p, accessPath=p, annotations={'evidence': role})
                                          for role, p in image_policy.APK_RECEIVER_ARTIFACT_PATHS.items()]
        evidence = {'distribution': 'alpine', 'release': '3.24.4', 'architecture': 'amd64',
                    'package_manager': 'apk', 'apk_architecture': 'x86_64',
                    'packages': deepcopy(entry['requires_apk']), 'apk_package_architectures': deepcopy(entry['requires_apk_architectures']),
                    'file_sha256': deepcopy(entry['file_sha256']), 'elf_paths': deepcopy(entry['requires_elf_paths']),
                    'image_configuration': deepcopy(image_policy.APK_RECEIVER_CONFIGURATION)}
        return policy, match, evidence

    def test_installed_apk_records_preserve_versions_and_each_package_architecture(self):
        packages, architectures = image_policy.apk_inventory(self.APK, 'x86_64')
        self.assertEqual({'musl': '1.2.6-r3', 'ca-certificates-bundle': '20261109-r0'}, packages)
        self.assertEqual({'musl': 'x86_64', 'ca-certificates-bundle': 'noarch'}, architectures)
        invalid = ['', self.APK.replace('A:x86_64', 'A:aarch64'),
                   self.APK.replace('V:1.2.6-r3\n', ''),
                   self.APK.replace('P:musl\n', 'P:musl\nP:other\n'),
                   self.APK.replace('A:x86_64\n', 'A:x86_64\nA:x86_64\n'),
                   self.APK + '\nP:musl\nV:other\nA:x86_64\n',
                   self.APK + '\nopaque undecodable record\n', self.APK + '\nX:unknown field\n',
                   self.APK.replace('P:musl', 'P:bad name')]
        for text in invalid:
            with self.subTest(text=text[:45]), self.assertRaises(RuntimeError):
                image_policy.apk_inventory(text, 'x86_64')
        with self.assertRaises(RuntimeError): image_policy.apk_inventory(self.APK, 'aarch64')

    def test_valid_dot_prefixed_virtual_packages_parse_but_change_the_frozen_inventory(self):
        virtual = (self.APK + '\nP:.python-rundeps\nV:20261110.223300\nA:noarch\n'
                   'T:virtual meta package\nD:musl\n\nP:.build-deps\nV:20261110.223301\nA:noarch\n')
        packages, architectures = image_policy.apk_inventory(virtual, 'x86_64')
        self.assertEqual('20261110.223300', packages['.python-rundeps'])
        self.assertEqual('noarch', architectures['.build-deps'])
        policy, match, evidence = self.sample()
        evidence.update(packages=packages, apk_package_architectures=architectures)
        self.assertIsNone(image_policy.assess(policy, match, evidence))

    def test_exact_alpine_identity_rejects_duplicate_opaque_or_conflicting_releases(self):
        raw = b'NAME="Alpine Linux"\nID=alpine\nVERSION_ID="3.24.4"\n'
        self.assertEqual('3.24.4', image_policy.alpine_release_identity(raw, b'3.24.4\n')['VERSION_ID'])
        for changed, release in [(raw + b'ID=alpine\n', b'3.24.4'),
                                 (raw.replace(b'alpine', b'debian'), b'3.24.4'),
                                 (raw, b'3.24.3'), (raw.replace(b'"3.24.4"', b'"3.24.4'), b'3.24.4'),
                                 (raw + b'opaque\n', b'3.24.4')]:
            with self.subTest(raw=changed), self.assertRaises(RuntimeError):
                image_policy.alpine_release_identity(changed, release)

    def test_alpine_backport_is_exact_source_binary_apk_arch_elf_and_receiver_bound(self):
        policy, match, evidence = self.sample()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'review.md').write_bytes(b'reviewed\n')
            path = root / 'policy.json'; path.write_text(json.dumps(policy))
            loaded = image_policy.load_policy(path, root)
            self.assertEqual('fixed_by_pinned_security_upgrade', image_policy.assess(loaded, match, evidence))
            (root / 'review.md').write_bytes(b'changed source review\n')
            with self.assertRaisesRegex(RuntimeError, 'source binding changed'):
                image_policy.load_policy(path, root)
        for field, value in [('package_manager', 'dpkg'), ('package_manager', None),
                             ('apk_architecture', 'aarch64'), ('architecture', 'arm64'), ('release', '3.24.3'),
                             ('packages', {'musl': 'changed'}), ('apk_package_architectures', {'musl': 'noarch'}),
                             ('file_sha256', {}), ('elf_paths', []), ('image_configuration', {'User': '0'})]:
            changed = deepcopy(evidence); changed[field] = value
            self.assertIsNone(image_policy.assess(policy, match, changed), field)
        for field, value in [('name', 'other'), ('version', '3.13.19'), ('type', 'apk')]:
            changed = deepcopy(match); changed['artifact'][field] = value
            self.assertIsNone(image_policy.assess(policy, changed, evidence))
        changed = deepcopy(match); changed['vulnerability']['id'] = 'CVE-new'
        self.assertIsNone(image_policy.assess(policy, changed, evidence))

    def test_missing_mixed_or_broad_apk_policy_requirements_are_rejected(self):
        policy, _, _ = self.sample()
        variants = []
        for key in ('requires_apk', 'requires_architecture', 'requires_apk_architectures',
                    'requires_elf_paths', 'requires_artifact_paths', 'requires_image_configuration', 'review_record'):
            changed = deepcopy(policy); del changed['assessments'][0][key]; variants.append(changed)
        for key, value in [('requires_dpkg', {'libc6': 'reviewed'}), ('artifact_type', 'apk'),
                           ('release', '3.24'), ('requires_apk_architectures', {'musl': 'noarch'}),
                           ('requires_elf_paths', ['/unreviewed.so']),
                           ('requires_image_configuration', {'Entrypoint': ['sh'], 'User': '1000:1000'}),
                           ('classification', 'not_affected_component_absent')]:
            changed = deepcopy(policy); changed['assessments'][0][key] = value; variants.append(changed)
        changed = deepcopy(policy); entry = changed['assessments'][0]
        entry['requires_dpkg'] = entry.pop('requires_apk'); variants.append(changed)
        changed = deepcopy(policy); entry = deepcopy(changed['assessments'][0])
        entry.update(distribution='debian', release='13', requires_dpkg={'libc6': 'reviewed'})
        del entry['requires_apk']; changed['assessments'].append(entry); variants.append(changed)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'review.md').write_bytes(b'reviewed\n'); path = root / 'policy.json'
            for index, variant in enumerate(variants):
                path.write_text(json.dumps(variant))
                with self.subTest(index=index), self.assertRaises(RuntimeError):
                    image_policy.load_policy(path, root)

    def test_same_version_python_at_other_missing_or_ambiguous_locations_is_not_fixed(self):
        policy, match, evidence = self.sample()
        variants = []
        changed = deepcopy(match); del changed['artifact']['locations']; variants.append(changed)
        changed = deepcopy(match); changed['artifact']['locations'].pop(); variants.append(changed)
        changed = deepcopy(match); changed['artifact']['locations'].append(deepcopy(changed['artifact']['locations'][0])); variants.append(changed)
        for field in ('path', 'accessPath'):
            for index in (0, 1):
                changed = deepcopy(match); changed['artifact']['locations'][index][field] = '/unreviewed/python3.13'; variants.append(changed)
        changed = deepcopy(match); changed['artifact']['locations'][1]['annotations']['evidence'] = 'primary'; variants.append(changed)
        for index, changed in enumerate(variants):
            with self.subTest(variant=index):
                self.assertIsNone(image_policy.assess(policy, changed, evidence))

    def test_each_actual_patch_carrier_and_socket_elf_is_mandatory(self):
        policy, match, evidence = self.sample()
        carriers = image_policy.APK_RECEIVER_PATCH_FILES | set(image_policy.APK_RECEIVER_ARTIFACT_PATHS.values())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'review.md').write_bytes(b'reviewed\n'); path = root / 'policy.json'
            for carrier in carriers:
                invalid = deepcopy(policy); del invalid['assessments'][0]['file_sha256'][carrier]
                # Removing its ELF declaration too must not weaken the mandatory contract.
                invalid['assessments'][0]['requires_elf_paths'] = [p for p in invalid['assessments'][0]['requires_elf_paths'] if p != carrier]
                path.write_text(json.dumps(invalid))
                with self.subTest(carrier=carrier), self.assertRaises(RuntimeError):
                    image_policy.load_policy(path, root)
                self.assertIsNone(image_policy.assess(invalid, match, evidence))
                for observed in (None, '0' * 64):
                    changed = deepcopy(evidence)
                    if observed is None:
                        changed['file_sha256'].pop(carrier)
                    else:
                        changed['file_sha256'][carrier] = observed
                    with self.subTest(carrier=carrier, observed=observed):
                        self.assertIsNone(image_policy.assess(policy, match, changed))
                if carrier in evidence['elf_paths']:
                    changed = deepcopy(evidence); changed['elf_paths'].remove(carrier)
                    with self.subTest(carrier=carrier, elf_magic_missing=True):
                        self.assertIsNone(image_policy.assess(policy, match, changed))
            invalid = deepcopy(policy); invalid['assessments'][0]['requires_elf_paths'].remove(image_policy.APK_RECEIVER_SOCKET)
            path.write_text(json.dumps(invalid))
            with self.assertRaises(RuntimeError): image_policy.load_policy(path, root)
            self.assertIsNone(image_policy.assess(invalid, match, evidence))

    def inventory_fixture(self, extra=None, architecture='amd64', database=None):
        calls = []
        files = {'usr/lib/os-release': b'ID=alpine\nVERSION_ID="3.24.4"\n',
                 'etc/alpine-release': b'3.24.4\n',
                 'lib/apk/db/installed': (database or self.APK).encode(),
                 'usr/local/bin/python3.13': b'\x7fELFreviewed',
                 'usr/local/lib/libpython3.13.so.1.0': b'\x7fELFlibrary',
                 image_policy.APK_RECEIVER_SOCKET.lstrip('/'): b'\x7fELFsocket',
                 'usr/local/lib/python3.13/http/client.py': b'# reviewed HTTP\n',
                 'usr/local/lib/python3.13/poplib.py': b'# reviewed POP3\n'}
        files.update(extra or {})
        def docker(command, **kwargs):
            calls.append(command)
            if command[1] == 'rm':
                self.assertEqual(['docker', 'rm', '--volumes', 'a' * 64], command)
                return type('Result', (), {'returncode': 0})()
            if command[1] == 'create':
                return type('Result', (), {'returncode': 0, 'stdout': 'a' * 64 + '\n'})()
            if command[1] == 'export':
                with tarfile.open(command[3], 'w') as archive:
                    link = tarfile.TarInfo('etc/os-release'); link.type = tarfile.SYMTYPE
                    link.linkname = '../usr/lib/os-release'; archive.addfile(link)
                    for name, raw in files.items():
                        member = tarfile.TarInfo(name); member.size = len(raw)
                        archive.addfile(member, io.BytesIO(raw))
                return type('Result', (), {'returncode': 0})()
            if command[1:3] == ['image', 'inspect']:
                field = command[-2]
                if field == '{{json .Config.Env}}': value = '["PRIVATE_KEY=must-not-persist"]'
                elif field == '{{json .Architecture}}': value = json.dumps(architecture)
                else: value = json.dumps(image_policy.APK_RECEIVER_CONFIGURATION)
                return type('Result', (), {'returncode': 0, 'stdout': value})()
            self.fail('Unexpected image operation: ' + command[1])
        return docker, calls

    def test_stopped_apk_export_resolves_os_release_and_records_exact_files_without_execution(self):
        policy, match, _ = self.sample()
        docker, calls = self.inventory_fixture()
        with tempfile.TemporaryDirectory() as folder, patch.object(image_policy.subprocess, 'run', side_effect=docker):
            evidence = image_policy.inventory('sha256:fixture', policy, Path(folder))
            self.assertEqual('apk', evidence['package_manager'])
            self.assertEqual('x86_64', evidence['apk_package_architectures']['musl'])
            self.assertEqual('noarch', evidence['apk_package_architectures']['ca-certificates-bundle'])
            self.assertIn('/var/lib/dpkg/status', evidence['absent_paths'])
            self.assertEqual('fixed_by_pinned_security_upgrade', image_policy.assess(policy, match, evidence))
            self.assertNotIn('must-not-persist', (Path(folder) / 'distribution-inventory.json').read_text())
            self.assertFalse(any(c[1] in ('run', 'start', 'exec', 'cp') for c in calls))

            self.assertEqual(1, sum(c[1] == 'rm' for c in calls))
            self.assertEqual(64, len(evidence['rootfs_archive']['sha256']))
            self.assertGreater(evidence['rootfs_archive']['bytes'], 0)
            self.assertFalse(list(Path(folder).rglob('*.tar')))
            self.assertEqual('cleaned', json.loads(Path(evidence['resource_manifest']).read_bytes())['status'])

    def test_inventory_interrupted_export_removes_only_owned_objects_and_allows_retry(self):
        policy, _, _ = self.sample()
        docker, calls = self.inventory_fixture()
        def interrupted(command, **kwargs):
            if command[1] == 'export':
                Path(command[3]).write_bytes(b'incomplete')
                raise KeyboardInterrupt
            return docker(command, **kwargs)
        with tempfile.TemporaryDirectory() as folder:
            other = Path(folder) / 'existing.tar'
            other.write_bytes(b'original')
            with patch.object(image_policy.subprocess, 'run', side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
                image_policy.inventory('sha256:fixture', policy, Path(folder))
            self.assertEqual(1, sum(c[1] == 'rm' for c in calls))
            with patch.object(image_policy.subprocess, 'run', side_effect=docker):
                image_policy.inventory('sha256:fixture', policy, Path(folder), cleanup_owned_resources=True)
            self.assertEqual(2, sum(c[1] == 'rm' for c in calls))
            self.assertEqual([other], list(Path(folder).rglob('*.tar')))
            self.assertEqual(b'original', other.read_bytes())
            self.assertEqual(1, len(list(Path(folder).glob('*-resource.json'))))

    def test_lost_create_response_recovers_only_the_unique_stopped_container(self):
        policy, _, _ = self.sample()
        for found in ['', 'a' * 64, 'a' * 64 + '\n' + 'b' * 64]:
            docker, calls = self.inventory_fixture()
            identity = []
            def lost(command, **kwargs):
                if command[1] == 'create':
                    pending = json.loads((Path(folder) / (command[3] + '-resource.json')).read_bytes())
                    self.assertEqual((command[3], command[5], 'creating'), (pending['name'], pending['label'], pending['status']))
                    identity.extend((command[3], command[5]))
                    raise TimeoutError
                if command[1] == 'ps':
                    self.assertIn('name=^/' + identity[0] + '$', command)
                    self.assertIn('label=' + identity[1], command)
                    self.assertIn('status=created', command)
                    return type('Result', (), {'stdout': found})()
                return docker(command, **kwargs)
            with tempfile.TemporaryDirectory() as folder, patch.object(image_policy.subprocess, 'run', side_effect=lost):
                with self.assertRaises(RuntimeError if '\n' in found else TimeoutError):
                    image_policy.inventory('sha256:fixture', policy, Path(folder))
                self.assertEqual(int(len(found) == 64), sum(c[1] == 'rm' for c in calls))

    def test_borrowed_inventory_is_never_removed(self):
        policy, _, _ = self.sample()
        docker, calls = self.inventory_fixture()
        def borrow(command, **kwargs):
            if command[1] == 'inspect':
                record = {'Name': '/trip-security-inventory-0123456789ab', 'Image': 'sha256:fixture', 'Id': 'b' * 64,
                          'State': {'Running': False, 'StartedAt': '0001-01-01T00:00:00Z'}, 'Config': {'Entrypoint': ['/bin/false']}}
                return type('Result', (), {'stdout': json.dumps([record])})()
            return docker(command, **kwargs)
        with tempfile.TemporaryDirectory() as folder, patch.object(image_policy.subprocess, 'run', side_effect=borrow):
            evidence = image_policy.inventory('sha256:fixture', policy, Path(folder), True, retained_container='b' * 64)
            self.assertFalse(any(c[1] in ('rm', 'create') for c in calls))
            self.assertEqual('retained', json.loads(Path(evidence['resource_manifest']).read_bytes())['status'])
            self.assertFalse(list(Path(folder).rglob('*.tar')))

    def test_cleanup_failure_and_report_write_failure_are_visible(self):
        policy, _, _ = self.sample()
        docker, calls = self.inventory_fixture()
        def failure(command, **kwargs):
            if command[1] == 'rm':
                return type('Result', (), {'returncode': 1})()
            return docker(command, **kwargs)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(image_policy.subprocess, 'run', side_effect=failure), self.assertRaisesRegex(RuntimeError, 'cleanup failed'):
                image_policy.inventory('sha256:fixture', policy, Path(folder))
            failed = next(Path(folder).glob('trip-security-inventory-*-resource.json'))
            self.assertEqual('cleanup_failed', json.loads(failed.read_bytes())['status'])
            with patch.object(image_policy.subprocess, 'run', side_effect=docker):
                image_policy.inventory('sha256:fixture', policy, Path(folder))
            self.assertEqual('cleanup_failed', json.loads(failed.read_bytes())['status'])
            calls.clear()
            with patch.object(image_policy.subprocess, 'run', side_effect=docker), patch.object(Path, 'write_text', side_effect=OSError), self.assertRaises(OSError):
                image_policy.inventory('sha256:fixture', policy, Path(folder))
            self.assertEqual(1, sum(c[1] == 'rm' for c in calls))

    def test_wrong_manager_arch_or_unparseable_apk_export_is_not_component_absence(self):
        policy, _, _ = self.sample()
        for extra, arch, database in [({'var/lib/dpkg/status': b'Package: libc6\n'}, 'amd64', None),
                                      ({}, 'arm64', None), ({}, 'amd64', 'P:incomplete\n')]:
            docker, calls = self.inventory_fixture(extra, arch, database)
            with self.subTest(arch=arch, database=database), tempfile.TemporaryDirectory() as folder, \
                 patch.object(image_policy.subprocess, 'run', side_effect=docker), self.assertRaises(RuntimeError):
                image_policy.inventory('sha256:fixture', policy, Path(folder))


if __name__ == '__main__':
    unittest.main()
