import hashlib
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


class PublicationInventoryTests(unittest.TestCase):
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

    def test_resolves_all_three_images_with_matching_docs_and_crlf_release_notes(self):
        verify_release_version(self.root, self.version, self.notes.replace('\n', '\r\n'))

    def test_browser_map_key_is_runtime_only_in_both_compose_routes(self):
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
            verify_release_version(self.root, self.version, self.notes)

    def test_rejects_implicit_fallback_to_previous_images(self):
        path = self.root / 'deploy/compose/images.yml'
        config = path.read_text(encoding='utf-8').replace(
            '${TRIP_VERSION:?Set TRIP_VERSION to the matching release tag}', '${TRIP_VERSION:-v2.3.3}')
        path.write_text(config, encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Compose must reject a missing TRIP_VERSION'):
            verify_release_version(self.root, self.version, self.notes)
