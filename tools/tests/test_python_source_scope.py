"""Offline source-profile contracts; fixtures are not OCI acceptance evidence."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import zipfile
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.tests.git_fixture import isolated_git

from tools.release import container_sources as source


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class PythonScopeTests(unittest.TestCase):
    def setUp(self):
        self.lock = (Path(__file__).resolve().parents[2] / 'backend/requirements-lock.txt').read_bytes()
        self.inventory = source.pgvector_lock_inventory(self.lock)
        self.packages = [{'name': name, 'version': version} for name, version in self.inventory.items()]
        self.platform = {'system': 'Linux', 'machine': 'x86_64',
                         'implementation': 'CPython', 'version': '3.13.18'}
        self.fields = ['libpq5:amd64', source.LIBPQ_BINARY_VERSION, 'postgresql-17',
                       source.LIBPQ_DEBIAN_VERSION, 'amd64']
        self.driver = {'implementation': 'python', 'libpq_version': 170012,
                       'psycopg': '3.3.10', 'pgvector': '0.5.1'}

    def manifest(self):
        image = {'id': 'sha256:' + 'a' * 64, 'layers': ['sha256:' + 'b' * 64]}
        return {
            'profile': source.PGVECTOR_PYTHON_PROFILE, 'images': {'agent': image},
            'python': {'packages': self.packages, 'scope': {
                'profile': source.PGVECTOR_PYTHON_PROFILE, 'lock_sha256': source.PGVECTOR_LOCK_SHA256,
                'platform': self.platform, 'image_id': image['id'], 'ordered_layers': image['layers'],
                'installed_distributions': self.inventory, 'libpq_package': self.fields,
                'driver': self.driver, 'libpq_original_copyright_sha256': source.LIBPQ_DEBIAN_NOTICE_SHA256,
                'installed_driver_notice_sha256': {name: item[3] for name, item in source.PGVECTOR_PYTHON_SOURCE.items()}}},
            'downloads': {'python/' + item[1]: {'sha256': item[2]} for item in source.PGVECTOR_PYTHON_SOURCE.values()},
            'materials': {f'licenses/python/{name}-{item[0]}/UPSTREAM-LICENSE.txt': item[3]
                          for name, item in source.PGVECTOR_PYTHON_SOURCE.items()},
        }

    def test_exact_lock_and_runtime(self):
        self.assertEqual(len(self.inventory), 89)
        self.assertEqual(self.inventory['psycopg'], '3.3.10')
        self.assertEqual(self.inventory['pgvector'], '0.5.1')
        for name in ('chromadb', 'onnxruntime', 'tokenizers', 'psycopg-binary', 'psycopg-c'):
            self.assertNotIn(name, self.inventory)
        self.assertEqual(source.validate_pgvector_python_inventory(self.lock, self.packages, self.platform),
                         self.inventory)
        with self.assertRaises(RuntimeError):
            source.pgvector_lock_inventory(self.lock + b'\n')

    def test_new_scope_rejects_old_or_unknown_and_missing(self):
        variants = [self.packages[:-1], self.packages + [{'name': 'chromadb', 'version': '1.5.9'}],
                    self.packages + [{'name': 'unreviewed', 'version': '1'}],
                    self.packages + [{'name': 'psycopg_binary', 'version': '3.3.10'}],
                    self.packages + [{'name': 'PSYCOPG', 'version': '3.3.10'}]]
        variants.append([dict(row, version='1') if row['name'] == 'psycopg' else row for row in self.packages])
        for rows in variants:
            with self.subTest(count=len(rows)), self.assertRaises(RuntimeError):
                source.validate_pgvector_python_inventory(self.lock, rows, self.platform)
        with self.assertRaises(RuntimeError):
            source.validate_pgvector_python_inventory(self.lock, self.packages, dict(self.platform, machine='aarch64'))

    def test_libpq_exact_native(self):
        source.validate_libpq_identity(self.fields, self.driver)
        for driver in (dict(self.driver, implementation='binary'), dict(self.driver, libpq_version=190000)):
            with self.assertRaises(RuntimeError):
                source.validate_libpq_identity(self.fields, driver)
        for change in (['libpq5:amd64', source.LIBPQ_DEBIAN_VERSION, *self.fields[2:]],
                       ['libpq5:amd64', 'wrong', *self.fields[2:]], [*self.fields[:-1], 'arm64']):
            with self.assertRaises(RuntimeError):
                source.validate_libpq_identity(change, self.driver)

    def test_saved_scope_binds_actual_identity_and_sources(self):
        self.assertEqual(source.verify_python_source_profile(self.manifest(), self.lock), source.PGVECTOR_PYTHON_PROFILE)
        for path, key, value in [
            (('python', 'scope'), 'image_id', 'sha256:' + 'd' * 64),
            (('python', 'scope'), 'ordered_layers', ['sha256:' + 'e' * 64]),
            (('python', 'scope'), 'lock_sha256', '0' * 64),
            (('python', 'scope'), 'installed_driver_notice_sha256', {}),
            (('python', 'scope'), 'installed_distributions', {}),
            ((), 'downloads', {}), ((), 'materials', {}),
        ]:
            data = copy.deepcopy(self.manifest())
            node = data
            for part in path:
                node = node[part]
            node[key] = value
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                source.verify_python_source_profile(data, self.lock)
        with self.assertRaises(RuntimeError):
            source.verify_python_source_profile(self.manifest())

    def test_historical_profile_is_explicit_compatibility(self):
        self.assertEqual(source.verify_python_source_profile({}), source.LEGACY_PYTHON_PROFILE)
        with self.assertRaises(RuntimeError):
            source.verify_python_source_profile({'profile': 'unknown'})
        data = self.manifest()
        data['profile'] = source.LEGACY_PYTHON_PROFILE
        with self.assertRaises(RuntimeError):
            source.verify_python_source_profile(data, self.lock)

    def test_driver_sdist_metadata_exact(self):
        for name, (version, filename, digest, _) in source.PGVECTOR_PYTHON_SOURCE.items():
            row = {'name': name, 'version': version}
            meta = {'filename': filename, 'digests': {'sha256': digest}}
            source.require_pgvector_python_source(row, meta)
            for wrong in (None, dict(meta, filename='unreviewed.tar.gz'), dict(meta, digests={'sha256': '0' * 64})):
                with self.assertRaises(RuntimeError):
                    source.require_pgvector_python_source(row, wrong)

    def test_new_project_source_profile_adds_only_exact_paths(self):
        original = set(source.profile_project_paths(source.LEGACY_PYTHON_PROFILE))
        profile = source.PGVECTOR_PYTHON_PROFILE
        old = original | {
            'backend/security/libpq', 'backend/requirements-lock.txt', 'backend/requirements.in',
            'backend/requirements-no-orjson.txt', 'backend/requirements-security-constraints.txt',
            'backend/install_requirements.py', 'deploy/docker/postgres.Dockerfile', 'tools/release/postgres',
            'backend/app/storage','backend/scripts/inspect_legacy_index_source.py',
            'backend/scripts/export_legacy_index.py','backend/scripts/import_legacy_index.py',
            'backend/scripts/finalize_legacy_storage.py','backend/scripts/migrate_agent_ledgers.py',
            'backend/scripts/provision_agent_database.py','backend/scripts/rag_migrate.py'}
        added = {'deploy/docker/gosu.go.mod', 'deploy/docker/gosu.go.sum', 'frontend/build/prepare-npm.cjs',
                 'frontend/build/esbuild.go.mod', 'frontend/build/esbuild.go.sum'}
        self.assertEqual(set(source.profile_project_paths(profile)),
                         old | added | {'backend/security/pillow-backport', 'backend/requirements.txt'})

        previous = '9bd29819b6fe753fe9b2a185f0b939529f4bc7c9'
        files = {'backend/security/pillow-backport/' + path for path in ('LICENSE', 'src/_imagingmath.c', 'backport.py')}
        current = old | files | added | {'backend/requirements.txt'}
        self.assertEqual(source.required_project_files(current, profile=profile, revision=previous), old)
        v042 = '82bc89bbd4d61b28afab6fee6699f16615e58d72'
        self.assertEqual(source.required_project_files(current, profile=profile, revision=v042), current - added)
        with self.assertRaisesRegex(RuntimeError, 'Missing tracked rebuild input'):
            source.required_project_files(current - files, profile=profile, revision=v042)
        self.assertEqual(source.required_project_files(current, profile=profile), current)
        for missing in (files, {'backend/requirements.txt'}, *({path} for path in added)):
            with self.subTest(missing=missing), self.assertRaisesRegex(RuntimeError, 'Missing tracked rebuild input'):
                source.required_project_files(current - missing, profile=profile, revision='b'*40)

    def test_rebuilt_gosu_needs_its_own_verified_module(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            locks = root / 'deploy/docker'
            locks.mkdir(parents=True)
            lock = locks / 'gosu.go.sum'
            lines = (Path(__file__).resolve().parents[2] / 'deploy/docker/gosu.go.sum').read_bytes()
            collector = source.Collector(root / 'bundle')
            lock.write_bytes(lines.replace(b'v0.50.0', b'v0.1.0'))
            with self.assertRaisesRegex(RuntimeError, 'module closure differs'):
                source.stage_rebuilt_gosu_dependency(collector, root)
            lock.write_bytes(lines + lines)
            with self.assertRaisesRegex(RuntimeError, 'Duplicate downstream'):
                source.stage_rebuilt_gosu_dependency(collector, root)
            lock.write_bytes(lines)
            original = collector.root / 'runtime-provenance/postgres/official-base/sumdb-go.sum'
            original.parent.mkdir(parents=True)
            original.write_text('github.com/moby/sys/user v0.4.1/go.mod '
                                'h1:E9QsW5WRe1kUAf7kW8hXKwu1uhsZEAdPLYHYSDudF4Y=\n', encoding='ascii')
            bad = collector.root / 'postgres-source/gosu-modules/golang.org-x-sys-v0.50.0/source.zip'
            bad.parent.mkdir(parents=True)
            bad.write_bytes(b'wrong archive')
            with patch.object(source, 'urlopen', side_effect=AssertionError('unexpected network')):
                with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
                    source.stage_rebuilt_gosu_dependency(collector, root)
            self.assertFalse((collector.root / 'licenses').exists())

    def test_unbound_full_postgres_role_cannot_package(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            (folder / 'manifest.json').write_text(json.dumps({'profile': source.PGVECTOR_PYTHON_PROFILE}))
            bundle = folder / 'unexpected.zip'
            for profile in (source.LEGACY_PYTHON_PROFILE, source.PGVECTOR_PYTHON_PROFILE):
                with self.subTest(profile=profile), self.assertRaises(RuntimeError):
                    source.write_source_bundle(folder, bundle, [], profile=profile)
                self.assertFalse(bundle.exists())
        with self.assertRaisesRegex(RuntimeError, 'UNBOUND'):
            source.verify_material_inventory({'profile': source.PGVECTOR_PYTHON_PROFILE}, {})

    def test_libpq_exact_descriptor_members(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            folder = base / 'debian'
            folder.mkdir()
            collector = source.Collector(base)
            members = {'postgresql-17_17.12.orig.tar.bz2': b'ordinary upstream source fixture',
                       'postgresql-17_17.12-0+deb13u1.debian.tar.xz': b'ordinary packaging fixture'}
            for name, content in members.items():
                (folder / name).write_bytes(content)
                collector.downloads['debian/' + name] = {'sha256': sha(content)}
            descriptor = f'postgresql-17_{source.LIBPQ_DEBIAN_VERSION}.dsc'
            raw = ('Source: postgresql-17\nVersion: ' + source.LIBPQ_DEBIAN_VERSION +
                   '\nChecksums-Sha256:\n' + ''.join(f' {sha(content)} {len(content)} {name}\n'
                                                      for name, content in members.items())).encode()
            (folder / descriptor).write_bytes(raw)
            collector.downloads['debian/' + descriptor] = {'sha256': sha(raw)}
            rows = [{'package': 'libpq5:amd64', 'version': source.LIBPQ_BINARY_VERSION,
                     'source': 'postgresql-17', 'source_version': source.LIBPQ_DEBIAN_VERSION}]
            with self.assertRaises(RuntimeError):
                source.verify_libpq_corresponding_source(collector, [dict(rows[0], version=source.LIBPQ_DEBIAN_VERSION)])
            # The descriptor and downloads agree with each other but are synthetic.
            with self.assertRaisesRegex(RuntimeError, 'pinned build inputs'):
                source.verify_libpq_corresponding_source(collector, rows)
            pins = {descriptor: sha(raw), **{name: sha(value) for name, value in members.items()}}
            self.enterContext(patch.object(source, 'libpq_source_pins', return_value=pins))
            proof = source.verify_libpq_corresponding_source(collector, rows)
            for invalid in (dict(pins, extra='a' * 64), {**pins, descriptor: 'f' * 64},
                            {**pins, next(iter(members)): 'f' * 64}):
                with patch.object(source, 'libpq_source_pins', return_value=invalid), self.assertRaisesRegex(
                        RuntimeError, 'pinned build inputs'):
                    source.verify_libpq_corresponding_source(collector, rows)
            self.assertTrue(proof['descriptor_members_verified'])
            self.assertFalse(proof['independent_source_signature_verified'])
            (folder / next(iter(members))).write_bytes(b'changed')
            with self.assertRaises(RuntimeError):
                source.verify_libpq_corresponding_source(collector, rows)

    def test_extension_contract_is_not_complete_role(self):
        image = 'sha256:' + 'a' * 64
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            collector = source.Collector(base)
            data = {'LICENSE': b'public license fixture', 'README.md': b'public readme fixture',
                    'vector.control': b"default_version = '1.0.0'\n"}
            spec = dict(source.PGVECTOR_EXTENSION)
            path = base / 'source.tar.gz'
            with tarfile.open(path, 'w:gz') as archive:
                for name, content in data.items():
                    member = tarfile.TarInfo(f'pgvector-{spec["commit"]}/{name}')
                    member.size = len(content)
                    archive.addfile(member, io.BytesIO(content))
            spec.update(sha256=source.checksum(path), bytes=path.stat().st_size, license_sha256=sha(data['LICENSE']))
            commands = {('pg_config', '--version'): b'PostgreSQL 17.12\n',
                        ('pg_config', '--pkglibdir'): b'/usr/local/lib/postgresql\n',
                        ('pg_config', '--sharedir'): b'/usr/local/share/postgresql\n',
                        ('cat', '/usr/local/share/postgresql/extension/vector.control'): data['vector.control'],
                        ('cat', '/usr/local/share/doc/pgvector/LICENSE'): data['LICENSE'],
                        ('cat', '/usr/local/share/doc/pgvector/README.md'): data['README.md'],
                        ('od', '-An', '-tx1', '-N4', '/usr/local/lib/postgresql/vector.so'): b'7f 45 4c 46',
                        ('sha256sum', '/usr/local/lib/postgresql/vector.so'):
                            ('b' * 64 + '  /usr/local/lib/postgresql/vector.so\n').encode(),
                        ('sha256sum', '/usr/local/lib/postgresql/bitcode/vector.index.bc'):
                            ('d' * 64 + '  /usr/local/lib/postgresql/bitcode/vector.index.bc\n').encode()}
            builder = dict(source.PGVECTOR_REVIEWED_BUILDER,
                           extension_sha256='b' * 64,
                           control_sha256=sha(data['vector.control']),
                           license_sha256=sha(data['LICENSE']),
                           llvm21_bitcode_index_sha256='d' * 64)
            with patch.object(source, 'PGVECTOR_EXTENSION', spec), patch.object(source, 'PGVECTOR_REVIEWED_BUILDER', builder), patch.object(collector, 'fetch', return_value=path), \
                    patch.object(source, 'run', return_value=json.dumps([{'Id': image,
                        'RootFS': {'Layers': ['sha256:' + 'c' * 64]}}]).encode()), \
                    patch.object(source, 'docker', side_effect=lambda _, *command: commands[command]):
                result = source.pgvector_extension_sources(collector, image)
                self.assertFalse(result['complete_postgres_role_source'])
                commands[('sha256sum', '/usr/local/lib/postgresql/bitcode/vector.index.bc')] = (
                    'e' * 64 + '  /usr/local/lib/postgresql/bitcode/vector.index.bc\n').encode()
                with self.assertRaises(RuntimeError):
                    source.pgvector_extension_sources(collector, image)
                commands[('sha256sum', '/usr/local/lib/postgresql/bitcode/vector.index.bc')] = (
                    'd' * 64 + '  /usr/local/lib/postgresql/bitcode/vector.index.bc\n').encode()
                commands[('cat', '/usr/local/share/doc/pgvector/LICENSE')] = b'changed'
                with self.assertRaises(RuntimeError):
                    source.pgvector_extension_sources(collector, image)


    def test_current_source_evidence_requires_pinned_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            relative = 'fixture-public.txt'
            raw = b'ordinary fixed public material'
            with patch.object(source, 'POSTGRES_REVIEWED_PUBLIC_OBJECTS', {relative: (len(raw), sha(raw))}):
                (root / relative).write_bytes(raw)
                self.assertEqual(source.verified_postgres_evidence_file(root, relative).read_bytes(), raw)
                (root / relative).write_bytes(b'changed')
                with self.assertRaises(RuntimeError):
                    source.verified_postgres_evidence_file(root, relative)

    def test_go_h1_native_algorithm(self):
        value = source.go_h1({'go.mod': b'module fixture.test\n'})
        import base64
        expected = base64.b64encode(hashlib.sha256(
            (sha(b'module fixture.test\n') + '  go.mod\n').encode()).digest()).decode()
        self.assertEqual(value, 'h1:' + expected)
        with self.assertRaises(RuntimeError):
            source.go_h1({'unexpected\nname': b'x'})

    def test_actual_toolchain_never_inferred_from_planned_recipe(self):
        self.assertEqual(source.GOSU_GO_UPSTREAM_SOURCE_PINS['go1.24.6'][2],
                         source.GOSU_ORIGINAL_TOOLCHAIN_SHA256)
        for version in ('go1.24.6', 'go1.27.4', 'go1.27.5'):
            with self.assertRaisesRegex(RuntimeError, 'UNBOUND'):
                source.gosu_toolchain_source_requirement(version)
        with self.assertRaises(RuntimeError):
            source.gosu_toolchain_source_requirement('go1.24.7')

    def test_static_gosu_buildinfo_contract(self):
        rows = ['fixture-gosu: go1.27.4', '\tpath\tgithub.com/tianon/gosu',
                '\tmod\tgithub.com/tianon/gosu\t(devel)\t',
                '\tdep\tgithub.com/moby/sys/user\tv0.4.1\th1:fixture',
                '\tbuild\tGOOS=linux', '\tbuild\tGOARCH=amd64',
                '\tbuild\tCGO_ENABLED=0', '\tbuild\t-trimpath=true']
        info = source.parse_actual_gosu_buildinfo('\n'.join(rows).encode())
        self.assertEqual(info['toolchain'], 'go1.27.4')
        with self.assertRaises(RuntimeError):
            source.gosu_toolchain_source_requirement(info['toolchain'])
        rows[-2] = '\tbuild\tCGO_ENABLED=1'
        with self.assertRaises(RuntimeError):
            source.parse_actual_gosu_buildinfo('\n'.join(rows).encode())

    def test_independent_signature_and_final_source_remain_unbound(self):
        fake = json.dumps({'independent_signature_verified': True, 'gpg_exit': 0}).encode()
        with self.assertRaisesRegex(RuntimeError, 'UNBOUND'):
            source.verify_approved_gosu_signature_receipt(fake)
        with self.assertRaises(RuntimeError):
            source.verify_approved_gosu_signature_receipt(fake, sha(fake))
        with self.assertRaisesRegex(RuntimeError, 'UNBOUND'):
            source.require_complete_postgres_source()

    def test_no_original_layer_binary_in_public_payloads(self):
        self.assertFalse(any('actual-base-small-layers' in name or name.endswith('.so')
                             for name in source.POSTGRES_PUBLIC_SOURCE_PAYLOADS))
        self.assertIn('large-official-sources/go1.24.6.src.tar.gz', source.POSTGRES_PUBLIC_SOURCE_PAYLOADS)
        self.assertNotIn('large-official-sources/go1.27.4.src.tar.gz', source.POSTGRES_PUBLIC_SOURCE_PAYLOADS)
        with self.assertRaises(RuntimeError):
            source.alpine_images_sources(None, {'backend': 'b', 'frontend': 'f'}, profile=source.PGVECTOR_PYTHON_PROFILE)


    def test_canonical_external_dossier_bytes(self):
        a = source.canonical_dossier_bytes({'b': 2, 'a': 1})
        self.assertEqual(a, b'{"a":1,"b":2}\n')
        self.assertEqual(source.parse_canonical_dossier(a), {'a': 1, 'b': 2})
        for raw in (a.rstrip(), b'{"b":2,"a":1}\n', b'{"a":1,"a":1}\n', b'{"a":NaN}\n'):
            with self.assertRaises((RuntimeError, ValueError)):
                source.parse_canonical_dossier(raw)

    def synthetic_dossier_actual(self):
        # Pure contract fixture, NOT actual signature/OCI/approval evidence.
        revision = 'a' * 40
        source_info = {'revision': revision, 'tree': 'b' * 40, 'archive': {
            'bytes': 5, 'sha256': '1' * 64, 'tracked_files': 1, 'tracked_members_sha256': '2' * 64}}
        images = {}
        for role, digit in zip(source.CURRENT_SOURCE_ROLES, '3456'):
            layers = ['sha256:' + digit * 64]
            if role == 'postgres':
                layers = source.POSTGRES_BASE_ORDERED_DIFFIDS + layers
            images[role] = {'id': 'sha256:' + digit * 64, 'layers': layers,
                            'config_digest': 'sha256:' + digit * 64, 'revision': revision, 'platform': 'linux/amd64'}
        candidate = {'archive': {'bytes': 100, 'sha256': '7' * 64}, 'images': images, 'ordered_layer_bytes_verified': True}
        deps = [['github.com/moby/sys/user', 'v0.4.1', 'h1:RgjRlaDKi/Xmyrz4t8lyzXT6v2ooFeO/7xtchmhVWE0='],
                ['golang.org/x/sys', 'v0.1.0', 'h1:kunALQeHf1/185U1i0GOB/fy1IPRDDpuoOOqRReG57U=']]
        rebuilt = [deps[0], ['golang.org/x/sys', 'v0.50.0', 'h1:dkKZEFTEKaLr1sjhs0WiKqoi8Jj5nHbS3Njmx1UoMJs=']]
        url, length, digest = source.GOSU_GO_UPSTREAM_SOURCE_PINS['go1.27.4']
        go = {'version': 'go1.27.4', 'url': url, 'bytes': length, 'source_sha256': digest,
              'notices': {'LICENSE': {'bytes': 1, 'sha256': '8' * 64}, 'PATENTS': {'bytes': 1, 'sha256': '9' * 64}}}
        pg = images['postgres']
        postgres = {'actual_final_postgres_image_id': pg['id'], 'ordered_layers': pg['layers'],
                    'source_revision': revision, 'runtime_elf_executed': False, 'new_gosu_elf_sha256': '0' * 64,
                    'new_gosu_buildinfo': {'toolchain': 'go1.27.4', 'dependencies': rebuilt,
                       'settings': {'GOOS': 'linux', 'GOARCH': 'amd64', 'CGO_ENABLED': '0', '-trimpath': 'true'}},
                    'new_gosu_toolchain_source': go}
        official = {'official_base_index': source.POSTGRES_BASE_INDEX, 'official_base_amd64': source.POSTGRES_BASE_AMD64,
                    'official_base_config': source.POSTGRES_BASE_CONFIG,
                    'official_base_ordered_diffids': source.POSTGRES_BASE_ORDERED_DIFFIDS,
                    'original_server_source_sha256': source.POSTGRES_SERVER_SHA256,
                    'original_gosu_sha256': source.GOSU_ORIGINAL_BINARY_SHA256,
                    'original_gosu_toolchain_source_sha256': source.GOSU_ORIGINAL_TOOLCHAIN_SHA256,
                    'original_public_objects_verified': len(source.POSTGRES_REVIEWED_PUBLIC_OBJECTS),
                    'original_gosu_modules': [{'module': m, 'version': v, 'h1': h} for m, v, h in deps]}
        extension = {'image_id': pg['id'], 'ordered_layers': pg['layers'],
                     'library_sha256': source.PGVECTOR_REVIEWED_BUILDER['extension_sha256'],
                     'control_sha256': source.PGVECTOR_REVIEWED_BUILDER['control_sha256'],
                     'llvm21_bitcode_index_sha256': source.PGVECTOR_REVIEWED_BUILDER['llvm21_bitcode_index_sha256'],
                     'source': source.PGVECTOR_EXTENSION, 'builder_only_receipt': source.PGVECTOR_REVIEWED_BUILDER}
        core = {'members': 5, 'sha256': 'a' * 64, 'metadata_sha256': 'b' * 64}
        system = {role: {'final_packages': 3, 'final_package_inventory_sha256': 'c' * 64,
                         'historical_source_sha256': 'd' * 64} for role in source.CURRENT_SOURCE_ROLES}
        system['libpq_source'] = {'synthetic_scope_only': True}
        signature = {'independent_signature_verified': True, 'gpg_exit': 0,
                     'primary_fingerprint': source.GOSU_KEY_FINGERPRINT,
                     'signing_fingerprint': source.GOSU_KEY_FINGERPRINT, 'gpg_validsig': 1, 'gpg_goodsig': 1,
                     'negative_status': 0, 'unknown_machine_status': 0,
                     'repository': 'WangJinyangX/langchain-trip-planner', 'repository_id': '1346935542',
                     'owner': 'WangJinyangX','branch': 'validation/gosu-official-signature-r1',
                     'source_parent': 'fef0394421d323d4ad5a8661854099a2c0ea3868',
                     'run_attempt': 1, 'control_commit': 'c' * 40, 'control_tree': 'd' * 40,
                     'control_workflow_blob': 'e' * 40, 'run_id': '123',
                     'isolated_gpg_cleanup_exit': 0, 'isolated_temp_removed': True,
                     'signature_version': 4, 'public_key_algorithm': 1, 'hash_algorithm': 10,
                     'signature_class': '00', 'binary_executed': False, 'publication': False,
                     'fixed_inputs': {
                         'gosu-amd64': {'bytes': 1774474, 'sha256': source.GOSU_ORIGINAL_BINARY_SHA256},
                         'gosu-amd64.asc': {'bytes': 566, 'sha256': source.POSTGRES_REVIEWED_PUBLIC_OBJECTS['gosu-amd64.asc'][1]},
                         'gosu-release-public-key.asc': {'bytes': 34494, 'sha256': source.POSTGRES_REVIEWED_PUBLIC_OBJECTS['gosu-release-public-key.asc'][1]}}}
        signature_raw = source.canonical_dossier_bytes(signature)
        return dict(actual_source=source_info, actual_candidate=candidate, actual_postgres=postgres,
                    actual_extension=extension, actual_official=official, actual_core=core, actual_system=system,
                    signature_receipt=signature_raw, approved_signature_sha256=sha(signature_raw))

    def test_candidate_and_external_promotion_are_distinct(self):
        actual = self.synthetic_dossier_actual()
        raw = source.canonical_dossier_bytes(source.candidate_dossier_from_actual(**actual))
        technical = source.verify_candidate_source_dossier(raw, **actual)
        self.assertTrue(technical['technical_candidate_verified'])
        self.assertFalse(technical['publication_authorized'])
        for missing in (None, '', '0' * 64):
            with self.assertRaises(RuntimeError):
                source.verify_final_source_dossier(raw, missing, **actual)
        final = source.verify_final_source_dossier(raw, sha(raw), **actual)
        self.assertTrue(final['externally_approved_digest_matches'])
        self.assertFalse(final['publication_authorized'])

    def test_external_dossier_rejects_wrong_actual_roles_source_material_and_signature(self):
        actual = self.synthetic_dossier_actual()
        raw = source.canonical_dossier_bytes(source.candidate_dossier_from_actual(**actual))
        changes = (
            lambda a: a['actual_source'].update(revision='e' * 40),
            lambda a: a['actual_candidate']['archive'].update(sha256='0' * 64),
            lambda a: a['actual_candidate']['images'].pop('postgres'),
            lambda a: a['actual_candidate']['images']['postgres'].update(layers=['sha256:'+'f'*64]),
            lambda a: a['actual_postgres'].update(new_gosu_elf_sha256='f'*64),
            lambda a: a['actual_postgres']['new_gosu_buildinfo'].update(toolchain='go1.25.0'),
            lambda a: a['actual_postgres']['new_gosu_buildinfo'].update(dependencies=source.GOSU_ORIGINAL_MODULES),
            lambda a: a['actual_official']['original_gosu_modules'][1].update(version='v0.50.0'),
            lambda a: a['actual_extension'].update(llvm21_bitcode_index_sha256='f'*64),
            lambda a: a['actual_core'].update(sha256='f'*64),
            lambda a: a['actual_system'].pop('postgres'),
            lambda a: a.update(signature_receipt=b'{"independent_signature_verified":true}'),
        )
        for change in changes:
            altered = copy.deepcopy(actual)
            change(altered)
            with self.assertRaises((RuntimeError, KeyError)):
                source.verify_final_source_dossier(raw, sha(raw), **altered)
        tamper = json.loads(raw)
        tamper['scope'] = 'publication_authorized'
        with self.assertRaises(RuntimeError):
            source.verify_candidate_source_dossier(source.canonical_dossier_bytes(tamper), **actual)

    def test_published_rebuild_inventories_are_commit_specific(self):
        for revision, profile in (
            ('13f7489dccfef00b7b133faf55d872d22404a86e', source.LEGACY_PYTHON_PROFILE),
            ('0a09701632bca676bfb6be0bc8ed7d149750227b', source.LEGACY_PYTHON_PROFILE),
            ('049efbc58b0fa00888fae433f829cc854245e0a4', source.PGVECTOR_PYTHON_PROFILE),
        ):
            with self.subTest(revision=revision):
                old = set("""
                    .gitattributes AGENTS.md LICENSE THIRD_PARTY_NOTICES.md docs/licenses
                    backend/security/native-backports backend/security/glibc-hardening
                    backend/security/cpython-backports backend/security/sqlite-backport
                    backend/security/pam-backport backend/security/dash-backport backend/security/openssl-backport
                    deploy/images/busybox-backport deploy/images/openssl-backport
                    backend/Dockerfile business-backend/Dockerfile frontend/Dockerfile
                    tools/release/container_sources.py tools/release/container_license_supplements.py
                    tools/release/container_release.py tools/release/container-wheel-sources.json
                    tools/release/container-java-dependencies.json
                """.split())
                if profile == source.PGVECTOR_PYTHON_PROFILE:
                    old.update("""
                        deploy/images/curl-maintenance deploy/images/postgres.Dockerfile backend/security/libpq
                        backend/requirements-lock.txt backend/requirements.in backend/requirements-no-orjson.txt
                        backend/requirements-security-constraints.txt backend/install_requirements.py backend/app/storage
                        backend/scripts/inspect_legacy_index_source.py backend/scripts/export_legacy_index.py
                        backend/scripts/import_legacy_index.py backend/scripts/finalize_legacy_storage.py
                        backend/scripts/migrate_agent_ledgers.py backend/scripts/provision_agent_database.py
                        backend/scripts/rag_migrate.py
                    """.split())
                with self.assertRaisesRegex(RuntimeError, 'sync_busybox_inputs'):
                    source.required_project_files(old, profile=profile, revision=revision)
                old.add('tools/sync_busybox_inputs.py')
                self.assertEqual(source.required_project_files(old, profile=profile, revision=revision), old)
                with self.assertRaisesRegex(RuntimeError, 'deploy/docker/'):
                    source.required_project_files(old, profile=profile, revision='b'*40)
                with self.assertRaisesRegex(RuntimeError, 'profile'):
                    other = (source.PGVECTOR_PYTHON_PROFILE if profile == source.LEGACY_PYTHON_PROFILE
                             else source.LEGACY_PYTHON_PROFILE)
                    source.required_project_files(old, profile=other, revision=revision)

    def test_core_has_no_self_reference_and_preserves_metadata(self):
        profile = source.PGVECTOR_PYTHON_PROFILE
        original = source.CANONICAL_GIT_SOURCE_MATERIAL
        archive_identity = {'bytes': 5, 'sha256': 'e'*64}
        rows = {'project/README.md': {'bytes': 3, 'sha256': 'a'*64},
                'python/source.tar.gz': {'bytes': 3, 'sha256': 'b'*64}, original: dict(archive_identity)}
        manifest = {'profile': profile, 'downloads': {'python/source.tar.gz': {'sha256': 'b'*64}},
                    'materials': {original: archive_identity['sha256']}, 'review_supplements': {'native_rust_source_locks': {}},
                    'candidate_context': {'source_revision':'c'*40, 'actual_source':{'archive':archive_identity}},
                    'dossier_state': 'UNBOUND'}
        with patch.object(source, 'profile_project_paths', return_value=('README.md',)):
            first = source.source_core_identity_from_rows(rows, manifest)
            manifest.update(final_source_dossier={'synthetic': 1}, final_source_dossier_sha256='d'*64,
                            dossier_state='TECHNICAL_CANDIDATE_NONPUBLICATION')
            self.assertEqual(first, source.source_core_identity_from_rows(rows, manifest))
            changed = copy.deepcopy(manifest)
            changed['candidate_context']['source_revision'] = 'e'*40
            self.assertNotEqual(first, source.source_core_identity_from_rows(rows, changed))
            with self.assertRaises(RuntimeError):
                source.source_core_identity_from_rows(dict(rows, **{'manifest.json': {'bytes':1,'sha256':'a'*64}}), manifest)
            for wrong in ({k:v for k,v in rows.items() if k!=original},
                          {**rows,original:{'bytes':6,'sha256':archive_identity['sha256']}},
                          {**rows,original:{'bytes':5,'sha256':'0'*64}}):
                with self.assertRaisesRegex(RuntimeError, 'canonical Git ZIP'):
                    source.source_core_identity_from_rows(wrong,manifest)
            missing_material = copy.deepcopy(manifest)
            missing_material['materials'].pop(original)
            with self.assertRaisesRegex(RuntimeError, 'canonical Git ZIP'):
                source.source_core_identity_from_rows(rows,missing_material)

    @isolated_git()
    def test_current_canonical_git_zip_staged_as_exact_original_public_material(self):
        with tempfile.TemporaryDirectory(prefix='git-source-material-') as temporary:
            base = Path(temporary).resolve()
            root = base/'repo'; root.mkdir()
            env = os.environ.copy()
            def git(*args):
                return subprocess.check_output(['git','-c','core.autocrlf=false','-c','user.name=source-fixture',
                    '-c','user.email=fixture@example.invalid','-c','commit.gpgsign=false',*args],cwd=root,env=env,stderr=subprocess.PIPE)
            git('init','--quiet')
            (root/'LICENSE').write_bytes(b'only public fixture license\n')
            (root/'app.py').write_bytes(b'print(42)\n')
            git('add','LICENSE','app.py');git('commit','--quiet','-m','source fixture')
            revision=git('rev-parse','HEAD').decode().strip(); tree=git('rev-parse','HEAD^{tree}').decode().strip()
            archive=base/'original.zip'; raw=git('archive','--format=zip',revision);archive.write_bytes(raw)
            identity=source.verify_full_git_source_archive(archive,revision,tree,root)
            folder=base/'collection';folder.mkdir()
            target=source.stage_canonical_git_source_material(folder,archive,identity,root)
            self.assertEqual(target,folder/source.CANONICAL_GIT_SOURCE_MATERIAL)
            self.assertEqual(target.read_bytes(),raw)
            self.assertEqual(source.verify_canonical_git_source_material(folder,identity,root),identity)
            # Never overwrite the exact collected material or silently accept an
            # archive with a different reviewed raw digest/tree.
            with self.assertRaises(FileExistsError):
                source.stage_canonical_git_source_material(folder,archive,identity,root)
            self.assertEqual(target.read_bytes(),raw)
            wrong=copy.deepcopy(identity);wrong['archive']['sha256']='0'*64
            other=base/'other';other.mkdir()
            with self.assertRaisesRegex(RuntimeError,'identity changed'):
                source.stage_canonical_git_source_material(other,archive,wrong,root)
            self.assertFalse((other/source.CANONICAL_GIT_SOURCE_MATERIAL).exists())
            target.write_bytes(b'not the original public source archive')
            with self.assertRaises((RuntimeError,zipfile.BadZipFile)):
                source.verify_canonical_git_source_material(folder,identity,root)
            self.assertEqual(archive.read_bytes(),raw)

    def test_current_go_archive_actual_bytes_and_licenses_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'go-source.tar.gz'
            with tarfile.open(path,'w:gz') as t:
                for name,data in {'VERSION':b'go1.27.4\n','LICENSE':b'fixture license','PATENTS':b'fixture patents'}.items():
                    member=tarfile.TarInfo('go/'+name);member.size=len(data);t.addfile(member,io.BytesIO(data))
            pin=('https://go.dev/dl/go1.27.4.src.tar.gz',path.stat().st_size,source.checksum(path))
            with patch.dict(source.GOSU_GO_UPSTREAM_SOURCE_PINS, {'go1.27.4':pin}):
                actual=source.gosu_toolchain_source_requirement('go1.27.4',path)
                self.assertEqual(actual['source_sha256'],pin[2])
                self.assertFalse('go1.24.6' == actual['version'])
                path.write_bytes(b'changed')
                with self.assertRaises(RuntimeError):
                    source.gosu_toolchain_source_requirement('go1.27.4',path)

    @isolated_git()
    def test_exact_git_archive_fixture_paths_bytes_modes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve()
            commands=lambda *args: subprocess.check_output(['git',*args],cwd=root).decode().strip()
            commands('init','-q');(root/'README.md').write_bytes(b'fixture source\n')
            commands('add','README.md');commands('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
            revision=commands('rev-parse','HEAD');tree=commands('rev-parse','HEAD^{tree}')
            archive=root/'exact.zip'
            info=zipfile.ZipInfo('README.md');info.create_system=3;info.external_attr=0o100644<<16
            with zipfile.ZipFile(archive,'w') as z:z.writestr(info,b'fixture source\n')
            self.assertEqual(source.verify_full_git_source_archive(archive,revision,tree,root)['archive']['tracked_files'],1)
            with zipfile.ZipFile(archive,'w') as z:z.writestr(info,b'wrong source\n')
            with self.assertRaises(RuntimeError):
                source.verify_full_git_source_archive(archive,revision,tree,root)


    def test_synthetic_four_role_preseal_archive_config_and_all_layers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve(); path=root/'preseal.tar'
            blobs={};images={};entries=[];revision='a'*40
            for role in source.CURRENT_SOURCE_ROLES:
                stream=io.BytesIO()
                with tarfile.open(fileobj=stream,mode='w') as layer:
                    data=role.encode();member=tarfile.TarInfo('fixture.txt');member.size=len(data)
                    layer.addfile(member,io.BytesIO(data))
                layer_raw=stream.getvalue();diffid='sha256:'+sha(layer_raw)
                config={'config':{'Labels':{'org.opencontainers.image.revision':revision},'Env':[role]},
                        'rootfs':{'diff_ids':[diffid]},'os':'linux','architecture':'amd64'}
                cf=json.dumps(config).encode();identity='sha256:'+sha(cf)
                config_path=role+'.json';layer_path=role+'/layer.tar'
                blobs[config_path]=cf;blobs[layer_path]=layer_raw
                entries.append({'Config':config_path,'Layers':[layer_path],'RepoTags':[role+':fixture']})
                images[role]={'Id':identity,'RootFS':{'Layers':[diffid]},'Config':config['config'],
                              'Os':'linux','Architecture':'amd64'}
            blobs['manifest.json']=json.dumps(entries).encode()
            def archive(content):
                with tarfile.open(path,'w') as tar:
                    for name,data in content.items():
                        member=tarfile.TarInfo(name);member.size=len(data);tar.addfile(member,io.BytesIO(data))
            archive(blobs)
            receipt=source.verify_preseal_archive(path,images,revision)
            self.assertEqual(set(receipt['images']),set(source.CURRENT_SOURCE_ROLES))
            self.assertTrue(receipt['ordered_layer_bytes_verified'])
            self.assertEqual(receipt['archive']['sha256'],source.checksum(path))
            legacy=copy.deepcopy(images)
            for image in legacy.values():
                image['Config'].update(Tty=False, Entrypoint=None, Hostname='')
            self.assertEqual(source.verify_preseal_archive(path,legacy,revision), receipt)
            legacy['backend']['Config']['Tty']=True
            with self.assertRaisesRegex(RuntimeError, 'config/diff-ID'):
                source.verify_preseal_archive(path,legacy,revision)
            changed=dict(blobs);changed['postgres/layer.tar']=b'invalid layer';archive(changed)
            with self.assertRaises(RuntimeError):
                source.verify_preseal_archive(path,images,revision)
            archive(blobs)
            with self.assertRaises(RuntimeError):
                source.verify_preseal_archive(path,{k:v for k,v in images.items() if k!='postgres'},revision)
            wrong=copy.deepcopy(blobs);cfg=json.loads(wrong['postgres.json']);cfg['architecture']='arm64'
            wrong['postgres.json']=json.dumps(cfg).encode();archive(wrong)
            with self.assertRaises(RuntimeError):
                source.verify_preseal_archive(path,images,revision)

    def test_public_dossier_binding_only_integrity(self):
        actual=self.synthetic_dossier_actual()
        images=actual['actual_candidate']['images']
        archive_sha=actual['actual_candidate']['archive']['sha256']
        metadata={'profile':source.PGVECTOR_PYTHON_PROFILE,'images':{},'materials':{},
                  'debian':[{'package':'fixture'}],'alpine':{},'downloads':{},'review_supplements':{
                      'native_rust_source_locks':{}},'historical_alpine':{'archive_sha256':archive_sha,'images':{}}}
        for role,img in images.items():
            metadata['images'][role]={'id':img['id'],'layers':img['layers'],
                                      'labels':{'org.opencontainers.image.revision':img['revision']}}
            path='runtime-provenance/'+role+'/database.txt'
            metadata['materials'][path]='f'*64
            history={'image_id':img['id'],'ordered_layers':img['layers'],'packages':[{'package':'fixture'}],
                     'databases':[{'layer_index':0,'diff_id':img['layers'][0],'path':path,'sha256':'f'*64}]}
            if role=='agent':
                history['archive_sha256']=archive_sha
                metadata['historical_debian']=history
            else:
                metadata['historical_alpine']['images'][role]=history
                metadata['alpine'][role]=[{'P':'fixture'}]
        descriptor='debian/postgresql-17_'+source.LIBPQ_DEBIAN_VERSION+'.dsc'
        metadata['downloads']={descriptor:{'sha256':'e'*64},
                               'debian/fixture.tar.gz':{'sha256':'d'*64,'bytes':2}}
        metadata['libpq_corresponding_source']={'source':'postgresql-17','version':source.LIBPQ_DEBIAN_VERSION,
            'descriptor_sha256':'e'*64,'descriptor_members_verified':True,
            'members':{'fixture.tar.gz':{'sha256':'d'*64,'bytes':2}}}
        with self.assertRaisesRegex(RuntimeError, 'pinned build inputs'):
            source.derive_source_system_binding(metadata,actual['actual_candidate'])
        self.enterContext(patch.object(source, 'libpq_source_pins', return_value={
            Path(descriptor).name: 'e'*64, 'fixture.tar.gz': 'd'*64}))
        actual['actual_system']=source.derive_source_system_binding(metadata,actual['actual_candidate'])
        context={key:actual[key] for key in ('actual_source','actual_candidate','actual_postgres','actual_extension',
                                              'actual_official','approved_signature_sha256')}
        metadata['candidate_context']=context
        dossier=source.candidate_dossier_from_actual(**actual);raw=source.canonical_dossier_bytes(dossier)
        metadata.update(final_source_dossier=dossier,final_source_dossier_sha256=sha(raw),
                        dossier_state='TECHNICAL_CANDIDATE_NONPUBLICATION')
        released={role:{'base_id':img['id'],'base_layers':img['layers'],'application_revision':img['revision'],
                        'layers':img['layers']+['sha256:'+'e'*64],'config_digest':'sha256:'+'0'*64}
                  for role,img in images.items()}
        args=dict(current_source=actual['actual_source'],current_core=actual['actual_core'],
                  released_images=released,source_manifest=metadata,signature_receipt_raw=actual['signature_receipt'])
        result=source.verify_public_dossier_binding(raw,sha(raw),**args)
        self.assertTrue(result['public_integrity_binding_verified'])
        self.assertFalse(result['publication_authorized'])
        self.assertFalse(result['preseal_archive_reverified_by_public_consumer'])
        changed=copy.deepcopy(args);changed['released_images']['postgres']['layers'].append('sha256:'+'d'*64)
        with self.assertRaises(RuntimeError):
            source.verify_public_dossier_binding(raw,sha(raw),**changed)
        changed=copy.deepcopy(args);changed['current_core']['sha256']='1'*64
        with self.assertRaises(RuntimeError):
            source.verify_public_dossier_binding(raw,sha(raw),**changed)


    @isolated_git()
    def test_native_archive_allows_only_tracked_public_knowledge_under_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            def git(*args):
                return subprocess.check_output(['git', '-c', 'user.name=Fixture',
                    '-c', 'user.email=fixture@example.invalid', *args], cwd=root)
            git('init', '-q')
            data = root / 'backend/data'
            (data / 'knowledge').mkdir(parents=True)
            (data / 'knowledge/beijing.md').write_bytes(b'Public knowledge')
            git('add', 'backend')
            git('commit', '-qm', 'public')
            archive = root / 'source.zip'
            revision = git('rev-parse', 'HEAD').decode().strip()
            tree = git('rev-parse', 'HEAD^{tree}').decode().strip()
            clean = git('archive', '--format=zip', revision)
            archive.write_bytes(clean)
            result = source.verify_full_git_source_archive(archive, revision, tree, root)
            self.assertEqual(result['archive']['tracked_files'], 1)
            for name in ('backend/data/chroma/', 'backend/data/chroma/chroma.sqlite3', 'backend/data/usage.db'):
                with self.subTest(name=name):
                    archive.write_bytes(clean)
                    with zipfile.ZipFile(archive, 'a') as z:
                        z.writestr(name, b'')
                    with self.assertRaises(RuntimeError):
                        source.verify_full_git_source_archive(archive, revision, tree, root)
            (data / 'usage.db').write_bytes(b'synthetic')
            git('add', 'backend')
            git('commit', '-qm', 'private')
            archive.write_bytes(git('archive', '--format=zip', 'HEAD'))
            with self.assertRaisesRegex(RuntimeError, 'private committed'):
                source.verify_full_git_source_archive(archive, git('rev-parse', 'HEAD').decode().strip(),
                    git('rev-parse', 'HEAD^{tree}').decode().strip(), root)

    @isolated_git()
    def test_native_git_archive_regular_and_executable_mode_representation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve()
            def run(*args):
                return subprocess.check_output(['git',*args],cwd=root)
            run('init','-q')
            run('config','core.autocrlf','false')
            (root/'README.md').write_bytes(b'fixture source\n')
            (root/'dir').mkdir()
            (root/'dir/run.sh').write_bytes(b'#!/bin/sh\n')
            run('add','README.md','dir/run.sh');run('update-index','--chmod=+x','dir/run.sh')
            run('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
            revision=run('rev-parse','HEAD').decode().strip();tree=run('rev-parse','HEAD^{tree}').decode().strip()
            path=root/'native.zip';path.write_bytes(run('-c','core.autocrlf=false','archive','--format=zip','HEAD'))
            self.assertEqual(source.verify_full_git_source_archive(path,revision,tree,root)['archive']['tracked_files'],2)
            with zipfile.ZipFile(path) as z:
                rows=[(i,z.read(i)) for i in z.infolist()]
            with zipfile.ZipFile(path,'w') as z:
                for info,raw in rows:
                    if info.filename=='dir/run.sh':
                        info.create_system=0;info.external_attr=0
                    z.writestr(info,raw)
            with self.assertRaises(RuntimeError):
                source.verify_full_git_source_archive(path,revision,tree,root)


if __name__ == '__main__':
    unittest.main()
