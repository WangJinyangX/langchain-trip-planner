import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
from threading import Thread
import unittest
import zipfile
from unittest.mock import patch
from urllib.request import urlopen

from tools.tests.git_fixture import isolated_git
from tools.release.container_sources import Collector, PROJECT_SOURCE_PATHS, alpine_recipe_sources, busybox_provenance, copy_project_sources, rebuild_materials, material_inventory, verify_collected_materials, write_source_bundle, glibc_hardening_provenance, paragraphs, verify_busybox_recipe


class SourceCollectionTests(unittest.TestCase):
    def test_ortools_requires_the_original_wheel_license_before_collecting_sources(self):
        from tools.release.container_sources import python_sources

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            collector = Collector(folder)
            for notices in ({}, {'ortools-9.15.6755.dist-info/licenses/LICENSE': 'unreviewed text'}):
                packages = [{'name': 'ortools', 'version': '9.15.6755', 'notices': notices}]
                with self.subTest(notices=notices), \
                     patch('tools.release.container_sources.docker', return_value=json.dumps(packages).encode()), \
                     patch.object(collector, 'json', return_value={'urls': []}):
                    with self.assertRaisesRegex(RuntimeError, 'Installed OR-Tools license'):
                        python_sources(collector, 'agent')
                self.assertFalse((folder / 'licenses/python/ortools-9.15.6755/LICENSE').exists())

    def test_rebuilt_gosu_preserves_the_official_moby_module_file(self):
        from tools.release.container_sources import stage_rebuilt_gosu_dependency

        real = Path(__file__).resolve().parents[2] / 'deploy/docker/gosu.go.sum'
        lock = real.read_text(encoding='ascii').splitlines()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / 'deploy/docker'
            folder.mkdir(parents=True)
            collector = Collector(root)
            original = root / 'runtime-provenance/postgres/official-base/sumdb-go.sum'
            original.parent.mkdir(parents=True)
            original.write_text('\n'.join(line for line in lock if line.startswith('github.com/moby/')) + '\n',
                                encoding='ascii')
            changed = [line.split(' h1:')[0] + ' h1:changed' if 'moby/sys/user v0.4.1/go.mod ' in line else line
                       for line in lock]
            (folder / 'gosu.go.sum').write_text('\n'.join(changed) + '\n', encoding='ascii')
            with patch.object(collector, 'fetch', side_effect=AssertionError('unexpected download')):
                with self.assertRaisesRegex(RuntimeError, 'Moby module file'):
                    stage_rebuilt_gosu_dependency(collector, root)

    def test_release_materials_include_collector_recipes_and_license_commands(self):
        root = Path(__file__).resolve().parents[2]
        materials = {
            'tools/release/container_sources.py', 'tools/release/container_license_supplements.py',
            'tools/release/container_release.py', 'tools/release/container-wheel-sources.json',
            'tools/release/container-java-dependencies.json',
        }
        self.assertTrue(materials.issubset(PROJECT_SOURCE_PATHS))
        with tempfile.TemporaryDirectory() as temporary:
            collector = Collector(Path(temporary))
            with patch('tools.release.container_sources.PROJECT_SOURCE_PATHS', sorted(materials)):
                copy_project_sources(collector, root)
            for name in materials:
                self.assertEqual((collector.root / 'project' / name).read_bytes(), (root / name).read_bytes())

    def test_complete_bundle_checks_downloaded_and_generated_paths(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as temporary, patch(
                'tools.release.container_sources.PROJECT_SOURCE_PATHS', ('LICENSE',)):
            folder = Path(temporary).resolve()
            copy_project_sources(Collector(folder), root)
            (folder / 'manifest.json').write_bytes(b'{}')
            bundle = folder / 'sources.zip'
            for name in ['python/.env', 'crates/.local/private', 'archives/.git/config']:
                (folder / name).parent.mkdir(parents=True)
                (folder / name).write_bytes(b'synthetic')
                with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'Invalid source bundle member'):
                    write_source_bundle(folder, bundle, [name])
                self.assertFalse(bundle.exists())
            (folder / 'python/library.whl').write_bytes(b'package')
            write_source_bundle(folder, bundle, ['python/library.whl'])
            with zipfile.ZipFile(bundle) as archive:
                self.assertEqual(set(archive.namelist()), {
                    'SHA256SUMS', 'manifest.json', 'python/library.whl', 'project/LICENSE'})

    def test_unlisted_license_and_changed_provenance_block_supplementation(self):
        with tempfile.TemporaryDirectory() as temporary, patch(
                'tools.release.container_sources.PROJECT_SOURCE_PATHS', ('LICENSE',)):
            folder = Path(temporary).resolve()
            copy_project_sources(Collector(folder), Path(__file__).resolve().parents[2])
            provenance = folder / 'runtime-provenance/agent/record'
            provenance.parent.mkdir(parents=True)
            provenance.write_bytes(b'reviewed')
            source = {'materials': material_inventory(folder)}
            verify_collected_materials(folder, source, final=False)
            provenance.write_bytes(b'changed')
            with self.assertRaisesRegex(RuntimeError, 'changed since collection'):
                verify_collected_materials(folder, source, final=False)
            provenance.write_bytes(b'reviewed')
            notice = folder / 'licenses/notes'
            notice.parent.mkdir()
            notice.write_bytes(b'local')
            with self.assertRaisesRegex(RuntimeError, 'changed since collection'):
                verify_collected_materials(folder, source, final=False)

    def test_packaging_rechecks_the_materials_after_license_collection(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as temporary, patch(
                'tools.release.container_sources.PROJECT_SOURCE_PATHS', ('LICENSE',)):
            folder = Path(temporary).resolve()
            copy_project_sources(Collector(folder), root)
            notice = folder / 'licenses/NOTICE'
            notice.parent.mkdir(exist_ok=True)
            notice.write_text('license')
            project_license = folder / 'project/LICENSE'
            self.assertEqual(rebuild_materials(folder), {project_license, notice})
            project_license.rename(folder / 'omitted')
            with self.assertRaisesRegex(RuntimeError, 'Incomplete'):
                rebuild_materials(folder)
            (folder / 'omitted').rename(project_license)
            extra = folder / 'project/other.txt'
            extra.write_text('other')
            with self.assertRaisesRegex(RuntimeError, 'Unlisted'):
                rebuild_materials(folder)
            extra.rename(folder / 'licenses/.env')
            with self.assertRaisesRegex(RuntimeError, 'Private/runtime'):
                rebuild_materials(folder)

    def test_busybox_runtime_cannot_supply_an_archive_different_from_the_canonical_input(self):
        canonical = Path(__file__).resolve().parents[2] / 'deploy/docker/busybox-backport'
        lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
        packages = [{'P': name, 'V': lock['PACKAGE_VERSION'] + '-r0', 'o': 'busybox'}
                    for name in ('busybox', 'busybox-binsh', 'ssl_client')]

        def image_content(image, *args):
            self.assertEqual(args[0], 'cat')
            name = args[1].rsplit('/', 1)[1]
            if name in ('source.lock', 'CVE-2025-60876.patch'):
                return (canonical / name).read_bytes()
            if name == 'aports-busybox.tar.gz':
                return b'changed original source archive'
            return b'fixture metadata'

        with tempfile.TemporaryDirectory() as temporary:
            collector = Collector(Path(temporary))
            with patch('tools.release.container_sources.docker', side_effect=image_content):
                with self.assertRaisesRegex(RuntimeError, 'source provenance differs.*aports-busybox'):
                    busybox_provenance(collector, 'immutable-image', 'fixture', packages)
            self.assertFalse((collector.root / 'runtime-provenance').exists())

    def test_busybox_provenance_checks_compiled_features_and_both_executables(self):
        canonical = Path(__file__).resolve().parents[2] / 'deploy/docker/busybox-backport'
        lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
        packages = [{'P': name, 'V': lock['PACKAGE_VERSION'] + '-r0', 'o': 'busybox'}
                    for name in ('busybox', 'busybox-binsh', 'ssl_client')]
        features = (b'#define ENABLE_WGET 1\n#define ENABLE_FEATURE_WGET_AUTHENTICATION 0\n'
                    b'#define ENABLE_FEATURE_WGET_FTP 0\n#define ENABLE_HTTPD 0\n#define ENABLE_FEATURE_HTTPD_CGI 0\n')
        sums = b'a' * 64 + b'  /bin/busybox\n' + b'b' * 64 + b'  /usr/bin/ssl_client\n'
        metadata = {'runtime-features.txt': features, 'runtime-sha256.txt': sums}

        def image_content(image, *args):
            if args[0] == 'sha256sum':
                self.assertEqual(args[1:], ('/bin/busybox', '/usr/bin/ssl_client'))
                return sums
            name = args[1].rsplit('/', 1)[1]
            source = canonical / name
            return source.read_bytes() if source.is_file() else metadata.get(name, b'fixture')

        with tempfile.TemporaryDirectory() as temporary, patch(
                'tools.release.container_sources.docker', side_effect=image_content):
            collector = Collector(Path(temporary))
            metadata['runtime-features.txt'] = features.replace(b'HTTPD 0', b'HTTPD 1')
            with self.assertRaisesRegex(RuntimeError, 'runtime features'):
                busybox_provenance(collector, 'immutable-image', 'fixture', packages)
            metadata['runtime-features.txt'] = features
            metadata['runtime-sha256.txt'] = sums.splitlines(keepends=True)[0]
            with self.assertRaisesRegex(RuntimeError, 'file digests'):
                busybox_provenance(collector, 'immutable-image', 'fixture', packages)
            metadata['runtime-sha256.txt'] = sums
            busybox_provenance(collector, 'immutable-image', 'fixture', packages)

    def test_core_alpine_images_require_both_downstream_openssl_libraries(self):
        from tools.release.container_sources import alpine_openssl_provenance
        packages = [{'P': name, 'V': 'upstream', 'o': 'openssl', 'A': 'x86_64'}
                    for name in ('libssl3', 'libcrypto3')]
        for inventory in ([], packages[:1], packages):
            with self.subTest(inventory=inventory), self.assertRaisesRegex(RuntimeError, 'OpenSSL package set'):
                alpine_openssl_provenance(None, 'immutable-image', 'fixture', inventory)

    def test_only_reviewed_nss_wrapper_uses_community_and_checks_recipe_bytes(self):
        commit = '44ce39a091100c59a3bd90df6c0312d302be3171'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'substitute.tar.gz'
            with tarfile.open(source, 'w:gz') as archive:
                for name, data in {'APKBUILD': b'pkgname=nss_wrapper\n', 'tests.patch': b'changed'}.items():
                    member = tarfile.TarInfo('aports/community/nss_wrapper/' + name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            for origin, revision, section in [('nss_wrapper', commit, 'community'),
                                               ('nss_wrapper', 'b' * 40, 'main'),
                                               ('other', commit, 'main')]:
                with self.subTest(origin=origin, revision=revision):
                    collector = Collector(root / origin / revision)
                    with patch('tools.release.container_sources.urlopen', side_effect=lambda request, **kw: urlopen(source.as_uri())) as remote:
                        if section == 'community':
                            with self.assertRaisesRegex(RuntimeError, 'Unreviewed nss_wrapper'):
                                alpine_recipe_sources(collector, origin, revision)
                        else:
                            alpine_recipe_sources(collector, origin, revision)
                    expected = f'https://gitlab.alpinelinux.org/alpine/aports/-/archive/{revision}/aports-{revision}.tar.gz'
                    self.assertEqual(remote.call_args.args[0].full_url, expected + f'?path={section}/{origin}')

    def test_nss_wrapper_rejects_duplicate_names_and_special_members(self):
        commit = '44ce39a091100c59a3bd90df6c0312d302be3171'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'duplicate.tar.gz'
            for case, entries in enumerate([('APKBUILD', 'tests.patch', 'another/APKBUILD'),
                            ('APKBUILD', 'another/APKBUILD'), ('APKBUILD', 'link')]):
                with self.subTest(entries=entries), patch('tools.release.container_sources.urlopen',
                        side_effect=lambda request, **kw: urlopen(source.as_uri())):
                    with tarfile.open(source, 'w:gz') as archive:
                        for name in entries:
                            member = tarfile.TarInfo('community/nss_wrapper/' + name)
                            if name == 'link':
                                member.name = 'community/nss_wrapper/tests.patch'
                                member.type = tarfile.SYMTYPE
                                member.linkname = 'APKBUILD'
                            archive.addfile(member)
                    with self.assertRaisesRegex(RuntimeError, 'Unexpected nss_wrapper recipe members'):
                        alpine_recipe_sources(Collector(root / str(case)), 'nss_wrapper', commit)

    def test_vendored_alpine_recipe_collection_uses_local_bytes_and_preserves_origin(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'aports-busybox.tar.gz'
            local_input = b'original Alpine input\n'
            recipe = ('pkgver=1.37.0\nsha512sums="\n' + hashlib.sha512(local_input).hexdigest()
                      + '  original.patch\n"\n').encode()
            with tarfile.open(source, 'w:gz') as archive:
                for name, content in {'APKBUILD': recipe, 'original.patch': local_input}.items():
                    entry = tarfile.TarInfo('aports/main/busybox/' + name)
                    entry.size = len(content)
                    archive.addfile(entry, io.BytesIO(content))

            def local_only(request, **kwargs):
                self.assertTrue(request.full_url.startswith('file:'), request.full_url)
                return urlopen(request, **kwargs)

            collector = Collector(root / 'bundle')
            with patch('tools.release.container_sources.urlopen', side_effect=local_only):
                files = alpine_recipe_sources(collector, 'busybox', 'a' * 40,
                                              hashlib.sha256(source.read_bytes()).hexdigest(), source)
            self.assertEqual(files['APKBUILD'], recipe)
            record, = collector.downloads.values()
            self.assertEqual(record['acquisition'], 'vendored_project_input')
            self.assertTrue(record['url'].startswith('https://gitlab.alpinelinux.org/'))
            self.assertNotIn('file:', record['url'])
            self.assertEqual(record['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())

    def glibc_fixture(self, root):
        canonical = root / 'backend/security/glibc-hardening'
        canonical.mkdir(parents=True)
        source = {'runtime-check.sh': b'check installed runtime\n',
                  'upstream-tests.txt': b'nptl/test-thread\nmalloc/test-arena\n',
                  'test.c': b'actual regression source\n', 'tls.patch': b'reviewed TLS patch\n'}
        for name, content in source.items():
            (canonical / name).write_bytes(content)

        def sums(files):
            return ''.join(hashlib.sha256(content).hexdigest() + '  ' + name + '\n'
                           for name, content in sorted(files.items())).encode()

        source['tests.sha256'] = sums({name: source[name] for name in ('runtime-check.sh', 'upstream-tests.txt', 'test.c')})
        source['hardening-patches.sha256'] = sums({'tls.patch': source['tls.patch']})
        for name in ('tests.sha256', 'hardening-patches.sha256'):
            (canonical / name).write_bytes(source[name])
        elf_hashes = {name: hashlib.sha256(name.encode()).hexdigest()
                      for name in ('libc.so.6', 'ld-linux-x86-64.so.2', 'libresolv.so.2')}
        summary = {'result': 'passed', 'packaged_libc': 'libc6_2.41-12+deb13u4+trip4_amd64.deb',
                   'packaged_elf_sha256': elf_hashes, 'upstream_nptl_pass': 1, 'upstream_malloc_pass': 1,
                   'upstream_results': ['PASS: nptl/test-thread', 'PASS: malloc/test-arena']}
        proof = {name: name.encode() for name in ('tls-guard-regression', 'stack-randomization-regression',
                                                 'arena-regression', 'stack-independent-lifecycle')}
        proof.update({'runtime-check.sh': source['runtime-check.sh'],
                      'summary.json': json.dumps(summary).encode(), 'RUN-CHECKS.txt': b'runtime instructions\n',
                      'SOURCE-INPUTS.sha256': sums(source),
                      'packaged-elf-sha256.txt': ''.join(digest + '  /usr/lib/x86_64-linux-gnu/' + name + '\n'
                                                       for name, digest in elf_hashes.items()).encode()})
        proof['SHA256SUMS'] = sums(proof)

        def transport(image, *args):
            if args[0] == 'dpkg-query':
                return b'2.41-12+deb13u4+trip4'
            if args[0] == 'cat':
                return proof[args[1].rsplit('/', 1)[1]]
            if args[0] in ('sh', 'sha256sum'):
                return b'fixture checksum command accepted\n'
            self.fail('Unexpected container command: ' + str(args))

        return proof, transport

    def test_glibc_proof_binds_sources_and_elf_checks_without_copying_binaries(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            proof, transport = self.glibc_fixture(root)
            collector = Collector(root / 'bundle')
            with patch('tools.release.container_sources.docker', side_effect=transport) as command:
                record = glibc_hardening_provenance(collector, 'immutable-image', root)
            self.assertEqual(record['status'], 'verified_provenance')
            self.assertFalse(record['runtime_checks_executed_by_collector'])
            folder = collector.root / 'runtime-provenance/agent/glibc-hardening'
            self.assertEqual((folder / 'SOURCE-INPUTS.sha256').read_bytes(), proof['SOURCE-INPUTS.sha256'])
            self.assertFalse((folder / 'arena-regression').exists())
            self.assertFalse((collector.root / 'project').exists())
            command.assert_any_call('immutable-image', 'sha256sum', '-c',
                                    '/usr/local/share/tripplanner/glibc-hardening/packaged-elf-sha256.txt')
            command.assert_any_call('immutable-image', 'sh', '-c',
                                    'cd /usr/local/share/tripplanner/glibc-hardening/ && sha256sum -c SHA256SUMS')

    def test_glibc_trip3_does_not_claim_or_require_new_proof(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch('tools.release.container_sources.docker', return_value=b'2.41-12+deb13u4+trip3') as command:
                record = glibc_hardening_provenance(Collector(root / 'bundle'), 'old-image', root)
            self.assertFalse(record['required'])
            self.assertEqual(record['status'], 'not_required_for_this_package_revision')
            self.assertEqual(command.call_count, 1)
            self.assertFalse((root / 'bundle').exists())

    def test_glibc_trip4_missing_or_failed_hash_proof_is_blocking(self):
        for failed_command in ('cat', 'sh', 'sha256sum'):
            with self.subTest(failed_command=failed_command), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                proof, transport = self.glibc_fixture(root)

                def fail_at(image, *args):
                    if args[0] == failed_command:
                        raise subprocess.CalledProcessError(1, [args[0]])
                    return transport(image, *args)

                collector = Collector(root / 'bundle')
                with patch('tools.release.container_sources.docker', side_effect=fail_at):
                    with self.assertRaises(subprocess.CalledProcessError):
                        glibc_hardening_provenance(collector, 'immutable-image', root)
                self.assertFalse((collector.root / 'runtime-provenance').exists())

    def test_glibc_self_consistent_proof_cannot_bind_different_sources_or_package(self):
        for change in ('changed-source', 'missing-source-entry', 'wrong-package'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                proof, transport = self.glibc_fixture(root)
                if change == 'changed-source':
                    (root / 'backend/security/glibc-hardening/tls.patch').write_bytes(b'different reviewed TLS order')
                    message = 'Canonical glibc source checksum mismatch'
                elif change == 'missing-source-entry':
                    proof['SOURCE-INPUTS.sha256'] = b''
                    replacement_digest = hashlib.sha256(proof['SOURCE-INPUTS.sha256']).hexdigest()
                    lines = proof['SHA256SUMS'].decode().splitlines()
                    proof['SHA256SUMS'] = ('\n'.join(replacement_digest + '  SOURCE-INPUTS.sha256' if line.endswith('  SOURCE-INPUTS.sha256') else line
                                                       for line in lines) + '\n').encode()
                    message = 'Installed glibc source inputs differ'
                else:
                    summary = json.loads(proof['summary.json'])
                    summary['packaged_libc'] = 'libc6_2.41-12+deb13u4+trip3_amd64.deb'
                    proof['summary.json'] = json.dumps(summary).encode()
                    replacement_digest = hashlib.sha256(proof['summary.json']).hexdigest()
                    lines = proof['SHA256SUMS'].decode().splitlines()
                    proof['SHA256SUMS'] = ('\n'.join(replacement_digest + '  summary.json' if line.endswith('  summary.json') else line
                                                       for line in lines) + '\n').encode()
                    message = 'glibc proof summary differs'
                with patch('tools.release.container_sources.docker', side_effect=transport):
                    with self.assertRaisesRegex(RuntimeError, message):
                        glibc_hardening_provenance(Collector(root / 'bundle'), 'immutable-image', root)

    @isolated_git()
    def test_hardening_bundle_copies_new_build_inputs_and_nested_tests_dynamically(self):
        relative = 'backend/security/glibc-hardening'
        self.assertIn(relative, PROJECT_SOURCE_PATHS)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'repo' / relative
            (source / 'tests').mkdir(parents=True)
            files = {'stack-randomization.h': b'LGPL source header\n',
                     'check-hardening.sh': b'build and check entry point\n',
                     'tests/later-added-regression.c': b'future real regression input\n'}
            for name, content in files.items():
                (source / name).write_bytes(content)
            subprocess.run(['git', 'init', '--quiet'], cwd=root / 'repo', check=True)
            subprocess.run(['git', 'add', '--', relative], cwd=root / 'repo', check=True)
            (source / 'untracked.txt').write_text('local notes')
            (source / '.local').mkdir()
            (source / '.local/notes.md').write_text('private notes')
            (source / '__pycache__').mkdir()
            (source / '__pycache__/build.cpython-313.pyc').write_bytes(b'generated bytecode')
            (source / 'tests/regression.pyc').write_bytes(b'generated bytecode')
            collector = Collector(root / 'bundle')
            with patch('tools.release.container_sources.PROJECT_SOURCE_PATHS', (relative,)):
                copy_project_sources(collector, root / 'repo')
            for name, content in files.items():
                self.assertEqual((collector.root / 'project' / relative / name).read_bytes(), content)
            self.assertFalse((collector.root / 'project' / relative / 'untracked.txt').exists())
            self.assertFalse((collector.root / 'project' / relative / '.local').exists())
            self.assertFalse((collector.root / 'project' / relative / '__pycache__').exists())
            self.assertFalse((collector.root / 'project' / relative / 'tests/regression.pyc').exists())

    def test_downstream_busybox_preserves_all_inputs_including_alpine_wget_fix(self):
        patch = b'upstream security patch'
        upstream = b'CONFIG_WGET=y\nCONFIG_FEATURE_WGET_FTP=y\nCONFIG_FEATURE_WGET_AUTHENTICATION=y\n'
        runtime = (b'CONFIG_WGET=y\n# CONFIG_FEATURE_WGET_FTP is not set\n'
                   b'# CONFIG_FEATURE_WGET_AUTHENTICATION is not set\n')
        original = ('pkgver=1.37.0\nsha512sums="\n' + 'a' * 128 + '  source.tar.bz2\n'
                    + 'b' * 128 + '  prior-security.patch\n'
                    + hashlib.sha512(upstream).hexdigest() + '  busyboxconfig\n'
                    + hashlib.sha512(patch).hexdigest() + '  0044-wget-control-chars-or-spaces-in-url.patch\n"\n')
        modified = original.replace('pkgver=1.37.0\n', 'pkgver=1.37.0_p20261230\n').replace(
            hashlib.sha512(upstream).hexdigest(), hashlib.sha512(runtime).hexdigest())

        def verify(recipe, source_patch=patch, version='1.37.0_p20261230', config=runtime):
            verify_busybox_recipe(original, recipe, source_patch, version, upstream, config)

        verify(modified)
        with self.assertRaisesRegex(RuntimeError, 'inputs differ'):
            verify(modified.replace('b' * 128 + '  prior-security.patch\n', ''))
        with self.assertRaisesRegex(RuntimeError, 'inputs differ'):
            verify(modified, source_patch=b'different patch')
        with self.assertRaisesRegex(RuntimeError, 'inputs differ'):
            verify(modified, version='1.37.0_unreviewed')
        with self.assertRaisesRegex(RuntimeError, 'inputs differ'):
            verify(modified.replace(hashlib.sha512(runtime).hexdigest(), 'f' * 128))
        for drift in (upstream, runtime.replace(b'CONFIG_WGET=y', b'# CONFIG_WGET is not set')):
            with self.subTest(config=drift), self.assertRaisesRegex(RuntimeError, 'configuration'):
                verify(modified.replace(hashlib.sha512(runtime).hexdigest(), hashlib.sha512(drift).hexdigest()),
                       config=drift)

    def test_distribution_multiline_checksums_and_epochs_survive_parsing(self):
        row, = paragraphs('Package: zlib\nVersion: 1:1.3-1\nChecksums-Sha256:\n abc 12 file.tar\n def 4 file.dsc\n')
        self.assertEqual(row['Version'], '1:1.3-1')
        self.assertEqual(row['Checksums-Sha256'].split(), ['abc', '12', 'file.tar', 'def', '4', 'file.dsc'])

    def test_local_source_checksum_and_windows_epoch_filename(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'original'
            source.write_bytes(b'upstream source')
            collector = Collector(root / 'bundle')
            target = collector.fetch(source.as_uri(), 'indexes/zlib-1:1.3.json', hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(target.name, 'zlib-1%3A1.3.json')
            self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_corrupt_download_is_not_promoted_or_recorded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'original'
            source.write_bytes(b'truncated')
            collector = Collector(root / 'bundle')
            with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
                collector.fetch(source.as_uri(), 'source.tar', '0' * 64)
            self.assertFalse((root / 'bundle/source.tar').exists())
            self.assertEqual(collector.downloads, {})

    def test_external_output_path_is_rejected_before_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            collector = Collector(Path(temporary))
            with self.assertRaisesRegex(ValueError, 'escapes'):
                collector.fetch('https://example.invalid/source', '../outside.tar')

    def test_truncated_http_body_resumes_and_still_requires_the_full_checksum(self):
        content = b'actual source bytes' * 100
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                header = self.headers.get('Range')
                requests.append(header)
                offset = int(header.removeprefix('bytes=').removesuffix('-')) if header else 0
                self.send_response(206 if header else 200)
                self.send_header('Content-Length', str(len(content) - offset))
                if header:
                    self.send_header('Content-Range', f'bytes {offset}-{len(content)-1}/{len(content)}')
                self.end_headers()
                self.wfile.write(content[offset:] if header else content[:100])
                self.close_connection = True

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                collector = Collector(Path(temporary))
                path = collector.fetch(f'http://127.0.0.1:{server.server_port}/source', 'source.tar', hashlib.sha256(content).hexdigest())
                self.assertEqual(path.read_bytes(), content)
                self.assertEqual(requests, [None, 'bytes=100-'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
