"""Collect sources and notices for the exact Linux/amd64 application images.

Uses distribution source indexes, installed package metadata and locked npm
archives. Missing identities or checksums stop collection before publication.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import gzip
from http.client import IncompleteRead
import io
import json
import lzma
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import tomllib
from urllib.parse import quote
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zipfile

# These PyPI releases have no sdist. Official release tags were resolved to
# immutable source commits on 2026-11-09; a different version requires review.
PYTHON_SOURCE_RELEASES = {
    ('flatbuffers', '25.12.19'): ('google/flatbuffers', 'v25.12.19', '7e163021e59cca4f8e1e35a7c828b5c6b7915953'),
    ('onnxruntime', '1.29.0'): ('microsoft/onnxruntime', 'v1.29.0', '2e2543fbe9fae542f921d47a72d21d5a4ef0b710'),
    ('ortools', '9.15.6755'): ('google/or-tools', 'v9.15', '551ad10d94835c99e5e1e684500d3db398c0e345'),
}

# Reviewed against the official Dockerfiles and signed nginx.org APK index.
# A new upstream package release needs a matching packaging/source review.
NGINX_RELEASES = {
    '1.30.6': {
        'version': '1.30.6', 'release': '1', 'njs': '1.0.2', 'acme': '0.4.1',
        'quickjs': '2025.09.13', 'quickjs_commit': 'fa628f8c523ecac8ce560c081411e91fcaba2d20',
        'pkg_oss_commit': '3e9e3b9f85308c0bb7b1cf849c87d1f7df98dfc3',
        'pkg_oss_sha512': 'c16280934a44f7358992d39bb1d876a58e978c58371b96fd212de3f58c7ba40c31a683c54ee46c85d0844ca18fd7addeafbb29a8e06a9d1e164a8628a4739eee',
        'docker_commit': 'd99174e2cecfc7e5db51c05aff54c2c9dee45803',
        'key_sha512': 'e09fa32f0a0eab2b879ccbbc4d0e4fb9751486eedda75e35fac65802cc9faa266425edf83e261137a2f4d16281ce2c1a5f4502930fe75154723da014214f0655',
    },
    '1.30.7': {
        'version': '1.30.7', 'release': '1', 'njs': '1.0.2', 'acme': '0.4.2',
        'quickjs': '2025.09.13', 'quickjs_commit': 'fa628f8c523ecac8ce560c081411e91fcaba2d20',
        'pkg_oss_commit': '57e124e48fcbce09568f9896dd28b7d571caaa79',
        'pkg_oss_sha512': 'ea7a8c2bac050f3def3dcab7c2c3078898288788c08ea48cc2009c001ff9ab45bf675cacbaed208f3234c8336421708ed3dec9d132ab6e27de9a74093237bb4e',
        'docker_commit': 'a2a986d19aac4a79a330e6e0b5171aae4e521926',
        'key_sha512': 'e09fa32f0a0eab2b879ccbbc4d0e4fb9751486eedda75e35fac65802cc9faa266425edf83e261137a2f4d16281ce2c1a5f4502930fe75154723da014214f0655',
    },
    '1.30.8': {
        'version': '1.30.8', 'release': '1', 'njs': '1.0.2', 'acme': '0.4.2',
        'quickjs': '2025.09.13', 'quickjs_commit': 'fa628f8c523ecac8ce560c081411e91fcaba2d20',
        'pkg_oss_commit': '75d67b27b6adcc57b87f6ef51a74881683aeddf5',
        'pkg_oss_sha512': '029fd2bc1c27492fe6b095f346358692dca4fafd49c82269958ef8383a985d6b0383e5acd8af5603900d037e6f7fe569de15581873e50cc711b1f600259dfd9d',
        'docker_commit': 'd6e8ee84e5fa87b7279a3a25b0b6de7d55c24f3e',
        'key_sha512': 'e09fa32f0a0eab2b879ccbbc4d0e4fb9751486eedda75e35fac65802cc9faa266425edf83e261137a2f4d16281ce2c1a5f4502930fe75154723da014214f0655',
    },
    '1.30.9': {
        'version': '1.30.9', 'release': '1', 'njs': '1.0.2', 'acme': '0.4.2',
        'quickjs': '2025.09.13', 'quickjs_commit': 'fa628f8c523ecac8ce560c081411e91fcaba2d20',
        'pkg_oss_commit': 'c84a4c9f782dfca525f8129d339ebe3a0be8a39d',
        'pkg_oss_sha512': '6f7cdf1c4f29b7a13fd3c0a75d74bd65431fb594256a21a04044145cd18e52d08d1a244fd8b3d7120b38c7a82145847ed9a0f9355af71962fe7f1d88a6658646',
        'docker_commit': '0f97ccfcfb9b2c1947583e741d33ee2535953ffa',
        'key_sha512': 'e09fa32f0a0eab2b879ccbbc4d0e4fb9751486eedda75e35fac65802cc9faa266425edf83e261137a2f4d16281ce2c1a5f4502930fe75154723da014214f0655',
    },
}
NGINX_PACKAGES = {'nginx', 'nginx-module-acme', 'nginx-module-geoip',
                  'nginx-module-image-filter', 'nginx-module-njs', 'nginx-module-xslt'}

# Explicit distribution profiles. Never infer a migration from missing packages.
LEGACY_PYTHON_PROFILE = 'legacy-chroma-v1'
PGVECTOR_PYTHON_PROFILE = 'pgvector-agent-v1'
PGVECTOR_LOCK_SHA256 = '407143ceb905e2cdb80a530741d300e79d3235e174e5a08ef55831a9cae1e975'
PGVECTOR_LOCK_INACTIVE_LINUX = {'colorama', 'httpx2-jsfetch', 'pywin32', 'tzdata'}
PGVECTOR_BOOTSTRAP = {'pip': '26.2.2', 'setuptools': '84.2.1'}
PGVECTOR_PYTHON_SOURCE = {
    'psycopg': ('3.3.10', 'psycopg-3.3.10.tar.gz',
                '29583a16c32c3472839df753e4297ce1b02511b3b0204d7f8e90c53de6a1d972',
                'e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118'),
    'pgvector': ('0.5.1', 'pgvector-0.5.1.tar.gz',
                 '94998a54b801b1075d623b8fa677fcb8210a7977b88f8e2203ab115c155af2e4',
                 '8a631592536e9967bae49aaa121c1312c1571eab9544ab288ff96b08c21d5893'),
}
PGVECTOR_EXTENSION = {
    'version': '1.0.0',
    'commit': '5ffa949c3f286ec8fe3b37ec4c17dd24d2522afc',
    'sha256': 'da29e434fa3eca443878bd6f7995b1ed9479130185a83d5e8dd7214e940dc247',
    'license_sha256': '6bba9ebeb73e27477463b05e5ef1bf303bccbddb3db9bbc95905d351604d6a87',
    'bytes': 148947,
}
LIBPQ_DEBIAN_VERSION = '17.12-0+deb13u1'
LIBPQ_BINARY_VERSION = LIBPQ_DEBIAN_VERSION + '+trip1'
LIBPQ_DEBIAN_NOTICE_SHA256 = 'afcc052a946b4117667527211b4ca303f07044f5585222f4c8f577e0764b2123'

POSTGRES_REVIEWED_PUBLIC_OBJECTS = {'actual-base-small-layers/layer-2.tar.gz': (901100,
                                             '329a9259bb1903d3224c730e87dbbb6963f5980d2021a5b243fb7dde4203cd5c'),
 'actual-base-small-layers/layer-7.tar.gz': (6105,
                                             '347a7fa9ed7231add53985b20f81720093f18aa9729130a418b96c22682d40de'),
 'gosu-amd64.asc': (566, 'cc08c8b99953396c88ea15955b489d378ad28da511c69ec0deccf137679ef827'),
 'gosu-dependency-sources/github.com-moby-sys-user-v0.4.1/LICENSE': (11358,
                                                                     'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'),
 'gosu-dependency-sources/github.com-moby-sys-user-v0.4.1/source.info': (205,
                                                                         'fba02d3057df0ed2f80e3133e50e957c17465e287653245af3deb523ca1046dd'),
 'gosu-dependency-sources/github.com-moby-sys-user-v0.4.1/source.mod': (266,
                                                                        'b32137c4588ee86da690b1cbdd5d6d086fb2254625893b6cb590fb2c02672cb6'),
 'gosu-dependency-sources/github.com-moby-sys-user-v0.4.1/source.zip': (22548,
                                                                        'acfdb68bda18ee112adacf55e0b20752a1f5633c55fb020f2a10a9b2eeaec46a'),
 'gosu-dependency-sources/golang.org-x-sys-v0.1.0/LICENSE': (1479,
                                                             '2d36597f7117c38b006835ae7f537487207d8ec407aa9d9980794b2030cbc067'),
 'gosu-dependency-sources/golang.org-x-sys-v0.1.0/PATENTS': (1303,
                                                             '96f408bfae65bf137fc2525d3ecb030271c50c1e90799f87abf8846d8dd505cc'),
 'gosu-dependency-sources/golang.org-x-sys-v0.1.0/source.info': (188,
                                                                 '9e1b3869f6fd67d974f364d46713ecc2fd8ced9fbf260ed745a83b0f21b28e8d'),
 'gosu-dependency-sources/golang.org-x-sys-v0.1.0/source.mod': (33,
                                                                'f033333096fe198f3151deed93f2deba74e50bbfe7739134045bc3b7ce4a5024'),
 'gosu-dependency-sources/golang.org-x-sys-v0.1.0/source.zip': (1861264,
                                                                'e7cbe58ed3745ba63d482fe82603119bd635f9a5dd914ed95a4c1826fdcf54a7'),
 'gosu-metadata/LICENSE': (11358, 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'),
 'gosu-metadata/go.mod': (110, '216dbdc31af7371e368b90a85837c6dcf8aa7139cb449ecceaa0526d91900c3a'),
 'gosu-metadata/go.sum': (318, '3f4d244f09dc5009ad68d99b2d99815f48fddf693fad8e734bbe820b315f43e7'),
 'gosu-release-public-key.asc': (34494, '1c4c20f7b2a036e7d1bd9a153342662896041d71b5c89e66fa47cef15e196a6b'),
 'gosu-source.tar.gz': (18160, '2b70da8a5480fafedc16bb1fc91b572f064d03df736cbd91a616af2f1b66ab51'),
 'gosu-sumdb-evidence/golang-x-sys.lookup': (3613,
                                             '1646212d651d6547917f9a2c4a227c9fdec39956f10330e389eb56a860967ec2'),
 'gosu-sumdb-evidence/moby-user.lookup': (3629,
                                          'b735c59e9c6725def56d10c33a726231a3c6eb071018a66ae701faf7512cdb43'),
 'gosu-sumdb-evidence/sumdb-go.sum': (318, '3f4d244f09dc5009ad68d99b2d99815f48fddf693fad8e734bbe820b315f43e7'),
 'large-official-sources/go-original-notices/LICENSE': (1453,
                                                        '911f8f5782931320f5b8d1160a76365b83aea6447ee6c04fa6d5591467db9dad'),
 'large-official-sources/go-original-notices/PATENTS': (1303,
                                                        '96f408bfae65bf137fc2525d3ecb030271c50c1e90799f87abf8846d8dd505cc'),
 'large-official-sources/go1.24.6.src.tar.gz': (30794139,
                                                'e1cb5582aab588668bc04c07de18688070f6b8c9b2aaf361f821e19bd47cfdbd'),
 'large-official-sources/postgresql-17.12-original-notices/COPYRIGHT': (1198,
                                                                        '3d6af92ff8a4c2cdf69afb1cf44edea727922f5cd0cf8b5f72b11cdecac8fdfd'),
 'large-official-sources/postgresql-17.12.tar.bz2': (22292547,
                                                     '9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55'),
 'official-gosu-release-metadata.json': (33844,
                                         '38b71398cac08e629a9e469a2c2409316d4a8ec888146b343ad3ade5a801cff4'),
 'official-gosu-tag-1.20.json': (323, '5b582f6df15a73d08c26ae759e58e0cef268d6583c4690730c561573357c5616'),
 'official-pg-amd64-attestation-manifest.json': (840,
                                                 'a0619c77b66a4d59c6d5862e783f8314bedde2ac572899ceecc418f29ea2e9d8'),
 'official-pg-amd64-config.json': (8519, 'fa7e2700e906190f900a3c9d47e87f9032cfa38b60d9ac25129a357f85c2da8c'),
 'official-pg-amd64-manifest.json': (2678, 'e80acae3f1109e8e4533618b594918936f2858c63afc7204c4773148a673add8'),
 'official-pg-amd64-provenance.json': (39833, 'fc266ea8b801753643e1d537668cb21cc9777c28e848ec6e199b5fced7777a27'),
 'official-pg-index.json': (10301, '526f86d93c6ea08fd3f1fe5605650cacc781b2c6013169a0ad8f42c7d3d84f32'),
 'official-pg-recipe-dir.json': (3289, 'b13c77b3d7f0b9ebadd514aff10f70e2d78c7d27fc0e5d8d09eb5d8e17edbd26'),
 'postgres-recipe/Dockerfile': (8258, 'fcf7fb7774524f66153592e1073f32a35aa3649edfefb94e5afb939739951ce1'),
 'postgres-recipe/LICENSE': (1084, '87ffd2c45e3f90cfa3407b5c40ef8333e87c3e875e4895f8b64df758198deafc'),
 'postgres-recipe/docker-ensure-initdb.sh': (2317,
                                             '922ade6b23a312e65023349b36e873752b15ff38ae4c0ae461d74451e104f312'),
 'postgres-recipe/docker-entrypoint.sh': (14565,
                                          '48647812e68165e2943abe82a1a7cb8364d6e9f8b6b6aefc179868b66a327c46'),
 'postgresql-17.12.tar.bz2.sha256': (91, 'f3b9c9e83351ac8f1208d0cc7f05352f864dac3d29e082ca4555dae0395f6145')}
POSTGRES_REVIEWED_PUBLIC_OBJECTS['actual-gosu-original-base-buildinfo-sanitized.json'] = (583, 'd943582a612ea546e36f7673c858294b3527f7060f2ea01737756f2e81a5c792')
POSTGRES_BASE_INDEX = 'sha256:526f86d93c6ea08fd3f1fe5605650cacc781b2c6013169a0ad8f42c7d3d84f32'
POSTGRES_BASE_AMD64 = 'sha256:e80acae3f1109e8e4533618b594918936f2858c63afc7204c4773148a673add8'
POSTGRES_BASE_CONFIG = 'sha256:fa7e2700e906190f900a3c9d47e87f9032cfa38b60d9ac25129a357f85c2da8c'
POSTGRES_BASE_ORDERED_DIFFIDS = ['sha256:75f1d9657d880da5f75298e8f40e9928bb6e260c50d26f97af196845307e3064',
 'sha256:49e89b68f3e96515abbb5a0c6f9dfb7d07d460aeb66332f49cd055981843bf5e',
 'sha256:3ff9db87daca41e8e9e348632ab512bdf2b4cba49db6e1d36b056d4fd58c2757',
 'sha256:286cd51193e58cdf34c624d3406595111589ed58083805cda02b0116c274e10b',
 'sha256:32c03b3f67c306c869729cbcc4a787b6813d1402fce00c4ff41d52c614d58158',
 'sha256:b36c870d5b584f85abeebd9d24ca834a7665f58028ab87d619923a525e37e319',
 'sha256:8100beda58affcb5d8e978e651db12ec5b17af5b0077811baf644d25220bdf65',
 'sha256:1cd791314a258a328da9e9772be0bed9a32a55216a42bd3683ba681477d08aaf',
 'sha256:15d547b5af36b5ef53d2888da9e2a37a4dbf08f96e50819317ce2c68d09b95ae']
POSTGRES_RECIPE_REVISION = 'ac9627dcf544a8454f212a12ddeebfcdc0803d3e'
POSTGRES_RECIPE_SOURCE = 'https://github.com/docker-library/postgres.git#' + POSTGRES_RECIPE_REVISION + ':17/alpine3.24'
POSTGRES_SERVER_SHA256 = '9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55'
GOSU_SOURCE_REVISION = '29b939aa5bd4dc588af765b8248f6e39150d2565'
GOSU_ORIGINAL_BINARY_SHA256 = 'b1892636c281590f34bc63c1118f058cd9de66c4ea463772e3909672d8b302ac'
GOSU_ORIGINAL_TOOLCHAIN = 'go1.24.6'
GOSU_ORIGINAL_MODULES = [
    ['github.com/moby/sys/user', 'v0.4.1', 'h1:RgjRlaDKi/Xmyrz4t8lyzXT6v2ooFeO/7xtchmhVWE0='],
    ['golang.org/x/sys', 'v0.1.0', 'h1:kunALQeHf1/185U1i0GOB/fy1IPRDDpuoOOqRReG57U=']]
GOSU_REBUILT_MODULES = [
    GOSU_ORIGINAL_MODULES[0],
    ['golang.org/x/sys', 'v0.50.0', 'h1:dkKZEFTEKaLr1sjhs0WiKqoi8Jj5nHbS3Njmx1UoMJs=']]
GOSU_SYS_SOURCES = {
    'zip': 'b115e8a144a7c9d1df3ffb8af20b283e162844b5b624a97ee342955cca69b9e6',
    'mod': '9522f4c9806d1c26586ea80fa56292929bd295865e71981927f52996c6b1c831',
    'info': '66d20b66b4e79360b772477ae1dcf4de59404583e01052192f7400facd03c05d',
}
GOSU_ORIGINAL_TOOLCHAIN_SHA256 = 'e1cb5582aab588668bc04c07de18688070f6b8c9b2aaf361f821e19bd47cfdbd'
GOSU_KEY_FINGERPRINT = 'B42F6819007F00F88E364FD4036A9C25BF357DD4'
# Immutable public upstream source identities only. They do not claim that
# either version is the actual newly built final Go runtime. Final candidate,
# approval and the independently accepted signature digest are supplied
# externally at seal time. The public receipt is a reproducible input only.
GOSU_GO_UPSTREAM_SOURCE_PINS = {
    'go1.24.6': ('https://go.dev/dl/go1.24.6.src.tar.gz', 30794139,
                  'e1cb5582aab588668bc04c07de18688070f6b8c9b2aaf361f821e19bd47cfdbd'),
    'go1.27.4': ('https://go.dev/dl/go1.27.4.src.tar.gz', 35153471,
                  '73cfb8571aec0c01177687db87163d46aa20e9779672772891aa17654d9a6099'),
    'go1.27.5': ('https://go.dev/dl/go1.27.5.src.tar.gz', 35216288,
                  '72b8bac669666b1a72706f0703babf8936f316183afd4cdc479adb2a59b34779'),
}
FINAL_SOURCE_DOSSIER_SCHEMA = 'tripplanner-final-source-dossier-v1'
CURRENT_SOURCE_ROLES = ('agent', 'backend', 'frontend', 'postgres')
PGVECTOR_REVIEWED_BUILDER = {
    'run_id': 51825485308, 'job_id': 160221978245,
    'receipt_sha256': 'b5399be3b4e3689d9e04fc433391de394bc022b83e37532fe813f1c862b95671',
    'extension_sha256': 'f0d1e82d5c807308f747e667da9ce6b91aa834f654b8ced08fd13f9a59f70ffd',
    'control_sha256': 'a62a3e5f3067f2bb5cc0c2b9fde03ccc9c5675ed22c1b1d9e4b79a9d7ffb0371',
    'license_sha256': '6bba9ebeb73e27477463b05e5ef1bf303bccbddb3db9bbc95905d351604d6a87',
    'llvm21_bitcode_index_sha256': '4a4b311a3023df34cc74c051095ba6962239fac16457b5fa86ba4dbc4800027a',
    'builder_only': True, 'actual_pg_tests_run': 0,
}



def source_profile(profile):
    if profile not in {LEGACY_PYTHON_PROFILE, PGVECTOR_PYTHON_PROFILE}:
        raise RuntimeError('Unknown reviewed source profile')
    return profile


def pgvector_lock_inventory(raw):
    """Exact reviewed lock, Linux/amd64 CPython 3.13.18 only.

    The SHA pins the marker expressions as well as the pins. The four
    inactive names correspond to independently evaluated platform markers,
    not a general exclusion list.
    """
    if hashlib.sha256(raw).hexdigest() != PGVECTOR_LOCK_SHA256:
        raise RuntimeError('Agent Python lock is not the reviewed pgvector lock')
    versions = {}
    for line in raw.decode('utf-8').splitlines():
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)==([^ ;]+)(?: ; .+)?', line)
        if not match:
            raise RuntimeError('Unexpected reviewed lock row')
        name = re.sub(r'[-_.]+', '-', match[1]).lower()
        if name in versions:
            raise RuntimeError('Duplicate reviewed lock distribution')
        versions[name] = match[2]
    if len(versions) != 91 or not PGVECTOR_LOCK_INACTIVE_LINUX <= versions.keys():
        raise RuntimeError('Unexpected reviewed lock inventory')
    active = {name: version for name, version in versions.items()
              if name not in PGVECTOR_LOCK_INACTIVE_LINUX}
    if len(active) != 87 or active.keys() & PGVECTOR_BOOTSTRAP.keys():
        raise RuntimeError('Unexpected active lock or bootstrap overlap')
    return active | PGVECTOR_BOOTSTRAP


def installed_python_inventory(packages):
    versions = {}
    for row in packages:
        name, version = row['name'], row['version']
        if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', name)
                or not isinstance(version, str) or not version):
            raise RuntimeError('Malformed installed distribution identity')
        name = re.sub(r'[-_.]+', '-', name).lower()
        if name in versions:
            raise RuntimeError('Duplicate installed distribution identity')
        versions[name] = version
    return versions


def validate_pgvector_python_inventory(raw, packages, platform_identity):
    if platform_identity != {'system': 'Linux', 'machine': 'x86_64',
                             'implementation': 'CPython', 'version': '3.13.18'}:
        raise RuntimeError('Python runtime is not the reviewed Linux/amd64 identity')
    actual = installed_python_inventory(packages)
    if actual != pgvector_lock_inventory(raw):
        raise RuntimeError('Actual installed Python closure differs from the reviewed lock and bootstrap')
    return dict(sorted(actual.items()))


def validate_libpq_identity(package_fields, runtime):
    expected = ['libpq5:amd64', LIBPQ_BINARY_VERSION, 'postgresql-17',
                LIBPQ_DEBIAN_VERSION, 'amd64']
    if package_fields != expected or runtime != {
            'implementation': 'python', 'libpq_version': 170012,
            'psycopg': '3.3.10', 'pgvector': '0.5.1'}:
        raise RuntimeError('Actual pure psycopg/system libpq identity differs from the reviewed native package')


def pgvector_python_scope(collector, image, packages):
    raw = docker(image, 'cat', '/app/requirements-lock.txt')
    if raw != (ROOT / 'backend/requirements-lock.txt').read_bytes():
        raise RuntimeError('Installed lock differs from the reviewed source checkout')
    platform_identity = json.loads(docker(image, 'python', '-c',
        "import json,platform; print(json.dumps(dict(system=platform.system(),"
        "machine=platform.machine(),implementation=platform.python_implementation(),"
        "version=platform.python_version())))"))
    actual = validate_pgvector_python_inventory(raw, packages, platform_identity)
    info = json.loads(run('docker', 'image', 'inspect', image))[0]
    if info['Id'] != image or not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise RuntimeError('Agent source collection requires the inspected immutable image ID')
    layers = info['RootFS']['Layers']
    if not layers or any(not re.fullmatch(r'sha256:[a-f0-9]{64}', layer) for layer in layers):
        raise RuntimeError('Agent image ordered layer identity is incomplete')
    fields = docker(image, 'dpkg-query', '-W',
                    '-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\t${Architecture}',
                    'libpq5').decode('ascii').split('\t')
    runtime = json.loads(docker(image, 'python', '-c',
        "import json,importlib.metadata as m; from psycopg import pq; "
        "print(json.dumps(dict(implementation=pq.__impl__,libpq_version=pq.version(),"
        "psycopg=m.version('psycopg'),pgvector=m.version('pgvector'))))"))
    validate_libpq_identity(fields, runtime)
    notice_program = '''
import hashlib, importlib.metadata as m, json
result = {}
for name in ('psycopg', 'pgvector'):
    distribution = m.distribution(name)
    names = [item for item in distribution.files or []
             if str(item).endswith('.dist-info/licenses/LICENSE.txt')]
    if len(names) != 1:
        raise RuntimeError('Expected one original installed driver license')
    result[name] = hashlib.sha256(distribution.locate_file(names[0]).read_bytes()).hexdigest()
print(json.dumps(result))
'''
    installed_notices = json.loads(docker(image, 'python', '-c', notice_program))
    if installed_notices != {name: row[3] for name, row in PGVECTOR_PYTHON_SOURCE.items()}:
        raise RuntimeError('Actual installed Python driver original license bytes differ')
    notice = docker(image, 'cat', '/usr/share/doc/libpq5/copyright')
    if hashlib.sha256(notice).hexdigest() != LIBPQ_DEBIAN_NOTICE_SHA256:
        raise RuntimeError('Installed libpq Debian notice differs')
    upstream = docker(image, 'cat', '/usr/local/share/tripplanner/libpq/COPYRIGHT')
    if (len(upstream), hashlib.sha256(upstream).hexdigest()) != POSTGRES_REVIEWED_PUBLIC_OBJECTS[
            'large-official-sources/postgresql-17.12-original-notices/COPYRIGHT']:
        raise RuntimeError('Installed libpq PostgreSQL notice differs')
    destination = collector.root / 'runtime-provenance/agent/postgres-python'
    destination.mkdir(parents=True, exist_ok=True)
    (destination / 'libpq-original-copyright.txt').write_bytes(notice)
    (destination / 'postgresql-COPYRIGHT').write_bytes(upstream)
    scope = {'profile': PGVECTOR_PYTHON_PROFILE, 'lock_sha256': PGVECTOR_LOCK_SHA256,
             'platform': platform_identity, 'image_id': image, 'ordered_layers': layers,
             'installed_distributions': actual, 'libpq_package': fields, 'driver': runtime,
             'installed_driver_notice_sha256': installed_notices,
             'libpq_original_copyright_sha256': hashlib.sha256(notice).hexdigest()}
    (destination / 'collection.json').write_text(json.dumps(scope, indent=2) + '\n', encoding='utf-8')
    return scope


def verify_python_source_profile(source, raw=None):
    """Verify saved source identity against the exact lock, not absence alone."""
    profile = source_profile(source.get('profile', LEGACY_PYTHON_PROFILE))
    if profile == LEGACY_PYTHON_PROFILE:
        if 'scope' in source.get('python', {}):
            raise RuntimeError('Historical manifest cannot claim a pgvector scope')
        return profile
    if raw is None:
        raise RuntimeError('The exact pgvector source lock is required')
    scope = source['python']['scope']
    images = source['images']
    if (scope['profile'] != profile or scope['lock_sha256'] != PGVECTOR_LOCK_SHA256
            or scope['image_id'] != images['agent']['id']
            or scope['ordered_layers'] != images['agent']['layers']):
        raise RuntimeError('Python scope is not bound to the exact collected Agent image')
    actual = validate_pgvector_python_inventory(raw, source['python']['packages'], scope['platform'])
    if actual != scope['installed_distributions']:
        raise RuntimeError('Collected Python inventory does not match its source scope')
    validate_libpq_identity(scope['libpq_package'], scope['driver'])
    if scope['installed_driver_notice_sha256'] != {name: row[3] for name, row in PGVECTOR_PYTHON_SOURCE.items()}:
        raise RuntimeError('Missing exact installed Python driver notice identities')
    if scope['libpq_original_copyright_sha256'] != LIBPQ_DEBIAN_NOTICE_SHA256:
        raise RuntimeError('Missing system libpq original copyright identity')
    for name, (version, filename, digest, notice_sha) in PGVECTOR_PYTHON_SOURCE.items():
        if source['downloads'].get('python/' + filename, {}).get('sha256') != digest:
            raise RuntimeError('Missing exact Python corresponding source: ' + name)
        material = f'licenses/python/{name}-{version}/UPSTREAM-LICENSE.txt'
        if source.get('materials', {}).get(material) != notice_sha:
            raise RuntimeError('Missing exact original Python source license: ' + name)
    return profile


def require_pgvector_python_source(row, source):
    name = re.sub(r'[-_.]+', '-', row['name']).lower()
    if name not in PGVECTOR_PYTHON_SOURCE:
        return
    version, filename, digest, _ = PGVECTOR_PYTHON_SOURCE[name]
    if (row['version'] != version or not source or source['filename'] != filename
            or source['digests']['sha256'] != digest):
        raise RuntimeError('New Python driver source identity differs from official release')


def copy_pgvector_python_source_notice(collector, row, path, source):
    name = re.sub(r'[-_.]+', '-', row['name']).lower()
    if name not in PGVECTOR_PYTHON_SOURCE:
        return
    version, filename, digest, notice_sha = PGVECTOR_PYTHON_SOURCE[name]
    if (row['version'] != version or source['filename'] != filename
            or source['digests']['sha256'] != digest or checksum(path) != digest):
        raise RuntimeError('New Python driver source identity differs from official release')
    with tarfile.open(path) as archive:
        member = archive.getmember(f'{name}-{version}/LICENSE.txt')
        if not member.isfile():
            raise RuntimeError('Expected original Python driver license file')
        notice = archive.extractfile(member).read()
    if hashlib.sha256(notice).hexdigest() != notice_sha:
        raise RuntimeError('Original Python driver source notice differs')
    destination = collector.root / 'licenses/python' / f'{name}-{version}' / 'UPSTREAM-LICENSE.txt'
    destination.write_bytes(notice)


ROOT = Path(__file__).resolve().parents[2]
PROJECT_SOURCE_PATHS = (
    '.gitattributes', 'AGENTS.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'docs/licenses', 'backend/security/native-backports',
    'backend/security/glibc-hardening', 'backend/security/cpython-backports', 'backend/security/sqlite-backport',
    'backend/security/pam-backport', 'backend/security/dash-backport', 'backend/security/openssl-backport',
    'deploy/docker/busybox-backport', 'deploy/docker/openssl-backport', 'deploy/docker/curl-maintenance',
    'backend/Dockerfile', 'business-backend/Dockerfile', 'frontend/Dockerfile',
    'tools/release/container_sources.py', 'tools/release/container_license_supplements.py',
    'tools/release/container_release.py', 'tools/release/container-wheel-sources.json',
    'tools/release/container-java-dependencies.json',
)


def run(*args):
    return subprocess.check_output(args)


def docker(image, *args):
    return run('docker', 'run', '--rm', '--network', 'none', '--entrypoint', args[0], image, *args[1:])


def paragraphs(text):
    for block in text.strip().split('\n\n'):
        fields, key = {}, None
        for line in block.splitlines():
            if line.startswith(' '):
                fields[key] += '\n' + line.strip()
            elif ':' in line:
                key, value = line.split(':', 1)
                fields[key] = value.strip()
        yield fields


def checksum(path, algorithm='sha256'):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


class Collector:
    def __init__(self, root):
        self.root = root
        self.downloads = {}

    def fetch(self, url, relative, expected=None, algorithm='sha256', *, immutable=False):
        relative = relative.replace(':', '%3A')
        path = self.root / relative
        resolved, bundle = path.resolve(), self.root.resolve()
        if not resolved.is_relative_to(bundle):
            raise ValueError(f'Source output path escapes the bundle: {relative} ({resolved}; root={bundle})')
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            print('Downloading ' + relative, flush=True)
            temporary = path.with_name(path.name + '.part')
            # Observed truncated HTTPS bodies must not become cached sources.
            # Resume checksum-bound sources or pinned Git archives. A complete
            # gzip stream is required for the latter before promotion.
            deadline = time.monotonic() + 600
            for attempt in range(12):
                try:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Source transfer exceeded ten minutes')
                    offset = temporary.stat().st_size if (expected or immutable) and temporary.exists() else 0
                    headers = {'User-Agent': 'trip-container-sources'}
                    if offset:
                        headers['Range'] = f'bytes={offset}-'
                    with urlopen(Request(url, headers=headers), timeout=min(120, deadline-time.monotonic())) as response:
                        if response.status == 206:
                            content_range = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                            if not content_range or int(content_range[1]) != offset:
                                raise RuntimeError('Source range does not match the requested offset')
                        else:
                            offset = 0
                        length = response.headers.get('Content-Length')
                        with temporary.open('ab' if offset else 'wb') as output:
                            while chunk := response.read(64 * 1024):
                                output.write(chunk)
                                if time.monotonic() >= deadline:
                                    raise TimeoutError('Source transfer exceeded ten minutes')
                        if length and temporary.stat().st_size != offset + int(length):
                            raise IncompleteRead(b'', offset + int(length) - temporary.stat().st_size)
                    if not expected and relative.endswith(('.tar.gz', '.tgz')):
                        with gzip.open(temporary) as archive:
                            while archive.read(1024 * 1024):
                                pass
                    break
                except HTTPError as error:
                    raise RuntimeError(f'Source HTTP {error.code}: {url}') from error
                except (IncompleteRead, EOFError, URLError, TimeoutError, ConnectionError):
                    if attempt == 11 or time.monotonic() >= deadline:
                        raise
                    print('Retrying truncated/failed transport: ' + relative, flush=True)
            if expected and checksum(temporary, algorithm) != expected:
                raise RuntimeError('Source checksum mismatch: ' + relative)
            temporary.replace(path)
        if expected and checksum(path, algorithm) != expected:
            raise RuntimeError('Source checksum mismatch: ' + relative)
        if not expected and relative.endswith(('.tar.gz', '.tgz')):
            with gzip.open(path) as archive:
                while archive.read(1024 * 1024):
                    pass
        self.downloads[relative] = {'url': url, 'sha256': checksum(path), 'bytes': path.stat().st_size,
                                    'upstream_checksum': expected, 'algorithm': algorithm if expected else None, 'immutable_reference': immutable}
        return path

    def json(self, url, relative):
        return json.loads(self.fetch(url, relative).read_bytes())


def apt_sources(collector, image, distribution, suites, *, additional_packages=()):
    installed = docker(image, 'dpkg-query', '-W', '-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n').decode()
    packages = [dict(zip(('package', 'version', 'source', 'source_version'), row.split('\t'))) for row in installed.splitlines()]
    needed = {(p['source'], re.sub(r'\+trip\d+$', '', p['source_version']))
              for p in [*packages, *additional_packages]}
    found = {}
    for host, suite in suites:
        archive = 'debian-security' if host == 'security.debian.org' else distribution
        url = f'https://{host}/{archive}/dists/{suite}/main/source/Sources.xz'
        path = collector.fetch(url, f'indexes/{distribution}-{suite}-Sources.xz')
        for entry in paragraphs(lzma.decompress(path.read_bytes()).decode()):
            identity = entry.get('Package'), entry.get('Version')
            if identity in needed:
                found[identity] = host, entry
    tasks = []
    for identity, (host, entry) in found.items():
        archive = 'debian-security' if host == 'security.debian.org' else distribution
        for row in entry['Checksums-Sha256'].splitlines():
            if row.strip():
                digest, _, filename = row.split()
                tasks.append((f'https://{host}/{archive}/{entry["Directory"]}/{filename}', f'{distribution}/{filename}', digest))
    for name, version in sorted(needed - found.keys()):
        if distribution == 'ubuntu':
            url = 'https://api.launchpad.net/1.0/ubuntu/+archive/primary?ws.op=getPublishedSources&exact_match=true'
            records = collector.json(url + f'&source_name={quote(name)}&version={quote(version)}', f'indexes/ubuntu-{name}.json')
            publication = next(r for r in records['entries'] if r['source_package_version'] == version)
            urls = collector.json(publication['self_link'] + '?ws.op=sourceFileUrls', f'indexes/ubuntu-{name}-files.json')
            dsc_url = next(u for u in urls if u.endswith('.dsc'))
            dsc = collector.fetch(dsc_url, 'ubuntu/' + dsc_url.rsplit('/', 1)[1]).read_text()
            sums = re.search(r'Checksums-Sha256:\n((?: .+\n)+)', dsc).group(1)
            for row in sums.splitlines():
                digest, _, filename = row.split()
                tasks.append((next(u for u in urls if u.endswith('/' + filename)), 'ubuntu/' + filename, digest))
        else:
            records = collector.json(f'https://snapshot.debian.org/mr/package/{quote(name)}/{quote(version)}/srcfiles', f'indexes/debian-{name}-{version}.json')
            for record in records['result']:
                digest = record['hash']
                details = collector.json(f'https://snapshot.debian.org/mr/file/{digest}/info', f'indexes/debian-file-{digest}.json')
                filename = details['result'][0]['name']
                tasks.append((f'https://snapshot.debian.org/file/{digest}', 'debian/' + filename, digest, 'sha1'))
    grouped = {}
    for task in tasks:
        grouped.setdefault(task[1], []).append(task)

    def fetch_shared_source(rows):
        path = collector.fetch(*rows[0])
        for row in rows[1:]:
            algorithm = row[3] if len(row) == 4 else 'sha256'
            if checksum(path, algorithm) != row[2]:
                raise RuntimeError('Conflicting source checksum for shared archive: ' + row[1])

    # Multiple Debian revisions can share the same orig archive. One writer
    # fetches it; each revision's recorded checksum is still verified.
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(fetch_shared_source, grouped.values()))
    return packages


def alpine_recipe_sources(collector, origin, commit, recipe_sha256=None, recipe_archive=None):
    # PostgreSQL 17.12 uses this community APK. Its official GitLab archive
    # and the reviewed GitHub mirror tar have identical files, different headers.
    nss_wrapper = (origin, commit) == ('nss_wrapper', '44ce39a091100c59a3bd90df6c0312d302be3171')
    section = 'community' if nss_wrapper else 'main'
    url = f'https://gitlab.alpinelinux.org/alpine/aports/-/archive/{commit}/aports-{commit}.tar.gz?path={section}/{origin}'
    relative = f'alpine/recipes/{origin}-{commit}.tar.gz'
    raw = collector.fetch(recipe_archive.as_uri() if recipe_archive else url,
                          relative, recipe_sha256, immutable=True)
    if recipe_archive:
        collector.downloads[relative].update(url=url, acquisition='vendored_project_input',
                                             project_path='deploy/docker/busybox-backport/' + recipe_archive.name)
    with tarfile.open(raw) as archive:
        members = [member for member in archive if not member.isdir()]
        if nss_wrapper and (len(members) != 2 or any(not member.isfile() for member in members)
                            or {Path(member.name).name for member in members} != {'APKBUILD', 'tests.patch'}):
            raise RuntimeError('Unexpected nss_wrapper recipe members')
        files = {Path(member.name).name: archive.extractfile(member).read() for member in members if member.isfile()}
    if nss_wrapper and {name: hashlib.sha256(data).hexdigest() for name, data in files.items()} != {
        'APKBUILD': 'e8b205ec6039c6e11ef60281f8b44365f27aee655c9af514daf80e84fc05a39a',
        'tests.patch': '51c4c5aa0fc987599fb728c2734bc6e0579c8af3a631f774a5268d6a806a2e94',
    }:
        raise RuntimeError('Unreviewed nss_wrapper recipe or patch')
    recipe = files['APKBUILD'].decode()
    sums = re.search(r'sha512sums="(.*?)"', recipe, re.S)
    if not sums:
        if re.search(r'^source=', recipe, re.M):
            raise RuntimeError('Missing Alpine checksums: ' + origin)
        return files
    for digest, filename in re.findall(r'([a-f0-9]{128})\s+(\S+)', sums.group(1)):
        if filename in files:
            if hashlib.sha512(files[filename]).hexdigest() != digest:
                raise RuntimeError('Alpine recipe checksum mismatch: ' + filename)
        else:
            url = 'https://distfiles.alpinelinux.org/distfiles/v3.24/' + filename
            relative = 'alpine/distfiles/' + filename
            if origin == 'libyuv' and filename.startswith('libyuv-'):
                # Its official fetch/unpack overrides validate sorted source
                # contents because Gitiles changes archive timestamps.
                expected = re.search(r'^_libyuvchecksum=([a-f0-9]{128})$', recipe, re.M).group(1)
                path = collector.fetch(url, relative)
                content_hash = hashlib.sha512()
                with tarfile.open(path) as source:
                    for member in sorted(source.getmembers(), key=lambda item: item.name):
                        if member.isfile():
                            content_hash.update(source.extractfile(member).read())
                if content_hash.hexdigest() != expected:
                    raise RuntimeError('Alpine libyuv source content checksum mismatch')
                collector.downloads[relative]['upstream_source_content_sha512'] = expected
            else:
                collector.fetch(url, relative, digest, 'sha512')
    return files


def verify_busybox_recipe(original, modified, patch, version, upstream_config, runtime_config):
    def sums(recipe):
        block = re.search(r'sha512sums="(.*?)"', recipe, re.S)
        if not block:
            raise RuntimeError('BusyBox recipe checksums missing')
        return {name: digest for digest, name in re.findall(r'([a-f0-9]{128})\s+(\S+)', block.group(1))}
    expected = sums(original)
    if expected.get('busyboxconfig') != hashlib.sha512(upstream_config).hexdigest():
        raise RuntimeError('Original BusyBox configuration checksum mismatch')
    config = upstream_config
    for option in (b'CONFIG_FEATURE_WGET_AUTHENTICATION', b'CONFIG_FEATURE_WGET_FTP'):
        config, replacements = re.subn(rb'(?m)^' + option + rb'=y$', b'# ' + option + b' is not set', config)
        if replacements != 1:
            raise RuntimeError('Unexpected upstream BusyBox configuration')
    if config != runtime_config:
        raise RuntimeError('Unreviewed downstream BusyBox configuration')
    expected['busyboxconfig'] = hashlib.sha512(runtime_config).hexdigest()
    if (expected.get('0044-wget-control-chars-or-spaces-in-url.patch') != hashlib.sha512(patch).hexdigest()
            or sums(modified) != expected
            or not re.search(r'^pkgver=' + re.escape(version) + '$', modified, re.M)):
        raise RuntimeError('Downstream BusyBox inputs differ from the reviewed Alpine recipe and security patch')


def busybox_provenance(collector, image, service, packages):
    names = {'busybox', 'busybox-binsh', 'ssl_client'}
    installed = {p['P']: p for p in packages if p['P'] in names}
    root = ROOT
    canonical = root / 'deploy/docker/busybox-backport'
    lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
    if set(installed) != names or any(p['V'] != lock['PACKAGE_VERSION'] + '-r0' or p['o'] != 'busybox' for p in installed.values()):
        raise RuntimeError('Unexpected installed downstream BusyBox package identity')
    path = '/usr/local/share/tripplanner/busybox-backport/'
    provenance = {name: docker(image, 'cat', path + name) for name in
                  ('source.lock', 'CVE-2025-60876.patch', 'aports-busybox.tar.gz', 'APKBUILD', 'busyboxconfig',
                   'runtime-sha256.txt', 'package-sha256.txt', 'runtime-features.txt')}
    for name in ('source.lock', 'CVE-2025-60876.patch', 'aports-busybox.tar.gz'):
        if provenance[name] != (canonical / name).read_bytes():
            raise RuntimeError('Installed BusyBox source provenance differs from the project: ' + name)
    if hashlib.sha256(provenance['aports-busybox.tar.gz']).hexdigest() != lock['APKBUILD_SHA256']:
        raise RuntimeError('Vendored BusyBox recipe archive checksum mismatch')
    if provenance['runtime-features.txt'] != (
            b'#define ENABLE_WGET 1\n#define ENABLE_FEATURE_WGET_AUTHENTICATION 0\n'
            b'#define ENABLE_FEATURE_WGET_FTP 0\n#define ENABLE_HTTPD 0\n#define ENABLE_FEATURE_HTTPD_CGI 0\n'):
        raise RuntimeError('Unexpected BusyBox runtime features')
    if provenance['runtime-sha256.txt'] != docker(image, 'sha256sum', '/bin/busybox', '/usr/bin/ssl_client'):
        raise RuntimeError('BusyBox runtime file digests differ from installed binaries')
    destination = collector.root / 'runtime-provenance' / service / 'busybox'
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in provenance.items():
        (destination / name).write_bytes(content)
    return lock, provenance


def alpine_openssl_provenance(collector, image, service, packages):
    canonical = ROOT / 'deploy/docker/openssl-backport'
    lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
    names = {'libcrypto3', 'libssl3', 'openssl'}
    installed = {row['P']: row for row in packages if row['P'] in names}
    if (not {'libcrypto3', 'libssl3'}.issubset(installed)
            or any(row['V'] != lock['PACKAGE_VERSION'] or row['o'] != 'openssl' or row['A'] != 'x86_64'
                   for row in installed.values())):
        raise RuntimeError('Unexpected downstream Alpine OpenSSL package set')
    prefix = '/usr/local/share/tripplanner/openssl-backport/'
    destination = collector.root / 'runtime-provenance' / service / 'openssl'
    destination.mkdir(parents=True, exist_ok=True)
    for name in ('source.lock', 'recipe.tar.gz', 'libraries.sha256', 'cli.sha256'):
        content = docker(image, 'cat', prefix + name)
        if content != (canonical / name).read_bytes():
            raise RuntimeError('Installed Alpine OpenSSL provenance differs from the project: ' + name)
        (destination / name).write_bytes(content)
    if checksum(destination / 'recipe.tar.gz') != lock['RECIPE_SHA256']:
        raise RuntimeError('Alpine OpenSSL package recipe digest mismatch')
    docker(image, 'sha256sum', '-c', prefix + 'libraries.sha256')
    if 'openssl' in installed:
        docker(image, 'sha256sum', '-c', prefix + 'cli.sha256')
    version = lock['UPSTREAM_VERSION']
    collector.fetch(f'https://distfiles.alpinelinux.org/distfiles/v3.24/openssl-{version}.tar.gz',
                    f'alpine/distfiles/openssl-{version}.tar.gz', lock['UPSTREAM_SHA256'], immutable=True)
    return set(installed)



def curl_package_rows(packages, lock):
    names = {'libcurl', 'curl'}
    rows = [row for row in packages if row.get('P') in names]
    installed = {row['P']: row for row in rows}
    if (len(rows) != len(installed) or 'libcurl' not in installed
            or any(row.get('V') != lock['PACKAGE_VERSION'] or row.get('o') != 'curl'
                   or row.get('A') != 'x86_64' or row.get('L') != 'curl'
                   for row in rows)):
        raise RuntimeError('Unexpected downstream Alpine Curl runtime package identity')
    return installed


def curl_checksum_listing(content, paths):
    result = {}
    for line in content.decode('ascii').splitlines():
        match = re.fullmatch(r'([a-f0-9]{64})  (.+)', line)
        if match is None or match[2] in result:
            raise RuntimeError('Invalid Curl package/runtime checksum listing')
        result[match[2]] = match[1]
    if set(result) != set(paths):
        raise RuntimeError('Incomplete or unexpected Curl package/runtime checksum targets')
    return result


def alpine_curl_provenance(collector, image, service, packages):
    canonical = ROOT / 'deploy/docker/curl-maintenance'
    lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
    installed = curl_package_rows(packages, lock)
    prefix = '/usr/local/share/tripplanner/curl-maintenance/'
    destination = collector.root / 'runtime-provenance' / service / 'curl'
    destination.mkdir(parents=True, exist_ok=True)
    fixed_files = {
        'source.lock': None,
        'APKBUILD': 'DOWNSTREAM_RECIPE_SHA256',
        'curl-8.24.0.tar.xz.asc': 'SIGNATURE_SHA256',
        'release-public-certificate.asc': 'PUBLIC_CERTIFICATE_SHA256',
    }
    for name, key in fixed_files.items():
        content = docker(image, 'cat', prefix + name)
        if content != (canonical / name).read_bytes():
            raise RuntimeError('Installed Curl source provenance differs from canonical inputs: ' + name)
        if key and hashlib.sha256(content).hexdigest() != lock[key]:
            raise RuntimeError('Curl provenance checksum mismatch: ' + name)
        (destination / name).write_bytes(content)
    version = docker(image, 'cat', prefix + 'runtime-version.txt')
    expected = ('upstream_version=' + lock['UPSTREAM_VERSION'] + '\npackage_version='
                + lock['PACKAGE_VERSION'] + '\ncurl_cli_installed='
                + ('yes' if 'curl' in installed else 'no') + '\n').encode('ascii')
    if version != expected:
        raise RuntimeError('Curl runtime version/CLI receipt differs from actual package inventory')
    (destination / 'runtime-version.txt').write_bytes(version)
    capabilities = {}
    for name in ('baseline-capabilities.txt', 'runtime-capabilities.txt'):
        content = docker(image, 'cat', prefix + name)
        lines = content.decode('ascii').splitlines()
        if (not lines or len(lines) != len(set(lines))
                or any(not re.fullmatch(r'(feature|protocol):[A-Za-z0-9._+/-]+', line) for line in lines)):
            raise RuntimeError('Invalid Curl linked runtime capability inventory')
        capabilities[name] = set(lines)
        (destination / name).write_bytes(content)
    if not capabilities['baseline-capabilities.txt'].issubset(capabilities['runtime-capabilities.txt']):
        raise RuntimeError('Curl runtime lost a baseline feature or protocol')
    lib = docker(image, 'readlink', '-f', '/usr/lib/libcurl.so.4').decode('ascii').strip()
    if not re.fullmatch(r'/usr/lib/libcurl\.so\.4\.[0-9.]+', lib):
        raise RuntimeError('Unexpected Curl shared library identity')
    runtime_targets = [lib] + (['/usr/bin/curl'] if 'curl' in installed else [])
    runtime = docker(image, 'cat', prefix + 'runtime-sha256.txt')
    curl_checksum_listing(runtime, runtime_targets)
    docker(image, 'sha256sum', '-c', prefix + 'runtime-sha256.txt')
    (destination / 'runtime-sha256.txt').write_bytes(runtime)
    package_proof = docker(image, 'cat', prefix + 'package-sha256.txt')
    curl_checksum_listing(package_proof, [name + '-' + lock['PACKAGE_VERSION'] + '.apk'
                                          for name in ('curl', 'libcurl')])
    (destination / 'package-sha256.txt').write_bytes(package_proof)
    source_name = 'curl-' + lock['UPSTREAM_VERSION'] + '.tar.xz'
    source = collector.fetch('https://curl.se/download/' + source_name,
                             'alpine/distfiles/' + source_name, lock['UPSTREAM_SHA256'], immutable=True)
    if source.stat().st_size != int(lock['UPSTREAM_BYTES']) or checksum(source, 'sha512') != lock['UPSTREAM_SHA512']:
        raise RuntimeError('Curl original release identity mismatch')
    archive_notices(collector, source, 'alpine-curl-' + lock['UPSTREAM_VERSION'])
    license_path = (collector.root / 'licenses/native' / ('alpine-curl-' + lock['UPSTREAM_VERSION'])
                    / ('curl-' + lock['UPSTREAM_VERSION']) / 'COPYING')
    if not license_path.is_file() or checksum(license_path) != lock['LICENSE_SHA256']:
        raise RuntimeError('Original Curl permission notice is missing or mismatched')
    return set(installed)


def validate_official_nginx_packages(packages, environment):
    release = NGINX_RELEASES.get(environment.get('NGINX_VERSION'))
    if release is None:
        raise RuntimeError('Official NGINX package source review requires the exact reviewed release: '
                           + str(environment.get('NGINX_VERSION')))
    expected_env = {'NGINX_VERSION': release['version'], 'PKG_RELEASE': release['release'],
                    'DYNPKG_RELEASE': '1', 'NJS_VERSION': release['njs'],
                    'NJS_RELEASE': '1', 'ACME_VERSION': release['acme']}
    if any(environment.get(name) != value for name, value in expected_env.items()):
        raise RuntimeError('Official NGINX package source review requires the exact reviewed release: '
                           + json.dumps({name: environment.get(name) for name in expected_env}))
    if {p['P'] for p in packages} != NGINX_PACKAGES or len(packages) != len(NGINX_PACKAGES):
        raise RuntimeError('Unreviewed NGINX package group: ' + ', '.join(p['P'] + '=' + p['V'] for p in packages))
    package_release = '-r' + release['release']
    versions = {name: release['version'] + package_release for name in NGINX_PACKAGES}
    versions['nginx-module-njs'] = release['version'] + '.' + release['njs'] + package_release
    versions['nginx-module-acme'] = release['version'] + '.' + release['acme'] + package_release
    for row in packages:
        if (row['V'] != versions[row['P']] or row.get('m') != 'NGINX Packaging <nginx-packaging@f5.com>'
                or row.get('U') != 'https://nginx.org/' or row.get('o') != row['P']
                or row.get('A') != 'x86_64' or row.get('c')):
            raise RuntimeError('Unreviewed NGINX package identity: ' + json.dumps(row))
    return release


def nginx_acme_crate_sources(collector, source):
    with tarfile.open(source) as archive:
        member, = [m for m in archive.getmembers() if m.name.endswith('/Cargo.lock')]
        lock = archive.extractfile(member).read()
        license_member, = [m for m in archive.getmembers() if m.name.endswith('/LICENSE') and len(Path(m.name).parts) == 2]
        apache_terms = archive.extractfile(license_member).read()
    packages = tomllib.loads(lock.decode())['package']
    rows = []
    for row in packages:
        if 'source' not in row:
            continue  # Workspace source is already in the complete ACME archive.
        if row['source'] != 'registry+https://github.com/rust-lang/crates.io-index' or not row.get('checksum'):
            raise RuntimeError('Unreviewed NGINX ACME dependency source: ' + json.dumps(row))
        rows.append(row)

    def collect(row):
        name, version = row['name'], row['version']
        path = collector.fetch(f'https://static.crates.io/crates/{name}/{name}-{version}.crate',
                               f'nginx/crates/{name}-{version}.crate', row['checksum'])
        archive_notices(collector, path, f'nginx-acme-crates/{name}-{version}')
        with tarfile.open(path) as archive:
            member, = [m for m in archive.getmembers() if m.name == f'{name}-{version}/Cargo.toml']
            manifest = archive.extractfile(member).read()
            package = tomllib.loads(manifest.decode())['package']
        if not package.get('license') and not package.get('license-file'):
            raise RuntimeError(f'Missing NGINX ACME crate license metadata: {name}={version}')
        notices = collector.root / 'licenses/native/nginx-acme-crates' / f'{name}-{version}'
        if not any(p.is_file() for p in notices.rglob('*')):
            if (name, version, package.get('license')) != ('http-serde', '2.1.1', 'Apache-2.0 OR MIT'):
                raise RuntimeError(f'Missing NGINX ACME crate license text: {name}={version}')
            notices.mkdir(parents=True, exist_ok=True)
            (notices / 'UPSTREAM-Cargo.toml').write_bytes(manifest)
            (notices / 'Apache-2.0.txt').write_bytes(apache_terms)
            (notices / 'LICENSE-CHOICE.txt').write_text(
                'The unchanged published Cargo.toml declares Apache-2.0 OR MIT but contains no standalone LICENSE/NOTICE.\n'
                'This distribution selects Apache-2.0 and supplies its unchanged standard text from the pinned Apache-2.0 ACME source.\n'
                'Upstream author/repository metadata is preserved; no copyright holder or year has been invented.\n', encoding='utf-8')
        return {'name': name, 'version': version, 'sha256': row['checksum'],
                'license': package.get('license'), 'license_file': package.get('license-file')}

    with ThreadPoolExecutor(max_workers=6) as pool:
        crates = list(pool.map(collect, rows))
    return {'cargo_lock_sha256': hashlib.sha256(lock).hexdigest(), 'crates': crates,
            'rebuild': 'The preserved pkg-oss recipe uses cargo vendor --locked. Every registry archive named by its Cargo.lock is included and checksum-verified; toolchain/index setup follows that recipe.'}


def verify_nginx_index(collector, image):
    repository = 'file:///nginx-source-proof/indexes/nginx/v3.24'
    command = ['docker', 'run', '--rm', '--network', 'none', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--mount',
               f'type=bind,source={collector.root.resolve().as_posix()},target=/nginx-source-proof,readonly',
               '--entrypoint', 'sh', image, '-c',
               'mkdir -p /tmp/nginx-index-cache && apk --repositories-file /dev/null '
               '--keys-dir /nginx-source-proof/licenses/nginx/signing-key '
               '--cache-dir /tmp/nginx-index-cache --repository ' + repository + ' --no-network update']
    result = subprocess.run(command, capture_output=True, text=True)
    # apk update can return zero after rejecting an untrusted index, because
    # installed packages remain available. Require the actual repository open
    # and reject its signature warning instead of treating exit zero as proof.
    if result.returncode or result.stderr.strip() or '[' + repository + ']' not in result.stdout:
        raise RuntimeError('Official NGINX index signature verification failed: '
                           + result.stdout + result.stderr)
    return result.stdout


def official_nginx_sources(collector, image, service, packages):
    environment = dict(value.split('=', 1) for value in json.loads(run('docker', 'image', 'inspect', image))[0]['Config']['Env'])
    release = validate_official_nginx_packages(packages, environment)
    key_path = collector.fetch('https://nginx.org/keys/nginx_signing.rsa.pub',
                               'licenses/nginx/signing-key/nginx_signing.rsa.pub', release['key_sha512'], 'sha512')
    if docker(image, 'cat', '/etc/apk/keys/nginx_signing.rsa.pub') != key_path.read_bytes():
        raise RuntimeError('Installed NGINX signing key differs from the reviewed official Docker key')
    alpine = docker(image, 'cat', '/etc/alpine-release').decode().strip()
    if not alpine.startswith('3.24.'):
        raise RuntimeError('Unreviewed NGINX Alpine repository release: ' + alpine)
    index = collector.fetch('https://nginx.org/packages/alpine/v3.24/main/x86_64/APKINDEX.tar.gz',
                            'indexes/nginx/v3.24/x86_64/APKINDEX.tar.gz')
    with tarfile.open(index) as archive:
        if '.SIGN.RSA256.nginx_signing.rsa.pub' not in archive.getnames():
            raise RuntimeError('NGINX repository lacks the expected signature member')
        index_packages = list(paragraphs(archive.extractfile('APKINDEX').read().decode()))
    # apk writes its private cache/log in this disposable container. The mounted
    # source material is read-only and the verifier has no network access.
    verified = verify_nginx_index(collector, image)
    for row in packages:
        matches = [p for p in index_packages if p.get('P') == row['P'] and p.get('V') == row['V']]
        if len(matches) != 1 or any(matches[0].get(field) != row.get(field) for field in ('C', 'm', 'o', 'U', 'A', 'L')):
            raise RuntimeError('Installed NGINX package differs from signed official index: ' + row['P'] + '=' + row['V'])

    recipe_tag = f'{release["version"]}-{release["release"]}'
    recipe = collector.fetch(f'https://github.com/nginx/pkg-oss/archive/{recipe_tag}.tar.gz',
                             f'nginx/pkg-oss-{recipe_tag}.tar.gz', release['pkg_oss_sha512'], 'sha512', immutable=True)
    docker_source = collector.fetch(f'https://codeload.github.com/nginx/docker-nginx/tar.gz/{release["docker_commit"]}',
                                    f'nginx/docker-nginx-{release["docker_commit"]}.tar.gz', immutable=True)
    archive_notices(collector, recipe, 'nginx-pkg-oss')
    archive_notices(collector, docker_source, 'nginx-docker')
    with tarfile.open(recipe) as archive:
        files = {m.name.split('/', 1)[1]: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()}
    filenames = {'nginx': f'nginx-{release["version"]}.tar.gz', 'njs': f'njs-{release["njs"]}.tar.gz',
                 'nginx-acme': f'nginx-acme-{release["acme"]}.tar.gz',
                 'quickjs': f'quickjs-{release["quickjs"]}-{release["quickjs_commit"]}.tar.gz'}
    sources = {}
    for component, filename in filenames.items():
        sums = dict((name, digest) for digest, name in
                    re.findall(r'^([a-f0-9]{128})\s+(\S+)$', files[f'contrib/src/{component}/SHA512SUMS'].decode(), re.M))
        path = collector.fetch(f'https://packages.nginx.org/contrib/{component}/{filename}',
                               'nginx/sources/' + filename, sums[filename], 'sha512')
        archive_notices(collector, path, 'nginx-' + component)
        sources[component] = path

    copyrights = {}
    for row in packages:
        name = row['P']
        copyright_name = name if name in ('nginx-module-njs', 'nginx-module-acme') else 'nginx'
        content = docker(image, 'cat', '/usr/share/licenses/' + name + '/COPYRIGHT')
        if content != files['docs/' + copyright_name + '.copyright']:
            raise RuntimeError('Installed NGINX copyright differs from official recipe: ' + name)
        destination = collector.root / 'licenses/nginx' / name / 'COPYRIGHT'
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        copyrights[name] = hashlib.sha256(content).hexdigest()
    cargo = nginx_acme_crate_sources(collector, sources['nginx-acme'])
    (collector.root / 'licenses/nginx/SOURCE-MATERIALS.txt').write_text(
        'Official NGINX packages have no Alpine aports commit field. They are not assigned a synthetic one.\n'
        'Installed package names, versions, vendor/origin/architecture and C identifiers match the signed nginx.org APK index.\n'
        'The isolated apk verifier trusts only the official NGINX key pinned by the preserved Dockerfiles.\n'
        f'nginx/pkg-oss {recipe_tag} (commit {release["pkg_oss_commit"]}) provides original Alpine recipes, patches and per-module notices.\n'
        'Its full archive and the pinned official docker-nginx archive are under nginx/.\n'
        'nginx/sources/ contains checksum-bound nginx, njs, QuickJS and nginx-acme sources.\n'
        'GeoIP, image-filter and XSLT module implementations are part of the nginx core source.\n'
        'The pkg-oss QuickJS build patch is retained with that recipe.\n'
        'nginx/crates/ preserves every registry source in the official ACME Cargo.lock, including build/target-only entries; this is not a claim they are all linked at runtime.\n'
        'The preserved pkg-oss recipe documents cargo vendor --locked; source-toolchain/index setup follows upstream.\n'
        'Actual installed COPYRIGHT files and extracted upstream/crate notices are preserved under licenses/.\n'
        'ACME uses Apache-2.0 plus dependency terms; the generic APK BSD label is not a complete license description.\n'
        'QuickJS retains its own MIT notice. Shared-library dependencies retain separate Alpine source/notices.\n'
        'runtime-provenance/<service>/nginx/ records exact signed package identities and this source mapping.\n'
        'These are official source/build materials for unchanged upstream packages, not a claim of byte-for-byte binary reproduction.\n',
        encoding='utf-8')
    destination = collector.root / 'runtime-provenance' / service / 'nginx'
    destination.mkdir(parents=True, exist_ok=True)
    record = {'packages': packages, 'source_provider': 'NGINX official packages, not Alpine aports',
              'recipe': release, 'index_signature_verification': verified,
              'installed_copyright_sha256': copyrights, 'acme_cargo': cargo,
              'core_modules': 'geoip, image-filter and xslt are built from the collected nginx core source; their Alpine shared-library dependencies retain their own sources/notices.',
              'license_boundary': 'The APK label is not the full license inventory. ACME includes Apache-2.0 and separately licensed Rust crates; QuickJS has its own MIT notice.'}
    (destination / 'collection.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    (destination / 'nginx-V.txt').write_bytes(docker(image, 'sh', '-c', 'nginx -V 2>&1'))


POSTGRES_RUNDEPS = '.postgresql-rundeps'
POSTGRES_RUNDEPS_RECORD = '91dc20a3ebb665090fd732650ee8f61d0600f57d1189316b97c744b5c6f61264'
POSTGRES_RUNDEPS_DATABASE = '9f01bf33d5c68cb8747f8aaf7e9e06600d26037138533960f8d9e499a43db821'
POSTGRES_RUNDEPS_LAYER = 4


def apk_inventory(collector, raw, service, database=None):
    """Keep the no-files runtime meta package and prove its origin outside aports."""
    rows = list(paragraphs(raw.decode().replace('\r\n', '\n')))
    packages = [row for row in rows if row['P'] == POSTGRES_RUNDEPS]
    if service != 'postgres' or (database is not None and database['layer_index'] < POSTGRES_RUNDEPS_LAYER):
        if packages:
            raise RuntimeError('PostgreSQL meta package outside its origin')
        return rows

    records = [record for record in raw.split(b'\n\n') if b'P:.postgresql-rundeps\n' in record]
    if len(packages) != 1 or len(records) != 1 or hashlib.sha256(records[0]).hexdigest() != POSTGRES_RUNDEPS_RECORD:
        raise RuntimeError('Unexpected PostgreSQL runtime meta package')
    recipe_path = 'postgres-source/recipe/Dockerfile'
    recipe = (collector.root / recipe_path).read_bytes()
    recipe_sha = POSTGRES_REVIEWED_PUBLIC_OBJECTS['postgres-recipe/Dockerfile'][1]
    if hashlib.sha256(recipe).hexdigest() != recipe_sha or recipe.count(b'apk add --no-cache --virtual .postgresql-rundeps ') != 1:
        raise RuntimeError('Unexpected Docker Official Image recipe')
    origin = POSTGRES_BASE_ORDERED_DIFFIDS[POSTGRES_RUNDEPS_LAYER]
    sha = hashlib.sha256(raw).hexdigest()
    if database is not None:
        if sha != database['sha256']:
            raise RuntimeError('Historical database changed')
        if database['layer_index'] == POSTGRES_RUNDEPS_LAYER and (
                database['diff_id'] != origin or sha != POSTGRES_RUNDEPS_DATABASE):
            raise RuntimeError('Missing original PostgreSQL meta package source layer')

    providers = {}
    for dependency in packages[0]['D'].split():
        matches = [p for p in rows if p['P'] == dependency or any(
            item.split('=', 1)[0] == dependency for item in p.get('p', '').split())]
        if not matches or any(p['P'] == POSTGRES_RUNDEPS for p in matches):
            raise RuntimeError('Missing PostgreSQL runtime dependency: ' + dependency)
        providers[dependency] = sorted(p['P'] + '=' + p['V'] for p in matches)
    proof = {'package': packages[0], 'record_sha256': POSTGRES_RUNDEPS_RECORD, 'providers': providers,
             'dockerfile': recipe_path, 'sha256': recipe_sha, 'revision': POSTGRES_RECIPE_REVISION,
             'source_layer': origin, 'database_sha256': sha}
    name = 'final' if database is None else str(database['layer_index'])
    with (collector.root / f'runtime-provenance/postgres/rundeps-{name}.json').open('x', encoding='utf-8', newline='\n') as out:
        json.dump(proof, out, indent=2, sort_keys=True)
    return rows


def alpine_sources(collector, image, service, *, profile=LEGACY_PYTHON_PROFILE):
    profile = source_profile(profile)
    if service == 'postgres' and profile != PGVECTOR_PYTHON_PROFILE:
        raise RuntimeError('PostgreSQL source collection requires the explicit current four-role profile')
    packages = apk_inventory(collector, docker(image, 'cat', '/lib/apk/db/installed'), service)
    packages = [{k: row.get(k) for k in ('P', 'V', 'L', 'o', 'c', 'm', 'U', 'A', 'C')} for row in packages]
    lock, provenance = busybox_provenance(collector, image, service, packages)
    downstream = alpine_openssl_provenance(collector, image, service, packages)
    if service == 'postgres':
        # The current distinct PostgreSQL Dockerfile installs the reviewed
        # BusyBox/OpenSSL downstream source, not the Java/Web curl recipe.
        # A new downstream curl is an identity change, not a source exemption.
        path = ROOT / 'deploy/docker/postgres.Dockerfile'
        if checksum(path) != '3724e58153e47e763aecb944b3eba3819b664eaaaecec5ff8b21cf1b9d477261':
            raise RuntimeError('PostgreSQL source recipe changed; independent review required')
        curl = dict(line.split('=', 1) for line in (ROOT / 'deploy/docker/curl-maintenance/source.lock').read_text().splitlines())
        if any(row['P'] in {'curl', 'libcurl'} and row['V'] == curl['PACKAGE_VERSION'] for row in packages):
            raise RuntimeError('Unexpected downstream curl in the exact PostgreSQL source recipe')
        # All ordinary upstream APKs, including any actual upstream curl,
        # remain in the original immutable source recipe collection below.
    else:
        downstream |= alpine_curl_provenance(collector, image, service, packages)
    upstream = [row for row in packages if row['P'] not in downstream and row['o'] != 'busybox']
    missing = [row for row in upstream if not row['c'] and row['P'] != POSTGRES_RUNDEPS]
    unknown = [row for row in missing if row['P'] not in NGINX_PACKAGES]
    if unknown:
        raise RuntimeError('Alpine package lacks an immutable source recipe: '
                           + ', '.join(f'{p["P"]}={p["V"]} (origin={p["o"]}, maintainer={p["m"]})' for p in unknown))
    if missing:
        official_nginx_sources(collector, image, service, missing)
    origins = {(row['o'], row['c']) for row in upstream if row['c']}
    origins.add(('busybox', lock['APKBUILD_COMMIT']))
    for origin, commit in sorted(origins):
        files = alpine_recipe_sources(collector, origin, commit,
                                      lock['APKBUILD_SHA256'] if origin == 'busybox' else None,
                                      ROOT / 'deploy/docker/busybox-backport/aports-busybox.tar.gz'
                                      if origin == 'busybox' else None)
        if origin == 'busybox':
            verify_busybox_recipe(files['APKBUILD'].decode(), provenance['APKBUILD'].decode(),
                                  provenance['CVE-2025-60876.patch'], lock['PACKAGE_VERSION'],
                                  files['busyboxconfig'], provenance['busyboxconfig'])
            source = collector.root / 'alpine/distfiles' / ('busybox-' + lock['UPSTREAM_VERSION'] + '.tar.bz2')
            if checksum(source) != lock['UPSTREAM_SHA256']:
                raise RuntimeError('BusyBox original source SHA-256 mismatch')
    return packages


def alpine_images_sources(collector, images, *, profile=LEGACY_PYTHON_PROFILE):
    profile = source_profile(profile)
    if profile == PGVECTOR_PYTHON_PROFILE and set(images) != {'backend', 'frontend', 'postgres'}:
        raise RuntimeError('Actual three Alpine roles required for current four-role source inventory')
    # Collect shared recipe/source paths sequentially; one writer per archive.
    return {service: alpine_sources(collector, image, service, profile=profile) for service, image in images.items()}




def libpq_source_pins():
    return sha256_entries((ROOT / 'backend/security/libpq/inputs.sha256').read_bytes(), 'libpq build inputs')


def check_libpq_build_inputs(descriptor_sha256, members):
    descriptor = f'postgresql-17_{LIBPQ_DEBIAN_VERSION}.dsc'
    actual = {name: row['sha256'] for name, row in members.items()}
    if descriptor in actual or {descriptor: descriptor_sha256, **actual} != libpq_source_pins():
        raise RuntimeError('libpq corresponding source differs from the pinned build inputs')


def verify_libpq_corresponding_source(collector, packages):
    """Cross-check the source package's complete descriptor member set.

    The downstream build checks the Debian source files against the signed APT index.
    It does not assert independent OpenPGP verification of the descriptor.
    """
    selected = [row for row in packages if row['package'] in {'libpq5', 'libpq5:amd64'}]
    if (len(selected) != 1 or selected[0] != {
            'package': selected[0]['package'], 'version': LIBPQ_BINARY_VERSION,
            'source': 'postgresql-17', 'source_version': LIBPQ_DEBIAN_VERSION}):
        raise RuntimeError('Collected Debian inventory lacks the exact system libpq package')
    descriptor = f'debian/postgresql-17_{LIBPQ_DEBIAN_VERSION}.dsc'
    path = collector.root / descriptor
    if not path.is_file() or collector.downloads.get(descriptor, {}).get('sha256') != checksum(path):
        raise RuntimeError('Missing exact system libpq source descriptor')
    text = path.read_text(encoding='utf-8')
    if (re.findall(r'^Source: (.+)$', text, re.M) != ['postgresql-17']
            or re.findall(r'^Version: (.+)$', text, re.M) != [LIBPQ_DEBIAN_VERSION]):
        raise RuntimeError('System libpq source descriptor has a different source identity')
    blocks = re.findall(r'^Checksums-Sha256:\n((?: [^\n]+\n)+)', text, re.M)
    if len(blocks) != 1:
        raise RuntimeError('Missing exact system libpq source member checksums')
    members = {}
    for line in blocks[0].splitlines():
        match = re.fullmatch(r' ([a-f0-9]{64}) ([0-9]+) ([A-Za-z0-9_.+~-]+)', line)
        if not match or match[3] in members:
            raise RuntimeError('Duplicate or invalid system libpq source member')
        name = 'debian/' + match[3]
        target = collector.root / name
        if (not target.is_file() or target.resolve() != target
                or target.stat().st_size != int(match[2]) or checksum(target) != match[1]
                or collector.downloads.get(name, {}).get('sha256') != match[1]):
            raise RuntimeError('Incomplete or different system libpq source member')
        members[match[3]] = {'sha256': match[1], 'bytes': int(match[2])}
    if not (any('.orig.tar.' in name for name in members) and
            any('.debian.tar.' in name for name in members)):
        raise RuntimeError('Complete original and Debian packaging sources are required')
    check_libpq_build_inputs(checksum(path), members)
    return {'source': 'postgresql-17', 'version': LIBPQ_DEBIAN_VERSION,
            'descriptor_sha256': checksum(path), 'members': members,
            'descriptor_members_verified': True, 'independent_source_signature_verified': False}



def verified_postgres_evidence_file(root, relative):
    root = root.resolve(strict=True)
    expected_size, expected_sha = POSTGRES_REVIEWED_PUBLIC_OBJECTS[relative]
    path = root / relative
    if (path.resolve(strict=True) != path or not path.is_file() or path.is_symlink()
            or path.stat().st_size != expected_size or checksum(path) != expected_sha):
        raise RuntimeError('Reviewed PostgreSQL/Gosu source identity differs: ' + relative)
    return path


def go_h1(files):
    digest = hashlib.sha256()
    for name, content in sorted(files.items()):
        if not isinstance(name, str) or '\n' in name:
            raise RuntimeError('Malformed Go source member')
        digest.update((hashlib.sha256(content).hexdigest() + '  ' + name + '\n').encode('utf-8'))
    return 'h1:' + base64.b64encode(digest.digest()).decode('ascii')


def verify_reviewed_go_module(root, module, version, folder, locked):
    prefix = 'gosu-dependency-sources/' + folder + '/'
    mod = verified_postgres_evidence_file(root, prefix + 'source.mod').read_bytes()
    source = verified_postgres_evidence_file(root, prefix + 'source.zip')
    info = json.loads(verified_postgres_evidence_file(root, prefix + 'source.info').read_bytes())
    if info.get('Version') != version:
        raise RuntimeError('Official Go module metadata version differs')
    files = _verified_module_files(module, version, source, mod, locked)
    for notice in ('LICENSE', 'PATENTS'):
        key = prefix + notice
        if key in POSTGRES_REVIEWED_PUBLIC_OBJECTS and files.get(module + '@' + version + '/' + notice) != verified_postgres_evidence_file(root, key).read_bytes():
            raise RuntimeError('Go module original notice differs')
    return {'module': module, 'version': version, 'h1': locked[(module, version)],
            'go_mod_h1': locked[(module, version + '/go.mod')], 'members': len(files),
            'archive_sha256': checksum(source)}


def _verified_module_files(module, version, source, mod, locked):
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        if (not names or len(names) != len(set(names)) or any(
                not name.startswith(module + '@' + version + '/') or '..' in PurePosixPath(name).parts
                or '\\' in name or archive.getinfo(name).is_dir() for name in names)):
            raise RuntimeError('Unexpected Go module source ZIP members')
        files = {name: archive.read(name) for name in names}
    if go_h1(files) != locked[(module, version)] or go_h1({'go.mod': mod}) != locked[(module, version + '/go.mod')]:
        raise RuntimeError('Go module source or module file differs from original pinned H1')
    return files


def stage_rebuilt_gosu_dependency(collector, root):
    """Ship the downstream x/sys separately from the original signed layer."""
    module, version, _ = GOSU_REBUILT_MODULES[1]
    locked = {}
    for line in (root / 'deploy/docker/gosu.go.sum').read_text(encoding='ascii').splitlines():
        name, ver, value = line.split()
        if (name, ver) in locked:
            raise RuntimeError('Duplicate downstream Gosu module lock')
        locked[name, ver] = value
    if (set(locked) != {(n, v + suffix) for n, v, _ in GOSU_REBUILT_MODULES for suffix in ('', '/go.mod')}
            or any(locked[n, v] != digest for n, v, digest in GOSU_REBUILT_MODULES)):
        raise RuntimeError('Downstream Gosu module closure differs')
    moby, original_version, _ = GOSU_REBUILT_MODULES[0]
    key = (moby, original_version + '/go.mod')
    original = collector.root / 'runtime-provenance/postgres/official-base/sumdb-go.sum'
    if ' '.join((*key, locked[key])) not in original.read_text(encoding='ascii').splitlines():
        raise RuntimeError('Downstream Gosu Moby module file differs from the signed layer')
    folder = 'golang.org-x-sys-' + version
    sources = {ext: collector.fetch('https://proxy.golang.org/' + module + '/@v/' + version + '.' + ext,
                                    'postgres-source/gosu-modules/' + folder + '/source.' + ext,
                                    expected=digest, immutable=True)
               for ext, digest in GOSU_SYS_SOURCES.items()}
    mod = sources['mod'].read_bytes()
    files = _verified_module_files(module, version, sources['zip'], mod, locked)
    prefix = module + '@' + version + '/'
    if files.get(prefix + 'go.mod') != mod or json.loads(sources['info'].read_bytes()).get('Version') != version:
        raise RuntimeError('Downstream Gosu module metadata differs')
    terms = collector.root / 'licenses/postgres' / folder
    if terms.resolve() != terms:
        raise RuntimeError('Unexpected downstream Gosu license destination')
    terms.mkdir(parents=True, exist_ok=False)
    for name in ('LICENSE', 'PATENTS'):
        with (terms / name).open('xb') as stream:
            stream.write(files[prefix + name])


def verify_small_base_layer(root, manifest, config, index, paths):
    relative = f'actual-base-small-layers/layer-{index}.tar.gz'
    path = verified_postgres_evidence_file(root, relative)
    layer = manifest['layers'][index]
    raw = path.read_bytes()
    if (layer['size'] != len(raw) or layer['digest'] != 'sha256:' + hashlib.sha256(raw).hexdigest()):
        raise RuntimeError('Official PostgreSQL compressed layer differs')
    content = gzip.decompress(raw)
    if 'sha256:' + hashlib.sha256(content).hexdigest() != config['rootfs']['diff_ids'][index]:
        raise RuntimeError('Official PostgreSQL uncompressed layer differs')
    selected = {}
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        for member in archive:
            name = member.name.lstrip('./')
            if name in paths:
                if not member.isfile() or member.mode != 0o755 or name in selected:
                    raise RuntimeError('Unexpected official PostgreSQL layer member')
                selected[name] = archive.extractfile(member).read()
    if set(selected) != set(paths):
        raise RuntimeError('Missing required original PostgreSQL layer member')
    return selected


def canonical_dossier_bytes(value):
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                       separators=(',', ':')) + '\n').encode('ascii')


def canonical_dossier_digest(value):
    return hashlib.sha256(canonical_dossier_bytes(value)).hexdigest()


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError('Duplicate canonical dossier JSON key')
        result[key] = value
    return result


def parse_canonical_dossier(raw):
    if not isinstance(raw, bytes) or len(raw) > 2 * 1024 * 1024:
        raise RuntimeError('Invalid canonical dossier size')
    result = json.loads(raw, object_pairs_hook=_unique_json,
                        parse_constant=lambda _: (_ for _ in ()).throw(RuntimeError('Invalid dossier numeric constant')))
    if not isinstance(result, dict) or canonical_dossier_bytes(result) != raw:
        raise RuntimeError('External dossier is not exact canonical JSON')
    return result


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _git_sha(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{40}', value) is not None


def _oci_identity(value):
    return isinstance(value, str) and re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None


def _positive_size(value):
    return type(value) is int and value > 0


CANONICAL_GIT_SOURCE_MATERIAL = "runtime-provenance/current/canonical-git-source.zip"


def verify_full_git_source_archive(archive, revision, tree, root=ROOT):
    """Canonical rootless Git source ZIP, not just corresponding-source subset."""
    archive = archive.absolute()
    if archive.resolve(strict=True) != archive or not archive.is_file() or archive.is_symlink():
        raise RuntimeError('Exact full Git source archive must be a regular nonlinked file')
    if not _git_sha(revision) or not _git_sha(tree):
        raise RuntimeError('Invalid exact source revision/tree')
    actual_tree = subprocess.check_output(['git', 'rev-parse', revision + '^{tree}'], cwd=root, text=True).strip()
    if actual_tree != tree:
        raise RuntimeError('Actual Git source tree differs')
    raw = subprocess.check_output(['git', 'ls-tree', '-r', '-z', '--full-tree', revision], cwd=root)
    expected = {}
    for entry in raw.split(b'\0'):
        if not entry:
            continue
        metadata, name = entry.split(b'\t', 1)
        mode, kind, blob = metadata.decode('ascii').split()
        name = name.decode('utf-8')
        path = PurePosixPath(name)
        if (kind != 'blob' or mode not in {'100644', '100755'} or not _git_sha(blob)
                or path.is_absolute() or '..' in path.parts or path.as_posix() != name
                or '\\' in name or private_source_path(name) or name in expected):
            raise RuntimeError('Invalid or private committed source member')
        expected[name] = (mode, blob)
    if not expected:
        raise RuntimeError('Empty exact Git source tree')
    observed = {}
    names = set()
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            name = info.filename
            path = PurePosixPath(name)
            if (name in names or path.is_absolute() or '..' in path.parts or '\\' in name
                    or (not info.is_dir() and private_source_path(name))):
                raise RuntimeError('Unsafe or duplicate full Git source ZIP member')
            names.add(name)
            if info.is_dir():
                native_dos_dir = info.create_system == 0 and info.external_attr == 16
                unix_dir = info.create_system == 3 and (info.external_attr >> 16) == 0o40755
                # Git includes directory entries for public knowledge files under backend/data.
                # Only accept empty ancestors of already checked tracked files.
                if (info.file_size or not (native_dos_dir or unix_dir)
                        or not any(item.startswith(name) for item in expected)):
                    raise RuntimeError('Unlisted or nonregular full source directory')
                continue
            if name not in expected:
                raise RuntimeError('Unexpected full Git source ZIP member')
            mode, blob = expected[name]
            # Native Git archive uses DOS 0 for a non-executable regular file
            # and Unix mode 100755 for executables. The committed Git tree,
            # not absent DOS Unix bits, establishes the exact tracked mode.
            native_dos_file = mode == '100644' and info.create_system == 0 and info.external_attr == 0
            unix_file = info.create_system == 3 and info.external_attr == int(mode, 8) << 16
            if not (native_dos_file or unix_file):
                raise RuntimeError('Full Git source member is not an exact native Git mode representation')
            git_digest = hashlib.sha1(b'blob ' + str(info.file_size).encode('ascii') + b'\0')
            content_digest = hashlib.sha256()
            count = 0
            with z.open(info) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    count += len(chunk)
                    git_digest.update(chunk)
                    content_digest.update(chunk)
            if count != info.file_size or git_digest.hexdigest() != blob:
                raise RuntimeError('Full Git source member bytes differ from committed blob')
            observed[name] = {'mode': mode, 'blob': blob, 'bytes': count,
                              'sha256': content_digest.hexdigest()}
    if observed.keys() != expected.keys():
        raise RuntimeError('Full Git source ZIP is missing committed material')
    return {'revision': revision, 'tree': tree, 'archive': {
        'bytes': archive.stat().st_size, 'sha256': checksum(archive),
        'tracked_files': len(observed), 'tracked_members_sha256': canonical_dossier_digest(observed)}}


# Docker 28 image inspect emits these unset container fields even when absent
# from the OCI image config. Do not normalize values actually present in OCI.
_INSPECT_DEFAULTS = {
    'AttachStderr': False, 'AttachStdin': False, 'AttachStdout': False,
    'Domainname': '', 'Entrypoint': None, 'Hostname': '', 'Image': '',
    'OnBuild': None, 'OpenStdin': False, 'StdinOnce': False, 'Tty': False, 'Volumes': None,
}


def archive_config_matches(config, inspected):
    if not isinstance(config, dict) or not isinstance(inspected, dict):
        return False
    expected = dict(config)
    for key in inspected.keys() - config.keys():
        if key not in _INSPECT_DEFAULTS:
            return False
        expected[key] = _INSPECT_DEFAULTS[key]
    return json.dumps(expected, sort_keys=True) == json.dumps(inspected, sort_keys=True)


def verify_preseal_archive(archive_path, images, revision):
    """Bind exact four actual inspected images to all byte-verified source layers."""
    archive_path = archive_path.absolute()
    if archive_path.resolve(strict=True) != archive_path or not archive_path.is_file() or archive_path.is_symlink():
        raise RuntimeError('Exact pre-seal archive must be a regular nonlinked file')
    if set(images) != set(CURRENT_SOURCE_ROLES) or not _git_sha(revision):
        raise RuntimeError('Expected exact four actual inspected images and source revision')
    result, expected_layers, expected_configs = {}, {}, set()
    with tarfile.open(archive_path) as archive:
        entries = json.load(archive.extractfile('manifest.json'))
        if len(entries) != len(CURRENT_SOURCE_ROLES):
            raise RuntimeError('Unexpected image count in pre-seal archive')
        used = set()
        for service in CURRENT_SOURCE_ROLES:
            image = images[service]
            layers = image['RootFS']['Layers']
            if (not _oci_identity(image['Id']) or not layers or not all(_oci_identity(d) for d in layers)
                    or (image['Os'], image['Architecture']) != ('linux', 'amd64')
                    or image['Config']['Labels'].get('org.opencontainers.image.revision') != revision):
                raise RuntimeError('Actual image source, platform or identity differs: ' + service)
            matched = []
            for number, entry in enumerate(entries):
                config_raw = archive.extractfile(entry['Config']).read()
                config = json.loads(config_raw)
                if (config['rootfs']['diff_ids'] == layers and archive_config_matches(config['config'], image['Config'])
                        and config.get('architecture') == 'amd64' and config.get('os') == 'linux'):
                    matched.append((number, entry, config_raw))
            if len(matched) != 1 or matched[0][0] in used:
                raise RuntimeError('Actual image config/diff-ID not uniquely present: ' + service)
            number, entry, config_raw = matched[0]
            used.add(number)
            expected_configs.add(entry['Config'])
            if len(entry['Layers']) != len(layers):
                raise RuntimeError('Actual pre-seal ordered layer count differs')
            for layer_name, identity in zip(entry['Layers'], layers, strict=True):
                if layer_name in expected_layers and expected_layers[layer_name] != identity:
                    raise RuntimeError('Conflicting expected layer byte identity')
                expected_layers[layer_name] = identity
            result[service] = {'id': image['Id'], 'layers': layers,
                               'config_digest': 'sha256:' + hashlib.sha256(config_raw).hexdigest(),
                               'revision': revision, 'platform': 'linux/amd64'}
        if len(used) != len(entries):
            raise RuntimeError('Unreferenced actual pre-seal image')
    seen, outer_names = set(), set()
    with tarfile.open(archive_path, 'r|*') as archive:
        for member in archive:
            name = member.name.rstrip('/')
            p = PurePosixPath(name)
            if (p.is_absolute() or '..' in p.parts or p.as_posix() != name or '\\' in name
                    or name in outer_names or not (member.isdir() or member.isfile())):
                raise RuntimeError('Unsafe, duplicate or unsupported outer image archive member')
            outer_names.add(name)
            if name not in expected_layers:
                continue
            if name in seen or not member.isfile():
                raise RuntimeError('Duplicate or nonregular actual image layer')
            seen.add(member.name)
            raw = io.BufferedReader(archive.extractfile(member))
            stream = gzip.GzipFile(fileobj=raw) if raw.peek(2)[:2] == b'\x1f\x8b' else raw
            if 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest() != expected_layers[member.name]:
                raise RuntimeError('Actual pre-seal image layer bytes differ')
    if seen != expected_layers.keys() or not {'manifest.json', *expected_configs} <= outer_names:
        raise RuntimeError('Missing actual pre-seal archive layer or configuration')
    if len({row['id'] for row in result.values()}) != len(CURRENT_SOURCE_ROLES):
        raise RuntimeError('Roles must bind four distinct actual images')
    return {'archive': {'bytes': archive_path.stat().st_size, 'sha256': checksum(archive_path)},
            'images': result, 'ordered_layer_bytes_verified': True}


def stage_canonical_git_source_material(folder, archive, identity, root=ROOT):
    folder = folder.absolute()
    if not folder.is_dir() or folder.resolve(strict=True) != folder or folder.is_symlink():
        raise RuntimeError('Exact ordinary source collection directory required')
    actual = verify_full_git_source_archive(archive, identity['revision'], identity['tree'], root=root)
    if actual != identity:
        raise RuntimeError('Original canonical Git source archive identity changed')
    target = folder / CANONICAL_GIT_SOURCE_MATERIAL
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.resolve(strict=True) != target.parent or target.resolve() != target:
        raise RuntimeError('Invalid canonical Git source material destination')
    with archive.open('rb') as stream, target.open('xb') as output:
        shutil.copyfileobj(stream, output)
    if verify_full_git_source_archive(target, identity['revision'], identity['tree'], root=root) != identity:
        raise RuntimeError('Collected canonical Git source material changed')
    return target


def verify_canonical_git_source_material(folder, identity, root=ROOT):
    target = folder.resolve() / CANONICAL_GIT_SOURCE_MATERIAL
    actual = verify_full_git_source_archive(target, identity['revision'], identity['tree'], root=root)
    if actual != identity:
        raise RuntimeError('Collected canonical full Git source material identity differs')
    return actual


def source_core_identity(folder, source):
    """Exact pre-dossier material set; no manifest/dossier/ZIP self-reference."""
    folder = folder.resolve()
    if source_profile(source.get('profile', LEGACY_PYTHON_PROFILE)) != PGVECTOR_PYTHON_PROFILE:
        raise RuntimeError('Current source core requires explicit profile')
    paths = rebuild_materials(folder, profile=PGVECTOR_PYTHON_PROFILE)
    known = source['downloads']
    locks = source['review_supplements']['native_rust_source_locks']
    for name in {*known, *locks}:
        path = folder / name
        if (not path.is_relative_to(folder) or path.resolve() != path or not path.is_file()
                or private_source_path(name) or path.relative_to(folder).as_posix() != name):
            raise RuntimeError('Invalid core source file')
        paths.add(path)
    rows = {}
    for path in sorted(paths):
        name = path.relative_to(folder).as_posix()
        if name in {'manifest.json', 'SHA256SUMS'}:
            raise RuntimeError('Core source inventory cannot contain final manifest or sums')
        digest = checksum(path)
        if name in known and known[name]['sha256'] != digest:
            raise RuntimeError('Actual source download changed before dossier')
        if name in locks and locks[name]['sha256'] != digest:
            raise RuntimeError('Actual source lock changed before dossier')
        rows[name] = {'bytes': path.stat().st_size, 'sha256': digest}
    generated = material_inventory(folder, profile=PGVECTOR_PYTHON_PROFILE)
    if generated != source['materials']:
        raise RuntimeError('Generated actual license/source material differs')
    return source_core_identity_from_rows(rows, source)


def source_core_identity_from_rows(rows, source, *, revision=None):
    """Public or private core inventory of ACTUALLY hash-checked members.

    Anonymous consumer supplies rows from real ZIP bytes and keeps its
    original exact project/source/material inventories and CRC checks.
    """
    if source_profile(source.get('profile', LEGACY_PYTHON_PROFILE)) != PGVECTOR_PYTHON_PROFILE or not rows:
        raise RuntimeError('Missing exact current source core inventory')
    for name, row in rows.items():
        p = PurePosixPath(name)
        if (name in {'manifest.json', 'SHA256SUMS'} or p.is_absolute() or
                p.as_posix() != name or '..' in p.parts or private_source_path(name)
                or (name.startswith('project/') and private_source_path(name.removeprefix('project/')))
                or not _sha256(row['sha256']) or type(row['bytes']) is not int or row['bytes'] < 0):
            raise RuntimeError('Invalid actual source core row')
    canonical_archive = source['candidate_context']['actual_source']['archive']
    if (rows.get(CANONICAL_GIT_SOURCE_MATERIAL) != {'bytes': canonical_archive['bytes'], 'sha256': canonical_archive['sha256']}
            or source['materials'].get(CANONICAL_GIT_SOURCE_MATERIAL) != canonical_archive['sha256']):
        raise RuntimeError('Original canonical Git ZIP is missing or differs from current core provenance')
    expected = {}
    for identities in ({name: value['sha256'] for name, value in source['downloads'].items()},
                       source['materials'], {name: value['sha256'] for name, value in
                                              source['review_supplements']['native_rust_source_locks'].items()}):
        for name, digest in identities.items():
            if name in expected and expected[name] != digest:
                raise RuntimeError('Conflicting collected source core identities')
            expected[name] = digest
    if any(rows.get(name, {}).get('sha256') != digest for name, digest in expected.items()):
        raise RuntimeError('Actual source core row differs from collected source/material identities')
    if any(rows[name]['bytes'] != value['bytes'] for name, value in source['downloads'].items() if 'bytes' in value):
        raise RuntimeError('Actual source core download length differs')
    if any(name not in expected and not name.startswith('project/') for name in rows):
        raise RuntimeError('Unexpected actual core source file')
    project_names = {name.removeprefix('project/') for name in rows if name.startswith('project/')}
    if required_project_files(project_names, profile=PGVECTOR_PYTHON_PROFILE, revision=revision) != project_names:
        raise RuntimeError('Unexpected current corresponding project rebuild inventory')
    # Core metadata also binds the actual official source identities/URLs,
    # source receipts and collected role inventories. The later embedded
    # dossier is excluded explicitly, not by a blanket prefix or wild card.
    metadata = {key: value for key, value in source.items()
                if key not in {'final_source_dossier', 'final_source_dossier_sha256', 'dossier_state'}}
    return {'members': len(rows), 'sha256': canonical_dossier_digest(rows),
            'metadata_sha256': canonical_dossier_digest(metadata)}


def verify_reviewed_postgres_evidence(root):
    """Validate recovered official material without executing an image.

    This does NOT establish a final candidate or that GPG already succeeded.
    The actual signed receipt and candidate/system/source gates remain separate.
    """
    files = {name: verified_postgres_evidence_file(root, name) for name in POSTGRES_REVIEWED_PUBLIC_OBJECTS}
    def read(name):
        return files[name].read_bytes()
    def doc(name):
        return json.loads(read(name))
    index = doc('official-pg-index.json')
    manifest = doc('official-pg-amd64-manifest.json')
    config = doc('official-pg-amd64-config.json')
    attest = doc('official-pg-amd64-attestation-manifest.json')
    prov = doc('official-pg-amd64-provenance.json')
    if (('sha256:' + checksum(files['official-pg-index.json'])) != POSTGRES_BASE_INDEX
            or ('sha256:' + checksum(files['official-pg-amd64-manifest.json'])) != POSTGRES_BASE_AMD64
            or ('sha256:' + checksum(files['official-pg-amd64-config.json'])) != POSTGRES_BASE_CONFIG):
        raise RuntimeError('Unexpected original PostgreSQL image identity')
    matched = [row for row in index['manifests'] if row.get('platform') == {'architecture': 'amd64', 'os': 'linux'}]
    if (len(matched) != 1 or matched[0]['digest'] != POSTGRES_BASE_AMD64 or
            matched[0]['annotations']['org.opencontainers.image.source'] != POSTGRES_RECIPE_SOURCE
            or manifest['config']['digest'] != POSTGRES_BASE_CONFIG or len(manifest['layers']) != 9
            or len(config['rootfs']['diff_ids']) != 9):
        raise RuntimeError('Official PostgreSQL index/platform/source mapping differs')
    att = [row for row in index['manifests']
           if row.get('annotations', {}).get('vnd.docker.reference.digest') == POSTGRES_BASE_AMD64]
    if len(att) != 1 or att[0]['digest'] != 'sha256:' + checksum(files['official-pg-amd64-attestation-manifest.json']):
        raise RuntimeError('Original PostgreSQL provenance manifest differs')
    pred = [row for row in attest['layers'] if row.get('annotations', {}).get('in-toto.io/predicate-type') == 'https://slsa.dev/provenance/v0.2']
    if (len(pred) != 1 or pred[0]['digest'] != 'sha256:' + checksum(files['official-pg-amd64-provenance.json'])
            or prov['predicateType'] != 'https://slsa.dev/provenance/v0.2'
            or not prov['subject'] or any(row['digest'].get('sha256') != POSTGRES_BASE_AMD64[7:] for row in prov['subject'])):
        raise RuntimeError('Original PostgreSQL SLSA subject differs')
    predicate = prov['predicate']
    if (predicate['invocation']['configSource']['uri'] != POSTGRES_RECIPE_SOURCE
            or predicate['invocation']['configSource']['entryPoint'] != 'Dockerfile'
            or not any(row.get('digest', {}).get('sha1') == POSTGRES_RECIPE_REVISION
                       and row.get('uri') == 'https://github.com/docker-library/postgres.git#' + POSTGRES_RECIPE_REVISION
                       for row in predicate['materials'])):
        raise RuntimeError('Official PostgreSQL recipe is not bound by the provenance material')
    environment = dict(v.split('=', 1) for v in config['config']['Env'])
    expected_env = {'PG_VERSION': '17.12', 'PG_SHA256': POSTGRES_SERVER_SHA256, 'GOSU_VERSION': '1.20'}
    if any(environment.get(k) != v for k, v in expected_env.items()):
        raise RuntimeError('Original PostgreSQL configure identity differs')
    recipe_rows = doc('official-pg-recipe-dir.json')
    recipe = {}
    for row in recipe_rows:
        name = row['name']
        raw = read('postgres-recipe/' + name)
        blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
        if row['type'] != 'file' or row['size'] != len(raw) or row['sha'] != blob or name in recipe:
            raise RuntimeError('Original PostgreSQL recipe Git blob differs')
        recipe[name] = blob
    if set(recipe) != {'Dockerfile', 'docker-entrypoint.sh', 'docker-ensure-initdb.sh'}:
        raise RuntimeError('Unexpected official PostgreSQL recipe directory inventory')
    dockerfile = read('postgres-recipe/Dockerfile')
    if not all(line.encode() in dockerfile.splitlines() for line in (
            'ENV PG_VERSION 17.12', 'ENV PG_SHA256 ' + POSTGRES_SERVER_SHA256, 'ENV GOSU_VERSION 1.20')):
        raise RuntimeError('Official PostgreSQL recipe and actual config differ')
    gosu = verify_small_base_layer(root, manifest, config, 2, {'usr/local/bin/gosu'})['usr/local/bin/gosu']
    if not gosu.startswith(b'\x7fELF') or hashlib.sha256(gosu).hexdigest() != GOSU_ORIGINAL_BINARY_SHA256:
        raise RuntimeError('Original PostgreSQL Gosu ELF differs')
    entry = verify_small_base_layer(root, manifest, config, 7, {
        'usr/local/bin/docker-entrypoint.sh', 'usr/local/bin/docker-ensure-initdb.sh'})
    if any(content != read('postgres-recipe/' + Path(name).name) for name, content in entry.items()):
        raise RuntimeError('Original PostgreSQL installed script differs from actual recipe')
    release = doc('official-gosu-release-metadata.json')
    tag = doc('official-gosu-tag-1.20.json')
    asset = [row for row in release['assets'] if row['name'] == 'gosu-amd64']
    if (tag['ref'] != 'refs/tags/1.20' or tag['object'] != {
            'sha': GOSU_SOURCE_REVISION, 'type': 'commit', 'url': 'https://api.github.com/repos/tianon/gosu/git/commits/' + GOSU_SOURCE_REVISION}
            or len(asset) != 1 or asset[0]['size'] != len(gosu)
            or asset[0]['digest'] != 'sha256:' + GOSU_ORIGINAL_BINARY_SHA256):
        raise RuntimeError('Official Gosu release and tag identity differs')
    original = doc('actual-gosu-original-base-buildinfo-sanitized.json')
    if (original['runtime_toolchain'] != GOSU_ORIGINAL_TOOLCHAIN
            or original['source_commit_via_official_release_tag'] != GOSU_SOURCE_REVISION
            or not original['actual_release_asset_matches_layer'] or original['elf_executed']):
        raise RuntimeError('Original Gosu actual static build identity differs')
    lock = read('gosu-metadata/go.sum')
    if lock != read('gosu-sumdb-evidence/sumdb-go.sum'):
        raise RuntimeError('Original and native official sumdb reconstructed locks differ')
    locked = {}
    for line in lock.decode('ascii').splitlines():
        module, version, value = line.split()
        if (module, version) in locked:
            raise RuntimeError('Duplicate Go source lock')
        locked[module, version] = value
    modules = [('github.com/moby/sys/user', 'v0.4.1', 'github.com-moby-sys-user-v0.4.1'),
               ('golang.org/x/sys', 'v0.1.0', 'golang.org-x-sys-v0.1.0')]
    if set(locked) != {(m, v + suffix) for m, v, _ in modules for suffix in ('', '/go.mod')}:
        raise RuntimeError('Unexpected Gosu dependency closure')
    checked = [verify_reviewed_go_module(root, m, v, folder, locked) for m, v, folder in modules]
    if {(row['path'], row['version'], row['h1']) for row in original['dependencies']} != {
            (row['module'], row['version'], row['h1']) for row in checked}:
        raise RuntimeError('Original Gosu actual-linked Go modules differ')
    with tarfile.open(files['gosu-source.tar.gz']) as archive:
        for name in ('go.mod', 'go.sum', 'LICENSE'):
            member = archive.getmember('gosu-' + GOSU_SOURCE_REVISION + '/' + name)
            if not member.isfile() or archive.extractfile(member).read() != read('gosu-metadata/' + name):
                raise RuntimeError('Original Gosu source/notice differs')
    # The prior independent whole-archive receipt and exact SHA recorded every
    # member. Confirm the original licenses/version directly from those archives.
    for tar_name, prefix, names in (
            ('postgresql-17.12.tar.bz2', 'postgresql-17.12', {'COPYRIGHT': 'postgresql-17.12-original-notices/COPYRIGHT'}),
            ('go1.24.6.src.tar.gz', 'go', {'LICENSE': 'go-original-notices/LICENSE', 'PATENTS': 'go-original-notices/PATENTS'})):
        with tarfile.open(files['large-official-sources/' + tar_name]) as archive:
            for name, relative in names.items():
                member = archive.getmember(prefix + '/' + name)
                if not member.isfile() or archive.extractfile(member).read() != read('large-official-sources/' + relative):
                    raise RuntimeError('Original server/toolchain notice differs')
            marker = archive.extractfile(prefix + ('/VERSION' if prefix == 'go' else '/configure.ac')).read()
            if (prefix == 'go' and marker.splitlines()[0] != b'go1.24.6') or (
                    prefix != 'go' and not re.search(rb'AC_INIT\(\[PostgreSQL\],\s*\[17\.12\]', marker)):
                raise RuntimeError('Original server/toolchain version differs')
    return {'official_base_index': POSTGRES_BASE_INDEX, 'official_base_amd64': POSTGRES_BASE_AMD64,
            'official_base_config': POSTGRES_BASE_CONFIG, 'official_base_ordered_diffids': config['rootfs']['diff_ids'],
            'recipe_revision': POSTGRES_RECIPE_REVISION, 'recipe_blobs': recipe,
            'original_server_source_sha256': POSTGRES_SERVER_SHA256,
            'original_gosu_sha256': GOSU_ORIGINAL_BINARY_SHA256, 'original_gosu_source_revision': GOSU_SOURCE_REVISION,
            'original_gosu_toolchain': GOSU_ORIGINAL_TOOLCHAIN,
            'original_gosu_toolchain_source_sha256': GOSU_ORIGINAL_TOOLCHAIN_SHA256,
            'original_gosu_modules': checked, 'original_public_objects_verified': len(files),
            'original_gosu_independent_signature_verified': False,
            'actual_final_postgres_image_verified': False, 'full_candidate_source_complete': False,
            'pgvector_reviewed_builder': PGVECTOR_REVIEWED_BUILDER}


def gosu_toolchain_source_requirement(observed, archive=None):
    """Require the actual observed Go runtime's immutable official source."""
    if observed not in GOSU_GO_UPSTREAM_SOURCE_PINS:
        raise RuntimeError('New actual Gosu Go toolchain source identity is UNBOUND')
    url, length, digest = GOSU_GO_UPSTREAM_SOURCE_PINS[observed]
    if archive is None:
        raise RuntimeError('Actual Gosu Go toolchain source archive is UNBOUND')
    archive = archive.absolute()
    if archive.resolve(strict=True) != archive or archive.is_symlink():
        raise RuntimeError('Actual Go source archive must be a regular nonlinked file')
    if not archive.is_file() or archive.stat().st_size != length or checksum(archive) != digest:
        raise RuntimeError('Actual Gosu Go toolchain source archive differs')
    notices = {}
    with tarfile.open(archive) as source:
        version = source.getmember('go/VERSION')
        if not version.isfile() or source.extractfile(version).read().splitlines()[0].decode('ascii') != observed:
            raise RuntimeError('Actual Gosu Go source VERSION differs')
        for name in ('LICENSE', 'PATENTS'):
            member = source.getmember('go/' + name)
            if not member.isfile():
                raise RuntimeError('Missing original Go source notice')
            content = source.extractfile(member).read()
            notices[name] = {'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
    return {'version': observed, 'url': url, 'bytes': length, 'source_sha256': digest, 'notices': notices}


def stage_current_go_source(collector, archive, proof):
    """Add new actual linked Go source only after exact upstream proof."""
    checked = gosu_toolchain_source_requirement(proof['version'], archive)
    if checked != proof:
        raise RuntimeError('Actual linked Go source proof differs')
    relative = 'postgres-source/' + proof['version'] + '.src.tar.gz'
    target = collector.root / relative
    if target.resolve() != target:
        raise RuntimeError('Unexpected current Go source path')
    if target.exists():
        if checksum(target) != proof['source_sha256'] or target.stat().st_size != proof['bytes']:
            raise RuntimeError('Existing current Go source differs')
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open('rb') as incoming, target.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing)
        if checksum(target) != proof['source_sha256'] or target.stat().st_size != proof['bytes']:
            raise RuntimeError('Staged current Go source differs')
    collector.downloads[relative] = {'url': proof['url'], 'sha256': proof['source_sha256'],
                                     'bytes': proof['bytes'], 'upstream_checksum': proof['source_sha256'],
                                     'algorithm': 'sha256', 'immutable_reference': True}
    with tarfile.open(target) as source:
        for name, expected in proof['notices'].items():
            raw = source.extractfile('go/' + name).read()
            dest = collector.root / 'licenses/postgres' / proof['version'] / name
            if dest.resolve() != dest:
                raise RuntimeError('Unexpected current Go notice path')
            if len(raw) != expected['bytes'] or hashlib.sha256(raw).hexdigest() != expected['sha256']:
                raise RuntimeError('Actual current Go original notice differs')
            if dest.exists() and dest.read_bytes() != raw:
                raise RuntimeError('Existing current Go notice differs')
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open('xb') as stream:
                    stream.write(raw)


