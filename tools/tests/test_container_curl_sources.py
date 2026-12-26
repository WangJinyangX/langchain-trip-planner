"""Ordinary source/runtime identity contract for locally maintained Curl."""
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from tools.release import container_sources as sources


class CurlSourceTests(unittest.TestCase):
    def fixture(self, root, cli=True):
        source_root = root / 'project/deploy/images/curl-maintenance'
        source_root.mkdir(parents=True)
        source = root / 'official-curl.tar.xz'
        copying = b'fixture permissive license'
        with tarfile.open(source, 'w:xz') as archive:
            info = tarfile.TarInfo('curl-8.24.0/COPYING')
            info.size = len(copying)
            archive.addfile(info, io.BytesIO(copying))
        version = '8.24.0_p20261225-r0'
        fixed = {'APKBUILD': b'fixture recipe',
                 'curl-8.24.0.tar.xz.asc': b'fixture signature',
                 'release-public-certificate.asc': b'fixture public certificate'}
        lock = {'UPSTREAM_VERSION': '8.24.0', 'PACKAGE_VERSION': version,
                'UPSTREAM_BYTES': str(source.stat().st_size),
                'UPSTREAM_SHA256': sources.checksum(source),
                'UPSTREAM_SHA512': sources.checksum(source, 'sha512'),
                'LICENSE_SHA256': hashlib.sha256(copying).hexdigest()}
        for name, key in [('APKBUILD', 'DOWNSTREAM_RECIPE_SHA256'),
                          ('curl-8.24.0.tar.xz.asc', 'SIGNATURE_SHA256'),
                          ('release-public-certificate.asc', 'PUBLIC_CERTIFICATE_SHA256')]:
            lock[key] = hashlib.sha256(fixed[name]).hexdigest()
        fixed['source.lock'] = ''.join(f'{k}={v}\n' for k, v in lock.items()).encode()
        for name, raw in fixed.items():
            (source_root / name).write_bytes(raw)
        packages = [{'P': name, 'V': version, 'o': 'curl', 'A': 'x86_64', 'L': 'curl'}
                    for name in (('curl', 'libcurl') if cli else ('libcurl',))]
        lib = '/usr/lib/libcurl.so.4.8.0'
        targets = [lib] + (['/usr/bin/curl'] if cli else [])
        fixed['runtime-version.txt'] = (
            'upstream_version=8.24.0\npackage_version=' + version
            + '\ncurl_cli_installed=' + ('yes' if cli else 'no') + '\n').encode()
        fixed['runtime-sha256.txt'] = ''.join('a' * 64 + '  ' + name + '\n' for name in targets).encode()
        fixed['package-sha256.txt'] = ''.join('b' * 64 + '  ' + name + '-' + version + '.apk\n'
                                               for name in ('curl', 'libcurl')).encode()
        fixed['baseline-capabilities.txt'] = b'feature:SSL\nprotocol:https\n'
        fixed['runtime-capabilities.txt'] = b'feature:SSL\nfeature:HTTP2\nprotocol:https\n'
        def container(image, operation, path, *args):
            self.assertEqual(image, 'fixed-test-image')
            if operation == 'readlink':
                self.assertEqual((path, *args), ('-f', '/usr/lib/libcurl.so.4'))
                return (lib + '\n').encode()
            if operation == 'sha256sum':
                self.assertEqual((path, *args), ('-c', '/usr/local/share/tripplanner/curl-maintenance/runtime-sha256.txt'))
                return b'fixture verified'
            self.assertEqual(operation, 'cat')
            return fixed[Path(path).name]
        collector = sources.Collector(root / 'bundle')
        return source, lock, fixed, packages, container, collector

    def test_exact_library_and_optional_cli_provenance_preserves_license_and_source(self):
        for cli in (True, False):
            with self.subTest(cli=cli), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source, lock, fixed, packages, container, collector = self.fixture(root, cli)
                with patch.object(sources, 'ROOT', root / 'project'), \
                        patch.object(sources, 'docker', side_effect=container), \
                        patch.object(collector, 'fetch', return_value=source) as fetch:
                    self.assertEqual(sources.alpine_curl_provenance(collector, 'fixed-test-image', 'backend', packages),
                                     {'curl', 'libcurl'} if cli else {'libcurl'})
                fetch.assert_called_once_with('https://curl.se/download/curl-8.24.0.tar.xz',
                                              'alpine/distfiles/curl-8.24.0.tar.xz', lock['UPSTREAM_SHA256'], immutable=True)
                self.assertEqual((collector.root / 'licenses/native/alpine-curl-8.24.0/curl-8.24.0/COPYING').read_bytes(),
                                 b'fixture permissive license')
                self.assertFalse((collector.root / 'runtime-provenance/backend/curl/official.APKBUILD').exists())

    def test_package_identity_fail_closed_for_old_library_duplicate_or_wrong_metadata(self):
        version = '8.24.0_p20261225-r0'
        lock = {'PACKAGE_VERSION': version}
        row = {'P': 'libcurl', 'V': version, 'o': 'curl', 'A': 'x86_64', 'L': 'curl'}
        cases = ([],
                 [{**row, 'V': '8.23.0-r0'}],
                 [{**row, 'A': 'aarch64'}],
                 [{**row, 'o': 'unrelated'}],
                 [{**row, 'L': 'unreviewed'}],
                 [row, row],
                 [row, {**row, 'P': 'curl', 'V': '8.23.0-r0'}])
        self.assertEqual(sources.curl_package_rows([row], lock), {'libcurl': row})
        for case in cases:
            with self.subTest(case=len(case)), self.assertRaisesRegex(RuntimeError, 'runtime package identity'):
                sources.curl_package_rows(case, lock)

    def test_source_and_runtime_evidence_fail_closed(self):
        mutations = [
            ('APKBUILD', b'changed recipe', 'provenance differs'),
            ('release-public-certificate.asc', b'changed certificate', 'provenance differs'),
            ('runtime-version.txt', b'not the current candidate', 'version/CLI receipt'),
            ('runtime-capabilities.txt', b'feature:SSL\n', 'lost a baseline'),
            ('runtime-capabilities.txt', b'feature:SSL\nfeature:SSL\n', 'capability inventory'),
            ('runtime-sha256.txt', b'a'*64+b'  /unused\n', 'checksum targets'),
            ('package-sha256.txt', b'b'*64+b'  missing.apk\n', 'checksum targets'),
        ]
        for name, changed, message in mutations:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source, lock, fixed, packages, container, collector = self.fixture(root)
                fixed[name] = changed
                with patch.object(sources, 'ROOT', root / 'project'), \
                        patch.object(sources, 'docker', side_effect=container), \
                        patch.object(collector, 'fetch', return_value=source) as fetch:
                    with self.assertRaisesRegex(RuntimeError, message):
                        sources.alpine_curl_provenance(collector, 'fixed-test-image', 'backend', packages)
                    fetch.assert_not_called()

    def test_archive_identity_and_license_fail_closed(self):
        for key, message in (('UPSTREAM_SHA512', 'release identity'), ('LICENSE_SHA256', 'permission notice')):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source, lock, fixed, packages, container, collector = self.fixture(root)
                lock[key] = '0' * len(lock[key])
                fixed['source.lock'] = ''.join(f'{k}={v}\n' for k, v in lock.items()).encode()
                (root / 'project/deploy/images/curl-maintenance/source.lock').write_bytes(fixed['source.lock'])
                with patch.object(sources, 'ROOT', root / 'project'), \
                        patch.object(sources, 'docker', side_effect=container), \
                        patch.object(collector, 'fetch', return_value=source):
                    with self.assertRaisesRegex(RuntimeError, message):
                        sources.alpine_curl_provenance(collector, 'fixed-test-image', 'backend', packages)

    def test_historical_downstream_requires_actual_current_source_receipt_and_keeps_old_layers(self):
        project = Path(__file__).resolve().parents[2]
        lock_path = project / 'deploy/images/curl-maintenance/source.lock'
        lock = dict(line.split('=', 1) for line in lock_path.read_text().splitlines())
        for valid in (False, True):
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / 'fixture.tar'
                archive.write_bytes(b'fixture conventional layer archive')
                collector = sources.Collector(root / 'bundle')
                collector.root.mkdir()
                database = collector.root / 'apk.txt'
                database.write_text('P:libcurl\nV:8.23.0-r0\no:curl\nc:' + 'a' * 40 + '\nL:curl\nA:x86_64\n\n'
                                    'P:libcurl\nV:' + lock['PACKAGE_VERSION'] + '\no:curl\nL:curl\nA:x86_64\n')
                result = {'backend': {'databases': [{'path': 'apk.txt'}]}}
                if valid:
                    proof = collector.root / 'runtime-provenance/backend/curl/source.lock'
                    proof.parent.mkdir(parents=True)
                    proof.write_bytes(lock_path.read_bytes())
                with patch.object(sources, 'image_layer_databases', return_value=result), \
                        patch.object(sources, 'alpine_recipe_sources') as fetch:
                    if valid:
                        final = sources.historical_alpine_sources(collector, archive, {'backend': {'Config': {}}})
                        fetch.assert_called_once()
                        self.assertEqual(fetch.call_args.args[1:3], ('curl', 'a' * 40))
                        self.assertEqual(len(final['images']['backend']['packages']), 2)
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'verified current source provenance'):
                            sources.historical_alpine_sources(collector, archive, {'backend': {'Config': {}}})
                        fetch.assert_not_called()
