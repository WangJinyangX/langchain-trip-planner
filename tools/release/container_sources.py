"""Collect sources and notices for the exact Linux/amd64 application images.

Uses distribution source indexes, installed package metadata and locked npm
archives. Missing identities or checksums stop collection before publication.
"""
import argparse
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
import subprocess
import tarfile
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

ROOT = Path(__file__).resolve().parents[2]
PROJECT_SOURCE_PATHS = (
    '.gitattributes', 'AGENTS.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'docs/licenses', 'backend/security/native-backports',
    'backend/security/glibc-hardening', 'backend/security/cpython-backports', 'backend/security/sqlite-backport',
    'backend/security/pam-backport', 'backend/security/dash-backport', 'backend/security/openssl-backport',
    'deploy/images/busybox-backport', 'deploy/images/openssl-backport', 'deploy/images/curl-maintenance', 'tools/sync_busybox_inputs.py',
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
    url = f'https://gitlab.alpinelinux.org/alpine/aports/-/archive/{commit}/aports-{commit}.tar.gz?path=main/{origin}'
    relative = f'alpine/recipes/{origin}-{commit}.tar.gz'
    raw = collector.fetch(recipe_archive.as_uri() if recipe_archive else url,
                          relative, recipe_sha256, immutable=True)
    if recipe_archive:
        collector.downloads[relative].update(url=url, acquisition='vendored_project_input',
                                             project_path='deploy/images/busybox-backport/' + recipe_archive.name)
    with tarfile.open(raw) as archive:
        files = {Path(member.name).name: archive.extractfile(member).read() for member in archive.getmembers() if member.isfile()}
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


def verify_busybox_recipe(original, modified, patch, version):
    def sums(recipe):
        block = re.search(r'sha512sums="(.*?)"', recipe, re.S)
        if not block:
            raise RuntimeError('BusyBox recipe checksums missing')
        return {name: digest for digest, name in re.findall(r'([a-f0-9]{128})\s+(\S+)', block.group(1))}
    expected = sums(original)
    if (expected.get('0044-wget-control-chars-or-spaces-in-url.patch') != hashlib.sha512(patch).hexdigest()
            or sums(modified) != expected
            or not re.search(r'^pkgver=' + re.escape(version) + '$', modified, re.M)):
        raise RuntimeError('Downstream BusyBox inputs differ from the reviewed Alpine recipe and security patch')


def busybox_provenance(collector, image, service, packages):
    names = {'busybox', 'busybox-binsh', 'ssl_client'}
    installed = {p['P']: p for p in packages if p['P'] in names}
    root = ROOT
    canonical = root / 'deploy/images/busybox-backport'
    lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
    if set(installed) != names or any(p['V'] != lock['PACKAGE_VERSION'] + '-r0' or p['o'] != 'busybox' for p in installed.values()):
        raise RuntimeError('Unexpected installed downstream BusyBox package identity')
    path = '/usr/local/share/tripplanner/busybox-backport/'
    provenance = {name: docker(image, 'cat', path + name) for name in
                  ('source.lock', 'CVE-2025-60876.patch', 'aports-busybox.tar.gz', 'APKBUILD', 'runtime-sha256.txt', 'package-sha256.txt')}
    for name in ('source.lock', 'CVE-2025-60876.patch', 'aports-busybox.tar.gz'):
        if provenance[name] != (canonical / name).read_bytes():
            raise RuntimeError('Installed BusyBox source provenance differs from the project: ' + name)
    if hashlib.sha256(provenance['aports-busybox.tar.gz']).hexdigest() != lock['APKBUILD_SHA256']:
        raise RuntimeError('Vendored BusyBox recipe archive checksum mismatch')
    docker(image, 'sha256sum', '-c', path + 'runtime-sha256.txt')
    destination = collector.root / 'runtime-provenance' / service / 'busybox'
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in provenance.items():
        (destination / name).write_bytes(content)
    return lock, provenance


def alpine_openssl_provenance(collector, image, service, packages):
    canonical = ROOT / 'deploy/images/openssl-backport'
    lock = dict(line.split('=', 1) for line in (canonical / 'source.lock').read_text().splitlines())
    names = {'libcrypto3', 'libssl3', 'openssl'}
    installed = {row['P']: row for row in packages if row['P'] in names}
    if all(row['V'] != lock['PACKAGE_VERSION'] for row in installed.values()):
        return set()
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
    canonical = ROOT / 'deploy/images/curl-maintenance'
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


def alpine_sources(collector, image, service):
    packages = list(paragraphs(docker(image, 'cat', '/lib/apk/db/installed').decode()))
    packages = [{k: row.get(k) for k in ('P', 'V', 'L', 'o', 'c', 'm', 'U', 'A', 'C')} for row in packages]
    lock, provenance = busybox_provenance(collector, image, service, packages)
    downstream = alpine_openssl_provenance(collector, image, service, packages)
    downstream |= alpine_curl_provenance(collector, image, service, packages)
    upstream = [row for row in packages if row['P'] not in downstream and row['o'] != 'busybox']
    missing = [row for row in upstream if not row['c']]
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
                                      ROOT / 'deploy/images/busybox-backport/aports-busybox.tar.gz'
                                      if origin == 'busybox' else None)
        if origin == 'busybox':
            verify_busybox_recipe(files['APKBUILD'].decode(), provenance['APKBUILD'].decode(),
                                  provenance['CVE-2025-60876.patch'], lock['PACKAGE_VERSION'])
            source = collector.root / 'alpine/distfiles' / ('busybox-' + lock['UPSTREAM_VERSION'] + '.tar.bz2')
            if checksum(source) != lock['UPSTREAM_SHA256']:
                raise RuntimeError('BusyBox original source SHA-256 mismatch')
    return packages


