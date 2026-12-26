import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from tools.release import container_release as release
from tools.release.container_release import verify_registry_destinations, verify_release_version

ROOT = Path(__file__).resolve().parents[2]


class ContainerPublicationGuards(unittest.TestCase):
    def command(self, version, directory, **environment):
        env = {**os.environ, 'CI': '', 'GITHUB_REPOSITORY': '', 'GH_TOKEN': '', **environment}
        return subprocess.run([sys.executable, 'tools/release/container_release.py', '--version', version,
                               'promote', '--directory', str(directory)], env=env, capture_output=True, text=True)

    def test_unreadable_existing_package_does_not_authorize_a_push(self):
        with patch('tools.release.container_release.api', side_effect=HTTPError('https://example.invalid', 404, 'missing', {}, None)):
            with self.assertRaises(HTTPError):
                verify_registry_destinations('v2.3.4')

    def test_existing_registry_requires_a_nonempty_first_page_for_each_package(self):
        other = {'metadata': {'container': {'tags': ['v1.0.0']}}}
        with patch('tools.release.container_release.api', side_effect=[[other], [], [other]]):
            with self.assertRaisesRegex(RuntimeError, 'Empty package'):
                verify_registry_destinations('v2.3.4')
        with patch('tools.release.container_release.api', side_effect=[[other] * 100, [], [other], [other]]) as api:
            verify_registry_destinations('v2.3.4')
            self.assertEqual(api.call_count, 4)

    def test_existing_tag_in_last_destination_on_later_page_blocks_publication(self):
        other = {'metadata': {'container': {'tags': ['v1.0.0']}}}
        occupied = {'metadata': {'container': {'tags': ['v2.3.4']}}}
        pages = [[other], [other], [other] * 100, [occupied]]
        with patch('tools.release.container_release.api', side_effect=pages) as api:
            with self.assertRaisesRegex(RuntimeError, 'already exists'):
                verify_registry_destinations('v2.3.4')
        self.assertIn('frontend/versions?per_page=100&page=2', api.call_args.args[0])

    def test_local_execution_cannot_publish(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.command('v0.1.3', directory)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('requires this repository Actions workflow', result.stderr)

    def test_shell_like_version_is_rejected_before_any_candidate_read(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.command('v0.1.3;echo unexpected', directory)
            self.assertEqual(result.returncode, 2)
            self.assertIn('version must be vX.Y.Z', result.stderr)

    def test_mismatched_source_is_rejected_before_registry_or_github_access(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'container-manifest.json').write_text(json.dumps({
                'source': 'a' * 40, 'version': 'v0.1.3', 'platform': 'linux/amd64',
                'images': dict.fromkeys(('agent', 'backend', 'frontend'))}))
            result = self.command('v0.1.3', directory, CI='true', GITHUB_REPOSITORY='WangJinyangX/langchain-trip-planner',
                                  GH_TOKEN='synthetic-never-send', GITHUB_SHA='b' * 40)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Candidate version/source mismatch', result.stderr)


class ExternalCurrentProfileApprovalTests(unittest.TestCase):
    def test_requires_independent_dossier_and_exact_outer_checksum_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checks = root / 'SHA256SUMS'
            checks.write_bytes(b'synthetic validated three-asset checksum inventory\n')
            digest = hashlib.sha256(checks.read_bytes()).hexdigest()
            approval = hashlib.sha256(b'independently approved synthetic dossier').hexdigest()
            manifest = {'profile': release.container_sources.PGVECTOR_PYTHON_PROFILE,
                        'images': dict.fromkeys(release.PGVECTOR_SERVICES),
                        'source_dossier_sha256': approval}
            def verify(a, b):
                return release.verify_external_release_approval(root, manifest, a, b)
            verify(approval, digest)
            for a, b in ((None, digest), ('', digest), (approval, None), (approval, ''),
                         (approval.upper(), digest), (approval, 'x' * 64),
                         ('0' * 64, digest), (approval, '0' * 64)):
                with self.subTest(a=a, b=b), self.assertRaises(RuntimeError):
                    verify(a, b)
            checks.write_bytes(checks.read_bytes() + b'changed')
            with self.assertRaisesRegex(RuntimeError, 'checksum inventory'):
                verify(approval, digest)

    def test_historical_profile_is_not_reinterpreted(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = {'images': dict.fromkeys(release.SERVICES)}
            root = Path(directory)
            release.verify_external_release_approval(root, manifest, None, None)
            release.verify_external_release_approval(root, manifest, '', '')
            with self.assertRaisesRegex(RuntimeError, 'Historical profile'):
                release.verify_external_release_approval(root, manifest, '0' * 64, '1' * 64)

    def test_new_profile_missing_approval_blocks_before_remote_or_docker_activity(self):
        source = 'a' * 40
        manifest = {'version': 'v2.3.4', 'source': source, 'platform': 'linux/amd64',
                    'profile': release.container_sources.PGVECTOR_PYTHON_PROFILE,
                    'images': dict.fromkeys(release.PGVECTOR_SERVICES),
                    'source_dossier_sha256': 'b' * 64}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'container-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            args = SimpleNamespace(directory=root, version='v2.3.4')
            environment = {'CI':'true', 'GITHUB_REPOSITORY':release.REPOSITORY,
                           'GH_TOKEN':'synthetic-never-send', 'GITHUB_SHA':source}
            with patch.dict(os.environ, environment), patch.object(release, 'api') as api, \
                    patch.object(release.subprocess, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'independently approved'):
                    release.promote(args)
                api.assert_not_called()
                run.assert_not_called()


    def test_current_approved_digests_are_not_enough_without_owner_dispatch(self):
        source = 'a' * 40
        approval = hashlib.sha256(b'independently approved synthetic dossier').hexdigest()
        manifest = {'version': 'v2.3.4', 'source': source, 'platform': 'linux/amd64',
                    'profile': release.container_sources.PGVECTOR_PYTHON_PROFILE,
                    'images': dict.fromkeys(release.PGVECTOR_SERVICES),
                    'source_dossier_sha256': approval}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'container-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            checks = root / 'SHA256SUMS'; checks.write_bytes(b'validated fixture')
            args = SimpleNamespace(directory=root, version='v2.3.4',
                                   approved_source_dossier_sha256=approval,
                                   approved_release_checksums_sha256=hashlib.sha256(checks.read_bytes()).hexdigest())
            environment = {'CI':'true', 'GITHUB_REPOSITORY':release.REPOSITORY,
                           'GH_TOKEN':'synthetic-never-send', 'GITHUB_SHA':source,
                           'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_ACTOR':'synthetic-collaborator',
                           'GITHUB_TRIGGERING_ACTOR':'synthetic-collaborator'}
            with patch.dict(os.environ, environment), patch.object(release, 'api') as api, \
                    patch.object(release.subprocess, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'repository-owner workflow dispatch'):
                    release.promote(args)
                api.assert_not_called(); run.assert_not_called()


class PublicationInventoryTests(unittest.TestCase):
    def test_management_requires_the_same_main_source_and_successful_first_attempt(self):
        source = 'f' * 40
        runs = {'total_count': 2, 'workflow_runs': [
            dict(id=i, head_branch='main', head_sha=source, event='push', status='completed',
                 conclusion='success', path=f'.github/workflows/{name}.yml')
            for i, name in enumerate(('ci', 'security'), 1)]}
        names = ['Validate isolated Agent management and role restoration',
                 'Verify joint Java and Agent PostgreSQL recovery']
        for name in names:
            for verdict in ('success', 'skipped', 'failure', None):
                steps = [dict(name=n, conclusion=verdict if n == name else 'success') for n in names]
                jobs = {'total_count': 1, 'jobs': [dict(head_sha=source, run_attempt=1, steps=steps)]}
                with self.subTest(name=name, verdict=verdict), patch.object(release, 'api', side_effect=[runs, jobs]) as get:
                    if verdict == 'success':
                        release.verify_main_runs(source, require_pg_management=True)
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'management control'):
                            release.verify_main_runs(source, require_pg_management=True)
                    self.assertIn('/runs/1/attempts/1/jobs?', get.call_args.args[0])

    def test_public_source_before_promotion_requires_matching_anonymous_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'container-sources-v2.3.4.zip'
            path.write_bytes(b'approved')
            with patch('tools.release.public_container_consumer.request',
                       side_effect=[io.BytesIO(b'approved'), io.BytesIO(b'different'),
                                    RuntimeError('unavailable')]) as fetch:
                release.verify_anonymous_source(path, 'v2.3.4')
                fetch.assert_called_once_with('https://github.com/WangJinyangX/langchain-trip-planner/'
                                              'releases/download/v2.3.4/container-sources-v2.3.4.zip')
                with self.assertRaisesRegex(RuntimeError, 'differs'):
                    release.verify_anonymous_source(path, 'v2.3.4')
                with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                    release.verify_anonymous_source(path, 'v2.3.4')

    def test_new_profile_requires_all_four_roles_and_preserves_historic_inventory(self):
        legacy=dict(images=dict.fromkeys(release.SERVICES))
        new=dict(profile=release.container_sources.PGVECTOR_PYTHON_PROFILE,
                 images=dict.fromkeys(release.PGVECTOR_SERVICES))
        self.assertEqual(release.manifest_profile(legacy),release.container_sources.LEGACY_PYTHON_PROFILE)
        self.assertEqual(release.manifest_profile(new),new['profile'])
        for invalid in ({**new,'images':legacy['images']},{'images':new['images']},
                        {**new,'profile':'unrecognized'}):
            with self.assertRaises(RuntimeError):
                release.manifest_profile(invalid)

    def test_seal_checks_materials_and_all_base_revisions_before_building(self):
        source = 'a' * 40
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = SimpleNamespace(sources=root, output=root / 'sealed', notes=root / 'notes', version='v2.3.4',
                                   agent='agent', backend='backend', frontend='frontend')
            args.notes.write_bytes(b'notes')
            collected = {'images': {s: {'id': s, 'layers': [s]} for s in release.SERVICES}}
            (root / 'manifest.json').write_text(json.dumps(collected))
            bases = [dict(Id=s, Os='linux', Architecture='amd64', RootFS={'Layers': [s]},
                          Config={'Labels': {'org.opencontainers.image.revision': source}}) for s in release.SERVICES]
            bases[-1]['Config']['Labels'] = {}
            with patch.object(release.subprocess, 'check_output', side_effect=[b'', source]), \
                    patch.object(release, 'verify_release_version'), patch.object(release, 'rebuild_materials', return_value=[]), \
                    patch.object(release.container_sources, 'verify_collected_materials') as verify, \
                    patch.object(release, 'inspect', side_effect=bases), patch.object(release.subprocess, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'release commit: frontend'):
                    release.seal(args)
                verify.assert_called_once_with(root, collected, final=True)
                run.assert_not_called()
                self.assertFalse(args.output.exists())

    def test_assets_include_all_pages_and_reject_duplicates_across_pages(self):
        first = [{'name': str(index)} for index in range(100)]
        get = Mock(side_effect=[first, [{'name': 'last'}]])
        self.assertEqual(release.release_assets(7, get)[-1]['name'], 'last')
        self.assertIn('/releases/7/assets?per_page=100&page=2', get.call_args.args[0])
        for invalid in ([first[-1]], {}):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                release.release_assets(7, Mock(side_effect=[first, invalid]))

    def test_main_checks_ignore_other_pushes_and_require_latest_success(self):
        source = 'a' * 40
        ci = dict(path='.github/workflows/ci.yml', event='push', head_branch='main', head_sha=source,
                  status='completed', conclusion='success', id=10)
        security = dict(ci, path='.github/workflows/security.yml', id=11)
        first = [dict(ci, head_branch='other', id=n) for n in range(100)]
        with patch.object(release, 'api', side_effect=[{'workflow_runs': first, 'total_count': 102},
                                                       {'workflow_runs': [ci, security], 'total_count': 102}]) as get:
            release.verify_main_runs(source)
            self.assertIn('page=2', get.call_args.args[0])
        for bad in (dict(ci, head_branch='other'), dict(ci, event='pull_request'),
                    dict(ci, head_sha='b' * 40), dict(ci, status='in_progress')):
            with self.subTest(bad=bad), patch.object(release, 'api', return_value={
                    'workflow_runs': [bad, security], 'total_count': 2}), self.assertRaises(RuntimeError):
                release.verify_main_runs(source)
        with patch.object(release, 'api', return_value={
                'workflow_runs': [ci, security, dict(ci, id=12, conclusion='failure')], 'total_count': 3}):
            with self.assertRaises(RuntimeError):
                release.verify_main_runs(source)

    def test_actual_assets_and_checksums_must_match_exactly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = ['application-images-v2.3.4.tar.gz', 'container-manifest.json', 'container-sources-v2.3.4.zip']
            for name in names:
                (root / name).write_bytes(name.encode())
            def digest(name):
                return hashlib.sha256((root / name).read_bytes()).hexdigest()

            sums = ''.join(f'{digest(name)}  {name}\n' for name in names)
            manifest = {'version': 'v2.3.4', 'archive': {'name': names[0], 'sha256': digest(names[0])}}

            def assets():
                return [dict(name=name, size=(root / name).stat().st_size, state='uploaded',
                             digest='sha256:' + digest(name)) for name in [*names, 'SHA256SUMS']]

            (root / 'SHA256SUMS').write_bytes(sums.encode())
            rows = assets()
            release.verify_release_assets(root, manifest, rows)
            for invalid in [rows[:-1], rows + [dict(rows[-1], name='other')], rows + [rows[0]],
                            rows[:-1] + [dict(rows[-1], digest='sha256:' + '0' * 64)],
                            rows[:-1] + [dict(rows[-1], state='starter')], rows[:-1] + [dict(rows[-1], size=1)]]:
                with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                    release.verify_release_assets(root, manifest, invalid)
            (root / 'SHA256SUMS').write_bytes((sums + '0' * 64 + '  extra\n').encode())
            with self.assertRaises(RuntimeError):
                release.verify_release_assets(root, manifest, assets())


class RegistryPublicationTests(unittest.TestCase):
    def setUp(self):
        self.version = 'v2.3.4'
        self.source = 'a' * 40
        self.digest = 'sha256:' + '1' * 64
        self.config_digest = 'sha256:' + '2' * 64
        self.config = {'Labels': {'org.opencontainers.image.revision': self.source}}
        self.images = {service: {'tag': f'{release.IMAGE_PREFIX}{service}:{self.version}',
                                 'layers': [service], 'config_digest': self.config_digest,
                                 'configuration': {k: self.config.get(k) for k in release.CONFIG_FIELDS}}
                       for service in release.SERVICES}
        self.manifest = dict(version=self.version, source=self.source, images=self.images, platform='linux/amd64')
        self.other = [{'name': self.digest, 'metadata': {'container': {'tags': ['v1.0.0']}}}]
        self.occupied = [{'name': self.digest, 'metadata': {'container': {'tags': [self.version]}}}]

    def pulled_image(self, tag):
        service = tag.rsplit('-', 1)[-1].split(':')[0]
        return dict(RepoDigests=[tag.rsplit(':', 1)[0] + '@' + self.digest], Config=self.config,
                    RootFS={'Layers': [service]}, Os='linux', Architecture='amd64')

    def publish(self, pages):
        receipts = {}
        with patch.object(release, 'api', side_effect=pages), patch.object(release, 'inspect', side_effect=self.pulled_image), \
                patch.object(release.subprocess, 'check_output', return_value=json.dumps({'config': {'digest': self.config_digest}})):
            release.publish_images(self.manifest, receipts)
        return receipts

    def test_partial_publication_only_pushes_missing_targets_and_repeat_never_pushes(self):
        with patch.object(release.subprocess, 'run') as run:
            receipts = self.publish([self.occupied, self.other, self.other] * 2)
            self.assertEqual(set(receipts), set(release.SERVICES))
            self.assertTrue(receipts['agent']['reused'])
            self.assertFalse(receipts['frontend']['reused'])
            self.assertEqual([c.args[0][2] for c in run.call_args_list if c.args[0][1] == 'push'],
                             [self.images[k]['tag'] for k in ('backend', 'frontend')])
            run.reset_mock()
            repeated = self.publish([self.occupied] * 6)
            self.assertTrue(all(row['reused'] and row['digest'] == self.digest for row in repeated.values()))
            self.assertFalse(any(c.args[0][1] == 'push' for c in run.call_args_list))

    def test_same_name_conflicts_prevent_any_push_even_at_the_last_target(self):
        for field, value in [('config_digest', 'sha256:' + '3' * 64), ('layers', ['different']), ('configuration', {})]:
            with self.subTest(field=field), patch.dict(self.images['frontend'], {field: value}), \
                    patch.object(release.subprocess, 'run') as run, self.assertRaises(RuntimeError):
                self.publish([self.other, self.other, self.occupied])
            self.assertFalse(any(c.args[0][1] == 'push' for c in run.call_args_list))

    def test_destination_is_rechecked_immediately_before_each_push(self):
        changed = [dict(self.occupied[0], name='sha256:' + '4' * 64)]
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaises(RuntimeError):
                self.publish([self.other] * 3 + [changed])
            self.assertFalse(any(c.args[0][1] == 'push' for c in run.call_args_list))
            with self.assertRaises(RuntimeError):
                self.publish([self.occupied] * 3 + [self.other])
            self.assertFalse(any(c.args[0][1] == 'push' for c in run.call_args_list))

    def test_conflicting_digest_on_later_page_blocks_all_writes(self):
        changed = [dict(self.occupied[0], name='sha256:' + '4' * 64)]
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'digest differs'):
                self.publish([self.other, self.other, self.other * 100, changed])
            self.assertFalse(any(c.args[0][1] == 'push' for c in run.call_args_list))

    def test_duplicate_tag_across_pages_is_ambiguous_even_if_both_images_match(self):
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'unique digest'):
                self.publish([self.other * 99 + self.occupied, self.occupied])
            run.assert_not_called()


