"""Security policy counterexamples: incomplete scans never count as clean."""
import hashlib
import importlib.util
import subprocess
import io
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import date

spec = importlib.util.spec_from_file_location('security_gate', Path(__file__).resolve().parents[1] / 'security_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)



class RepositoryScanTests(unittest.TestCase):
    def test_git_scope_and_receipt_match_the_scanned_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            (root / '.gitignore').write_bytes(b'private.env\n')
            (root / 'private.env').write_bytes(b'private')
            (root / 'tracked.txt').write_bytes(b'initial')
            subprocess.run(['git', 'add', '.gitignore', 'tracked.txt'], cwd=root, check=True)
            (root / 'tracked.txt').write_bytes(b'edited')
            (root / 'extra.txt').write_bytes(b'new')
            expected = {'.gitignore': b'private.env\n', 'tracked.txt': b'edited'}

            def run(args, log):
                if args[1] == 'dir':
                    exported = {f.name: f.read_bytes() for f in Path(args[-1]).iterdir()}
                    self.assertEqual(exported, expected)
                log.with_suffix('.json').write_text('[]')
                return 0

            for include in (False, True):
                if include:
                    expected['extra.txt'] = b'new'
                with tempfile.TemporaryDirectory() as reports, patch.object(gate, 'ROOT', root), \
                        patch.object(gate, 'tool', return_value='scanner'), patch.object(gate, 'run', side_effect=run):
                    row = gate.scan_repository(Path(reports), include)[1]
                    raw = (Path(reports) / 'gitleaks-sources.json').read_bytes()
                    self.assertEqual(json.loads(raw), {k: hashlib.sha256(v).hexdigest() for k, v in expected.items()})
                    self.assertEqual(row['source_count'], len(expected))
                    self.assertEqual(row['source_manifest_sha256'], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(row['status'], 'pass')

    def test_temporary_source_export_is_owned_and_removed_even_on_failure(self):
        for outcome in ('pass', 'blocked_findings', 'error', 'interrupt'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                reports = root / 'reports'
                reports.mkdir()
                prior = root / '.cache/security-source-exports/tracked-prior'
                prior.mkdir(parents=True)
                (root / 'source.txt').write_bytes(b'input')
                (root / 'private.env').write_bytes(b'private')

                def run(args, log):
                    report = Path(next(a for a in args if a.startswith('--report-path=')).split('=', 1)[1])
                    if args[1] == 'git':
                        report.write_text('[]')
                        return 0
                    export = Path(args[-1])
                    self.assertEqual([item.name for item in export.iterdir()], ['source.txt'])
                    self.assertEqual((export / 'source.txt').read_bytes(), b'input')
                    if outcome == 'interrupt':
                        raise KeyboardInterrupt
                    if outcome == 'error':
                        return 2
                    report.write_text('[{}]' if outcome == 'blocked_findings' else '[]')
                    return int(outcome == 'blocked_findings')

                with patch.object(gate, 'ROOT', root), patch.object(gate, 'tool', return_value='scanner'), \
                        patch.object(gate.subprocess, 'check_output', return_value=b'source.txt\0'), \
                        patch.object(gate, 'run', side_effect=run):
                    if outcome == 'interrupt':
                        with self.assertRaises(KeyboardInterrupt):
                            gate.scan_repository(reports)
                    else:
                        records = gate.scan_repository(reports)
                        self.assertEqual(records[1]['status'], outcome)
                self.assertEqual(list(prior.parent.iterdir()), [prior])
                self.assertEqual(json.loads((reports / 'gitleaks-sources.json').read_bytes()),
                                 {'source.txt': hashlib.sha256(b'input').hexdigest()})


class GateFailureTests(unittest.TestCase):
    def test_expired_delta_cli_cannot_select_alternate_sources(self):
        for flag, value in (('--source-equivalence', 'restore-response-v1'), ('--codeql-language', 'python')):
            with self.subTest(flag=flag), patch('sys.argv', ['security_gate.py', 'sarif', flag, value]), \
                 patch('sys.stderr', new_callable=io.StringIO) as errors, patch.object(gate, 'sarif') as scan:
                with self.assertRaises(SystemExit) as failure:
                    gate.main()
                self.assertEqual(2, failure.exception.code)
                self.assertIn('unrecognized arguments', errors.getvalue())
                scan.assert_not_called()

    def test_fixed_receiver_vendor_requires_actual_profile_and_exact_current_source(self):
        from tools.tests.test_image_policy import AlpineBackportTests
        policy, match, evidence = AlpineBackportTests().sample()
        raw = {'source': {'type': 'image'}, 'matches': [match]}
        good = gate.image_policy.APK_RECEIVER_CONFIGURATION
        profiles = [good, {**good, 'User': '0'}, {**good, 'Entrypoint': ['sh']},
                    {**good, 'Cmd': ['other']},
                    {**good, 'Cmd': ['uvicorn', 'app.agent_api.main:app', '--host', '0.0.0.0', '--port', '9000', '--workers', '1']}]
        for profile, revision in [(p, 'a' * 40) for p in profiles] + [(good, 'unknown')]:
            def inspection(command, **kwargs):
                field = command[-2]
                if field == '{{json .Id}}': value = json.dumps('sha256:fixture')
                elif field == '{{json .Config.Cmd}}': value = json.dumps(profile['Cmd'])
                elif field.startswith('{{index .Config.Labels'): value = revision
                else: value = json.dumps(profile)
                return type('Inspection', (), {'returncode': 0, 'stdout': value})()
            with self.subTest(profile=profile, revision=revision), tempfile.TemporaryDirectory() as name, \
                 patch.object(gate, 'tool', return_value='grype'), patch.object(gate, 'run', return_value=2), \
                 patch.object(gate, 'report', return_value=raw), \
                 patch.object(gate.subprocess, 'run', side_effect=inspection), \
                 patch.object(gate.subprocess, 'check_output', return_value='a' * 40), \
                 patch.object(gate.image_policy, 'inventory', return_value=evidence) as inventory:
                record = gate.image(Path(name), 'fixture', vendor_policy=policy, all_severities=True)[0]
                valid = profile == good and revision == 'a' * 40
                self.assertEqual('pass_vendor_policy' if valid else 'blocked_findings', record['status'])
                self.assertEqual(valid, record['receiver_vendor_context_verified'])
                self.assertEqual(valid, record['image_revision_context_verified'])
                self.assertEqual(0 if valid else 1, record['blocking_findings'])
                self.assertEqual(valid, inventory.called)
                self.assertEqual(0, record['contextual_not_affected'])

    def test_apk_configuration_and_backport_keep_raw_results_and_require_successful_scan(self):
        path = gate.ROOT / '.github/security-vendor-policy-alpine-openssl.json'
        policy = gate.image_policy.load_policy(path, gate.ROOT)
        matches = []
        evidence = {'distribution': 'alpine', 'release': '3.24.4', 'architecture': 'amd64',
                    'package_manager': 'apk', 'apk_architecture': 'x86_64', 'packages': {},
                    'apk_package_architectures': {}, 'elf_paths': [], 'file_sha256': {}}
        for name, advisory, upstream in (('busybox', 'CVE-2026-157325', ''),
                                         ('libcrypto3', 'CVE-2026-120664', '&upstream=openssl')):
            entry, = [row for row in policy['assessments'] if name in row['artifact_versions']]
            version = entry['artifact_versions'][name]
            evidence['packages'].update(entry['requires_apk'])
            evidence['apk_package_architectures'].update(entry['requires_apk_architectures'])
            evidence['file_sha256'].update(entry['file_sha256'])
            evidence['elf_paths'].extend(entry['requires_elf_paths'])
            matches.append({'artifact': {'name': name, 'version': version, 'type': 'apk',
                                         'purl': f'pkg:apk/alpine/{name}@{version}?arch=x86_64&distro=alpine-3.24.4{upstream}',
                                         'locations': [{'path': '/lib/apk/db/installed', 'accessPath': '/lib/apk/db/installed',
                                                        'annotations': {'evidence': 'primary'}}]},
                            'vulnerability': {'id': advisory}})
        current = 'a' * 40
        for revision, code, unknown, expected in ((current, 2, False, 'pass_vendor_policy'),
                                                   ('b' * 40, 2, False, 'blocked_findings'),
                                                   (current, 2, True, 'blocked_findings'),
                                                   (current, 1, False, 'error')):
            def inspection(command, **kwargs):
                field = command[-2]
                value = {'{{json .Id}}': '"sha256:fixture"', '{{json .Config.Cmd}}': 'null'}.get(field, revision)
                return subprocess.CompletedProcess(command, 0, stdout=value)

            rows = list(matches)
            if unknown:
                rows.append({**matches[0], 'vulnerability': {'id': 'CVE-unreviewed'}})
            raw = {'source': {'type': 'image'}, 'matches': rows}
            with self.subTest(revision=revision, code=code, unknown=unknown), tempfile.TemporaryDirectory() as name, \
                 patch.object(gate, 'tool', return_value='grype'), patch.object(gate, 'run', return_value=code), \
                 patch.object(gate, 'report', return_value=raw), patch.object(gate.subprocess, 'run', side_effect=inspection), \
                 patch.object(gate.subprocess, 'check_output', return_value=current), \
                 patch.object(gate.image_policy, 'inventory', return_value=evidence):
                record = gate.image(Path(name), 'fixture', vendor_policy=policy, all_severities=True)[0]
                self.assertEqual(expected, record['status'])
                self.assertEqual(len(rows), record['all_findings'])
                self.assertEqual(len(rows) if revision != current else int(unknown), record['blocking_findings'])
                if revision == current:
                    self.assertEqual(1, record['distribution_assessments']['fixed_by_distribution_backport'])
                    self.assertEqual(1, record['distribution_assessments']['not_affected_build_configuration'])

    def test_fixed_receiver_branch_forbids_python_vex_risk_acceptance_and_broad_policy(self):
        from tools.tests.test_image_policy import AlpineBackportTests
        policy, _, _ = AlpineBackportTests().sample()
        for option in ({'policy': {}}, {'approval': {}}, {'approval': {'approved': True}}):
            with self.subTest(option=option), patch.object(gate, 'tool') as tool, \
                 self.assertRaisesRegex(RuntimeError, 'forbids Python VEX and risk acceptance'):
                gate.image(Path('.'), 'fixture', vendor_policy=policy, **option)
            self.assertFalse(tool.called)
        bad = json.loads(json.dumps(policy)); bad['assessments'][0]['requires_image_configuration']['User'] = '0'
        with patch.object(gate, 'tool') as tool, self.assertRaisesRegex(RuntimeError, 'exact fixed APK backport'):
            gate.image(Path('.'), 'fixture', vendor_policy=bad)
        self.assertFalse(tool.called)

    def test_runtime_matrix_covers_existing_derivatives_and_receiver_root_context(self):
        workflow = (gate.ROOT / '.github/workflows/security.yml').read_text(encoding='utf-8')
        runtime = workflow.split('  runtime-image-scan:\n', 1)[1].split('\n  dependency-scan:', 1)[0]
        entries = {}
        for service, body in re.findall(r'^          - service: ([^\n]+)\n((?:            [^\n]+\n)+)', runtime, re.MULTILINE):
            entries[service] = dict(re.findall(r'^            ([a-z_]+): ([^\n]+)$', body, re.MULTILINE))
        expected = {'postgres', 'caddy', 'prometheus', 'alertmanager', 'alert-receiver'}
        self.assertTrue(expected <= set(entries))
        for service in expected:
            with self.subTest(service=service):
                self.assertEqual('.' if service == 'alert-receiver' else 'deploy/docker', entries[service]['context'])
                self.assertTrue((gate.ROOT / 'deploy/docker' / entries[service]['dockerfile']).is_file())
        self.assertIn('RUNTIME_BUILD_CONTEXT: ${{ matrix.context }}', runtime)
        build = next(line for line in runtime.splitlines() if 'run: docker build ' in line)
        self.assertIn('"$RUNTIME_BUILD_CONTEXT"', build)

    def test_monitoring_fixture_uses_the_reviewed_python_base(self):
        from tools.operations.monitoring_image_smoke import DEFAULT_RECEIVER_IMAGE

        recipe = (gate.ROOT / 'backend/Dockerfile').read_text(encoding='utf-8')
        base, = re.findall(r'^ARG PYTHON_BASE=(\S+)$', recipe, re.MULTILINE)
        self.assertRegex(base, r'@sha256:[0-9a-f]{64}$')
        self.assertEqual(DEFAULT_RECEIVER_IMAGE, base)

    def test_only_receiver_uses_its_fixed_vendor_policy_and_real_installed_runtime_probe(self):
        workflow = (gate.ROOT / '.github/workflows/security.yml').read_text(encoding='utf-8')
        runtime = workflow.split('  runtime-image-scan:\n', 1)[1].split('\n  dependency-scan:', 1)[0]
        self.assertTrue((gate.ROOT / 'deploy/docker/tests/receiver_security_check.py').is_file())
        probe = runtime.split('      - name: Verify installed receiver backports', 1)[1].split('      - name: Scan ', 1)[0]
        self.assertIn("if: matrix.service == 'alert-receiver'", probe)
        for required in ('--network none', '--hostname receiver-smoke', '--add-host receiver-smoke:127.0.0.1',
                         '--read-only', '--cap-drop ALL', 'no-new-privileges:true', 'target=/proof.py,readonly', '-B /proof.py'):
            self.assertIn(required, probe)
        branch = runtime.split("if [ \"$RUNTIME_SERVICE\" = 'alert-receiver' ]; then", 1)[1].split('          fi', 1)[0]
        receiver, other = branch.split('          else', 1)
        self.assertIn('--vendor-policy .github/security-vendor-policy-receiver.json', receiver)
        self.assertNotIn('--vex', receiver)
        self.assertNotIn('--risk-acceptance', receiver)
        self.assertIn('--vendor-policy .github/security-vendor-policy-alpine-openssl.json', other)
        self.assertNotIn('--risk-acceptance', other)
        self.assertIn('--all-severities', other)

    def test_all_release_workflow_scanner_call_sites_declare_all_severities(self):
        found = {'image': [], 'dependencies': [], 'sarif': []}
        folder = gate.ROOT / '.github/workflows'
        for workflow in [*folder.glob('*.yml'), *folder.glob('*.yaml')]:
            text = workflow.read_text(encoding='utf-8').replace('\\\n', ' ')
            for number, line in enumerate(text.splitlines(), 1):
                if line.lstrip().startswith('#'):
                    continue
                match = re.search(r'\btools/security_gate\.py\s+(image|dependencies|sarif)\b', line)
                if match:
                    mode = match.group(1)
                    with self.subTest(workflow=workflow.name, line=number, mode=mode):
                        self.assertIn('--all-severities', line[match.start():].split())
                    found[mode].append((workflow.name, number))
        # The runtime scan and both application branches must remain covered.
        self.assertGreaterEqual(len(found['image']), 3)
        self.assertTrue(found['dependencies'])
        self.assertTrue(found['sarif'])

    def test_sbom_uses_repository_wrapper_and_stops_if_it_fails(self):
        documents = [{'dependencies': [{'name': 'fixture', 'version': '1', 'vulns': []}]},
                     {'metadata': {'vulnerabilities': {'total': 0}}}, None]
        with tempfile.TemporaryDirectory() as folder, patch.object(gate, 'run', side_effect=[0, 0, 125]) as scanner, \
             patch.object(gate, 'report', side_effect=documents):
            records = gate.dependencies(Path(folder), all_severities=True)
        command = scanner.call_args.args[0]
        wrapper = gate.ROOT / 'business-backend' / ('mvnw.cmd' if gate.os.name == 'nt' else 'mvnw')
        self.assertIn(str(wrapper), command)
        self.assertTrue(any(arg.endswith(':makeAggregateBom') for arg in command))
        self.assertEqual('error', next(r['status'] for r in records if r['scanner'] == 'osv-maven'))

    def test_npm_low_report_blocks_all_mode_even_with_successful_cli_exit(self):
        documents = [
            {'dependencies': [{'name': 'fixture', 'version': '1', 'vulns': []}]},
            {'metadata': {'vulnerabilities': {'info': 0, 'low': 1, 'moderate': 0, 'high': 0, 'critical': 0, 'total': 1}}},
            {'components': [{'name': 'fixture'}]},
            {'results': [{'packages': [{'vulnerabilities': []}]}]},
        ]
        for all_severities in (False, True):
            with self.subTest(all_severities=all_severities), tempfile.TemporaryDirectory() as folder, \
                 patch.object(gate, 'run', return_value=0) as scanner, \
                 patch.object(gate, 'report', side_effect=documents), \
                 patch.object(gate, 'tool', return_value='osv-scanner'):
                result = next(r for r in gate.dependencies(Path(folder), all_severities=all_severities)
                              if r['scanner'] == 'npm-audit')
                self.assertEqual('blocked_findings' if all_severities else 'pass', result['status'])
                self.assertEqual(1 if all_severities else 0, result['blocking_findings'])
                self.assertEqual(0, result['raw_high_critical_findings'])
                command = next(call.args[0] for call in scanner.call_args_list if 'audit' in call.args[0])
                self.assertEqual(not all_severities, '--audit-level=high' in command)

    def test_all_mode_requires_valid_npm_total_instead_of_assuming_zero(self):
        for total in (None, True, '1', -1):
            documents = [{'dependencies': [{'name': 'fixture', 'vulns': []}]},
                         {'metadata': {'vulnerabilities': {'high': 0, 'critical': 0, 'total': total}}}]
            with self.subTest(total=total), tempfile.TemporaryDirectory() as folder, \
                 patch.object(gate, 'run', return_value=0), patch.object(gate, 'report', side_effect=documents), \
                 self.assertRaisesRegex(RuntimeError, 'Invalid npm vulnerability count'):
                gate.dependencies(Path(folder), all_severities=True)

    def test_all_severity_cli_allows_only_image_dependencies_and_sarif(self):
        for mode in ('image', 'dependencies', 'sarif', 'secrets', 'install'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder, \
                 patch('sys.argv', ['security_gate.py', mode, '--all-severities', '--image', 'fixture', '--reports', folder]), \
                 patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO), \
                 patch.object(gate, 'image', return_value=[{'status': 'pass'}]) as image, \
                 patch.object(gate, 'dependencies', return_value=[{'status': 'pass'}]) as dependencies, \
                 patch.object(gate, 'sarif', return_value=[{'status': 'pass'}]) as sarif:
                allowed = mode in ('image', 'dependencies', 'sarif')
                self.assertEqual(0 if allowed else 2, gate.main())
                if mode == 'image': self.assertTrue(image.call_args.kwargs['all_severities'])
                elif mode == 'dependencies': self.assertTrue(dependencies.call_args.kwargs['all_severities'])
                elif mode == 'sarif': self.assertTrue(sarif.call_args.kwargs['all_severities'])
                else:
                    self.assertFalse(image.called or dependencies.called or sarif.called)

    def test_new_not_affected_classes_are_counted_separately_while_unknown_raw_finding_blocks(self):
        base = {'distribution': 'debian', 'release': '13', 'artifact_type': 'deb',
                'artifact_versions': {'libc6': 'reviewed'}, 'requires_dpkg': {'libc6': 'reviewed'},
                'review_record': 'review.md'}
        execution = dict(base, classification='not_affected_execution_path', ids=['reviewed-execution'],
                         requires_source_lf_sha256={'/app/app/main.py': 'a'*64})
        configuration = dict(base, classification='not_affected_build_configuration', ids=['reviewed-configuration'],
                             file_sha256={'/lib/libc.so.6': 'b'*64}, requires_architecture='amd64')
        policy = {'schema_version': 2, 'review_policy': 'source_and_artifact_bound',
                  'source_bindings': {'review.md': 'c'*64}, 'assessments': [execution, configuration]}
        evidence = {'distribution': 'debian', 'release': '13', 'packages': {'libc6': 'reviewed'},
                    'source_lf_sha256': {'/app/app/main.py': 'a'*64},
                    'file_sha256': {'/lib/libc.so.6': 'b'*64}, 'architecture': 'amd64'}
        sample = {'source': {'type': 'image'}, 'matches': [
            {'artifact': {'type': 'deb', 'name': 'libc6', 'version': 'reviewed'},
             'vulnerability': {'id': identifier, 'severity': 'Unknown'}}
            for identifier in ('reviewed-execution', 'reviewed-configuration', 'raw-unknown')]}
        def inspection(command, **kwargs):
            field = command[-2]
            if field == '{{json .Id}}': output = '"sha256:fixture"'
            elif field == '{{json .Config.Cmd}}': output = json.dumps(['uvicorn', 'app.agent_api.main:app', '--host', '0.0.0.0', '--port', '9000', '--workers', '1'])
            else: output = 'reviewed-head'
            return type('Inspection', (), {'returncode': 0, 'stdout': output})()
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(gate, 'tool', return_value='grype'), \
             patch.object(gate.subprocess, 'run', side_effect=inspection), \
             patch.object(gate.subprocess, 'check_output', return_value='reviewed-head'), \
             patch.object(gate, 'run', return_value=2), \
             patch.object(gate, 'report', return_value=sample), \
             patch.object(gate.image_policy, 'inventory', return_value=evidence):
            result = gate.image(Path(folder), 'candidate', vendor_policy=policy, all_severities=True)[0]
            self.assertEqual('blocked_findings', result['status'])
            self.assertEqual(1, result['blocking_findings'])
            self.assertEqual(1, result['distribution_assessments']['not_affected_execution_path'])
            self.assertEqual(1, result['distribution_assessments']['not_affected_build_configuration'])
            self.assertEqual(0, result['distribution_assessments']['not_affected_component_absent'])
            sample['matches'].pop()
            result = gate.image(Path(folder), 'candidate', vendor_policy=policy, all_severities=True)[0]
            self.assertEqual('pass_vendor_policy', result['status'])
            self.assertEqual(0, result['blocking_findings'])

    def test_all_severity_image_gate_blocks_low_and_unknown_even_if_scanner_exit_is_zero(self):
        sample = {'matches': [{'vulnerability': {'id': 'low-fixture', 'severity': 'Low'}},
                              {'vulnerability': {'id': 'unknown-fixture', 'severity': 'Unknown'}}],
                  'source': {'type': 'image'}}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(gate, 'tool', return_value='grype'), \
                 patch.object(gate.subprocess, 'run', return_value=type('Inspection', (), {'returncode': 0, 'stdout': '"sha256:fixture"'})()), \
                 patch.object(gate, 'run', return_value=0), \
                 patch.object(gate, 'report', return_value=sample):
                records = gate.image(Path(folder), 'candidate', all_severities=True)
                self.assertEqual('blocked_findings', records[0]['status'])
                self.assertEqual(2, records[0]['blocking_findings'])
                self.assertEqual(0, records[0]['raw_high_critical_findings'])
                self.assertEqual('all', records[0]['severity_scope'])
                self.assertEqual(2, records[0]['all_findings'])

    def test_all_severity_image_gate_cannot_apply_residual_risk_acceptance(self):
        with self.assertRaisesRegex(RuntimeError, 'does not accept residual'):
            gate.image(Path('.'), 'candidate', approval={'approved': True}, all_severities=True)

    def test_unavailable_nonzero_empty_and_skipped_results_cannot_pass(self):
        self.assertEqual('error', gate.classify(125, {}, 0))
        self.assertEqual('error', gate.classify(0, None, 0))
        self.assertEqual('error', gate.classify(1, {}, 0))
        self.assertEqual('error', gate.classify(0, {}, 0, skipped=1))
        self.assertEqual('blocked_findings', gate.classify(2, {}, 1, valid_codes=(0, 2)))
        self.assertEqual('error', gate.classify(1, {'partial': True}, 3, valid_codes=(0, 2)))
        self.assertEqual('error', gate.classify(2, {'partial': True}, 3, valid_codes=(0, 1)))
        self.assertFalse(gate.image_document({}))
        self.assertFalse(gate.image_document({'matches': []}))
        self.assertFalse(gate.image_document({'matches': [], 'source': {'type': 'directory'}}))
        self.assertTrue(gate.image_document({'matches': [], 'source': {'type': 'image'}}))

    def test_codeql_high_result_blocks_while_medium_is_reported_without_block(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            sample = {'runs': [{'tool': {'driver': {'name': 'CodeQL', 'rules': [
                {'id': 'critical', 'properties': {'security-severity': '9.8'}},
                {'id': 'medium', 'properties': {'security-severity': '5.0'}}]}},
                'results': [{'ruleId': 'critical'}, {'ruleId': 'medium'}]}]}
            (folder / 'test.sarif').write_text(json.dumps(sample), encoding='utf-8')
            self.assertEqual(1, gate.sarif(folder)[0]['blocking_findings'])
            self.assertEqual('blocked_findings', gate.sarif(folder)[0]['status'])
            all_levels = gate.sarif(folder, all_severities=True)[0]
            self.assertEqual(2, all_levels['blocking_findings'])
            self.assertEqual(1, all_levels['raw_high_critical_findings'])

    def test_all_severity_codeql_gate_counts_low_medium_and_quality_warnings(self):
        rules = [
            {'id': 'low', 'properties': {'security-severity': '2.0'}},
            {'id': 'medium', 'properties': {'security-severity': '5.0'}},
            {'id': 'quality-warning', 'defaultConfiguration': {'level': 'warning'}},
            {'id': 'quality-note'},
            {'id': 'quality-none'},
        ]
        results = [{'ruleId': r['id']} for r in rules]
        results[3]['level'] = 'note'
        results[4]['level'] = 'none'
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            sample = {'runs': [{'tool': {'driver': {'name': 'CodeQL', 'rules': rules}}, 'results': results}]}
            (folder / 'quality.sarif').write_text(json.dumps(sample), encoding='utf-8')
            self.assertEqual('pass', gate.sarif(folder)[0]['status'])
            record = gate.sarif(folder, all_severities=True)[0]
            self.assertEqual('blocked_findings', record['status'])
            self.assertEqual(5, record['blocking_findings'])
            self.assertEqual(5, record['all_findings'])
            self.assertEqual('all', record['severity_scope'])
            self.assertEqual(0, record['raw_high_critical_findings'])

    def test_missing_or_malformed_codeql_output_is_failure(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            with self.assertRaises(RuntimeError):
                gate.sarif(folder)
            (folder / 'bad.sarif').write_text('{"runs":[]}', encoding='utf-8')
            with self.assertRaises(RuntimeError):
                gate.sarif(folder)
            (folder / 'bad.sarif').write_text('{}', encoding='utf-8')
            with self.assertRaises(RuntimeError):
                gate.sarif(folder)

    def test_vex_is_exact_unexpired_source_bound_and_never_default(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            source = root / 'client.py'
            source.write_text('embedded_only = True\n', encoding='utf-8')
            assessment = {'ecosystem': 'PyPI', 'package': 'chromadb', 'version': '1.5.9', 'ids': ['CVE-fixture'],
                          'status': 'not_affected', 'justification': 'vulnerable_code_not_in_execute_path', 'references': ['https://example.invalid/advisory']}
            policy = {'schema_version': 1, 'expires_on': '2026-11-25', 'source_bindings': {'client.py': gate.source_digest(source)}, 'assessments': [assessment]}
            path = root / 'vex.json'
            path.write_text(json.dumps(policy), encoding='utf-8')
            verified = gate.load_vex(path, today=date(2026, 10, 26), root=root)
            self.assertTrue(gate.contextual_not_affected(verified, 'chromadb', '1.5.9', ['CVE-fixture']))
            self.assertFalse(gate.contextual_not_affected(None, 'chromadb', '1.5.9', ['CVE-fixture']))
            self.assertFalse(gate.contextual_not_affected(verified, 'chromadb', '1.5.10', ['CVE-fixture']))
            self.assertFalse(gate.contextual_not_affected(verified, 'chromadb', '1.5.9', ['CVE-new']))
            with self.assertRaises(RuntimeError):
                gate.load_vex(path, today=date(2026, 11, 26), root=root)
            source.write_text('embedded_only = False\n', encoding='utf-8')
            with self.assertRaises(RuntimeError):
                gate.load_vex(path, today=date(2026, 10, 26), root=root)

    def test_source_bound_vex_survives_calendar_but_new_cve_version_or_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name); source = root/'client.py'
            source.write_text('embedded_only = True\n', encoding='utf-8')
            assessment = {'ecosystem':'PyPI', 'package':'chromadb', 'version':'1.5.9', 'ids':['CVE-fixture'],
                          'status':'not_affected', 'justification':'vulnerable_code_not_in_execute_path',
                          'references':['https://example.invalid/advisory']}
            policy = {'schema_version':2, 'review_policy':'source_and_execution_path_bound',
                      'source_bindings':{'client.py':gate.source_digest(source)}, 'assessments':[assessment]}
            path = root/'vex.json'; path.write_text(json.dumps(policy), encoding='utf-8')
            verified = gate.load_vex(path, today=date(2040,1,1), root=root)
            self.assertTrue(gate.contextual_not_affected(verified,'chromadb','1.5.9',['CVE-fixture']))
            self.assertFalse(gate.contextual_not_affected(verified,'chromadb','1.5.9',['CVE-new']))
            self.assertFalse(gate.contextual_not_affected(verified,'chromadb','new-version',['CVE-fixture']))
            self.assertFalse(gate.contextual_not_affected(None,'chromadb','1.5.9',['CVE-fixture']))
            source.write_text('remote_server = True\n', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError,'source binding changed'):
                gate.load_vex(path, today=date(2040,1,1), root=root)


if __name__ == '__main__':
    unittest.main()
