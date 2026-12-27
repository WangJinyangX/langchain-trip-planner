"""Check the original Alpine build inputs used by every application context."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2] / 'deploy/docker'


class AlpineInputsTests(unittest.TestCase):
    def test_locked_build_materials(self):
        for name, files in {
            'busybox-backport': {'aports-busybox.tar.gz': 'APKBUILD_SHA256'},
            'curl-maintenance': {'APKBUILD': 'DOWNSTREAM_RECIPE_SHA256',
                                 'curl-8.24.0.tar.xz.asc': 'SIGNATURE_SHA256',
                                 'release-public-certificate.asc': 'PUBLIC_CERTIFICATE_SHA256'},
        }.items():
            folder = ROOT / name
            lock = dict(line.split('=', 1) for line in (folder / 'source.lock').read_text().splitlines())
            for file, key in files.items():
                with self.subTest(file=file):
                    self.assertEqual(hashlib.sha256((folder / file).read_bytes()).hexdigest(), lock[key])
        self.assertFalse((ROOT / 'curl-maintenance/official.APKBUILD').exists())
