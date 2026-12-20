import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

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
                'source': 'a' * 40, 'version': 'v0.1.3', 'images': dict.fromkeys(('agent', 'backend', 'frontend'))}))
            result = self.command('v0.1.3', directory, CI='true', GITHUB_REPOSITORY='WangJinyangX/langchain-trip-planner',
                                  GH_TOKEN='synthetic-never-send', GITHUB_SHA='b' * 40)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Candidate version/source mismatch', result.stderr)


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
