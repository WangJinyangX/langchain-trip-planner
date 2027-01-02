"""Public consumer checks use canonical bytes and immutable image content."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from tools.tests.git_fixture import isolated_git
import zipfile


from tools.release import public_container_consumer as consumer

ROOT = Path(__file__).resolve().parents[2]


def archive_bytes(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


PRIVATE_PATHS = (
    '.local/maintenance.md', 'nested/.LOCAL/state', '.codex-private/state', 'backend/.env', '.env',
    'backend/.env.docker', 'frontend/.env', 'frontend/.ENV.local', 'deploy/runtime/config',
    'deploy/runtime-production/business.env', 'Deploy/RUNTIME-Production/agent.env',
    'backend/data/chroma/index', 'backend/data/knowledge_uploads/file', 'backend/data/agent-runtime/state',
    'backend/data/trip_planner.db-wal', 'backend/data/index-commands.sqlite3-shm',
    'backend/data/acceptance-budget.sqlite3', 'Backend/Data/Backups/snapshot', 'backend/data/service.lock',
    'backend/data/agent-instance.lock', 'backend/data/knowledge/local.sqlite3', 'backend/logs/application.log',
    'backend/evals/results/local.json', 'backend/evals/rag_report.json', 'backups/data', '.cache/output',
    'security-reports/report.json', 'frontend/node_modules/pkg', 'frontend/playwright-report/index.html',
    'frontend/test-results/trace.zip',
)


class CurrentSourceDossierAdapterTests(unittest.TestCase):
    @isolated_git()
    def test_embedded_original_git_zip_is_verified_against_actual_git_and_source_core(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            env = os.environ.copy()
            def git(*args):
                return subprocess.check_output(['git','-c','core.autocrlf=false',
                    '-c','user.name=source-fixture','-c','user.email=source@example.invalid',
                    '-c','commit.gpgsign=false',*args],cwd=root,env=env,stderr=subprocess.PIPE)
            git('init','--quiet')
            (root/'LICENSE').write_bytes(b'public fixture license\n')
            (root/'app.py').write_bytes(b'print(1)\n')
            git('add','LICENSE','app.py');git('commit','--quiet','-m','source fixture')
            revision = git('rev-parse','HEAD').decode().strip()
            tree = git('rev-parse','HEAD^{tree}').decode().strip()
            raw = git('archive','--format=zip',revision)
            original = root/'canonical.zip'; original.write_bytes(raw)
            actual = consumer.container_sources.verify_full_git_source_archive(original,revision,tree,root=root)
            nested = 'runtime-provenance/current/canonical-git-source.zip'
            signed = 'runtime-provenance/postgres/gosu-signature-receipt.json'
            signature = b'only a synthetic signature-receipt fixture'
            def digest(value):return hashlib.sha256(value).hexdigest()
            rows = {nested:{'bytes':len(raw),'sha256':digest(raw)},
                    signed:{'bytes':len(signature),'sha256':digest(signature)}}
            candidate = {'source':actual}
            source = {'final_source_dossier':candidate}
            manifest = {'source':revision,'images':{},'source_dossier_sha256':digest(
                consumer.container_sources.canonical_dossier_bytes(candidate))}
            result = {'public_integrity_binding_verified':True,
                      'preseal_archive_reverified_by_public_consumer':False,'publication_authorized':False}
            with zipfile.ZipFile(io.BytesIO(archive_bytes({nested:raw,signed:signature}))) as bundle, \
                patch.object(consumer.container_sources,'source_core_identity_from_rows',return_value={'fixture':1}) as core, \
                patch.object(consumer.container_sources,'verify_public_dossier_binding',return_value=result) as binding:
                self.assertEqual(consumer.verify_current_source_dossier(bundle,source,manifest,rows,root=root),result)
                core.assert_called_once_with(rows, source, revision=revision)
                self.assertEqual(binding.call_args.kwargs['current_source'],actual)
                self.assertEqual(binding.call_args.kwargs['signature_receipt_raw'],signature)
                self.assertFalse(result['publication_authorized'])
                for invalid in ({**manifest,'source_dossier_sha256':'0' * 64},
                                {**manifest,'source':'0' * 40}):
                    with self.assertRaises((RuntimeError,subprocess.CalledProcessError)):
                        consumer.verify_current_source_dossier(bundle,source,invalid,rows,root=root)
                for invalid in ({signed:rows[signed]},{**rows,nested:{**rows[nested],'sha256':'0' * 64}}):
                    with self.assertRaisesRegex(RuntimeError,'canonical full Git source archive'):
                        consumer.verify_current_source_dossier(bundle,source,manifest,invalid,root=root)
                self.assertEqual(binding.call_count,1)


class PublicConsumerTests(unittest.TestCase):
    def test_checksum_paths_and_duplicates_rejected(self):
        digest = 'a' * 64
        self.assertEqual(consumer.checksum_entries(f'{digest}  project/file\n'.encode()), {'project/file': digest})
        for names in (['../outside'], ['/absolute'], ['a\\b'], ['same', 'same']):
            with self.subTest(names=names), self.assertRaises(RuntimeError):
                consumer.checksum_entries(''.join(f'{digest}  {name}\n' for name in names).encode())

    def test_hosted_source_uses_canonical_bytes_and_excludes_private_paths(self):
        files = {'LICENSE': b'license\n', 'THIRD_PARTY_NOTICES.md': b'notices\n', 'README.md': b'LF\n'}
        files['AGENTS.md'] = b'public guide'
        files['backend/.env.example'] = b'example'
        files['backend/data/knowledge/beijing.md'] = b'public knowledge'
        hosted = lambda entries: archive_bytes({'repository-tag/' + name: value for name, value in entries.items()})
        result = consumer.compare_tag_archive(hosted(files), archive_bytes(files))
        self.assertTrue(result['all_file_contents_match_commit'])
        with self.assertRaisesRegex(RuntimeError, 'canonical'):
            consumer.compare_tag_archive(hosted({**files, 'README.md': b'CRLF\r\n'}), archive_bytes(files))
        for path in PRIVATE_PATHS:
            with self.subTest(path=path), self.assertRaisesRegex(RuntimeError, 'Private/runtime'):
                private = {**files, path: b'synthetic'}
                consumer.compare_tag_archive(hosted(private), archive_bytes(private))

    def test_project_zip_excludes_private_files_even_when_tag_and_checksums_match(self):
        images = {service: {'id': service, 'layers': [service]} for service in consumer.SERVICES}
        candidate = {'images': {service: {'base_id': service, 'base_layers': [service]} for service in images}}

        def verify(tag, extra=None):
            files = {'project/' + name: data for name, data in tag.items()}
            files.update(extra or {})
            files['manifest.json'] = json.dumps({'images': images, 'downloads': {}}).encode()
            files['SHA256SUMS'] = ''.join(
                hashlib.sha256(data).hexdigest() + '  ' + name + '\n' for name, data in files.items()
            ).encode()
            return consumer.verify_source_bundle(io.BytesIO(archive_bytes(files)), candidate, archive_bytes(tag))

        public = {'backend/data/knowledge/beijing.md': b'public knowledge', 'backend/.env.example': b'example'}
        self.assertTrue(verify(public)['project_files_match_tag'])  # Historical tag without a guide.
        public['AGENTS.md'] = b'public guide'
        self.assertTrue(verify(public)['project_files_match_tag'])
        for name in PRIVATE_PATHS:
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'Private/runtime'):
                verify({**public, name: b'synthetic'})
        for name in ('licenses/.local/notes.md', 'runtime-provenance/.env', 'python/pkg/.git/config'):
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'Private/runtime'):
                verify(public, {name: b'synthetic'})
        with self.assertRaisesRegex(RuntimeError, 'Noncanonical project source prefix'):
            verify(public, {'Project/README.md': b'synthetic'})

    def test_source_bundle_inner_hashes_and_base_binding(self):
        images = {service: {'id': service, 'layers': [service + '-layer']} for service in consumer.SERVICES}
        candidate = {'images': {service: {'base_id': row['id'], 'base_layers': row['layers']} for service, row in images.items()}}
        content = b'upstream bytes'
        project = archive_bytes({'source.txt': b'canonical source'})
        files = {'sources/input': content, 'project/source.txt': b'canonical source', 'manifest.json': json.dumps({
            'images': images, 'downloads': {'sources/input': {'sha256': hashlib.sha256(content).hexdigest()}}}).encode()}
        files['SHA256SUMS'] = ''.join(hashlib.sha256(value).hexdigest() + '  ' + name + '\n' for name, value in files.items()).encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sources.zip'
            path.write_bytes(archive_bytes(files))
            self.assertTrue(consumer.verify_source_bundle(path, candidate, project)['zip_crc_passed'])
            with self.assertRaisesRegex(RuntimeError, 'canonical Tag'):
                consumer.verify_source_bundle(path, candidate, archive_bytes({'source.txt': b'different Tag source'}))
            with self.assertRaisesRegex(RuntimeError, 'Missing public developer guide'):
                consumer.verify_source_bundle(path, candidate, archive_bytes({'AGENTS.md': b'guide'}))
            wrong = copy.deepcopy(candidate)
            wrong['images']['agent']['base_id'] = 'wrong'
            with self.assertRaisesRegex(RuntimeError, 'different application base'):
                consumer.verify_source_bundle(path, wrong, project)
            path.write_bytes(archive_bytes({**files, 'sources/input': b'tampered'}))
            with self.assertRaisesRegex(RuntimeError, 'hash differs'):
                consumer.verify_source_bundle(path, candidate, project)

    def test_image_config_digest_is_distinct_from_engine_id_and_mutations_fail(self):
        source = 'a' * 40
        config = {field: None for field in consumer.CONFIG_FIELDS}
        config['Labels'] = {'org.opencontainers.image.revision': source}
        actual = {'Id': 'sha256:engine-id', 'Config': copy.deepcopy(config),
                  'RootFS': {'Layers': ['sha256:layer1', 'sha256:layer2']}, 'Os': 'linux', 'Architecture': 'amd64'}
        expected = {'config_digest': 'sha256:archive-config', 'layers': actual['RootFS']['Layers'][:], 'configuration': config}
        registry = {'config': {'digest': expected['config_digest']}}
        consumer.registry_image_checks(actual, registry, expected, source, 'linux/amd64')
        mutations = [
            ('registry', lambda value: value['config'].update(digest='sha256:wrong')),
            ('actual', lambda value: value['RootFS']['Layers'].reverse()),
            ('actual', lambda value: value['Config'].update(Cmd=['unexpected'])),
            ('actual', lambda value: value['Config']['Labels'].update({'org.opencontainers.image.revision': 'b' * 40})),
            ('actual', lambda value: value.update(Architecture='arm64')),
        ]
        for target, mutation in mutations:
            with self.subTest(target=target):
                changed = {'registry': copy.deepcopy(registry), 'actual': copy.deepcopy(actual)}
                mutation(changed[target])
                with self.assertRaises(RuntimeError):
                    consumer.registry_image_checks(changed['actual'], changed['registry'], expected, source, 'linux/amd64')

    def test_project_source_crlf_equivalence_rejects_other_text_and_binary_changes(self):
        images = {service: {'id': service, 'layers': [service + '-layer']} for service in consumer.SERVICES}
        candidate = {'images': {service: {'base_id': row['id'], 'base_layers': row['layers']} for service, row in images.items()}}
        cases = [
            (b'first\r\nsecond\n', b'first\nsecond\n', True),
            ('中文\r\n'.encode(), '中文\n'.encode(), True),
            (b'changed\r\n', b'original\n', False),
            (b'\0binary\r\n', b'\0binary\n', False),
            (b'\xffbinary\r\n', b'\xffbinary\n', False),
            (b'first\r', b'first\n', False),
            (b'first\r\n', b'first', False),
            (b'\0unchanged\r\n', b'\0unchanged\r\n', True),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sources.zip'
            for bundled, committed, allowed in cases:
                files = {'project/source.txt': bundled,
                         'manifest.json': json.dumps({'images': images, 'downloads': {}}).encode()}
                files['SHA256SUMS'] = ''.join(hashlib.sha256(value).hexdigest() + '  ' + name + '\n' for name, value in files.items()).encode()
                path.write_bytes(archive_bytes(files))
                with self.subTest(bundled=bundled, committed=committed):
                    if allowed:
                        result = consumer.verify_source_bundle(path, candidate, archive_bytes({'source.txt': committed}))
                        self.assertEqual(['source.txt'] if bundled != committed else [], result['project_crlf_normalized_files'])
                        self.assertTrue(result['all_inner_hashes_verified'])
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'canonical Tag'):
                            consumer.verify_source_bundle(path, candidate, archive_bytes({'source.txt': committed}))

    def test_complete_distribution_requires_exact_project_and_generated_inventory(self):
        from unittest.mock import patch
        images = {service: {'id': service, 'layers': [service]} for service in consumer.SERVICES}
        manifest = {'source': 'c' * 40, 'images': {s: {'base_id': s, 'base_layers': [s]} for s in images}}
        tag = {'tools/release/container_sources.py': b'script', 'AGENTS.md': b'guide',
               'LICENSE': b'license', 'docs/licenses/notice': b'notice', 'README.md': b'docs'}
        files = {'project/' + k: v for k, v in tag.items() if k != 'README.md'}
        files['python/pkg.tar.gz'] = b'sdist'
        downloads = {'python/pkg.tar.gz': {'sha256': hashlib.sha256(b'sdist').hexdigest()}}
        locks = {'wheel-rust/pkg.lock': {'sha256': hashlib.sha256(b'lock').hexdigest(),
                                        'source_archive': 'python/pkg.tar.gz',
                                        'source_sha256': downloads['python/pkg.tar.gz']['sha256']}}
        supplements = {'native_rust_source_locks': locks, 'missing_wheel_notices': [{'material': 'licenses/wheel'}]}
        materials = {'licenses/REVIEW-SUPPLEMENTS.json': json.dumps(supplements).encode(),
                     'licenses/SUPPLEMENT-EXTRACTION.py': b'code', 'licenses/wheel': b'notice',
                     **{'runtime-provenance/' + s + '/record': b'proof' for s in images}}
        inventory = {k: hashlib.sha256(v).hexdigest() for k, v in materials.items()}
        files.update(materials)
        files['wheel-rust/pkg.lock'] = b'lock'
        files['manifest.json'] = json.dumps({'images': images,
                                             'review_supplements': supplements, 'materials': inventory, 'downloads': downloads}).encode()

        def verify(values):
            checks = ''.join(hashlib.sha256(v).hexdigest() + '  ' + k + '\n' for k, v in values.items())
            raw = archive_bytes({**values, 'SHA256SUMS': checks.encode()})
            return consumer.verify_source_bundle(io.BytesIO(raw), manifest, archive_bytes(tag))

        with patch('tools.release.container_sources.PROJECT_SOURCE_PATHS',
                   ('tools/release/container_sources.py', 'AGENTS.md', 'LICENSE', 'docs/licenses')):
            self.assertTrue(verify(files)['project_files_match_tag'])
            for name in ('project/LICENSE', 'project/docs/licenses/notice', 'wheel-rust/pkg.lock', *materials):
                with self.subTest(missing=name), self.assertRaises(RuntimeError):
                    verify({k: v for k, v in files.items() if k != name})
            for name in ('project/README.md', 'licenses/unlisted', 'notes', 'wheel-rust/pkg.lock', 'licenses/wheel'):
                with self.subTest(extra_or_changed=name), self.assertRaises(RuntimeError):
                    verify({**files, name: b'wrong'})

            for key, value in [('source_sha256', '0' * 64), ('source_archive', 'python/other.tar.gz')]:
                manifest_data = json.loads(files['manifest.json'])
                rows = manifest_data['review_supplements']
                rows['native_rust_source_locks']['wheel-rust/pkg.lock'][key] = value
                changed = json.dumps(rows).encode()
                manifest_data['materials']['licenses/REVIEW-SUPPLEMENTS.json'] = hashlib.sha256(changed).hexdigest()
                with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, 'Source lock'):
                    verify({**files, 'manifest.json': json.dumps(manifest_data).encode(),
                            'licenses/REVIEW-SUPPLEMENTS.json': changed})

    def test_historical_manifest_name_never_selects_the_pull_destination(self):
        for service in consumer.SERVICES:
            current = 'ghcr.io/wangjinyangx/langchain-trip-planner-' + service
            old = 'ghcr.io/w205614/langchain-trip-planner-' + service
            self.assertEqual(current + ':v0.3.1', consumer.pull_tag(service, 'v0.3.1', old + ':v0.3.1'))
            self.assertEqual(current + ':v1.2.3', consumer.pull_tag(service, 'v1.2.3', current + ':v1.2.3'))
            for tag in (old + ':v1.2.3', current + ':v1.2.4', 'another.example/test:v1.2.3'):
                with self.subTest(tag=tag), self.assertRaises(RuntimeError):
                    consumer.pull_tag(service, 'v1.2.3', tag)

    def test_matching_bytes_do_not_admit_zip_links_or_devices(self):
        files = {'LICENSE': b'license', 'THIRD_PARTY_NOTICES.md': b'notice'}
        for mode in (0o120777, 0o020644, 0o010600):
            entry = zipfile.ZipInfo('repo/LICENSE')
            entry.create_system = 3
            entry.external_attr = mode << 16
            hosted = archive_bytes({entry: b'license', 'repo/THIRD_PARTY_NOTICES.md': b'notice'})
            with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, 'file type'):
                consumer.compare_tag_archive(hosted, archive_bytes(files))

    def test_consumer_workflow_has_only_read_permissions_and_no_token(self):
        workflow = (ROOT / '.github/workflows/publish-containers.yml').read_text(encoding='utf-8')
        job = workflow.split('\n  consumer:\n', 1)[1]
        self.assertIn('needs: publish', job)
        self.assertIn('contents: read', job)
        self.assertNotIn('write', job)
        self.assertNotIn('GH_TOKEN', job)
        self.assertNotIn('secrets.', job)
        self.assertIn('ref: ${{ inputs.version }}', job)
        self.assertIn('fetch-depth: 0', job)
        self.assertIn('--source "$GITHUB_SHA"', job)

    @isolated_git()
    def test_standalone_consumer_uses_exact_verifier_and_immutable_tag_source(self):
        workflow = (ROOT / '.github/workflows/consume-published-containers.yml').read_text(encoding='utf-8')
        self.assertIn('workflow_dispatch:', workflow)
        self.assertIn('ref: ${{ github.sha }}', workflow)
        self.assertIn('fetch-depth: 0', workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertIn('contents: read', workflow)
        self.assertIn("f'refs/tags/{version}^{{commit}}'", workflow)
        self.assertIn('--source "$PUBLISHED_SOURCE"', workflow)
        for forbidden in ('packages: write', 'GH_TOKEN', 'secrets.', 'container_release.py',
                          'needs:', 'push:', 'pull_request:', '--source "$GITHUB_SHA"'):
            self.assertNotIn(forbidden, workflow)
        for pinned in ('actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1',
                       'actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0',
                       'actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9'):
            self.assertIn(pinned, workflow)
        resolver = textwrap.dedent(workflow.split("          python - <<'PY'\n", 1)[1].split('\n          PY', 1)[0])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = os.environ.copy()
            def git(*args):
                return subprocess.check_output(['git', '-c', 'user.name=consumer-fixture',
                    '-c', 'user.email=consumer@example.invalid', '-c', 'commit.gpgsign=false',
                    '-c', 'tag.gpgSign=false', *args], cwd=root, env=env, stderr=subprocess.PIPE, text=True).strip()
            git('init', '--quiet')
            (root / 'source.txt').write_text('published application source\n', encoding='utf-8')
            git('add', 'source.txt'); git('commit', '--quiet', '-m', 'published source')
            published = git('rev-parse', 'HEAD')
            git('tag', '-a', 'v1.2.3', '-m', 'immutable release')
            (root / 'verifier.txt').write_text('new verifier\n', encoding='utf-8')
            git('add', 'verifier.txt'); git('commit', '--quiet', '-m', 'new verifier')
            verifier = git('rev-parse', 'HEAD')
            output = root / 'workflow-env'
            env.update(VERSION='v1.2.3', GITHUB_SHA=verifier, GITHUB_ENV=str(output))
            result = subprocess.run([sys.executable, '-c', resolver], cwd=root, env=env, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr.decode())
            self.assertNotEqual(published, verifier)
            self.assertEqual('PUBLISHED_SOURCE=' + published + '\n', output.read_text(encoding='utf-8'))
            original = output.read_bytes()
            for version in ('invalid-version', 'v9.9.9'):
                env['VERSION'] = version
                result = subprocess.run([sys.executable, '-c', resolver], cwd=root, env=env, capture_output=True)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual(original, output.read_bytes())


if __name__ == '__main__':
    unittest.main()