POSTGRES_PUBLIC_SOURCE_PAYLOADS = {
    'large-official-sources/postgresql-17.12.tar.bz2': ('postgresql-17.12.tar.bz2',
        'https://ftp.postgresql.org/pub/source/v17.12/postgresql-17.12.tar.bz2'),
    'large-official-sources/go1.24.6.src.tar.gz': ('go1.24.6.src.tar.gz',
        'https://go.dev/dl/go1.24.6.src.tar.gz'),
    'gosu-source.tar.gz': ('gosu-' + GOSU_SOURCE_REVISION + '.tar.gz',
        'https://codeload.github.com/tianon/gosu/tar.gz/' + GOSU_SOURCE_REVISION),
    'gosu-amd64.asc': ('gosu-amd64.asc',
        'https://github.com/tianon/gosu/releases/download/1.20/gosu-amd64.asc'),
    'gosu-release-public-key.asc': ('gosu-release-public-key.asc',
        'https://keys.openpgp.org/vks/v1/by-fingerprint/' + GOSU_KEY_FINGERPRINT),
    'postgresql-17.12.tar.bz2.sha256': ('postgresql-17.12.tar.bz2.sha256',
        'https://ftp.postgresql.org/pub/source/v17.12/postgresql-17.12.tar.bz2.sha256'),
}
for _name in ('Dockerfile', 'docker-entrypoint.sh', 'docker-ensure-initdb.sh', 'LICENSE'):
    _source = ('LICENSE' if _name == 'LICENSE' else '17/alpine3.24/' + _name)
    POSTGRES_PUBLIC_SOURCE_PAYLOADS['postgres-recipe/' + _name] = (
        'recipe/' + _name, 'https://raw.githubusercontent.com/docker-library/postgres/' +
        POSTGRES_RECIPE_REVISION + '/' + _source)