class InitialPostgresTests(unittest.TestCase):
    def setUp(self):
        self.version = 'v0.4.0'
        self.digest = 'sha256:' + '4' * 64
        self.images = {role: {'tag': f'{release.IMAGE_PREFIX}{role}:{self.version}', 'config_digest': self.digest}
                       for role in release.PGVECTOR_SERVICES}
        self.manifest = dict(version=self.version, profile=release.container_sources.PGVECTOR_PYTHON_PROFILE,
                             images=self.images)
        self.target = self.images['postgres']['tag']
        self.path = 'https://api.github.com/users/WangJinyangX/packages/container/langchain-trip-planner-postgres'
        self.absent = HTTPError(self.path, 404, 'not found', {}, None)
        self.occupied = [{'name': self.digest, 'metadata': {'container': {'tags': [self.version]}}}]
        self.available = [{'name': self.digest, 'metadata': {'container': {'tags': ['another']}}}]

    def test_owner_confirmation_must_be_exact_and_single_attempt(self):
        env = dict(GITHUB_REF='refs/tags/v0.4.0', GITHUB_RUN_ATTEMPT='1')
        with patch.dict(os.environ, env):
            self.assertFalse(release.initial_postgres_approved(self.manifest, ''))
            self.assertTrue(release.initial_postgres_approved(self.manifest, self.target))
            for target in (self.target + ' ', self.target.replace('postgres', 'backend')):
                with self.assertRaises(RuntimeError):
                    release.initial_postgres_approved(self.manifest, target)
            for change in (dict(GITHUB_REF='refs/heads/main'), dict(GITHUB_RUN_ATTEMPT='2')):
                with patch.dict(os.environ, change), self.assertRaises(RuntimeError):
                    release.initial_postgres_approved(self.manifest, self.target)
            with self.assertRaises(RuntimeError):
                release.initial_postgres_approved(dict(self.manifest, version='v0.4.1'), self.target)
            legacy = dict(version=self.version, images={k: self.images[k] for k in release.SERVICES})
            with self.assertRaises(RuntimeError):
                release.initial_postgres_approved(legacy, self.target)

    def publish(self, responses, *, initial=True):
        receipts = {}
        with patch.object(release, 'api', side_effect=responses), \
                patch.object(release, 'verify_remote_image', return_value=self.digest) as verify:
            release.publish_images(self.manifest, receipts, initial_postgres=initial)
        self.assertEqual(verify.call_count, 7 if initial else 8)
        return receipts

    def test_unreadable_existing_inventory_or_ambiguous_first_package_blocks_all_writes(self):
        for results in ([self.available * 100, self.absent], [self.available] * 3 + [[]],
                        [self.available] * 3 + [self.absent, {}],
                        [self.available] * 3 + [HTTPError(self.path, 403, 'denied', {}, None)],
                        [self.available] * 3 + [HTTPError(self.path + '/versions', 404, 'unknown', {}, None)]):
            with patch.object(release.subprocess, 'run') as run, self.assertRaises((RuntimeError, HTTPError)):
                self.publish(results)
            run.assert_not_called()

    def test_only_create_new_target_then_recheck_and_reuse(self):
        with patch.object(release.subprocess, 'run') as run:
            receipts = self.publish([self.occupied] * 3 + [self.absent, self.absent] + [self.occupied] * 4)
            run.assert_called_once_with(['docker', 'push', self.target], check=True)
            self.assertFalse(receipts['postgres']['reused'])
            self.assertEqual(receipts['postgres']['digest'], self.digest)
            run.reset_mock()
            self.assertTrue(all(v['reused'] for v in self.publish([self.occupied] * 8, initial=False).values()))
            run.assert_not_called()

    def test_unreadable_new_target_stops_before_other_writes(self):
        for post in ([], self.available, self.absent):
            with patch.object(release.subprocess, 'run') as run, self.assertRaises((RuntimeError, HTTPError)):
                self.publish([self.available] * 3 + [self.absent, self.absent, post])
            run.assert_called_once_with(['docker', 'push', self.target], check=True)


