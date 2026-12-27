"""Resolve the seven upstream payloads missing from the pinned public metadata."""
import hashlib
import json
from pathlib import Path
import urllib.request as web
import zipfile
import sys

from tools.release import container_sources as sources

stage = Path(sys.argv[1]).resolve(strict=True)
receipts = Path(__file__).with_name('source-receipts.zip')
if sources.checksum(receipts) != '94ecfe40dfccd7f96dd6e58e0de8edde977835effc5285023dc921107862053e':
    raise ValueError('Wrong source receipts')
signature = Path(__file__).with_name('gosu-signature.json')
sources.verify_approved_gosu_signature_receipt(signature.read_bytes(), '564b7b220b082f04700a8d87c7da3ba0b24da81734e9c0ff1f2cad0580abd8dd')
pg = stage / 'postgres-evidence'
pg.mkdir(exist_ok=True)


def matches(target, size, digest):
    if not target.resolve().is_relative_to(stage) or target.is_symlink():
        raise ValueError('Input outside staging directory')
    if not target.exists():
        return False
    if target.stat().st_size != size or sources.checksum(target) != digest:
        raise ValueError('Existing input differs: ' + target.name)
    return True



objects = sources.POSTGRES_REVIEWED_PUBLIC_OBJECTS
with zipfile.ZipFile(receipts) as archive:
    if len(archive.namelist()) != 32 or len(set(archive.namelist())) != 32:
        raise ValueError('Unexpected receipts')
    for name in archive.namelist():
        size, digest = objects[name]
        data = archive.read(name)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('Public evidence identity differs')
        out = pg / name
        if matches(out, size, digest):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open('xb') as f:
            f.write(data)


def download(request, target, size, digest):
    if matches(target, size, digest):
        return
    with web.urlopen(request, timeout=120) as response:
        if not response.geturl().startswith('https://'):
            raise ValueError('Secure upstream transport required')
        b = response.read(size + 1)
    if len(b) != size or hashlib.sha256(b).hexdigest() != digest:
        raise ValueError('Unexpected upstream bytes for ' + target.name)
    target.parent.mkdir(exist_ok=True, parents=True)
    with target.open('xb') as f:
        f.write(b)

index = json.loads((pg / 'official-pg-amd64-manifest.json').read_bytes())
missing = {}
for layer in (2, 7):
    name = 'actual-base-small-layers/layer-' + str(layer) + '.tar.gz'
    size, digest = objects[name]
    if index['layers'][layer]['digest'] != 'sha256:' + digest:
        raise ValueError('Incorrect base layer digest')
    if not matches(pg / name, size, digest):
        missing[name] = size, digest
if missing:
    auth = 'https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/postgres:pull'
    with web.urlopen(auth, timeout=25) as stream:
        pull = json.load(stream)['token']
    for name, (size, digest) in missing.items():
        req = web.Request('https://registry-1.docker.io/v2/library/postgres/blobs/sha256:' + digest)
        req.add_unredirected_header('Authorization', 'Bearer ' + pull)
        download(req, pg / name, size, digest)
    del req, pull
for name, (size, digest) in objects.items():
    if not matches(pg / name, size, digest):
        url = sources.POSTGRES_PUBLIC_SOURCE_PAYLOADS[name][1]
        download(url, pg / name, size, digest)
sources.verify_reviewed_postgres_evidence(pg)
url, size, digest = sources.GOSU_GO_UPSTREAM_SOURCE_PINS['go1.27.4']
go = stage / 'go1.27.4.src.tar.gz'
download(url, go, size, digest)
sources.gosu_toolchain_source_requirement('go1.27.4', go)
print('All 39 PostgreSQL source inputs and Gosu signature and toolchain verified')