for _module, _version, _folder in (
        ('github.com/moby/sys/user', 'v0.4.1', 'github.com-moby-sys-user-v0.4.1'),
        ('golang.org/x/sys', 'v0.1.0', 'golang.org-x-sys-v0.1.0')):
    for _extension in ('zip', 'mod', 'info'):
        POSTGRES_PUBLIC_SOURCE_PAYLOADS['gosu-dependency-sources/' + _folder + '/source.' + _extension] = (
            'gosu-modules/' + _folder + '/source.' + _extension,
            'https://proxy.golang.org/' + _module + '/@v/' + _version + '.' + _extension)


def stage_postgres_source_materials(collector, evidence_root):
    """Stage only the exact known public sources, never original layer binaries.

    A successful staging receipt is NOT a complete final-image role receipt.
    """
    public_proof = verify_reviewed_postgres_evidence(evidence_root)
    for relative, (name, url) in POSTGRES_PUBLIC_SOURCE_PAYLOADS.items():
        src = verified_postgres_evidence_file(evidence_root, relative)
        result = 'postgres-source/' + name
        target = collector.root / result
        size, digest = POSTGRES_REVIEWED_PUBLIC_OBJECTS[relative]
        if target.resolve() != target or target.exists():
            raise RuntimeError('Unexpected PostgreSQL source destination')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.resolve() != target or target.exists():
            raise RuntimeError('Unexpected PostgreSQL source destination')
        with src.open('rb') as original, target.open('xb') as copied:
            shutil.copyfileobj(original, copied)
        if target.stat().st_size != size or checksum(target) != digest:
            raise RuntimeError('PostgreSQL staged source SHA differs')
        collector.downloads[result] = {'url': url, 'sha256': digest, 'bytes': size,
                                       'upstream_checksum': digest, 'algorithm': 'sha256',
                                       'immutable_reference': True}
    # Original terms and public native SumDB records are generated-material
    # inputs, not falsely described as new upstream downloads.
    terms = {
        'large-official-sources/postgresql-17.12-original-notices/COPYRIGHT': 'server/COPYRIGHT',
        'large-official-sources/go-original-notices/LICENSE': 'go1.24.6/LICENSE',
        'large-official-sources/go-original-notices/PATENTS': 'go1.24.6/PATENTS',
        'gosu-metadata/LICENSE': 'gosu/LICENSE',
        'gosu-dependency-sources/github.com-moby-sys-user-v0.4.1/LICENSE': 'moby-user/LICENSE',
        'gosu-dependency-sources/golang.org-x-sys-v0.1.0/LICENSE': 'x-sys/LICENSE',
        'gosu-dependency-sources/golang.org-x-sys-v0.1.0/PATENTS': 'x-sys/PATENTS',
        'postgres-recipe/LICENSE': 'recipe/LICENSE',
    }
    for relative, name in terms.items():
        target = collector.root / 'licenses/postgres' / name
        if target.resolve() != target or target.exists():
            raise RuntimeError('Unexpected PostgreSQL original notice destination')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.resolve() != target or target.exists():
            raise RuntimeError('Unexpected PostgreSQL original notice destination')
        target.write_bytes(verified_postgres_evidence_file(evidence_root, relative).read_bytes())
    provenance = collector.root / 'runtime-provenance/postgres/official-base'
    if provenance.resolve() != provenance or provenance.exists():
        raise RuntimeError('Unexpected PostgreSQL source provenance destination')
    provenance.mkdir(parents=True, exist_ok=False)
    for relative in ('official-pg-index.json', 'official-pg-amd64-manifest.json', 'official-pg-amd64-config.json',
                     'official-pg-amd64-attestation-manifest.json', 'official-pg-amd64-provenance.json',
                     'official-pg-recipe-dir.json', 'official-gosu-tag-1.20.json', 'official-gosu-release-metadata.json',
                     'actual-gosu-original-base-buildinfo-sanitized.json', 'gosu-sumdb-evidence/moby-user.lookup',
                     'gosu-sumdb-evidence/golang-x-sys.lookup', 'gosu-sumdb-evidence/sumdb-go.sum'):
        (provenance / Path(relative).name).write_bytes(verified_postgres_evidence_file(evidence_root, relative).read_bytes())
    (provenance / 'collection.json').write_text(json.dumps(public_proof, indent=2) + '\n', encoding='utf-8')
    return public_proof