class ReleaseVersionChecks(unittest.TestCase):
    version = 'v2.3.4'
    notes = (
        'git clone --branch v2.3.4 https://github.com/WangJinyangX/langchain-trip-planner.git\n'
        'TRIP_VERSION=v2.3.4\n'
    )
    readme = (
        '当前正式版本：[v2.3.4](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v2.3.4)\n'
        + notes
    )

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'README.md').write_text(self.readme, encoding='utf-8')
        for name in ('docker-compose.yml', 'deploy/compose/images.yml'):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, self.root / name)

    def prepare_config_fixture(self):
        runtime = self.root / 'deploy/runtime'
        runtime.mkdir()
        for name in ('business.env', 'agent.env', 'postgres.env', 'agent-db-provision.env',
                     'agent-db-runtime.dsn', 'agent-db-migration.dsn', 'agent-db-embedding.json'):
            (runtime / name).touch()

    def test_config_only_render_does_not_need_or_read_daily_runtime(self):
        # Some supported Compose builds still stat env_files with
        # --no-env-resolution. Reproduce that precondition even on newer CLIs.
        original = release.subprocess.check_output
        names = ('postgres.env', 'business.env', 'agent.env', 'agent-db-provision.env')
        daily = self.root / 'deploy/runtime'
        daily.mkdir()
        sentinel = b'invalid synthetic daily input, must not be read or rewritten\n'
        (daily / 'business.env').write_bytes(sentinel)
        renders = []

        def check(command, **kwargs):
            directory = Path(kwargs['cwd'])
            self.assertNotEqual(directory.resolve(), self.root.resolve())
            for name in names:
                # The synthetic copies must not contain any runtime secrets.
                self.assertEqual((directory / 'deploy/runtime' / name).read_bytes(), b'')
            for name in ('docker-compose.yml', 'deploy/compose/images.yml'):
                self.assertEqual((directory / name).read_bytes(), (self.root / name).read_bytes())
            renders.append(directory)
            return original(command, **kwargs)

        with patch.object(release.subprocess, 'check_output', side_effect=check):
            verify_release_version(self.root, self.version, self.notes,
                                   profile=release.container_sources.PGVECTOR_PYTHON_PROFILE)
        self.assertEqual(len(renders), 1)
        self.assertFalse(renders[0].exists())
        self.assertEqual({p.name for p in daily.iterdir()}, {'business.env'})
        self.assertEqual((daily / 'business.env').read_bytes(), sentinel)

    def test_isolated_compose_preserves_prepared_checkout_relative_model(self):
        # Compare the entire merged model rather than only the image map.
        # Do not compare absolute checkout-specific host paths.
        self.prepare_config_fixture()
        original = release.subprocess.check_output
        checked = []

        def check(command, **kwargs):
            relative = [*command, '--no-path-resolution']
            self.assertEqual(json.loads(original(relative, cwd=self.root, env=kwargs['env'])),
                             json.loads(original(relative, **kwargs)))
            checked.append(True)
            return original(command, **kwargs)

        with patch.object(release.subprocess, 'check_output', side_effect=check):
            verify_release_version(self.root, self.version, self.notes,
                                   profile=release.container_sources.PGVECTOR_PYTHON_PROFILE)
        self.assertEqual(checked, [True])

    def test_rejects_only_provisioner_using_previous_agent(self):
        path = self.root / 'deploy/compose/images.yml'
        before, marker, after = path.read_text(encoding='utf-8').partition('  agent-storage-provision:')
        self.assertTrue(marker)
        _, newline, rest = after.lstrip('\n').partition('\n')
        path.write_text(before + marker + '\n    image: ' + release.IMAGE_PREFIX + 'agent:v0.3.3'
                        + newline + rest, encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Storage provisioning'):
            verify_release_version(self.root, self.version, self.notes,
                                   profile=release.container_sources.PGVECTOR_PYTHON_PROFILE)

    def test_resolves_all_four_images_with_matching_docs_and_crlf_release_notes(self):
        profile=release.container_sources.PGVECTOR_PYTHON_PROFILE
        verify_release_version(self.root,self.version,self.notes.replace('\n','\r\n'),profile=profile)
        with self.assertRaisesRegex(RuntimeError,'Compose application images must be'):
            verify_release_version(self.root,self.version,self.notes)
        # The source/tag of an actual older release had exactly three
        # distributed image roles. Preserve that historical contract too.
        path=self.root/'deploy/compose/images.yml'
        config=path.read_text(encoding='utf-8')
        for service in ('postgres','agent-storage-provision'):
            pattern=r'(?m)^  '+service+r':\n    image:[^\n]*\n'
            import re
            config,count=re.subn(pattern,'',config)
            self.assertEqual(count,1)
        path.write_text(config,encoding='utf-8')
        verify_release_version(self.root,self.version,self.notes,profile=release.container_sources.LEGACY_PYTHON_PROFILE)
        with self.assertRaisesRegex(RuntimeError,'Compose application images must be'):
            verify_release_version(self.root,self.version,self.notes,profile=profile)

    def test_browser_map_key_is_runtime_only_in_both_compose_routes(self):
        self.prepare_config_fixture()
        env = {**os.environ, 'COMPOSE_DISABLE_ENV_FILE': '1', 'TRIP_VERSION': self.version}
        env.pop('COMPOSE_ENV_FILES', None)
        for overlay in ([], ['-f', 'deploy/compose/images.yml']):
            for key in ('', 'public-js-fixture'):
                with self.subTest(overlay=overlay, key=key):
                    config = subprocess.check_output(
                        ['docker', 'compose', '-f', 'docker-compose.yml', *overlay,
                         'config', '--no-env-resolution', '--format', 'json'],
                        cwd=self.root, env={**env, 'AMAP_WEB_JS_KEY': key})
                    services = json.loads(config)['services']
                    self.assertEqual(services['frontend']['environment']['AMAP_WEB_JS_KEY'], key)
                    self.assertNotIn('AMAP_WEB_JS_KEY', services['frontend']['build']['args'])
                    for name in ('agent', 'backend', 'postgres'):
                        self.assertNotIn('AMAP_WEB_JS_KEY', services[name].get('environment', {}))

    def test_rejects_previous_checkout_and_missing_release_version(self):
        for notes, field in (
            (self.notes.replace('--branch v2.3.4', '--branch v2.3.3'), 'git clone --branch'),
            (self.notes.splitlines()[0], 'TRIP_VERSION'),
        ):
            with self.subTest(field=field):
                with self.assertRaisesRegex(RuntimeError, f'Release notes: {field}'):
                    verify_release_version(self.root, self.version, notes)

    def test_rejects_readme_with_previous_release_link(self):
        readme = self.readme.replace('/releases/tag/v2.3.4', '/releases/tag/v2.3.3')
        (self.root / 'README.md').write_text(readme, encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'README.md: current Release link'):
            verify_release_version(self.root, self.version, self.notes)

    def test_rejects_one_application_image_with_previous_version(self):
        path = self.root / 'deploy/compose/images.yml'
        config = path.read_text(encoding='utf-8')
        agent = 'ghcr.io/wangjinyangx/langchain-trip-planner-agent:'
        config = config.replace(agent + '${TRIP_VERSION:?Set TRIP_VERSION to the matching release tag}',
                                agent + 'v2.3.3')
        path.write_text(config, encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Compose application images must be'):
            verify_release_version(self.root,self.version,self.notes,profile=release.container_sources.PGVECTOR_PYTHON_PROFILE)

    def test_rejects_implicit_fallback_to_previous_images(self):
        path = self.root / 'deploy/compose/images.yml'
        config = path.read_text(encoding='utf-8').replace(
            '${TRIP_VERSION:?Set TRIP_VERSION to the matching release tag}', '${TRIP_VERSION:-v2.3.3}')
        path.write_text(config, encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Compose must reject a missing TRIP_VERSION'):
            verify_release_version(self.root,self.version,self.notes,profile=release.container_sources.PGVECTOR_PYTHON_PROFILE)
