"""Build-only, tightly pinned Debian ABI-compatible library security updates.

Use the exact Debian archive bytes recorded in the reviewed signed indexes.
The simulated and actual complete package delta must match the lock.
"""
from __future__ import annotations

import argparse
import hashlib
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import re
from shutil import chown
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen


def run(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        print(result.stdout + result.stderr, file=sys.stderr, flush=True)
        raise RuntimeError('Reviewed runtime package command failed: ' + args[0])
    return result.stdout


def installed():
    return dict(line.split('\t', 1) for line in run('dpkg-query', '-W', '-f=${Package}\t${Version}\n').splitlines())


def validate_simulation(text, expected):
    changed = {line.split()[1].split(':')[0] for line in text.splitlines() if line.startswith('Inst ')}
    if changed != expected or any(line.startswith('Remv ') for line in text.splitlines()):
        raise RuntimeError('APT simulation proposed changes outside the reviewed library set')
    count = re.search(r'(\d+) upgraded, (\d+) newly installed, (\d+) to remove', text)
    if not count or tuple(map(int, count.groups())) != (len(expected), 0, 0):
        raise RuntimeError('APT simulation did not match the locked upgrade count with no new or removed packages')


def validate_base(lock, before):
    for name, version in lock['requires_base_versions'].items():
        if before.get(name) != version:
            raise RuntimeError('Base package changed; re-evaluate the patch instead of forcing a downgrade: ' + name)


def download_package(name, entry):
    # A truncated snapshot response is unusable. Fetch the same immutable
    # object once more, never a different version or an unchecked partial.
    for attempt in range(2):
        try:
            with urlopen(entry['source'], timeout=60) as response:
                data = response.read()
            break
        except IncompleteRead:
            if attempt:
                raise
            print(f'Incomplete archive for {name}. Retrying the same snapshot once.', file=sys.stderr)
    if hashlib.sha256(data).hexdigest() != entry['sha256']:
        raise RuntimeError('Downloaded package failed reviewed signed-index SHA256: ' + name)
    return data


def apply(lock_path):
    if os.name != 'posix' or os.geteuid() != 0 or os.environ.get('TRIP_SECURITY_IMAGE_BUILD') != '1':
        raise RuntimeError('Only the explicitly selected root Docker build step may apply these updates')
    lock = json.loads(lock_path.read_text())
    if lock['schema_version'] != 2 or lock['review_policy'] != 'base_and_package_bound':
        raise RuntimeError('Runtime package lock must bind the reviewed base and exact packages')
    release = Path('/usr/lib/os-release').read_text()
    if 'ID=debian' not in release or 'VERSION_ID="13"' not in release or run('dpkg', '--print-architecture').strip() != 'amd64':
        raise RuntimeError('Runtime package lock applies only to the reviewed Debian 13 amd64 ABI')
    before = installed()
    validate_base(lock, before)
    packages = lock['packages']
    with tempfile.TemporaryDirectory(prefix='trip-security-libraries-') as folder:
        chown(folder, user='_apt')
        archives = []
        for name, entry in packages.items():
            # A moving suite index can drop the reviewed version while Debian
            # Snapshot retains the exact archive.
            package_bytes = download_package(name, entry)
            archive = str(Path(folder) / f'{name}.deb')
            Path(archive).write_bytes(package_bytes)
            fields = run('dpkg-deb', '--field', archive, 'Package', 'Version', 'Architecture').splitlines()
            metadata = dict(line.split(': ', 1) for line in fields)
            if metadata != {'Package': name, 'Version': entry['version'], 'Architecture': 'amd64'}:
                raise RuntimeError('Downloaded package identity differs from lock: ' + name)
            payload = subprocess.check_output(['dpkg-deb', '--fsys-tarfile', archive])
            with tarfile.open(fileobj=io.BytesIO(payload)) as files:
                if not any(Path(member.name).name == entry['soname'] and member.issym() for member in files):
                    raise RuntimeError('Library does not preserve reviewed SONAME: ' + name)
            archives.append(archive)
        options = ('--no-install-recommends', '--no-remove', 'install')
        simulation = run('apt-get', '--simulate', *options, *archives)
        print(simulation, flush=True)
        validate_simulation(simulation, set(packages))
        run('apt-get', '-y', *options, *archives)
    after = installed()
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    if changed != set(packages) or any(after.get(name) != entry['version'] for name, entry in packages.items()):
        raise RuntimeError('Installed package delta exceeded the exact library lock')
    print(json.dumps({'status': 'applied', 'changed_packages': {name: after[name] for name in sorted(changed)},
                      'libc_unchanged': after.get('libc6') == before.get('libc6')}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', type=Path, required=True)
    apply(parser.parse_args().lock)