def alpine_images_sources(collector, images):
    # Both application images share Alpine recipe/source paths; collect them
    # sequentially so a shared checksum-bound download has only one writer.
    return {service: alpine_sources(collector, image, service) for service, image in images.items()}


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
                if configuration['rootfs']['diff_ids'] == expected and configuration['config'] == image['Config']:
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
    source_root = ROOT / 'deploy/images'
    busybox_lock = dict(line.split('=', 1) for line in (source_root / 'busybox-backport/source.lock').read_text().splitlines())
    openssl_lock = dict(line.split('=', 1) for line in (source_root / 'openssl-backport/source.lock').read_text().splitlines())
    curl_lock_path = source_root / 'curl-maintenance/source.lock'
    curl_lock = dict(line.split('=', 1) for line in curl_lock_path.read_text().splitlines())
    for service, row in result.items():
        versions = {}
        for database in row['databases']:
            for package in paragraphs((collector.root / database['path']).read_text(encoding='utf-8')):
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
            else:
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
                              ROOT / 'deploy/images/busybox-backport/aports-busybox.tar.gz'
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


def python_sources(collector, image):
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
    for row in packages:
        folder = collector.root / 'licenses/python' / (row['name'] + '-' + row['version'])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'metadata.json').write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding='utf-8')
        info = collector.json(f'https://pypi.org/pypi/{row["name"]}/{row["version"]}/json', f'indexes/pypi-{row["name"]}-{row["version"]}.json')
        source = next((r for r in info['urls'] if r['packagetype'] == 'sdist'), None)
        if source:
            collector.fetch(source['url'], 'python/' + source['filename'], source['digests']['sha256'])
        else:
            identity = row['name'].lower(), row['version']
            if identity not in PYTHON_SOURCE_RELEASES:
                raise RuntimeError('Missing Python source: ' + row['name'])
            repository, tag, commit = PYTHON_SOURCE_RELEASES[identity]
            row['source_release'] = {'repository': repository, 'tag': tag, 'commit': commit}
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
    native = wheel_library_sources(collector, image, packages)
    return {'packages': [{k: v for k, v in r.items() if k != 'notices'} for r in packages], 'native_libraries': native}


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


def wheel_library_sources(collector, image, packages):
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


def required_project_files(names):
    required = set()
    for relative in PROJECT_SOURCE_PATHS:
        entries = {name for name in names if name == relative or name.startswith(relative + '/')}
        if not entries:
            raise RuntimeError('Missing tracked rebuild input: ' + relative)
        required.update(entries)
    return required