def verify_approved_gosu_signature_receipt(receipt, expected_sha256=None):
    if not _sha256(expected_sha256):
        raise RuntimeError('Independent official Gosu GPG signature receipt is UNBOUND')
    if not isinstance(receipt, bytes) or hashlib.sha256(receipt).hexdigest() != expected_sha256:
        raise RuntimeError('Independent official Gosu signature receipt identity differs')
    data = json.loads(receipt, object_pairs_hook=_unique_json)
    expected = {
        'gosu-amd64': {'bytes': 1774474, 'sha256': GOSU_ORIGINAL_BINARY_SHA256},
        'gosu-amd64.asc': {'bytes': 566, 'sha256': POSTGRES_REVIEWED_PUBLIC_OBJECTS['gosu-amd64.asc'][1]},
        'gosu-release-public-key.asc': {'bytes': 34494, 'sha256': POSTGRES_REVIEWED_PUBLIC_OBJECTS['gosu-release-public-key.asc'][1]},
    }
    if (data.get('independent_signature_verified') is not True or data.get('gpg_exit') != 0
            or data.get('primary_fingerprint') != GOSU_KEY_FINGERPRINT
            or data.get('signing_fingerprint') != GOSU_KEY_FINGERPRINT
            or data.get('gpg_validsig') != 1 or data.get('gpg_goodsig') != 1
            or data.get('negative_status') != 0 or data.get('unknown_machine_status') != 0
            or data.get('fixed_inputs') != expected
            or data.get('repository') != 'WangJinyangX/langchain-trip-planner'
            or str(data.get('repository_id')) != '1346935542'
            or data.get('owner') != 'WangJinyangX'
            or data.get('branch') != 'validation/gosu-official-signature-r1'
            or data.get('source_parent') != 'fef0394421d323d4ad5a8661854099a2c0ea3868'
            or data.get('run_attempt') != 1 or not _git_sha(data.get('control_commit'))
            or not _git_sha(data.get('control_tree')) or not _git_sha(data.get('control_workflow_blob'))
            or not re.fullmatch(r'[1-9][0-9]*', str(data.get('run_id')))
            or data.get('isolated_gpg_cleanup_exit') != 0 or data.get('isolated_temp_removed') is not True
            or data.get('signature_version') != 4 or data.get('public_key_algorithm') != 1
            or data.get('hash_algorithm') != 10 or data.get('signature_class') != '00'
            or data.get('binary_executed') is not False or data.get('publication') is not False):
        raise RuntimeError('Independent official Gosu signature result is not the exact approved verdict')
    return {'receipt_sha256': expected_sha256, 'receipt_bytes': len(receipt),
            'control_commit': data['control_commit'], 'control_tree': data['control_tree'],
            'control_workflow_blob': data['control_workflow_blob'], 'run_id': str(data['run_id']),
            'primary_fingerprint': GOSU_KEY_FINGERPRINT, 'status': 'exact_detached_signature_verified'}


