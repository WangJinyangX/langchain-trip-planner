"""Resolve deployment inputs without starting services or loading private env files."""
import json
import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / 'deploy/compose'


def resolve(*files, profiles=()):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('COMPOSE_', 'TRIP_', 'PUBLIC_'))}
    env.update(COMPOSE_DISABLE_ENV_FILE='1', BUILD_REVISION='a' * 40, PUBLIC_HOSTNAME='trip.example.invalid',
               ACME_EMAIL='ops@example.invalid', TRIP_POSTGRES_CA_DIR=str(ROOT / 'cert-fixture'))
    cmd = ['docker', 'compose', '-p', 'trip-layout-test']
    for profile in profiles:
        cmd.extend(['--profile', profile])
    for file in files:
        cmd.extend(['-f', str(COMPOSE / file)])
    cmd.extend(['config', '--no-env-resolution', '--format', 'json'])
    return json.loads(subprocess.check_output(cmd, cwd=ROOT, env=env))['services']


class ComposeLayout(unittest.TestCase):
    def check_builds(self, services):
        contexts = {
            'postgres': 'deploy/docker', 'agent': 'backend', 'backend': 'business-backend',
            'frontend': 'frontend', 'edge': 'deploy/docker', 'amap-fixture': 'backend',
            'prometheus': 'deploy/docker', 'alertmanager': 'deploy/docker',
            'mailpit': 'deploy/docker/validation/mailpit', 's3mock': 'deploy/docker/validation/s3mock',
        }
        for name, relative in contexts.items():
            if name in services:
                build = services[name]['build']
                if name in ('backend', 'frontend', 's3mock'):
                    extra = build['additional_contexts']
                    self.assertEqual(set(extra), {'trip-alpine'})
                    self.assertEqual(Path(extra['trip-alpine']).resolve(), ROOT / 'deploy/docker')
                if name in ('prometheus', 'alertmanager'):
                    self.assertEqual(build['args']['VCS_REF'], 'a' * 40, name)
                self.assertEqual(Path(build['context']), ROOT / relative, name)
                self.assertTrue((ROOT / relative / build.get('dockerfile', 'Dockerfile')).is_file(), name)

    def check_mounts(self, services, name, mounts):
        binds = {v['target']: v for v in services[name]['volumes'] if v['type'] == 'bind'}
        self.assertEqual(set(binds), set(mounts), name)
        for target, relative in mounts.items():
            self.assertEqual(Path(binds[target]['source']), ROOT / relative, target)
            self.assertTrue(binds[target]['read_only'], target)

    def test_public_monitoring_and_cloud_database(self):
        files = ('production.yml', 'public.yml')
        services = resolve(*files, profiles=('monitoring',))
        self.assertEqual(set(services), {'postgres', 'backend', 'agent', 'frontend', 'edge',
                                         'prometheus', 'alertmanager', 'alert-receiver'})
        self.check_builds(services)
        receiver = services['alert-receiver']
        self.assertEqual(Path(receiver['build']['context']), ROOT / 'backend')
        self.assertEqual(receiver['build']['args']['VCS_REF'], 'a' * 40)
        self.assertEqual(receiver['entrypoint'], ['python', 'scripts/operational_alert_receiver.py'])
        self.assertEqual(receiver['volumes'][0]['target'], '/app/runtime')
        self.check_mounts(services, 'edge', {'/etc/caddy/Caddyfile': 'deploy/edge/Caddyfile'})
        self.check_mounts(services, 'prometheus', {
            '/etc/prometheus/prometheus.yml': 'deploy/monitoring/prometheus.yml',
            '/etc/prometheus/alerts.yml': 'deploy/monitoring/alerts.yml',
        })
        self.check_mounts(services, 'alertmanager', {
            '/etc/alertmanager/alertmanager.yml': 'deploy/monitoring/alertmanager.yml',
        })
        cloud = resolve(*files, 'cloud-db.yml')
        self.assertNotIn('postgres', cloud)
        self.assertNotIn('postgres', cloud['backend'].get('depends_on', {}))
        self.check_mounts(cloud, 'backend', {'/run/certs/postgres': 'cert-fixture'})

    def test_explicit_agent_database_provision_is_separate_from_normal_runtime(self):
        normal=resolve('production.yml')
        self.assertNotIn('agent-storage-provision',normal)
        self.assertEqual({row['source'] for row in normal['agent']['secrets']},{'agent_runtime_dsn'})
        for service in ('backend','postgres','frontend'):
            self.assertFalse(normal[service].get('secrets'))
        staged=resolve('production.yml',profiles=('storage-setup',))
        service=staged['agent-storage-provision']
        self.assertEqual(service['command'],['python','-m','scripts.initialize_agent_storage'])
        self.assertEqual(service['image'],'trip-layout-test-agent:latest')
        self.assertEqual({row['source'] for row in service['secrets']},
                         {'agent_runtime_dsn','agent_migration_dsn','agent_postgres_config','agent_embedding_identity'})
        self.assertEqual(set(service['depends_on']),{'postgres','backend'})
        self.assertEqual(service['pull_policy'],'never')
        self.assertFalse(service.get('ports'))
        self.assertFalse(service.get('volumes'))
        self.assertTrue(service['read_only'])
        self.assertEqual(service['cap_drop'],['ALL'])
        cloud=resolve('production.yml','cloud-db.yml',profiles=('storage-setup',))
        self.assertNotIn('agent-storage-provision',cloud)
        self.assertNotIn('postgres',cloud)

    def test_isolated_validation_includes_tests_and_contracts(self):
        services = resolve('validation/validation.yml', profiles=('test',))
        self.assertEqual(set(services), {'postgres', 'agent', 'backend', 'frontend', 'amap-fixture',
                                         'notification-receiver', 'tests', 'image-tests', 'prometheus', 'alertmanager'})
        self.check_builds(services)
        base = {'/app/tests': 'backend/tests', '/contracts': 'contracts'}
        self.check_mounts(services, 'image-tests', {
            **base, '/app/scripts/export_internal_contracts.py': 'backend/scripts/export_internal_contracts.py'})
        self.check_mounts(services, 'tests', {
            '/app/runtime-security-packages.json': 'backend/runtime-security-packages.json',
            '/business-backend/src/main/resources/db/migration/V16__object_storage.sql':
                'business-backend/src/main/resources/db/migration/V16__object_storage.sql',
            **base, '/app/scripts': 'backend/scripts', '/app/app/evals': 'backend/app/evals',
            '/app/app/storage/legacy_archive.py': 'backend/app/storage/legacy_archive.py',
            '/app/app/storage/legacy_import.py': 'backend/app/storage/legacy_import.py',
            **{'/app/evals/' + name: 'backend/evals/' + name for name in
               ('agent_cases_v1.json', 'business_cases.json', 'constraint_cases.json', 'rag_cases.json')}})
        self.check_mounts(services, 'notification-receiver', {
            '/app/scripts/fixtures/notification_receiver.py': 'backend/scripts/fixtures/notification_receiver.py'})
        self.check_mounts(services, 'amap-fixture', {'/app/scripts/fixtures': 'backend/scripts/fixtures'})
        self.check_mounts(services, 'agent', {
            '/app/' + name: 'backend/' + name for name in (
                'scripts/fixtures', 'scripts/smoke_http.py', 'scripts/assistant_proposal_acceptance.py',
                'scripts/business_benchmark.py', 'scripts/final_acceptance.py', 'scripts/final_scenarios.py',
                'evals/business_cases.json', 'app/evals/scenario_contracts.py')})
        self.check_mounts(services, 'prometheus', {
            '/etc/prometheus/prometheus.yml': 'deploy/monitoring/prometheus.validation.yml',
            '/etc/prometheus/alerts.yml': 'deploy/monitoring/alerts.yml',
        })
        self.check_mounts(services, 'alertmanager', {
            '/etc/alertmanager/alertmanager.yml': 'deploy/monitoring/alertmanager.validation.yml',
        })

    def test_edge_waits_for_both_locally_trusted_hosts(self):
        edge = resolve('validation/public-edge-validation.yml')['edge']
        health = edge['healthcheck']
        command = health['test']
        self.assertEqual(command[:2], ['CMD', 'curl'])
        self.assertIn('--fail-early', command)
        self.assertIn('--fail', command)
        self.assertFalse({'--insecure', '-k'}.intersection(command))
        self.assertEqual(command[command.index('--noproxy') + 1], '*')
        self.assertEqual(command[command.index('--cacert') + 1],
                         '/data/caddy/pki/authorities/local/root.crt')
        self.assertEqual(command[command.index('--resolve') + 1], 'edge:443:127.0.0.1')
        self.assertEqual([arg for arg in command if arg.startswith('https://')],
                         ['https://localhost/', 'https://edge/events'])
        # A failed first issuance can leave one host without a certificate for 60 s.
        self.assertGreater(int(health['interval'].removesuffix('s')) * health['retries'], 60)

    def test_public_fixtures_and_edge_import(self):
        fixtures = resolve('validation/public-validation.yml')
        self.assertEqual(set(fixtures), {'postgres', 'mailpit', 's3mock'})
        self.check_builds(fixtures)
        # A fixture build must never retag a daily image.
        for service in fixtures.values():
            self.assertNotIn('image', service)
        self.assertEqual([(p['host_ip'], p['published'], p['target'])
                          for p in fixtures['postgres']['ports']], [('127.0.0.1', '15439', 5432)])
        e2e = resolve('validation/public-e2e.yml')
        self.assertEqual(set(e2e), {'postgres', 'agent', 'backend', 'frontend', 'amap-fixture', 'mailpit'})
        self.check_builds(e2e)
        edge = resolve('validation/public-edge-validation.yml')
        self.assertEqual(set(edge), set(e2e) | {'edge', 'alert-receiver', 'webhook', 'prometheus', 'alertmanager'})
        self.check_builds(edge)
        for stack, published in ((fixtures, {'11025', '18025'}), (e2e, {'18026'}), (edge, {'18028'})):
            mail = stack['mailpit']
            self.assertEqual(mail['user'], '1000:1000')
            self.assertTrue(any(mount.split(':', 1)[0] == '/tmp' for mount in mail['tmpfs']))
            if 'backend' in stack:
                self.assertEqual(stack['backend']['depends_on']['mailpit']['condition'], 'service_healthy')
            self.assertEqual({(p['host_ip'], p['published']) for p in mail['ports']},
                             {('127.0.0.1', port) for port in published})
            self.assertEqual(mail['healthcheck']['test'], ['CMD', '/mailpit', 'readyz'])
        self.check_mounts(edge, 'edge', {
            '/repo/deploy/Caddyfile': 'deploy/edge/Caddyfile',
            '/etc/caddy/Caddyfile': 'deploy/edge/validation/Caddyfile.edge',
        })
        self.check_mounts(edge, 'mailpit', {'/tls': '.cache/public-edge-validation/tls'})
        self.check_mounts(edge, 'alertmanager', {
            '/etc/alertmanager/alertmanager.yml': '.cache/public-edge-validation/alertmanager.yml',
            '/tls': '.cache/public-edge-validation/tls',
        })
        self.check_mounts(edge, 'prometheus', {
            '/etc/prometheus/prometheus.yml': 'deploy/edge/validation/prometheus.edge.yml',
            '/etc/prometheus/edge-alerts.yml': 'deploy/edge/validation/alerts.edge.yml',
        })
        self.check_mounts(edge, 'webhook', {
            '/app/scripts/fixtures/edge_notification_fixture.py': 'backend/scripts/fixtures/edge_notification_fixture.py'})
        self.check_mounts(edge, 'alert-receiver', {})