def project_inputs(root):
    entries = subprocess.check_output(
        ['git', 'ls-files', '-z', '--stage', '--', *PROJECT_SOURCE_PATHS], cwd=root)
    files = set()
    for entry in entries.decode('utf-8').split('\0'):
        if not entry:
            continue
        metadata, name = entry.split('\t', 1)
        mode, _, stage = metadata.split()
        if mode not in ('100644', '100755') or stage != '0' or private_source_path(name):
            raise RuntimeError('Invalid project rebuild input')
        files.add(name)
    return required_project_files(files)


def copy_project_sources(collector, root):
    # Bundles are built from a release checkout. Never copy an entire local directory.
    root = root.resolve()
    for relative in sorted(project_inputs(root)):
        source = root / relative
        target = collector.root / 'project' / relative
        if source.resolve(strict=True) != source or not source.is_file():
            raise RuntimeError('Expected regular project source: ' + relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def rebuild_materials(folder):
    folder = folder.resolve()
    expected = project_inputs(ROOT)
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


def material_inventory(folder):
    folder = folder.resolve()
    return {path.relative_to(folder).as_posix(): checksum(path)
            for path in sorted(rebuild_materials(folder)) if not path.is_relative_to(folder / 'project')}


def verify_material_inventory(source, hashes):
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


def verify_collected_materials(folder, source, *, final):
    folder = folder.resolve()
    if material_inventory(folder) != source['materials']:
        raise RuntimeError('License or provenance materials changed since collection')
    if final:
        hashes = dict(source['materials'])
        for name in [*source['downloads'], *source['review_supplements']['native_rust_source_locks']]:
            path = folder / name
            if not path.is_relative_to(folder) or path.resolve() != path or not path.is_file() or private_source_path(name):
                raise RuntimeError('Invalid collected material path')
            hashes[name] = checksum(path)
        verify_material_inventory(source, hashes)


def write_source_bundle(folder, bundle, inputs):
    folder = folder.resolve()
    files = rebuild_materials(folder)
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
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--image-archive', type=Path, required=True,
                        help='Pre-seal Docker save archive of the exact unwrapped candidate image inputs')
    parser.add_argument('--version', help='Also write container-sources-vX.Y.Z.zip after collection')
    args = parser.parse_args()
    if args.version and not re.fullmatch(r'v\d+\.\d+\.\d+', args.version):
        parser.error('version must be vX.Y.Z')
    args.output.mkdir(parents=True, exist_ok=True)
    root = ROOT
    if any(args.output.iterdir()):
        raise RuntimeError('Source collection requires an empty directory')
    collector = Collector(args.output.resolve())
    images = {k: json.loads(run('docker', 'image', 'inspect', getattr(args, k)))[0] for k in ('agent', 'backend', 'frontend')}
    metadata = {'images': {k: {'id': v['Id'], 'layers': v['RootFS']['Layers'], 'labels': v['Config']['Labels']} for k, v in images.items()}}
    metadata['glibc_hardening'] = glibc_hardening_provenance(collector, images['agent']['Id'], root)
    metadata['historical_debian'] = historical_debian_packages(collector, args.image_archive, images['agent'])
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {
            pool.submit(apt_sources, collector, args.agent, 'debian', [('deb.debian.org', 'trixie'), ('deb.debian.org', 'trixie-updates'), ('security.debian.org', 'trixie-security')],
                        additional_packages=metadata['historical_debian']['packages']): 'debian',
            pool.submit(python_sources, collector, args.agent): 'python',
            pool.submit(alpine_images_sources, collector, {'backend': args.backend, 'frontend': args.frontend}): 'alpine',
            pool.submit(java_sources, collector, args.backend): 'java',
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
                                                            {key: images[key] for key in ('backend', 'frontend')})
    copy_project_sources(collector, root)
    metadata['materials'] = material_inventory(collector.root)
    metadata['downloads'] = dict(sorted(collector.downloads.items()))
    (collector.root / 'manifest.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if args.version:
        bundle = collector.root.parent / f'container-sources-{args.version}.zip'
        write_source_bundle(collector.root, bundle, collector.downloads)
    print(json.dumps({'source_downloads': len(collector.downloads), 'manifest': str(collector.root / 'manifest.json')}))


if __name__ == '__main__':
    main()