def parse_actual_gosu_buildinfo(raw):
    """Never infer a new runtime toolchain from Dockerfile FROM alone."""
    lines = raw.decode('utf-8').splitlines()
    if not lines:
        raise RuntimeError('Missing static Gosu build info')
    match = re.search(r': (go[0-9]+\.[0-9]+\.[0-9]+)$', lines[0])
    if not match:
        raise RuntimeError('Missing actual Gosu Go toolchain version')
    modules = []
    deps = []
    settings = {}
    paths = []
    for line in lines[1:]:
        row = line.strip().split('\t')
        if row[0] == 'path':
            paths.append(row[1])
        elif row[0] == 'mod':
            modules.append(row[1:])
        elif row[0] == 'dep':
            deps.append(row[1:])
        elif row[0] == 'build':
            setting, value = row[1].split('=', 1)
            if setting in settings:
                raise RuntimeError('Duplicate Gosu static build setting')
            settings[setting] = value
    if paths != ['github.com/tianon/gosu'] or len(modules) != 1 or modules[0][0] != 'github.com/tianon/gosu':
        raise RuntimeError('Actual Gosu executable module differs')
    if any(settings.get(k) != v for k, v in {'GOOS': 'linux', 'GOARCH': 'amd64',
                                              'CGO_ENABLED': '0', '-trimpath': 'true'}.items()):
        raise RuntimeError('Actual Gosu executable target/build settings differ')
    return {'toolchain': match[1], 'module': modules[0], 'dependencies': sorted(deps), 'settings': settings}


def verify_postgres_candidate_image(collector, image, official_proof, expected_revision, current_go_archive=None):
    """Future final-image identity check. This proof alone is not a gate pass."""
    info = json.loads(run('docker', 'image', 'inspect', image))[0]
    layers = info['RootFS']['Layers']
    base = official_proof['official_base_ordered_diffids']
    if (info['Id'] != image or not re.fullmatch(r'sha256:[a-f0-9]{64}', image)
            or len(layers) <= len(base) or layers[:len(base)] != base
            or not re.fullmatch(r'[a-f0-9]{40}', expected_revision)
            or info['Config']['Labels'].get('org.opencontainers.image.revision') != expected_revision):
        raise RuntimeError('Actual PostgreSQL final image source or ordered original base differs')
    for path, name in (('/usr/local/bin/docker-entrypoint.sh', 'docker-entrypoint.sh'),
                       ('/usr/local/bin/docker-ensure-initdb.sh', 'docker-ensure-initdb.sh')):
        if hashlib.sha256(docker(image, 'cat', path)).hexdigest() != POSTGRES_REVIEWED_PUBLIC_OBJECTS['postgres-recipe/' + name][1]:
            raise RuntimeError('Actual PostgreSQL installed entrypoint differs')
    actual_elf = docker(image, 'cat', '/usr/local/bin/gosu')
    if not actual_elf.startswith(b'\x7fELF') or len(actual_elf) > 32 * 1024 * 1024:
        raise RuntimeError('Unexpected actual Gosu executable object')
    if hashlib.sha256(actual_elf).hexdigest() == GOSU_ORIGINAL_BINARY_SHA256:
        raise RuntimeError('New exact built Gosu executable was not installed')
    # go version -m reads file metadata; it does not execute the ELF.
    go = shutil.which('go')
    if not go:
        raise RuntimeError('Standard Go static build info reader unavailable')
    with tempfile.TemporaryDirectory(prefix='trip-gosu-static-') as temporary:
        executable = Path(temporary) / 'gosu-elf'
        executable.write_bytes(actual_elf)
        static = parse_actual_gosu_buildinfo(run(go, 'version', '-m', str(executable)))
    installed = parse_actual_gosu_buildinfo(docker(image, 'cat', '/usr/local/share/tripplanner/gosu/gosu.buildinfo'))
    if static != installed:
        raise RuntimeError('Actual Gosu ELF does not match the recorded build metadata')
    if static['dependencies'] != GOSU_REBUILT_MODULES:
        raise RuntimeError('Actual new Gosu linked Go dependency closure changed')
    old_notice = POSTGRES_REVIEWED_PUBLIC_OBJECTS['gosu-metadata/LICENSE'][1]
    if hashlib.sha256(docker(image, 'cat', '/usr/local/share/tripplanner/gosu/LICENSE')).hexdigest() != old_notice:
        raise RuntimeError('Actual installed new Gosu original license differs')
    toolchain = gosu_toolchain_source_requirement(static['toolchain'], current_go_archive)
    return {'actual_final_postgres_image_id': image, 'ordered_layers': layers,
            'source_revision': expected_revision, 'new_gosu_elf_sha256': hashlib.sha256(actual_elf).hexdigest(),
            'new_gosu_buildinfo': static, 'new_gosu_toolchain_source': toolchain,
            'original_gosu_still_present_as_verified_lower_layer': True,
            'runtime_elf_executed': False, 'system_and_complete_source_gate_passed': False}


