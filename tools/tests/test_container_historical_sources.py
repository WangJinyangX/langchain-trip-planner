"""Lower OCI layers retain distributable bytes after runtime removal/upgrade."""
import hashlib
import io
import json
import lzma
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from tools.release import container_sources as sources


def tar_bytes(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return output.getvalue()


class PostgresRuntimePackageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.collector = sources.Collector(self.root)
        self.recipe = self.root / 'postgres-source/recipe/Dockerfile'
        self.recipe.parent.mkdir(parents=True)
        self.recipe.write_bytes(b'RUN apk add --no-cache --virtual .postgresql-rundeps bash so:libx\n')
        self.proof = self.root / 'runtime-provenance/postgres'
        self.proof.mkdir(parents=True)
        meta = b'P:.postgresql-rundeps\nV:1\nD:bash so:libx'
        self.raw = meta + b'\n\nP:bash\nV:2\n\nP:libx\nV:3\np:so:libx=3\n\n'
        self.origin = {'layer_index': 4, 'diff_id': sources.POSTGRES_BASE_ORDERED_DIFFIDS[4],
                       'sha256': hashlib.sha256(self.raw).hexdigest()}
        # Bind a small fixture to its own reviewed recipe and package bytes.
        self.enterContext(patch.dict(sources.POSTGRES_REVIEWED_PUBLIC_OBJECTS, {
            'postgres-recipe/Dockerfile': (self.recipe.stat().st_size, sources.checksum(self.recipe))}))
        self.enterContext(patch.object(sources, 'POSTGRES_RUNDEPS_RECORD', hashlib.sha256(meta).hexdigest()))
        self.enterContext(patch.object(sources, 'POSTGRES_RUNDEPS_DATABASE', self.origin['sha256']))

    def test_postgres_recipe_and_unexpected_downstream_curl_both_block_collection(self):
        # Keep the reviewed Dockerfile and curl lock real. Substitute only the image inventory.
        self.enterContext(patch.object(sources, 'docker', return_value=b''))
        inventory = self.enterContext(patch.object(sources, 'apk_inventory', return_value=[]))
        self.enterContext(patch.object(sources, 'busybox_provenance', return_value=({}, {})))
        self.enterContext(patch.object(sources, 'alpine_openssl_provenance', return_value=set()))
        def collect():
            sources.alpine_sources(self.collector, 'fixture', 'postgres', profile=sources.PGVECTOR_PYTHON_PROFILE)

        directory = self.root / 'deploy/docker'
        directory.mkdir(parents=True)
        reviewed = sources.ROOT / 'deploy/docker/postgres.Dockerfile'
        (directory / reviewed.name).write_bytes(reviewed.read_bytes() + b'RUN apk add curl\n')
        with patch.object(sources, 'ROOT', self.root), self.assertRaisesRegex(RuntimeError, 'PostgreSQL source recipe changed'):
            collect()
        lock = (sources.ROOT / 'deploy/docker/curl-maintenance/source.lock').read_text()
        version = next(line.partition('=')[2] for line in lock.splitlines() if line.startswith('PACKAGE_VERSION='))
        for name in ('curl', 'libcurl'):
            inventory.return_value = [{'P': name, 'V': version}]
            with self.subTest(package=name), self.assertRaisesRegex(RuntimeError, 'Unexpected downstream curl'):
                collect()

    def test_retains_package_and_direct_and_virtual_providers_in_each_inventory(self):
        for label, database in [('4', self.origin), ('12', dict(self.origin, layer_index=12)), ('final', None)]:
            rows = sources.apk_inventory(self.collector, self.raw, 'postgres', database)
            self.assertEqual([p['P'] for p in rows], ['.postgresql-rundeps', 'bash', 'libx'])
            proof = json.loads((self.proof / f'rundeps-{label}.json').read_bytes())
            self.assertEqual(proof['providers'], {'bash': ['bash=2'], 'so:libx': ['libx=3']})
            self.assertEqual(proof['source_layer'], self.origin['diff_id'])

    def test_rejects_wrong_role_layer_record_provider_and_recipe(self):
        for role, raw, database, reason in [
            ('backend', self.raw, None, 'outside'),
            ('postgres', self.raw, dict(self.origin, layer_index=3), 'outside'),
            ('postgres', self.raw, dict(self.origin, diff_id='wrong'), 'source layer'),
            ('postgres', self.raw, dict(self.origin, sha256='wrong'), 'database changed'),
            ('postgres', self.raw.replace(b'V:1', b'V:2'), None, 'meta package'),
            ('postgres', self.raw.replace(b'p:so:libx', b'p:so:other'), None, 'so:libx'),
            ('postgres', self.raw.replace(b'P:bash', b'P:other'), None, 'bash'),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                sources.apk_inventory(self.collector, raw, role, database)
        self.recipe.write_bytes(self.recipe.read_bytes() + b'# changed')
        with self.assertRaisesRegex(RuntimeError, 'recipe'):
            sources.apk_inventory(self.collector, self.raw, 'postgres')
        self.assertEqual(list(self.proof.iterdir()), [])

    def test_historical_collection_requires_the_original_database(self):
        later = dict(self.origin, layer_index=10)
        with patch.object(sources, 'image_layer_databases', return_value={'postgres': {'databases': [later]}}):
            with self.assertRaisesRegex(RuntimeError, 'source layer'):
                sources.historical_alpine_sources(self.collector, self.root / 'unused', {'postgres': {}})


class HistoricalAlpineSourcesTests(unittest.TestCase):
    def make_archive(self, directory, *, corrupt_layer=False, wrong_image=False, debian=False):
        first = b'P:old-copyleft\nV:1-r0\no:original\nc:' + b'a' * 40 + b'\nL:GPL-3.0-or-later\n'
        final = b'P:current\nV:2-r0\no:current\nc:' + b'b' * 40 + b'\nL:MIT\n'
        database = 'lib/apk/db/installed'
        if debian:
            database = 'var/lib/dpkg/status'
            first = b'Package: library\nStatus: install ok installed\nVersion: 1:1.2-1+deb13u3\nSource: upstream (1:1.2-1+deb13u3)\n'
            final = b'Package: library\nStatus: install ok installed\nVersion: 1:1.2-1+deb13u4+trip2\nSource: upstream (1:1.2-1+deb13u4+trip2)\n'
        layers = [tar_bytes({database: first, 'usr/bin/removed': b'original executable'}),
                  tar_bytes({database: final, 'usr/bin/.wh.removed': b''})]
        identities = ['sha256:' + hashlib.sha256(layer).hexdigest() for layer in layers]
        image = {'Id': 'immutable-image', 'RootFS': {'Layers': identities}, 'Config': {'Env': []}}
        files = {f'{index}/layer.tar': layer for index, layer in enumerate(layers)}
        if corrupt_layer:
            files['0/layer.tar'] = tar_bytes({'lib/apk/db/installed': first.replace(b'old-copyleft', b'tampered')})
        config_ids = ['sha256:wrong'] if wrong_image else identities
        files['config.json'] = json.dumps({'rootfs': {'diff_ids': config_ids}, 'config': image['Config']}).encode()
        files['manifest.json'] = json.dumps([{'Config': 'config.json', 'Layers': ['0/layer.tar', '1/layer.tar'], 'RepoTags': []}]).encode()
        path = directory / 'image.tar.gz'
        path.write_bytes(tar_bytes(files))
        return path, image

    def test_collects_removed_original_package_and_binds_all_layer_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, image = self.make_archive(root)
            with patch.object(sources, 'alpine_recipe_sources', return_value={}) as collect:
                result = sources.historical_alpine_sources(sources.Collector(root / 'sources'), archive, {'backend': image})
            self.assertEqual({call.args[1:3] for call in collect.call_args_list}, {('original', 'a' * 40), ('current', 'b' * 40)})
            row = result['images']['backend']
            self.assertEqual(len(row['databases']), 2)
            self.assertEqual({p['P'] for p in row['packages']}, {'old-copyleft', 'current'})
            self.assertTrue((root / 'sources' / row['databases'][0]['path']).is_file())

    def test_wrong_candidate_or_corrupted_layer_reject_before_source_fetch(self):
        for option, message in (('wrong_image', 'actual image'), ('corrupt_layer', 'diff-ID')):
            with self.subTest(option=option), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive, image = self.make_archive(root, **{option: True})
                with patch.object(sources, 'alpine_recipe_sources') as collect:
                    with self.assertRaisesRegex(RuntimeError, message):
                        sources.historical_alpine_sources(sources.Collector(root / 'sources'), archive, {'backend': image})
                collect.assert_not_called()

    def test_docker_inspect_defaults_and_exact_config_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, image = self.make_archive(root, debian=True)
            image['Config'].update(AttachStdin=False, AttachStdout=False, AttachStderr=False,
                                   Domainname='', Entrypoint=None, Hostname='', Image='', OnBuild=None,
                                   OpenStdin=False, StdinOnce=False, Tty=False, Volumes=None)
            result = sources.historical_debian_packages(sources.Collector(root / 'history'), archive, image)
            self.assertEqual(len(result['databases']), 2)
            for key, value in [('Env', None), ('AttachStdin', 0), ('Tty', True), ('Unknown', None),
                               ('Entrypoint', []), ('Volumes', {}), ('Image', 'different')]:
                with self.subTest(key=key):
                    altered = dict(image, Config={**image['Config'], key: value})
                    with self.assertRaisesRegex(RuntimeError, 'actual image'):
                        sources.historical_debian_packages(sources.Collector(root / key), archive, altered)
            self.assertFalse(sources.archive_config_matches({'Tty': False}, {}))

    def test_debian_history_keeps_distinct_updates_epochs_and_downstream_patch_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, image = self.make_archive(root, debian=True)
            result = sources.historical_debian_packages(sources.Collector(root / 'sources'), archive, image)
            self.assertEqual({p['source_version'] for p in result['packages']},
                             {'1:1.2-1+deb13u3', '1:1.2-1+deb13u4+trip2'})
            self.assertEqual({p['source'] for p in result['packages']}, {'upstream'})
            self.assertEqual(len(result['databases']), 2)


class HistoricalDebianSourceDownloadTests(unittest.TestCase):
    def check_shared_archive(self, mismatched_checksum=False):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'upstream_1.0.orig.tar.gz'
            source.write_bytes(b'exact shared upstream source')
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            second = '0' * 64 if mismatched_checksum else digest
            index = root / 'Sources.xz'
            index.write_bytes(lzma.compress(('\n\n'.join(
                'Package: upstream\nVersion: ' + version + '\nDirectory: pool/main/u/upstream\n'
                'Checksums-Sha256:\n ' + value + ' ' + str(source.stat().st_size) + ' ' + source.name
                for version, value in [('1.0-1', digest), ('1.0-2', second)]) + '\n').encode()))
            collector = sources.Collector(root)
            fetches = []

            def fetch(url, relative, *args):
                fetches.append(relative)
                return index if relative.endswith('Sources.xz') else source

            with patch.object(sources, 'docker', return_value=b'library\t1.0-1\tupstream\t1.0-1\n'), \
                    patch.object(collector, 'fetch', side_effect=fetch):
                arguments = (collector, 'exact-image', 'debian', [('deb.debian.org', 'trixie')])
                additional = [{'package': 'library', 'version': '1.0-2', 'source': 'upstream', 'source_version': '1.0-2'}]
                if mismatched_checksum:
                    with self.assertRaisesRegex(RuntimeError, 'Conflicting source checksum'):
                        sources.apt_sources(*arguments, additional_packages=additional)
                else:
                    sources.apt_sources(*arguments, additional_packages=additional)
            self.assertEqual(fetches.count('debian/' + source.name), 1)

    def test_distinct_debian_revisions_share_one_writer_for_the_same_orig_archive(self):
        self.check_shared_archive()

    def test_shared_archive_conflicting_revision_checksum_is_rejected(self):
        self.check_shared_archive(mismatched_checksum=True)