def pgvector_extension_sources(collector, image):
    """Collect exact extension provenance; not the complete PostgreSQL role."""
    info = json.loads(run('docker', 'image', 'inspect', image))[0]
    if info['Id'] != image or not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise RuntimeError('Postgres source collection requires the inspected immutable image ID')
    version = docker(image, 'pg_config', '--version').decode('ascii').strip()
    if version != 'PostgreSQL 17.12':
        raise RuntimeError('Unexpected PostgreSQL server identity')
    library = docker(image, 'pg_config', '--pkglibdir').decode('ascii').strip()
    share = docker(image, 'pg_config', '--sharedir').decode('ascii').strip()
    if library != '/usr/local/lib/postgresql' or share != '/usr/local/share/postgresql':
        raise RuntimeError('Unexpected official PostgreSQL installation layout')
    spec = PGVECTOR_EXTENSION
    source = collector.fetch(
        'https://codeload.github.com/pgvector/pgvector/tar.gz/' + spec['commit'],
        'postgres/pgvector-' + spec['commit'] + '.tar.gz', spec['sha256'])
    if source.stat().st_size != spec['bytes'] or checksum(source) != spec['sha256']:
        raise RuntimeError('Unexpected official pgvector source archive')
    expected = {}
    with tarfile.open(source) as archive:
        for name in ('LICENSE', 'README.md', 'vector.control'):
            member = archive.getmember(f'pgvector-{spec["commit"]}/{name}')
            if not member.isfile():
                raise RuntimeError('Unexpected original extension source member')
            expected[name] = archive.extractfile(member).read()
    if (hashlib.sha256(expected['LICENSE']).hexdigest() != spec['license_sha256']
            or b"default_version = '1.0.0'" not in expected['vector.control'].splitlines()):
        raise RuntimeError('Unexpected original extension license or control version')
    target = collector.root / 'runtime-provenance/postgres/pgvector'
    target.mkdir(parents=True, exist_ok=True)
    for name, content in expected.items():
        path = share + '/extension/vector.control' if name == 'vector.control' else '/usr/local/share/doc/pgvector/' + name
        if docker(image, 'cat', path) != content:
            raise RuntimeError('Installed pgvector original content differs: ' + name)
        (target / name).write_bytes(content)
    elf = library + '/vector.so'
    if docker(image, 'od', '-An', '-tx1', '-N4', elf).decode('ascii').split() != ['7f', '45', '4c', '46']:
        raise RuntimeError('Installed pgvector shared library is not ELF')
    digest = sha256_entries(docker(image, 'sha256sum', elf), 'pgvector shared library')
    if set(digest) != {elf}:
        raise RuntimeError('Unexpected pgvector shared library checksum output')
    bitcode = library + '/bitcode/vector.index.bc'
    bitcode_digest = sha256_entries(docker(image, 'sha256sum', bitcode), 'pgvector LLVM bitcode index')
    if (digest[elf] != PGVECTOR_REVIEWED_BUILDER['extension_sha256']
            or hashlib.sha256(expected['vector.control']).hexdigest() != PGVECTOR_REVIEWED_BUILDER['control_sha256']
            or hashlib.sha256(expected['LICENSE']).hexdigest() != PGVECTOR_REVIEWED_BUILDER['license_sha256']
            or bitcode_digest != {bitcode: PGVECTOR_REVIEWED_BUILDER['llvm21_bitcode_index_sha256']}):
        raise RuntimeError('Actual pgvector artifact differs from strict reviewed builder identity; new review required')
    record = {'profile': PGVECTOR_PYTHON_PROFILE, 'image_id': image,
              'ordered_layers': info['RootFS']['Layers'], 'server_version': version,
              'llvm21_bitcode_index_sha256': bitcode_digest[bitcode], 'builder_only_receipt': PGVECTOR_REVIEWED_BUILDER,
              'source': spec, 'library_sha256': digest[elf],
              'control_sha256': hashlib.sha256(expected['vector.control']).hexdigest(),
              'complete_postgres_role_source': False}
    (target / 'collection.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    return record


def _check_history(role, history, image, materials):
    if (history['image_id'] != image['id'] or history['ordered_layers'] != image['layers']
            or not history['databases'] or not history['packages']):
        raise RuntimeError('Actual historical package/source identity differs: ' + role)
    for row in history['databases']:
        index = row['layer_index']
        if (type(index) is not int or not 0 <= index < len(image['layers'])
                or row['diff_id'] != image['layers'][index]
                or materials.get(row['path']) != row['sha256']):
            raise RuntimeError('Actual historical package database differs: ' + role)
    return canonical_dossier_digest(history)


def derive_source_system_binding(source, candidate):
    if set(source['images']) != set(CURRENT_SOURCE_ROLES):
        raise RuntimeError('Current source manifest must cover exactly four base images')
    archive_sha = candidate['archive']['sha256']
    if (source['historical_debian']['archive_sha256'] != archive_sha
            or source['historical_alpine']['archive_sha256'] != archive_sha):
        raise RuntimeError('Package history does not describe this actual pre-seal archive')
    materials = source['materials']
    result = {}
    roles = {'agent': source['historical_debian'], **source['historical_alpine']['images']}
    if set(roles) != set(CURRENT_SOURCE_ROLES) or set(source['alpine']) != {'backend', 'frontend', 'postgres'}:
        raise RuntimeError('Exact current package history/source roles required')
    for role in CURRENT_SOURCE_ROLES:
        image = candidate['images'][role]
        collected = source['images'][role]
        if collected['id'] != image['id'] or collected['layers'] != image['layers']:
            raise RuntimeError('Actual collected source image differs: ' + role)
        if collected['labels']['org.opencontainers.image.revision'] != image['revision']:
            raise RuntimeError('Actual source revision differs: ' + role)
        packages = source['debian'] if role == 'agent' else source['alpine'][role]
        if not packages:
            raise RuntimeError('Missing actual current installed package inventory')
        result[role] = {'final_packages': len(packages),
                        'final_package_inventory_sha256': canonical_dossier_digest(packages),
                        'historical_source_sha256': _check_history(role, roles[role], image, materials)}
    libpq = source['libpq_corresponding_source']
    if (libpq['source'] != 'postgresql-17' or libpq['version'] != LIBPQ_DEBIAN_VERSION
            or not libpq['members'] or libpq['descriptor_members_verified'] is not True):
        raise RuntimeError('Missing complete actual system libpq corresponding source descriptor')
    descriptor = f'debian/postgresql-17_{LIBPQ_DEBIAN_VERSION}.dsc'
    if source['downloads'].get(descriptor, {}).get('sha256') != libpq['descriptor_sha256']:
        raise RuntimeError('Actual libpq source descriptor identity differs')
    for name, row in libpq['members'].items():
        download = source['downloads'].get('debian/' + name, {})
        if (download.get('sha256') != row['sha256'] or download.get('bytes') != row['bytes']):
            raise RuntimeError('Actual libpq source member identity differs')
    check_libpq_build_inputs(libpq['descriptor_sha256'], libpq['members'])
    result['libpq_source'] = libpq
    return result


def candidate_dossier_from_actual(*, actual_source, actual_candidate, actual_postgres,
                                  actual_extension, actual_official, actual_core, actual_system,
                                  signature_receipt, approved_signature_sha256):
    """Technical, non-publishing candidate dossier from actual verified receipts.

    Its output digest is *computed after* those artifacts exist. It cannot
    authorize publication; independent approval is a later external digest.
    """
    revision = actual_source['revision']
    arc = actual_source['archive']
    if not (_git_sha(revision) and _git_sha(actual_source['tree'])
            and _sha256(arc['sha256']) and _positive_size(arc['bytes'])
            and _positive_size(arc['tracked_files']) and _sha256(arc['tracked_members_sha256'])):
        raise RuntimeError('Incomplete exact full Git source identity')
    images = actual_candidate['images']
    archive = actual_candidate['archive']
    if (set(images) != set(CURRENT_SOURCE_ROLES) or not _sha256(archive['sha256'])
            or not _positive_size(archive['bytes'])
            or actual_candidate['ordered_layer_bytes_verified'] is not True):
        raise RuntimeError('Incomplete actual pre-seal archive identity')
    for role, image in images.items():
        if (not _oci_identity(image['id']) or not _oci_identity(image['config_digest'])
                or not image['layers'] or not all(_oci_identity(x) for x in image['layers'])
                or image['revision'] != revision or image['platform'] != 'linux/amd64'):
            raise RuntimeError('Actual role identity differs from the exact release source: ' + role)
    if len({row['id'] for row in images.values()}) != len(CURRENT_SOURCE_ROLES):
        raise RuntimeError('Actual role image identity is not distinct')
    pg = images['postgres']
    if (actual_postgres['actual_final_postgres_image_id'] != pg['id']
            or actual_postgres['ordered_layers'] != pg['layers'] or actual_postgres['source_revision'] != revision
            or actual_postgres['runtime_elf_executed'] is not False
            or not _sha256(actual_postgres['new_gosu_elf_sha256'])
            or actual_postgres['new_gosu_elf_sha256'] == GOSU_ORIGINAL_BINARY_SHA256):
        raise RuntimeError('Actual final PostgreSQL/Gosu source identity differs')
    go = actual_postgres['new_gosu_toolchain_source']
    go_version = actual_postgres['new_gosu_buildinfo']['toolchain']
    if go_version not in GOSU_GO_UPSTREAM_SOURCE_PINS:
        raise RuntimeError('Actual linked Go source identity is UNBOUND')
    url, length, digest = GOSU_GO_UPSTREAM_SOURCE_PINS[go_version]
    if (go['version'], go['url'], go['bytes'], go['source_sha256']) != (go_version, url, length, digest):
        raise RuntimeError('Actual new Gosu linked Go source proof differs')
    if set(go['notices']) != {'LICENSE', 'PATENTS'} or any(
            not _positive_size(row['bytes']) or not _sha256(row['sha256']) for row in go['notices'].values()):
        raise RuntimeError('Actual linked Go original notice identities missing')
    if (actual_official['official_base_index'] != POSTGRES_BASE_INDEX
            or actual_official['official_base_amd64'] != POSTGRES_BASE_AMD64
            or actual_official['official_base_config'] != POSTGRES_BASE_CONFIG
            or actual_official['official_base_ordered_diffids'] != POSTGRES_BASE_ORDERED_DIFFIDS
            or pg['layers'][:9] != POSTGRES_BASE_ORDERED_DIFFIDS
            or actual_official['original_server_source_sha256'] != POSTGRES_SERVER_SHA256
            or actual_official['original_gosu_sha256'] != GOSU_ORIGINAL_BINARY_SHA256
            or actual_official['original_gosu_toolchain_source_sha256'] != GOSU_ORIGINAL_TOOLCHAIN_SHA256
            or actual_official['original_public_objects_verified'] != len(POSTGRES_REVIEWED_PUBLIC_OBJECTS)):
        raise RuntimeError('Actual official PostgreSQL/Gosu source baseline differs')
    expected_modules = sorted([[row['module'], row['version'], row['h1']]
                               for row in actual_official['original_gosu_modules']])
    fixed_modules = GOSU_ORIGINAL_MODULES if revision in _HISTORICAL_BUNDLES else GOSU_REBUILT_MODULES
    settings = actual_postgres['new_gosu_buildinfo']['settings']
    if (expected_modules != GOSU_ORIGINAL_MODULES
            or actual_postgres['new_gosu_buildinfo']['dependencies'] != fixed_modules
            or any(settings.get(k) != v for k, v in {'GOOS': 'linux', 'GOARCH': 'amd64',
                                                    '-trimpath': 'true', 'CGO_ENABLED': '0'}.items())):
        raise RuntimeError('Actual linked Gosu module/target/source identity differs')
    if (actual_extension['image_id'] != pg['id'] or actual_extension['ordered_layers'] != pg['layers']
            or actual_extension['library_sha256'] != PGVECTOR_REVIEWED_BUILDER['extension_sha256']
            or actual_extension['control_sha256'] != PGVECTOR_REVIEWED_BUILDER['control_sha256']
            or actual_extension['llvm21_bitcode_index_sha256'] != PGVECTOR_REVIEWED_BUILDER['llvm21_bitcode_index_sha256']
            or actual_extension.get('source') != PGVECTOR_EXTENSION
            or actual_extension.get('builder_only_receipt') != PGVECTOR_REVIEWED_BUILDER):
        raise RuntimeError('Actual PostgreSQL extension/material identity differs')
    if (not _positive_size(actual_core['members']) or not _sha256(actual_core['sha256'])
            or not _sha256(actual_core['metadata_sha256'])):
        raise RuntimeError('Incomplete actual pre-dossier core source material set')
    if set(actual_system) != set(CURRENT_SOURCE_ROLES) | {'libpq_source'}:
        raise RuntimeError('Missing actual package/source evidence for current four roles')
    for role in CURRENT_SOURCE_ROLES:
        row = actual_system[role]
        if (not _positive_size(row['final_packages']) or not _sha256(row['final_package_inventory_sha256'])
                or not _sha256(row['historical_source_sha256'])):
            raise RuntimeError('Incomplete actual current package/source role: ' + role)
    signature = verify_approved_gosu_signature_receipt(signature_receipt, approved_signature_sha256)
    return {'schema': FINAL_SOURCE_DOSSIER_SCHEMA, 'profile': PGVECTOR_PYTHON_PROFILE,
            'scope': 'technical_candidate_nonpublication',
            'source': actual_source, 'candidate': actual_candidate, 'postgres': actual_postgres,
            'extension': actual_extension, 'official_postgres_source': actual_official,
            'source_core': actual_core, 'system_source': actual_system, 'gosu_signature': signature}


def verify_candidate_source_dossier(raw, **actual):
    document = parse_canonical_dossier(raw)
    expected = candidate_dossier_from_actual(**actual)
    if document != expected or raw != canonical_dossier_bytes(expected):
        raise RuntimeError('Candidate dossier differs from current actual source/archive/material evidence')
    return {'dossier_sha256': hashlib.sha256(raw).hexdigest(),
            'technical_candidate_verified': True, 'publication_authorized': False}


def verify_final_source_dossier(raw, approved_sha256, **actual):
    """Verify technical evidence AND independently supplied approved digest.

    No release command is run here. An external owner-controlled promotion
    must supply the independently approved SHA, never the manifest's own SHA.
    """
    if not _sha256(approved_sha256):
        raise RuntimeError('Independent final source dossier approval digest is UNBOUND')
    if hashlib.sha256(raw).hexdigest() != approved_sha256:
        raise RuntimeError('External approved final source dossier differs')
    candidate = verify_candidate_source_dossier(raw, **actual)
    return dict(candidate, externally_approved_digest_matches=True, publication_authorized=False)


def verify_public_dossier_binding(raw, expected_release_digest, *, current_source, current_core,
                                  released_images, source_manifest, signature_receipt_raw):
    """Public integrity only. A release manifest hash is NOT approval authority."""
    if not _sha256(expected_release_digest) or hashlib.sha256(raw).hexdigest() != expected_release_digest:
        raise RuntimeError('Published candidate dossier digest differs')
    document = parse_canonical_dossier(raw)
    if (document['schema'] != FINAL_SOURCE_DOSSIER_SCHEMA or document['profile'] != PGVECTOR_PYTHON_PROFILE
            or document['scope'] != 'technical_candidate_nonpublication' or document['source'] != current_source
            or document['source_core'] != current_core or set(released_images) != set(CURRENT_SOURCE_ROLES)):
        raise RuntimeError('Published exact source/core dossier binding differs')
    if (source_manifest.get('final_source_dossier_sha256') != expected_release_digest
            or canonical_dossier_bytes(source_manifest.get('final_source_dossier')) != raw
            or source_manifest.get('dossier_state') != 'TECHNICAL_CANDIDATE_NONPUBLICATION'):
        raise RuntimeError('Published source manifest and external release dossier differ')
    context = source_manifest['candidate_context']
    # Public integrity verification rechecks the complete technical structure
    # and exact signature receipt; pre-seal archive and actual source capture
    # were independently verified before seal, not falsely reconstructed here.
    actual = {'actual_source': current_source, 'actual_candidate': context['actual_candidate'],
              'actual_postgres': context['actual_postgres'], 'actual_extension': context['actual_extension'],
              'actual_official': context['actual_official'], 'actual_core': current_core,
              'actual_system': derive_source_system_binding(source_manifest, context['actual_candidate']),
              'signature_receipt': signature_receipt_raw,
              'approved_signature_sha256': context['approved_signature_sha256']}
    verify_candidate_source_dossier(raw, **actual)
    for role in CURRENT_SOURCE_ROLES:
        expected = document['candidate']['images'][role]
        actual = released_images[role]
        if (actual['base_id'] != expected['id'] or actual['base_layers'] != expected['layers']
                or actual['application_revision'] != current_source['revision']
                or expected['revision'] != current_source['revision']
                or actual['layers'][:-1] != expected['layers'] or not _oci_identity(actual['config_digest'])):
            raise RuntimeError('Published role base or one-layer sealed wrapper does not match candidate source dossier: ' + role)
    return {'dossier_sha256': expected_release_digest, 'public_integrity_binding_verified': True,
            'preseal_archive_reverified_by_public_consumer': False, 'publication_authorized': False}


def require_complete_postgres_source(dossier_raw=None, approved_sha256=None, **actual):
    """Current final release technical validation; external SHA is mandatory.

    Explicitly not a publication action or standalone authorization decision.
    The owner release workflow must supply the independently reviewed digest.
    """
    if dossier_raw is None or approved_sha256 is None:
        raise RuntimeError('PostgreSQL role source identity is UNBOUND: external final dossier and independent approval digest required')
    return verify_final_source_dossier(dossier_raw, approved_sha256, **actual)


def image_layer_databases(collector, archive_path, images, database_path, database_name):
    """Copy one package database from every byte-verified original image layer."""
    with tarfile.open(archive_path) as archive:
        entries = json.load(archive.extractfile('manifest.json'))
        layers, result = {}, {}
        for service, image in images.items():
            expected = image['RootFS']['Layers']
            matches = []
            for entry in entries:
                configuration = json.load(archive.extractfile(entry['Config']))
                if configuration['rootfs']['diff_ids'] == expected and archive_config_matches(configuration['config'], image['Config']):
                    matches.append(entry)
            if len(matches) != 1 or len(matches[0]['Layers']) != len(expected):
                raise RuntimeError('Layer archive does not uniquely describe the actual image: ' + service)
            for index, name in enumerate(matches[0]['Layers']):
                layers.setdefault(name, []).append((service, index, expected[index]))
            result[service] = {'image_id': image['Id'], 'ordered_layers': expected, 'databases': []}

    class HashedReader:
        def __init__(self, stream):
            self.stream, self.digest = stream, hashlib.sha256()

        def read(self, size=-1):
            content = self.stream.read(size)
            self.digest.update(content)
            return content

    seen = set()
    # Streaming twice over the existing archive avoids exporting/rebuilding images
    # or repeatedly seeking backwards through a large compressed archive.
    with tarfile.open(archive_path, 'r|*') as archive:
        for member in archive:
            if member.name not in layers:
                continue
            seen.add(member.name)
            raw = io.BufferedReader(archive.extractfile(member))
            stream = gzip.GzipFile(fileobj=raw) if raw.peek(2)[:2] == b'\x1f\x8b' else raw
            hashed = HashedReader(stream)
            databases = []
            with tarfile.open(fileobj=hashed, mode='r|') as layer:
                for item in layer:
                    if item.name.lstrip('./') == database_path and item.isfile():
                        databases.append(layer.extractfile(item).read())
            while hashed.read(1024 * 1024):
                pass
            if any('sha256:' + hashed.digest.hexdigest() != identity[2] for identity in layers[member.name]):
                raise RuntimeError('Layer bytes differ from the actual image diff-ID: ' + member.name)
            for service, index, diff_id in layers[member.name]:
                for content in databases:
                    relative = f'runtime-provenance/{service}/historical-layers/{index}-{database_name}.txt'
                    target = collector.root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                    result[service]['databases'].append({'layer_index': index, 'diff_id': diff_id,
                        'path': relative, 'sha256': hashlib.sha256(content).hexdigest()})
    if seen != layers.keys():
        raise RuntimeError('Layer archive is incomplete')
    if any(not row['databases'] for row in result.values()):
        raise RuntimeError('No historical ' + database_name + ' database for the selected image')
    return result


def historical_debian_packages(collector, archive_path, image):
    result = image_layer_databases(collector, archive_path, {'agent': image}, 'var/lib/dpkg/status', 'dpkg-status')['agent']
    packages = {}
    for database in result['databases']:
        for package in paragraphs((collector.root / database['path']).read_text(encoding='utf-8')):
            if package.get('Status') != 'install ok installed':
                continue
            source = re.fullmatch(r'(\S+)(?: \(([^)]+)\))?', package.get('Source', package['Package']))
            row = {'package': package['Package'], 'version': package['Version'], 'source': source[1],
                   'source_version': source[2] or package['Version']}
            packages[(row['package'], row['version'], row['source_version'])] = row
    result['packages'] = sorted(packages.values(), key=lambda row: (row['package'], row['version']))
    result['archive_sha256'] = checksum(archive_path)
    result['boundary'] = 'Every original Agent layer status database; exact Debian source versions are collected alongside any separately recorded downstream +trip patches.'
    return result


def historical_alpine_sources(collector, archive_path, images):
    """Read APK identities from every actual base layer, including later whiteouts."""
    result = image_layer_databases(collector, archive_path, images, 'lib/apk/db/installed', 'apk-installed')
    origins = set()
    source_root = ROOT / 'deploy/docker'
    busybox_lock = dict(line.split('=', 1) for line in (source_root / 'busybox-backport/source.lock').read_text().splitlines())
    openssl_lock = dict(line.split('=', 1) for line in (source_root / 'openssl-backport/source.lock').read_text().splitlines())
    curl_lock_path = source_root / 'curl-maintenance/source.lock'
    curl_lock = dict(line.split('=', 1) for line in curl_lock_path.read_text().splitlines())
    for service, row in result.items():
        versions = {}
        if service == 'postgres' and sum(
                db['layer_index'] == POSTGRES_RUNDEPS_LAYER for db in row['databases']) != 1:
            raise RuntimeError('Missing unique PostgreSQL meta package source layer')
        for database in row['databases']:
            raw = (collector.root / database['path']).read_bytes()
            for package in apk_inventory(collector, raw, service, database):
                identity = package['P'] + '=' + package['V']
                package = {key: package.get(key) for key in ('P', 'V', 'L', 'o', 'c', 'm', 'U', 'A', 'C')}
                if identity in versions and versions[identity] != package:
                    raise RuntimeError('Conflicting historical APK identity: ' + identity)
                versions[identity] = package
        packages = list(versions.values())
        missing = []
        for package in packages:
            if package['P'] in {'libcrypto3', 'libssl3', 'openssl'} and package['V'] == openssl_lock['PACKAGE_VERSION']:
                if package['o'] != 'openssl' or package['A'] != 'x86_64':
                    raise RuntimeError('Unexpected source identity for historical downstream OpenSSL APK')
            elif package['V'] == curl_lock['PACKAGE_VERSION']:
                if (package['P'] not in {'curl', 'libcurl'} or package['o'] != 'curl'
                        or package['A'] != 'x86_64' or package['L'] != 'curl'):
                    raise RuntimeError('Unexpected historical downstream Curl package identity')
                proof = collector.root / 'runtime-provenance' / service / 'curl' / 'source.lock'
                if not proof.is_file() or proof.read_bytes() != curl_lock_path.read_bytes():
                    raise RuntimeError('Historical downstream Curl requires verified current source provenance')
            elif package['c']:
                origins.add((package['o'], package['c']))
            elif package['o'] == 'busybox' and package['P'] in {'busybox', 'busybox-binsh', 'ssl_client'}:
                if package['V'] != busybox_lock['PACKAGE_VERSION'] + '-r0':
                    raise RuntimeError('Unknown historical downstream BusyBox: ' + package['P'] + '=' + package['V'])
            elif package['P'] != POSTGRES_RUNDEPS:
                missing.append(package)
        if missing:
            unknown = [package for package in missing if package['P'] not in NGINX_PACKAGES]
            if unknown:
                raise RuntimeError('Historical Alpine package lacks an immutable source recipe: '
                                   + ', '.join(p['P'] + '=' + p['V'] for p in unknown))
            environment = dict(value.split('=', 1) for value in images[service]['Config'].get('Env', []))
            validate_official_nginx_packages(missing, environment)
        row['packages'] = sorted(packages, key=lambda package: (package['P'], package['V']))
    before = set(collector.downloads)
    for origin, commit in sorted(origins):
        vendored = origin == 'busybox' and commit == busybox_lock['APKBUILD_COMMIT']
        alpine_recipe_sources(collector, origin, commit,
                              busybox_lock['APKBUILD_SHA256'] if vendored else None,
                              ROOT / 'deploy/docker/busybox-backport/aports-busybox.tar.gz'
                              if vendored else None)
    # Newly discovered lower-layer components retain their own notices alongside
    # the complete source archives; source-package labels do not replace them.
    for relative in sorted(set(collector.downloads) - before):
        path = collector.root / relative
        if relative.startswith('alpine/') and tarfile.is_tarfile(path):
            archive_notices(collector, path, 'historical-alpine-' + path.name)
    return {'archive_sha256': checksum(archive_path), 'images': result,
            'boundary': 'All exact original application-base layers and configuration, including packages removed or upgraded in later layers; input is a pre-seal Docker save archive.'}


def java_sources(collector, image):
    root = ROOT
    inventory = json.loads((root / 'tools/release/container-java-dependencies.json').read_bytes())
    if hashlib.sha256((root / 'business-backend/pom.xml').read_bytes().replace(b'\r\n', b'\n')).hexdigest() != inventory['pom_sha256_lf']:
        raise RuntimeError('Java dependency inventory requires fresh matching CI')
    coordinates_by_filename = {row['filename']: row for row in inventory['components']}
    release = docker(image, 'cat', '/opt/java/openjdk/release').decode()
    runtime = inventory['runtime_source']
    implementor = re.search(r'^IMPLEMENTOR_VERSION="([^"]+)', release, re.M).group(1)
    source_commit = re.search(r'^SOURCE="\.:git:([^"]+)', release, re.M).group(1)
    if implementor != runtime['implementor_version'] or not runtime['source_commit'].startswith(source_commit):
        raise RuntimeError('Java runtime differs from its reviewed source release')
    asset = runtime['archive']
    collector.fetch(asset['browser_download_url'], 'runtimes/' + asset['name'], asset['digest'].removeprefix('sha256:'))
    for field, repository in (('BUILD_SOURCE', 'temurin-build'),):
        commit = re.search(r'^' + field + r'="(?:\.:)?git:([^" ]+)', release, re.M).group(1)
        identity = collector.json(f'https://api.github.com/repos/adoptium/{repository}/commits/{commit}', f'indexes/{repository}-{commit}.json')
        if not identity['sha'].startswith(commit):
            raise RuntimeError('Java source revision prefix mismatch')
        collector.fetch(f'https://codeload.github.com/adoptium/{repository}/tar.gz/{commit}', f'runtimes/{repository}-{commit}.tar.gz', immutable=True)
    container = run('docker', 'create', image).decode().strip()
    jar_path = collector.root / 'application.jar'
    try:
        subprocess.run(['docker', 'cp', container + ':/app/app.jar', str(jar_path)], check=True, stdout=subprocess.DEVNULL)
    finally:
        subprocess.run(['docker', 'rm', container], check=True, stdout=subprocess.DEVNULL)
    packages = []
    embedded_modules = []
    missing_notices = []
    observed = set()
    with zipfile.ZipFile(jar_path) as application:
        for entry in application.namelist():
            if not entry.startswith('BOOT-INF/lib/') or not entry.endswith('.jar'):
                continue
            filename = Path(entry).name
            declared = coordinates_by_filename[filename]
            raw = application.read(entry)
            if hashlib.sha256(raw).hexdigest() != declared['sha256']:
                raise RuntimeError('Java dependency bytes differ from the reviewed inventory: ' + filename)
            observed.add(filename)
            with zipfile.ZipFile(io.BytesIO(raw)) as jar:
                props = [n for n in jar.namelist() if n.startswith('META-INF/maven/') and n.endswith('/pom.properties')]
                coordinates = {k: declared[k] for k in ('groupId', 'artifactId', 'version')}
                declared_modules = [dict(line.split('=', 1) for line in jar.read(p).decode().splitlines()
                                         if line.startswith(('groupId=', 'artifactId=', 'version='))) for p in props]
                if declared_modules and coordinates not in declared_modules:
                    raise RuntimeError('Outer Maven identity absent from embedded metadata: ' + filename)
                embedded_modules.extend(row for row in declared_modules if row != coordinates)
                name = coordinates['artifactId'] + '-' + coordinates['version']
                destination = collector.root / 'licenses/java' / name
                notices = 0
                for item in jar.namelist():
                    if item.upper().startswith('META-INF/') and re.search(r'(LICENSE|NOTICE|COPYING)', item.upper()) and not item.endswith('/'):
                        target = destination / item
                        if not target.resolve().is_relative_to(collector.root.resolve()):
                            raise ValueError('Java notice escapes the bundle')
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(jar.read(item))
                        notices += 1
                if not notices:
                    missing_notices.append(coordinates)
                packages.append(coordinates)
    if observed != set(coordinates_by_filename):
        raise RuntimeError('Java classpath differs from the reviewed inventory')
    sources = {(row['groupId'], row['artifactId'], row['version']): row for row in packages + embedded_modules}
    for row in sources.values():
        base = f'https://repo.maven.apache.org/maven2/{row["groupId"].replace(".", "/")}/{row["artifactId"]}/{row["version"]}/'
        name = row['artifactId'] + '-' + row['version']
        for suffix in ('.pom', '-sources.jar'):
            relative = f'java/{row["groupId"]}/{name}{suffix}'
            digest = collector.fetch(base + name + suffix + '.sha1', relative + '.sha1').read_text().split()[0]
            if not re.fullmatch(r'[a-f0-9]{40}', digest):
                raise RuntimeError('Maven source checksum unavailable: ' + name)
            collector.fetch(base + name + suffix, relative, digest, 'sha1')
    # Several published JARs omit separate license files. Preserve their actual
    # source headers and CI-resolved upstream declarations, with canonical terms.
    declarations = {(r['groupId'], r['artifactId'], r['version']): r['licenses'] for r in inventory['components']}
    terms_commit = '31846481de7ea17d92f2f46fad76abe58b2e9bb0'
    for row in missing_notices:
        name = row['artifactId'] + '-' + row['version']
        destination = collector.root / 'licenses/java' / name
        destination.mkdir(parents=True, exist_ok=True)
        declared = declarations[(row['groupId'], row['artifactId'], row['version'])]
        (destination / 'UPSTREAM-DECLARATION.json').write_text(json.dumps({'coordinates': row, 'licenses': declared,
            'source': 'Reviewed CycloneDX and checksum-verified upstream Maven POM/source JAR; binary JAR contains no separate notice'}, indent=2) + '\n', encoding='utf-8')
        shutil.copyfile(collector.root / 'java' / row['groupId'] / (name + '.pom'), destination / 'upstream.pom')
        if (row['groupId'], row['artifactId'], row['version']) == ('org.glassfish.expressly', 'expressly', '6.0.0'):
            # Upstream ships the EPL, GPL and Classpath Exception together in this release file.
            terms = collector.fetch(
                'https://raw.githubusercontent.com/eclipse-ee4j/expressly/28cb234b8df944c3e5fe4df0808a2ac78bb191f6/LICENSE.md',
                'licenses/java-terms/expressly-6.0.0-LICENSE.md',
                '6e1f002892b81cbe0647019b150c8a056efc1add565671a4f8af629b6cd2cc7b')
            shutil.copyfile(terms, destination / 'LICENSE.md')
            collector.fetch(
                'https://raw.githubusercontent.com/eclipse-ee4j/expressly/28cb234b8df944c3e5fe4df0808a2ac78bb191f6/NOTICE.md',
                'licenses/java/expressly-6.0.0/NOTICE.md',
                '0eb698671f779a65ecb692f219922f5c8adf999720cc31a2e5b7efd6585d920a')
        else:
            for license in declared:
                identifier = license['license']['id']
                if identifier not in ('Apache-2.0', 'BSD-3-Clause', 'CC0-1.0', 'MIT-0', 'EPL-2.0', 'LGPL-2.1-only'):
                    raise RuntimeError('Unreviewed Java license without original notice: ' + identifier)
                terms = collector.fetch(f'https://raw.githubusercontent.com/spdx/license-list-data/{terms_commit}/text/{identifier}.txt',
                                        'licenses/java-terms/' + identifier + '.txt')
                shutil.copyfile(terms, destination / (identifier + '.txt'))
        headers = []
        with zipfile.ZipFile(collector.root / 'java' / row['groupId'] / (name + '-sources.jar')) as archive:
            for member in archive.namelist():
                if member.endswith('.java'):
                    text = archive.read(member).decode('utf-8-sig')
                    header = re.match(r'\s*(/\*.*?\*/|(?://[^\n]*\n)+)', text, re.S)
                    if header:
                        headers.append(member + '\n' + header.group(0) + '\n')
        (destination / 'ORIGINAL-SOURCE-HEADERS.txt').write_text('\n'.join(headers), encoding='utf-8')
    return {'release': release, 'packages': packages, 'bundled_modules': embedded_modules}


def python_sources(collector, image, *, profile=LEGACY_PYTHON_PROFILE):
    profile = source_profile(profile)
    command = """
import importlib.metadata as m
import json
packages = []
for distribution in m.distributions():
    notices = {}
    for item in distribution.files or []:
        path = distribution.locate_file(item)
        if any(word in str(item).lower() for word in ('license', 'notice', 'copying')) and path.is_file() and path.stat().st_size < 2000000:
            notices[str(item)] = path.read_text(errors='replace')
    packages.append({'name': distribution.metadata['Name'], 'version': distribution.version,
        'license': distribution.metadata.get('License-Expression') or distribution.metadata.get('License'), 'notices': notices})
print(json.dumps(packages))
"""
    packages = json.loads(docker(image, 'python', '-c', command))
    scope = pgvector_python_scope(collector, image, packages) if profile == PGVECTOR_PYTHON_PROFILE else None
    for row in packages:
        folder = collector.root / 'licenses/python' / (row['name'] + '-' + row['version'])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'metadata.json').write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding='utf-8')
        info = collector.json(f'https://pypi.org/pypi/{row["name"]}/{row["version"]}/json', f'indexes/pypi-{row["name"]}-{row["version"]}.json')
        source = next((r for r in info['urls'] if r['packagetype'] == 'sdist'), None)
        if profile == PGVECTOR_PYTHON_PROFILE:
            require_pgvector_python_source(row, source)
        if source:
            path = collector.fetch(source['url'], 'python/' + source['filename'], source['digests']['sha256'])
            if profile == PGVECTOR_PYTHON_PROFILE:
                copy_pgvector_python_source_notice(collector, row, path, source)
        else:
            identity = row['name'].lower(), row['version']
            if identity not in PYTHON_SOURCE_RELEASES:
                raise RuntimeError('Missing Python source: ' + row['name'])
            repository, tag, commit = PYTHON_SOURCE_RELEASES[identity]
            row['source_release'] = {'repository': repository, 'tag': tag, 'commit': commit}
            if identity == ('ortools', '9.15.6755'):
                # Preserve the official license as a standalone file, outside the wheel metadata JSON.
                notice = row['notices'].get('ortools-9.15.6755.dist-info/licenses/LICENSE', '').encode('utf-8')
                if hashlib.sha256(notice).hexdigest() != 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30':
                    raise RuntimeError('Installed OR-Tools license differs from the reviewed upstream license')
                (folder / 'LICENSE').write_bytes(notice)
            if not row['notices']:
                if identity != ('flatbuffers', '25.12.19'):
                    raise RuntimeError('Permissive core notices unavailable: ' + row['name'])
                license_file = collector.fetch(f'https://raw.githubusercontent.com/{repository}/{commit}/LICENSE', 'licenses/python/' + row['name'] + '-' + row['version'] + '/UPSTREAM-LICENSE.txt')
                row['notices']['upstream/LICENSE'] = license_file.read_text()
            if row['name'].lower() == 'onnxruntime' and not any(name.endswith('/ThirdPartyNotices.txt') for name in row['notices']):
                raise RuntimeError('ONNX Runtime bundled notices unavailable')
            row['source_release']['url'] = f'https://github.com/{repository}/tree/{commit}'
            row['source_release']['distribution'] = 'Permissive core uses immutable official source access and unchanged installed notices; required bundled copyleft source is mirrored separately'
    info = json.loads(run('docker', 'image', 'inspect', image))[0]
    env = dict(e.split('=', 1) for e in info['Config']['Env'])
    version = env['PYTHON_VERSION']
    collector.fetch(f'https://www.python.org/ftp/python/{version}/Python-{version}.tar.xz', f'runtimes/Python-{version}.tar.xz', env['PYTHON_SHA256'])
    root = ROOT
    canonical = root / 'backend/security/cpython-backports'
    path = '/usr/local/share/tripplanner/cpython-backports/'
    provenance = {}
    for source in sorted(canonical.iterdir()):
        if source.suffix == '.patch' or source.name in ('patches.sha256', 'README.md'):
            content = docker(image, 'cat', path + source.name)
            if content != source.read_bytes():
                raise RuntimeError('Installed CPython source provenance differs from the project: ' + source.name)
            provenance[source.name] = content
    provenance['installed-files.sha256'] = docker(image, 'cat', path + 'installed-files.sha256')
    docker(image, 'sha256sum', '-c', path + 'installed-files.sha256')
    destination = collector.root / 'runtime-provenance/agent/cpython'
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in provenance.items():
        (destination / name).write_bytes(content)
    for component, hashes in (('pam', 'pam-userdb-sha256.txt'), ('dash', 'dash-sha256.txt')):
        canonical = root / f'backend/security/{component}-backport'
        path = f'/usr/local/share/tripplanner/{component}-backport/'
        destination = collector.root / 'runtime-provenance/agent' / component
        destination.mkdir(parents=True, exist_ok=True)
        for source in sorted(canonical.iterdir()):
            if source.is_file():
                content = docker(image, 'cat', path + source.name)
                if content != source.read_bytes():
                    raise RuntimeError(f'Installed {component} source provenance differs from the project: ' + source.name)
                (destination / source.name).write_bytes(content)
        content = docker(image, 'cat', path + hashes)
        docker(image, 'sha256sum', '-c', path + hashes)
        (destination / hashes).write_bytes(content)
    native = wheel_library_sources(collector, image, packages, profile=profile)
    result = {'packages': [{k: v for k, v in r.items() if k != 'notices'} for r in packages], 'native_libraries': native}
    if scope is not None:
        result['scope'] = scope
    return result


def archive_notices(collector, archive_path, component):
    with tarfile.open(archive_path) as archive:
        for member in archive.getmembers():
            if (not member.isfile() or len(Path(member.name).parts) > 4 or member.size > 2000000
                    or not re.fullmatch(r'(licen[cs]e|notice|copying|copyright)[^/]*', Path(member.name).name, re.I)):
                continue
            target = collector.root / 'licenses/native' / component / member.name
            if not target.resolve().is_relative_to(collector.root.resolve()):
                raise ValueError('Native notice escapes the bundle')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.extractfile(member).read())


def wheel_library_sources(collector, image, packages, *, profile=LEGACY_PYTHON_PROFILE):
    profile = source_profile(profile)
    if profile == PGVECTOR_PYTHON_PROFILE:
        expected = docker(image, 'cat', '/app/requirements-lock.txt')
        if installed_python_inventory(packages) != pgvector_lock_inventory(expected):
            raise RuntimeError('Native wheel source scope differs from reviewed current closure')
    root = ROOT
    recipe = json.loads((root / 'tools/release/container-wheel-sources.json').read_bytes())
    ortools = next(p for p in packages if p['name'].lower() == 'ortools')
    if ortools['version'] != recipe['ortools_version'] or ortools['source_release']['commit'] != recipe['upstream_source']:
        raise RuntimeError('OR-Tools wheel source recipe does not match the installed version')
    cmake = collector.fetch(recipe['recipe_url'], 'wheel-libraries/ortools-dependencies.CMakeLists.txt', recipe['recipe_sha256']).read_text()
    for row in recipe['github_sources']:
        block, = [b for b in re.findall(r'FetchContent_Declare\((.*?)\n\s*\)', cmake, re.S) if b.split()[0] == row['component']]
        block = '\n'.join(line for line in block.splitlines() if not line.lstrip().startswith('#'))
        repository = re.search(r'GIT_REPOSITORY\s+"?https://github.com/([^"\s]+?)\.git', block).group(1)
        ref = re.search(r'GIT_TAG\s+"?([^"\s]+)', block).group(1)
        if (repository, ref) != (row['repository'], row['ref']) or not re.fullmatch(r'[a-f0-9]{40}', row['commit']):
            raise RuntimeError('Bundled library source differs from the official OR-Tools recipe')
        for patch in re.findall(r'\$\{CMAKE_CURRENT_LIST_DIR\}/../../(patches/[^"\s]+)', block):
            collector.fetch(f'https://raw.githubusercontent.com/google/or-tools/{recipe["upstream_source"]}/{patch}', 'wheel-libraries/ortools/' + patch)
        path = collector.fetch(f'https://codeload.github.com/{repository}/tar.gz/{row["commit"]}', f'wheel-libraries/{row["component"]}-{row["commit"]}.tar.gz', immutable=True)
        archive_notices(collector, path, row['component'])
    eigen = collector.fetch(recipe['eigen']['url'], 'wheel-libraries/eigen-3.4.0.tar.gz')
    collector.fetch(f'https://raw.githubusercontent.com/google/or-tools/{recipe["upstream_source"]}/patches/eigen3-3.4.0.patch', 'wheel-libraries/ortools/patches/eigen3-3.4.0.patch')
    archive_notices(collector, eigen, 'eigen')
    program = """
import importlib.metadata as m
import json
from cryptography.hazmat.backends.openssl.backend import backend
from PIL import features
# This server uses image codecs, not Pillow's optional Tk GUI bridge. Probing
# every module attempts to load absent GUI libraries in the headless image.
names = [name for name in features.modules if name != 'tkinter']
names += list(features.codecs) + list(features.features)
print(json.dumps({'openssl': backend.openssl_version_text(),
    'pillow': {name: features.version(name) for name in names if features.check(name)},
    'pillow_optional_gui': {'tkinter': 'Not probed: outside the headless application capability'},
    'ortools_libraries': [str(f) for f in m.distribution('ortools').files if '/.libs/' in str(f)]}))
"""
    native = json.loads(docker(image, 'python', '-c', program))
    if profile == LEGACY_PYTHON_PROFILE:
        onnx = next(p for p in packages if p['name'].lower() == 'onnxruntime')
        onnx_recipe = recipe['onnxruntime']
        if (onnx['version'], onnx['source_release']['commit']) != (onnx_recipe['version'], onnx_recipe['commit']):
            raise RuntimeError('ONNX Runtime source recipe differs from installed package')
        dependencies = collector.fetch(onnx_recipe['deps_url'], 'wheel-libraries/onnxruntime-deps.txt', onnx_recipe['deps_sha256']).read_text()
        eigen = next(line for line in dependencies.splitlines() if line.startswith('eigen;')).split(';')
        if eigen[1:] != [onnx_recipe['eigen_url'], onnx_recipe['eigen_sha1']]:
            raise RuntimeError('ONNX Runtime Eigen source differs from its exact recipe')
        collector.fetch(eigen[1], 'wheel-libraries/onnxruntime-eigen.zip', eigen[2], 'sha1')
        native['onnxruntime_source_recipe'] = onnx_recipe
    version = re.fullmatch(r'OpenSSL (\d+\.\d+\.\d+) .+', native['openssl']).group(1)
    base = f'https://github.com/openssl/openssl/releases/download/openssl-{version}/openssl-{version}.tar.gz'
    digest = collector.fetch(base + '.sha256', f'indexes/openssl-{version}.sha256').read_text().split()[0]
    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise RuntimeError('OpenSSL release checksum unavailable')
    archive_notices(collector, collector.fetch(base, f'wheel-libraries/openssl-{version}.tar.gz', digest), 'openssl')
    native['ortools_source_recipe'] = recipe
    (collector.root / 'licenses/python-native-components.json').write_text(json.dumps(native, indent=2) + '\n', encoding='utf-8')
    return native


def npm_sources(collector, root):
    import base64
    packages = json.loads((root / 'frontend/package-lock.json').read_bytes())['packages']
    result = []
    for relative, row in packages.items():
        if not relative or row.get('dev'):
            continue
        algorithm, encoded = row['integrity'].split('-', 1)
        name = relative.rsplit('node_modules/', 1)[1]
        path = collector.fetch(row['resolved'], 'npm/' + name.replace('/', '__') + '-' + row['version'] + '.tgz', base64.b64decode(encoded).hex(), algorithm)
        with tarfile.open(path) as archive:
            notices = [m for m in archive.getmembers() if m.isfile() and re.search(r'(^|/)(licen[cs]e|notice|copying|copyright)[^/]*$', m.name, re.I)]
            if not notices:
                package = json.loads(archive.extractfile('package/package.json').read())
                if package.get('license') != 'MIT':
                    raise RuntimeError('Missing npm notices: ' + name)
                destination = collector.root / 'licenses/npm' / name
                destination.mkdir(parents=True, exist_ok=True)
                (destination / 'upstream-package.json').write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding='utf-8')
                terms = (root / 'LICENSE').read_text().split('Permission is hereby granted', 1)[1]
                (destination / 'MIT-DECLARATION.txt').write_text(
                    'The unchanged upstream package manifest declares SPDX MIT but the published archive contains no separate LICENSE.\n'
                    'Original author/publisher metadata is preserved alongside this standard MIT permission and disclaimer.\n'
                    'No upstream copyright holder or year has been invented.\n\nPermission is hereby granted' + terms, encoding='utf-8')
            for member in notices:
                target = collector.root / 'licenses/npm' / name / member.name
                if not target.resolve().is_relative_to(collector.root.resolve()):
                    raise ValueError('npm notice escapes the bundle')
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.extractfile(member).read())
        result.append({'name': name, 'version': row['version'], 'license': row.get('license')})
    return result


def private_source_path(name):
    # Use the same private-path boundary on Linux and case-insensitive checkouts.
    # Canonical tag names and contents are still compared without normalization.
    path = PurePosixPath(name.casefold())
    if any(part in {'.git', '.local', '.env', 'node_modules'} or part.startswith('.codex-') or
           (part.startswith('.env.') and part != '.env.example') for part in path.parts):
        return True
    if path.parts[:2] == ('backend', 'data'):
        # This shared directory also holds runtime databases, WALs, backups and locks.
        return path.parent != PurePosixPath('backend/data/knowledge') or path.suffix != '.md'
    return path.as_posix().startswith((
        '.cache/', 'backups/', 'security-reports/', 'deploy/runtime/', 'deploy/runtime-production/',
        'backend/logs/', 'backend/evals/results/', 'backend/evals/rag_report.json',
        'frontend/test-results/', 'frontend/playwright-report/',
    ))


_PILLOW_REBUILD_INPUTS = ('backend/security/pillow-backport', 'backend/requirements.txt')
_POST_V042_INPUTS = ('deploy/docker/gosu.go.mod', 'deploy/docker/gosu.go.sum', 'frontend/build/prepare-npm.cjs',
                     'frontend/build/esbuild.go.mod', 'frontend/build/esbuild.go.sum')


def profile_project_paths(profile):
    profile = source_profile(profile)
    if profile == PGVECTOR_PYTHON_PROFILE:
        return (*PROJECT_SOURCE_PATHS, *_PILLOW_REBUILD_INPUTS, 'backend/security/libpq',
                'backend/requirements-lock.txt', 'backend/requirements.in',
                'backend/requirements-no-orjson.txt', 'backend/requirements-security-constraints.txt',
                'backend/install_requirements.py', 'deploy/docker/postgres.Dockerfile', 'tools/release/postgres',
                *_POST_V042_INPUTS,
                'backend/app/storage',
                'backend/scripts/inspect_legacy_index_source.py', 'backend/scripts/export_legacy_index.py',
                'backend/scripts/import_legacy_index.py', 'backend/scripts/finalize_legacy_storage.py',
                'backend/scripts/migrate_agent_ledgers.py', 'backend/scripts/provision_agent_database.py',
                'backend/scripts/rag_migrate.py')
    return PROJECT_SOURCE_PATHS


# An absent input on any newer tag must not select an earlier inventory.
_V041_REVISION = '9bd29819b6fe753fe9b2a185f0b939529f4bc7c9'
_V042_REVISION = '82bc89bbd4d61b28afab6fee6699f16615e58d72'
_HISTORICAL_BUNDLES = {
    _V042_REVISION: PGVECTOR_PYTHON_PROFILE,
    _V041_REVISION: PGVECTOR_PYTHON_PROFILE,
    '13f7489dccfef00b7b133faf55d872d22404a86e': LEGACY_PYTHON_PROFILE,  # v0.3.2
    '0a09701632bca676bfb6be0bc8ed7d149750227b': LEGACY_PYTHON_PROFILE,  # v0.3.3
    '049efbc58b0fa00888fae433f829cc854245e0a4': PGVECTOR_PYTHON_PROFILE,  # v0.4.0
}


def required_project_files(names, *, profile=LEGACY_PYTHON_PROFILE, revision=None):
    paths = profile_project_paths(profile)
    if revision in _HISTORICAL_BUNDLES:
        if profile != _HISTORICAL_BUNDLES[revision]:
            raise RuntimeError('Published source profile differs')
        paths = [path for path in paths if path not in _POST_V042_INPUTS]
        if revision != _V042_REVISION:
            paths = [path for path in paths if path not in _PILLOW_REBUILD_INPUTS]
        # v0.4.1 already used deploy/docker/ but predates the Pillow backport.
        if revision not in (_V041_REVISION, _V042_REVISION):
            excluded = {'tools/release/postgres'}
            if profile == LEGACY_PYTHON_PROFILE:
                excluded.add('deploy/docker/curl-maintenance')
            paths = [path.replace('deploy/docker/', 'deploy/images/') for path in paths if path not in excluded]
            paths.append('tools/sync_busybox_inputs.py')
    required = set()
    for relative in paths:
        entries = {name for name in names if name == relative or name.startswith(relative + '/')}
        if not entries:
            raise RuntimeError('Missing tracked rebuild input: ' + relative)
        required.update(entries)
    return required


def project_inputs(root, *, profile=LEGACY_PYTHON_PROFILE):
    entries = subprocess.check_output(
        ['git', 'ls-files', '-z', '--stage', '--', *profile_project_paths(profile)], cwd=root)
    files = set()
    for entry in entries.decode('utf-8').split('\0'):
        if not entry:
            continue
        metadata, name = entry.split('\t', 1)
        mode, _, stage = metadata.split()
        if mode not in ('100644', '100755') or stage != '0' or private_source_path(name):
            raise RuntimeError('Invalid project rebuild input')
        files.add(name)
    return required_project_files(files, profile=profile)


def copy_project_sources(collector, root, *, profile=LEGACY_PYTHON_PROFILE):
    # Bundles are built from a release checkout. Never copy an entire local directory.
    root = root.resolve()
    for relative in sorted(project_inputs(root, profile=profile)):
        source = root / relative
        target = collector.root / 'project' / relative
        if source.resolve(strict=True) != source or not source.is_file():
            raise RuntimeError('Expected regular project source: ' + relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def rebuild_materials(folder, *, profile=LEGACY_PYTHON_PROFILE):
    folder = folder.resolve()
    expected = project_inputs(ROOT, profile=profile)
    files = set()
    for name in ('licenses', 'project', 'runtime-provenance'):
        parent = folder / name
        for path in (parent, *parent.rglob('*')):
            rel = path.relative_to(folder).as_posix()
            if path.resolve() != path or private_source_path(rel):
                raise RuntimeError('Private/runtime path or link in rebuild materials')
            if path.is_dir() or (path == parent and not path.exists()):
                continue
            if not path.is_file() or path == parent:
                raise RuntimeError('Expected ordinary rebuild material')
            if name == 'project':
                source = path.relative_to(parent).as_posix()
                if source not in expected:
                    raise RuntimeError('Unlisted project rebuild input')
                expected.remove(source)
            files.add(path)
    if expected:
        raise RuntimeError('Incomplete project rebuild inputs')
    return files


def material_inventory(folder, *, profile=LEGACY_PYTHON_PROFILE):
    folder = folder.resolve()
    return {path.relative_to(folder).as_posix(): checksum(path)
            for path in sorted(rebuild_materials(folder, profile=profile)) if not path.is_relative_to(folder / 'project')}


def verify_material_inventory(source, hashes, *, scope=None):
    profile = source_profile(source.get('profile', LEGACY_PYTHON_PROFILE))
    if profile == PGVECTOR_PYTHON_PROFILE and scope != 'current-core-integrity-only':
        require_complete_postgres_source()
    if profile == LEGACY_PYTHON_PROFILE and scope is not None:
        raise RuntimeError('Legacy material checks do not use a new candidate scope')
    materials = source['materials']
    if not all(name.startswith(('licenses/', 'runtime-provenance/')) for name in materials):
        raise RuntimeError('Unexpected generated material path')
    expected = {name: row['sha256'] for name, row in source['downloads'].items()}
    supplements = source['review_supplements']
    for name, row in supplements['native_rust_source_locks'].items():
        if hashes.get(name) != row['sha256'] or expected.get(row['source_archive']) != row['source_sha256']:
            raise RuntimeError('Source lock differs from the reviewed archive')
        expected[name] = row['sha256']
    for crate in supplements.get('crate_sources_and_notices', []):
        path = f"wheel-rust/crates/{crate['name']}-{crate['version']}.crate"
        if expected.get(path) != crate['checksum']:
            raise RuntimeError('Missing or inconsistent locked crate')
    for repo in supplements.get('git_sources', []):
        path = f"wheel-rust/git/{repo['repository'].replace('/', '-')}-{repo['commit']}.tar.gz"
        if expected.get(path) != repo['archive_sha256']:
            raise RuntimeError('Missing or inconsistent Git source')
    required = {'licenses/REVIEW-SUPPLEMENTS.json', 'licenses/SUPPLEMENT-EXTRACTION.py'}
    required.update(row['material'] for row in supplements['missing_wheel_notices'])
    if not required <= materials.keys() or not all(
            any(name.startswith(f'runtime-provenance/{service}/') for name in materials)
            for service in ('backend', 'frontend', 'agent')):
        raise RuntimeError('Missing notices or runtime provenance')
    if any(hashes.get(name) != digest for name, digest in materials.items()) or (
            hashes.keys() != expected.keys() | materials.keys()
            or any(hashes.get(name) != digest for name, digest in expected.items())):
        raise RuntimeError('Source bundle inventory differs from the collection')


def verify_collected_materials(folder, source, *, final, scope=None):
    folder = folder.resolve()
    profile = source_profile(source.get('profile', LEGACY_PYTHON_PROFILE))
    if profile == PGVECTOR_PYTHON_PROFILE:
        verify_python_source_profile(source, (folder / 'project/backend/requirements-lock.txt').read_bytes())
    if material_inventory(folder, profile=profile) != source['materials']:
        raise RuntimeError('License or provenance materials changed since collection')
    if final:
        hashes = dict(source['materials'])
        for name in [*source['downloads'], *source['review_supplements']['native_rust_source_locks']]:
            path = folder / name
            if not path.is_relative_to(folder) or path.resolve() != path or not path.is_file() or private_source_path(name):
                raise RuntimeError('Invalid collected material path')
            hashes[name] = checksum(path)
        verify_material_inventory(source, hashes, scope=scope)


def candidate_dossier_inputs_from_collection(folder, source):
    """Recompute actual material core from a strict previously collected context."""
    context = source['candidate_context']
    receipt_path = folder.resolve() / 'runtime-provenance/postgres/gosu-signature-receipt.json'
    if (not receipt_path.is_file() or receipt_path.resolve() != receipt_path
            or receipt_path.stat().st_size > 65536):
        raise RuntimeError('Exact actual independent Gosu signature receipt is unavailable')
    actual_source = verify_canonical_git_source_material(folder, context['actual_source'])
    return {'actual_source': actual_source, 'actual_candidate': context['actual_candidate'],
            'actual_postgres': context['actual_postgres'], 'actual_extension': context['actual_extension'],
            'actual_official': context['actual_official'], 'actual_core': source_core_identity(folder, source),
            'actual_system': derive_source_system_binding(source, context['actual_candidate']),
            'signature_receipt': receipt_path.read_bytes(),
            'approved_signature_sha256': context['approved_signature_sha256']}


def write_source_bundle(folder, bundle, inputs, *, profile=LEGACY_PYTHON_PROFILE,
                        candidate_dossier_raw=None):
    profile = source_profile(profile)
    folder = folder.resolve()
    metadata = json.loads((folder / 'manifest.json').read_bytes())
    if source_profile(metadata.get('profile', LEGACY_PYTHON_PROFILE)) != profile:
        raise RuntimeError('Requested source bundle scope differs from manifest profile')
    if profile == PGVECTOR_PYTHON_PROFILE:
        if not isinstance(candidate_dossier_raw, bytes):
            require_complete_postgres_source()
        if (metadata.get('dossier_state') != 'TECHNICAL_CANDIDATE_NONPUBLICATION'
                or metadata.get('final_source_dossier_sha256') != hashlib.sha256(candidate_dossier_raw).hexdigest()
                or canonical_dossier_bytes(metadata.get('final_source_dossier')) != candidate_dossier_raw):
            raise RuntimeError('Private candidate source ZIP dossier not bound')
        verify_candidate_source_dossier(candidate_dossier_raw, **candidate_dossier_inputs_from_collection(folder, metadata))
    elif candidate_dossier_raw is not None:
        raise RuntimeError('Legacy source ZIP must not claim a current candidate dossier')
    files = rebuild_materials(folder, profile=profile)
    for name in [*inputs, 'manifest.json']:
        path = folder / name
        if (not path.is_relative_to(folder) or path.resolve() != path or not path.is_file()
                or path.relative_to(folder).as_posix() != name or private_source_path(name)):
            raise RuntimeError('Invalid source bundle member')
        files.add(path)
    sums = ''.join(f'{checksum(path)}  {path.relative_to(folder).as_posix()}\n' for path in sorted(files))
    checksums = folder / 'SHA256SUMS'
    if checksums.resolve() != checksums:
        raise RuntimeError('Invalid checksum destination')
    checksums.write_text(sums, encoding='utf-8')
    files.add(checksums)
    with zipfile.ZipFile(bundle, 'x', compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(files):
            archive.write(path, path.relative_to(folder).as_posix())
    with zipfile.ZipFile(bundle) as archive:
        if archive.testzip():
            raise RuntimeError('Corrupt source bundle member')


def verify_project_bytes(bundled, committed, relative):
    """Return whether matching public text needed CRLF normalization."""
    if bundled == committed:
        return False
    message = 'Bundled project source differs from the canonical Tag: ' + relative
    if b'\0' in bundled or b'\0' in committed:
        raise RuntimeError(message)
    try:
        if bundled.decode('utf-8').replace('\r\n', '\n') == committed.decode('utf-8').replace('\r\n', '\n'):
            return True
    except UnicodeDecodeError:
        raise RuntimeError(message) from None
    raise RuntimeError(message)


def sha256_entries(content, label):
    entries = {}
    for line in content.decode('utf-8').splitlines():
        match = re.fullmatch(r'([a-f0-9]{64})  (.+)', line)
        if not match or match[2] in entries:
            raise RuntimeError('Invalid or duplicate SHA256 entry: ' + label)
        entries[match[2]] = match[1]
    return entries


def glibc_hardening_provenance(collector, image, root):
    version = docker(image, 'dpkg-query', '-W', '-f=${Version}', 'libc6').decode('ascii').strip()
    revision = re.search(r'\+trip(\d+)$', version)
    record = {'installed_libc6': version, 'required': bool(revision and int(revision[1]) >= 4)}
    if not record['required']:
        return {**record, 'status': 'not_required_for_this_package_revision'}

    path = '/usr/local/share/tripplanner/glibc-hardening/'
    binaries = {'tls-guard-regression', 'stack-randomization-regression',
                'arena-regression', 'stack-independent-lifecycle'}
    texts = {'runtime-check.sh', 'summary.json', 'packaged-elf-sha256.txt',
             'SOURCE-INPUTS.sha256', 'RUN-CHECKS.txt'}
    proof = {'SHA256SUMS': docker(image, 'cat', path + 'SHA256SUMS')}
    hashes = sha256_entries(proof['SHA256SUMS'], 'glibc proof')
    if hashes.keys() != binaries | texts:
        raise RuntimeError('Unexpected glibc hardening proof members')
    proof_check = docker(image, 'sh', '-c', 'cd ' + path + ' && sha256sum -c SHA256SUMS').decode()
    for name in sorted(texts):
        proof[name] = docker(image, 'cat', path + name)
        if hashlib.sha256(proof[name]).hexdigest() != hashes[name]:
            raise RuntimeError('glibc proof text checksum mismatch: ' + name)

    canonical = root / 'backend/security/glibc-hardening'
    inputs = {}
    for manifest in ('tests.sha256', 'hardening-patches.sha256'):
        content = (canonical / manifest).read_bytes()
        for name, expected in sha256_entries(content, manifest).items():
            source = canonical / name
            if not source.resolve().is_relative_to(canonical.resolve()):
                raise RuntimeError('glibc source input escapes canonical directory: ' + name)
            actual = checksum(source)
            if actual != expected:
                raise RuntimeError('Canonical glibc source checksum mismatch: ' + name)
            inputs[name] = actual
        inputs[manifest] = hashlib.sha256(content).hexdigest()
    if sha256_entries(proof['SOURCE-INPUTS.sha256'], 'glibc source inputs') != inputs:
        raise RuntimeError('Installed glibc source inputs differ from canonical inputs')
    if proof['runtime-check.sh'] != (canonical / 'runtime-check.sh').read_bytes():
        raise RuntimeError('Installed glibc runtime checker differs from canonical input')

    library_path = '/usr/lib/x86_64-linux-gnu/'
    libraries = {'libc.so.6', 'ld-linux-x86-64.so.2', 'libresolv.so.2'}
    elf_hashes = sha256_entries(proof['packaged-elf-sha256.txt'], 'glibc packaged ELFs')
    if elf_hashes.keys() != {library_path + name for name in libraries}:
        raise RuntimeError('Unexpected glibc packaged ELF paths')
    elf_check = docker(image, 'sha256sum', '-c', path + 'packaged-elf-sha256.txt').decode()
    summary = json.loads(proof['summary.json'])
    tests = (canonical / 'upstream-tests.txt').read_text().splitlines()
    if (summary.get('result') != 'passed'
            or summary.get('packaged_libc') != f'libc6_{version}_amd64.deb'
            or summary.get('packaged_elf_sha256') != {name: elf_hashes[library_path + name] for name in libraries}
            or summary.get('upstream_results') != ['PASS: ' + test for test in tests]
            or summary.get('upstream_nptl_pass') != sum(test.startswith('nptl/') for test in tests)
            or summary.get('upstream_malloc_pass') != sum(not test.startswith('nptl/') for test in tests)):
        raise RuntimeError('glibc proof summary differs from installed package or source-bound tests')

    destination = collector.root / 'runtime-provenance/agent/glibc-hardening'
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in proof.items():
        (destination / name).write_bytes(content)
    record.update(status='verified_provenance', image=image, proof_hash_check=proof_check,
                  installed_elf_hash_check=elf_check, source_inputs_sha256=inputs,
                  proof_binary_sha256={name: hashes[name] for name in sorted(binaries)},
                  binary_payloads_in_source_bundle=False, runtime_checks_executed_by_collector=False)
    (destination / 'collection.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for service in ('agent', 'backend', 'frontend'):
        parser.add_argument('--' + service, required=True)
    parser.add_argument('--profile', choices=(LEGACY_PYTHON_PROFILE, PGVECTOR_PYTHON_PROFILE),
                        default=LEGACY_PYTHON_PROFILE)
    parser.add_argument('--postgres', help='Exact immutable PostgreSQL image for the pgvector profile')
    parser.add_argument('--postgres-source-evidence', type=Path,
                        help='Private exact reviewed public PostgreSQL/Gosu source inputs')
    parser.add_argument('--prepare-current-core', action='store_true',
                        help='Collect a private non-publishing current source core, not a final release')
    parser.add_argument('--canonical-git-archive', type=Path)
    parser.add_argument('--gosu-signature-receipt', type=Path)
    parser.add_argument('--approved-gosu-signature-sha256')
    parser.add_argument('--current-gosu-go-source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--image-archive', type=Path, required=True,
                        help='Pre-seal Docker save archive of the exact unwrapped candidate image inputs')
    parser.add_argument('--version', help='Also write container-sources-vX.Y.Z.zip after collection')
    args = parser.parse_args()
    profile = source_profile(args.profile)
    if (profile == PGVECTOR_PYTHON_PROFILE) != bool(args.postgres):
        parser.error('The pgvector profile requires precisely one PostgreSQL role; the historical profile has three roles')
    if (profile == PGVECTOR_PYTHON_PROFILE) != bool(args.postgres_source_evidence):
        parser.error('The pgvector profile requires exact reviewed PostgreSQL source evidence')
    current_args = (args.prepare_current_core, args.canonical_git_archive, args.gosu_signature_receipt,
                    args.approved_gosu_signature_sha256, args.current_gosu_go_source)
    if profile == PGVECTOR_PYTHON_PROFILE:
        if not all(current_args) or args.version:
            raise RuntimeError('Current core is UNBOUND: exact nonpublication source/archive/Gosu signature and actual Go source inputs required')
        if args.gosu_signature_receipt.stat().st_size > 65536:
            raise RuntimeError('Unexpected independent signature receipt size')
        signature_bytes = args.gosu_signature_receipt.read_bytes()
        verify_approved_gosu_signature_receipt(signature_bytes, args.approved_gosu_signature_sha256)
        official = verify_reviewed_postgres_evidence(args.postgres_source_evidence)
    elif any(current_args):
        raise RuntimeError('Legacy profile must not claim current candidate inputs')
    if args.version and not re.fullmatch(r'v\d+\.\d+\.\d+', args.version):
        parser.error('version must be vX.Y.Z')
    args.output.mkdir(parents=True, exist_ok=True)
    root = ROOT
    if any(args.output.iterdir()):
        raise RuntimeError('Source collection requires an empty directory')
    collector = Collector(args.output.resolve())
    services = CURRENT_SOURCE_ROLES if profile == PGVECTOR_PYTHON_PROFILE else ('agent', 'backend', 'frontend')
    images = {k: json.loads(run('docker', 'image', 'inspect', getattr(args, k)))[0] for k in services}
    metadata = {'images': {k: {'id': v['Id'], 'layers': v['RootFS']['Layers'], 'labels': v['Config']['Labels']} for k, v in images.items()}}
    if profile == PGVECTOR_PYTHON_PROFILE:
        if subprocess.check_output(['git', 'status', '--porcelain'], cwd=root).strip():
            raise RuntimeError('Current candidate source core requires exact clean committed source')
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        tree = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], cwd=root, text=True).strip()
        actual_source = verify_full_git_source_archive(args.canonical_git_archive, revision, tree, root)
        stage_canonical_git_source_material(collector.root, args.canonical_git_archive, actual_source, root=root)
        actual_candidate = verify_preseal_archive(args.image_archive, images, revision)
        staged_official = stage_postgres_source_materials(collector, args.postgres_source_evidence)
        if staged_official != official:
            raise RuntimeError('Original official PostgreSQL source evidence changed')
        actual_postgres = verify_postgres_candidate_image(collector, images['postgres']['Id'], official,
                                                         revision, args.current_gosu_go_source)
        actual_extension = pgvector_extension_sources(collector, images['postgres']['Id'])
        stage_current_go_source(collector, args.current_gosu_go_source, actual_postgres['new_gosu_toolchain_source'])
        stage_rebuilt_gosu_dependency(collector, root)
        # The prior independently approved detached-signature receipt is
        # included as provenance, not final source approval.
        receipt = collector.root / 'runtime-provenance/postgres/gosu-signature-receipt.json'
        with receipt.open('xb') as stream:
            stream.write(signature_bytes)
        metadata.update({'profile': profile, 'dossier_state': 'UNBOUND',
                         'candidate_context': {'actual_source': actual_source, 'actual_candidate': actual_candidate,
                            'actual_postgres': actual_postgres, 'actual_extension': actual_extension,
                            'actual_official': official, 'approved_signature_sha256': args.approved_gosu_signature_sha256}})
    image_ref = {service: (images[service]['Id'] if profile == PGVECTOR_PYTHON_PROFILE else getattr(args, service))
                 for service in services}
    alpine_roles = ('backend', 'frontend', 'postgres') if profile == PGVECTOR_PYTHON_PROFILE else ('backend', 'frontend')
    metadata['glibc_hardening'] = glibc_hardening_provenance(collector, images['agent']['Id'], root)
    metadata['historical_debian'] = historical_debian_packages(collector, args.image_archive, images['agent'])
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {
            pool.submit(apt_sources, collector, image_ref['agent'], 'debian', [('deb.debian.org', 'trixie'), ('deb.debian.org', 'trixie-updates'), ('security.debian.org', 'trixie-security')],
                        additional_packages=metadata['historical_debian']['packages']): 'debian',
            pool.submit(python_sources, collector, image_ref['agent'], profile=profile): 'python',
            pool.submit(alpine_images_sources, collector, {role: image_ref[role] for role in alpine_roles}, profile=profile): 'alpine',
            pool.submit(java_sources, collector, image_ref['backend']): 'java',
            pool.submit(npm_sources, collector, root): 'npm',
        }
        failures = {}
        for job in as_completed(jobs):
            name = jobs[job]
            try:
                metadata[name] = job.result()
                print('Collected component: ' + name, flush=True)
            except Exception as error:
                failures[name] = f'{type(error).__name__}: {error}'
                print('Failed component: ' + name + ': ' + failures[name], flush=True)
        if failures:
            raise RuntimeError('Source collection incomplete: ' + json.dumps(failures))
    metadata['historical_alpine'] = historical_alpine_sources(collector, args.image_archive,
                                                            {key: images[key] for key in alpine_roles})
    if profile == PGVECTOR_PYTHON_PROFILE:
        metadata['libpq_corresponding_source'] = verify_libpq_corresponding_source(collector, metadata['debian'])
    copy_project_sources(collector, root, profile=profile)
    metadata['materials'] = material_inventory(collector.root, profile=profile)
    metadata['downloads'] = dict(sorted(collector.downloads.items()))
    (collector.root / 'manifest.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if args.version:
        bundle = collector.root.parent / f'container-sources-{args.version}.zip'
        write_source_bundle(collector.root, bundle, collector.downloads)
    print(json.dumps({'source_downloads': len(collector.downloads), 'manifest': str(collector.root / 'manifest.json')}))


if __name__ == '__main__':
    main()
