"""Seal local application images, then promote the same archive from Actions.

Publication is manual, requires both exact-commit CI workflows, and never
rebuilds images or overwrites a version tag.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from urllib.request import Request, urlopen

if __package__:
    from . import container_sources
    from .container_sources import checksum, rebuild_materials, verify_project_bytes
else:
    import container_sources
    from container_sources import checksum, rebuild_materials, verify_project_bytes

REPOSITORY = 'WangJinyangX/langchain-trip-planner'
ROOT = Path(__file__).resolve().parents[2]
SERVICES = ('agent', 'backend', 'frontend')
IMAGE_PREFIX = f'ghcr.io/{REPOSITORY.lower()}-'
CONFIG_FIELDS = ('User', 'WorkingDir', 'Entrypoint', 'Cmd', 'Env', 'Labels', 'ExposedPorts', 'Volumes', 'Healthcheck', 'StopSignal', 'Shell')


def inspect(image):
    return json.loads(subprocess.check_output(['docker', 'image', 'inspect', image]))[0]


def api(path):
    request = Request('https://api.github.com/' + path, headers={
        'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'User-Agent': 'trip-container-release',
        'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})
    with urlopen(request, timeout=40) as response:
        return json.load(response)


def verify_release_version(root, version, notes):
    readme = (root / 'README.md').read_text(encoding='utf-8')
    official = re.findall(
        rf'^当前正式版本[：:][^\n]*?https://github\.com/{re.escape(REPOSITORY)}/releases/tag/([^)\s]+)',
        readme, re.MULTILINE,
    )
    if official != [version]:
        raise RuntimeError(f'README.md: current Release link must point to {version} (found {official})')
    commands = {
        'git clone --branch': (r'^[ \t]*git clone[ \t]+--branch[ \t]+(\S+)[ \t]+'
                               rf'https://github\.com/{re.escape(REPOSITORY)}\.git[ \t]*$'),
        'TRIP_VERSION': r'^[ \t]*TRIP_VERSION[ \t]*=[ \t]*(\S+)',
    }
    notes = notes.replace('\r\n', '\n')
    for name, document in (('README.md', readme), ('Release notes', notes)):
        for command, pattern in commands.items():
            versions = re.findall(pattern, document, re.MULTILINE)
            if set(versions) != {version}:
                raise RuntimeError(f'{name}: {command} must specify {version} (found {versions})')

    compose = ['docker', 'compose', '-f', 'docker-compose.yml', '-f', 'deploy/compose/images.yml',
               'config', '--no-env-resolution', '--format', 'json']
    env = {**os.environ, 'COMPOSE_DISABLE_ENV_FILE': '1', 'AMAP_WEB_JS_KEY': '', 'TRIP_VERSION': version}
    env.pop('COMPOSE_ENV_FILES', None)
    config = json.loads(subprocess.check_output(compose, cwd=root, env=env))
    actual = {service: data.get('image') for service, data in config['services'].items() if service in SERVICES}
    expected = {service: f'{IMAGE_PREFIX}{service}:{version}' for service in SERVICES}
    if actual != expected:
        raise RuntimeError(f'Compose application images must be {expected} (found {actual})')

    del env['TRIP_VERSION']
    missing = subprocess.run(compose, cwd=root, env=env, capture_output=True, text=True)
    if missing.returncode == 0 or 'TRIP_VERSION' not in missing.stderr:
        raise RuntimeError('Compose must reject a missing TRIP_VERSION')
    print(f'{version}: README.md, Release notes and all three Compose application images match')


def source_access_text(version) -> str:
    return (
        f'Corresponding source and rebuild materials: https://github.com/{REPOSITORY}/releases/tag/{version}\n'
        f'Asset: container-sources-{version}.zip (verify SHA256SUMS).\n'
        'Third-party licenses and copyright notices retain their original terms.\n'
        'Shared LGPL libraries may be replaced or rebuilt; no additional restriction on debugging such modifications is imposed.\n'
    )


def seal(args):
    root = ROOT
    if subprocess.check_output(['git', 'status', '--porcelain'], cwd=root).strip():
        raise RuntimeError('Seal requires a clean committed source')
    verify_release_version(root, args.version, args.notes.read_text(encoding='utf-8-sig'))
    sources = json.loads((args.sources / 'manifest.json').read_bytes())
    container_sources.verify_collected_materials(args.sources, sources, final=True)
    project = args.sources.resolve() / 'project'
    for path in rebuild_materials(args.sources):
        if path.is_relative_to(project):
            relative = path.relative_to(project).as_posix()
            committed = subprocess.check_output(['git', 'show', 'HEAD:' + relative], cwd=root)
            verify_project_bytes(path.read_bytes(), committed, relative)
    source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    bases = {}
    for service in SERVICES:
        metadata = inspect(getattr(args, service))
        if (metadata['Config'].get('Labels') or {}).get('org.opencontainers.image.revision') != source:
            raise RuntimeError('Application was not built from the release commit: ' + service)
        if (metadata['Os'], metadata['Architecture']) != ('linux', 'amd64'):
            raise RuntimeError('This distribution supports Linux/amd64 only')
        collected = sources['images'][service]
        if metadata['Id'] != collected['id'] or metadata['RootFS']['Layers'] != collected['layers']:
            raise RuntimeError('Sources describe a different base image: ' + service)
        bases[service] = metadata
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = {'version': args.version, 'source': source, 'platform': 'linux/amd64', 'images': {}}
    licenses = args.output / 'licenses'
    shutil.copytree(args.sources / 'licenses', licenses)
    shutil.copytree(args.sources / 'project/docs/licenses', licenses / 'project')
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copyfile(root / name, licenses / name)
    (licenses / 'SOURCE-ACCESS.txt').write_text(source_access_text(args.version), encoding='utf-8', newline='\n')
    tags = []
    for service in SERVICES:
        base = getattr(args, service)
        metadata = bases[service]
        tag = f'{IMAGE_PREFIX}{service}:{args.version}'
        dockerfile = args.output / (service + '.Dockerfile')
        dockerfile.write_text(
            f'FROM {base}\nCOPY licenses /licenses\n'
            f'LABEL org.opencontainers.image.source="https://github.com/{REPOSITORY}" '
            f'org.opencontainers.image.revision="{source}" org.opencontainers.image.version="{args.version}" '
            f'io.tripplanner.application.revision="{metadata["Config"]["Labels"].get("org.opencontainers.image.revision", "unknown")}"\n', encoding='utf-8')
        subprocess.run(['docker', 'build', '--network', 'none', '--provenance=false', '-f', str(dockerfile), '-t', tag, str(args.output)], check=True)
        final = inspect(tag)
        if final['RootFS']['Layers'][:-1] != metadata['RootFS']['Layers']:
            raise RuntimeError('Distribution wrapper changed runtime layers: ' + service)
        manifest['images'][service] = {'tag': tag, 'base_id': metadata['Id'], 'base_layers': metadata['RootFS']['Layers'],
            'application_revision': metadata['Config']['Labels'].get('org.opencontainers.image.revision'), 'layers': final['RootFS']['Layers']}
        tags.append(tag)
    archive = args.output / ('application-images-' + args.version + '.tar.gz')
    with archive.open('xb') as raw:
        with gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as compressed:
            process = subprocess.Popen(['docker', 'image', 'save', *tags], stdout=subprocess.PIPE)
            shutil.copyfileobj(process.stdout, compressed)
            if process.wait() != 0:
                raise RuntimeError('Image export failed')
    with tarfile.open(archive) as bundle:
        entries = json.load(bundle.extractfile('manifest.json'))
        for service, image in manifest['images'].items():
            entry = next(e for e in entries if image['tag'] in e['RepoTags'])
            raw = bundle.extractfile(entry['Config']).read()
            image['config_digest'] = 'sha256:' + hashlib.sha256(raw).hexdigest()
            configuration = json.loads(raw)['config']
            image['configuration'] = {field: configuration.get(field) or None for field in CONFIG_FIELDS}
    manifest['archive'] = {'name': archive.name, 'sha256': checksum(archive)}
    (args.output / 'container-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'source': source, 'version': args.version, 'images': tags, 'archive_bytes': archive.stat().st_size}))


def _inventory(path, get, *, runs=False):
    separator = '&' if '?' in path else '?'
    rows = []
    page = 1
    while True:
        response = get(f'{path}{separator}per_page=100&page={page}')
        items = response['workflow_runs'] if runs else response
        if not isinstance(items, list) or len(items) > 100:
            raise RuntimeError('Invalid GitHub inventory page')
        rows.extend(items)
        if len(items) < 100:
            if runs and len(rows) != response['total_count']:
                raise RuntimeError('Incomplete workflow inventory')
            return rows
        page += 1


def release_assets(release_id, get=None):
    assets = _inventory(f'repos/{REPOSITORY}/releases/{release_id}/assets', get or api)
    if len({item['name'] for item in assets}) != len(assets):
        raise RuntimeError('Duplicate Release asset name')
    return assets


def verify_main_runs(source):
    runs = _inventory(f'repos/{REPOSITORY}/actions/runs?branch=main&head_sha={source}&event=push', api, runs=True)
    for workflow in ('.github/workflows/ci.yml', '.github/workflows/security.yml'):
        matching = [row for row in runs if row['path'] == workflow and row['head_sha'] == source
                    and row['head_branch'] == 'main' and row['event'] == 'push']
        latest = max(matching, key=lambda row: row['id'], default=None)
        if not latest or latest['status'] != 'completed' or latest['conclusion'] != 'success':
            raise RuntimeError('Required exact-commit main workflow did not pass: ' + workflow)


def verify_release_assets(directory, manifest, assets):
    archive = manifest['archive']['name']
    required = {archive, 'container-manifest.json', f"container-sources-{manifest['version']}.zip"}
    if len(assets) != 4 or {a['name'] for a in assets} != required | {'SHA256SUMS'}:
        raise RuntimeError('Expected exactly four distinct Release assets')
    hashes = {}
    for asset in assets:
        name = asset['name']
        path = directory / name
        if path.is_symlink() or not path.is_file() or asset['state'] != 'uploaded' or asset['size'] != path.stat().st_size:
            raise RuntimeError('Incomplete Release asset: ' + name)
        digest = checksum(path)
        if asset.get('digest') != 'sha256:' + digest:
            raise RuntimeError('Release asset checksum mismatch: ' + name)
        if name != 'SHA256SUMS':
            hashes[name] = digest
    if container_sources.sha256_entries((directory / 'SHA256SUMS').read_bytes(), 'Release') != hashes:
        raise RuntimeError('Release checksum list differs from the three validated assets')
    if hashes[archive] != manifest['archive']['sha256']:
        raise RuntimeError('Candidate archive mismatch')


def registry_digest(service, version):
    name = 'langchain-trip-planner-' + service
    versions = _inventory(f'users/WangJinyangX/packages/container/{name}/versions', api)
    if not versions:
        raise RuntimeError('Empty package inventory: ' + name)
    matches = []
    for row in versions:
        tags = row['metadata']['container']['tags']
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise RuntimeError('Invalid package tags: ' + name)
        if version in tags:
            matches.append(row.get('name') or '')
    if not matches:
        return None
    if len(matches) != 1 or not re.fullmatch(r'sha256:[0-9a-f]{64}', matches[0]):
        raise RuntimeError('A published version already exists without a unique digest: ' + name)
    return matches[0]


def verify_registry_destinations(version):
    return {service: registry_digest(service, version) for service in SERVICES}


def registry_image_checks(actual, registry, expected, source, platform):
    # Docker/containerd inspect.Id need not equal the OCI archive config digest.
    if registry['config']['digest'] != expected['config_digest']:
        raise RuntimeError('Registry configuration digest differs from candidate')
    if actual['RootFS']['Layers'] != expected['layers']:
        raise RuntimeError('Pulled ordered layers differ from candidate')
    if {key: actual['Config'].get(key) or None for key in CONFIG_FIELDS} != expected['configuration']:
        raise RuntimeError('Pulled operational configuration differs from candidate')
    if actual['Os'] + '/' + actual['Architecture'] != platform:
        raise RuntimeError('Pulled image platform differs')
    if actual['Config']['Labels']['org.opencontainers.image.revision'] != source:
        raise RuntimeError('Pulled image source differs')


def verify_remote_image(image, manifest, digest):
    tag = image['tag']
    subprocess.run(['docker', 'pull', tag], check=True)
    pulled = inspect(tag)
    prefix = tag.rsplit(':', 1)[0] + '@'
    references = [ref for ref in pulled['RepoDigests'] if ref.startswith(prefix)]
    if len(references) != 1 or not re.fullmatch('sha256:[0-9a-f]{64}', references[0][len(prefix):]):
        raise RuntimeError('Missing or ambiguous registry digest: ' + tag)
    reference = references[0]
    if digest is not None and reference != prefix + digest:
        raise RuntimeError('Registry digest differs from the package inventory: ' + tag)
    registry = json.loads(subprocess.check_output(['docker', 'buildx', 'imagetools', 'inspect', reference, '--raw']))
    registry_image_checks(pulled, registry, image, manifest['source'], manifest['platform'])
    return reference[len(prefix):]


def publish_images(manifest, receipts):
    version = manifest['version']
    destinations = verify_registry_destinations(version)
    # A conflict at the last destination must stop publication before the first write.
    for service, digest in destinations.items():
        if digest is not None:
            verify_remote_image(manifest['images'][service], manifest, digest)
    for service, image in manifest['images'].items():
        current = registry_digest(service, version)
        if destinations[service] is not None and current != destinations[service]:
            raise RuntimeError('Registry target changed during publication: ' + service)
        if current is None:
            subprocess.run(['docker', 'push', image['tag']], check=True)
        digest = verify_remote_image(image, manifest, current)
        receipts[service] = {'tag': image['tag'], 'digest': digest, 'config_digest': image['config_digest'],
                             'reused': current is not None}


def promote(args):
    if os.getenv('CI') != 'true' or os.getenv('GITHUB_REPOSITORY') != REPOSITORY or not os.getenv('GH_TOKEN'):
        raise RuntimeError('Promotion requires this repository Actions workflow')
    manifest = json.loads((args.directory / 'container-manifest.json').read_bytes())
    source = os.environ['GITHUB_SHA']
    if (manifest['source'] != source or manifest['version'] != args.version or manifest.get('platform') != 'linux/amd64'
            or set(manifest['images']) != set(SERVICES)):
        raise RuntimeError('Candidate version/source mismatch')
    if manifest['archive']['name'] != 'application-images-' + args.version + '.tar.gz':
        raise RuntimeError('Unexpected image archive name')
    verify_main_runs(source)
    release = api(f'repos/{REPOSITORY}/releases/tags/{args.version}')
    if (release['tag_name'] != args.version or release['draft']
            or release['target_commitish'] != source or release['prerelease']):
        raise RuntimeError('Expected published stable Release with matching source materials')
    reference = api(f'repos/{REPOSITORY}/git/ref/tags/{args.version}')['object']
    if reference['type'] == 'tag':
        reference = api(f'repos/{REPOSITORY}/git/tags/{reference["sha"]}')['object']
    if reference['type'] != 'commit' or reference['sha'] != source:
        raise RuntimeError('Version tag differs from candidate source')
    verify_release_version(ROOT, args.version, release['body'] or '')
    verify_release_assets(args.directory, manifest, release_assets(release['id']))
    subprocess.run(['docker', 'load', '-i', str(args.directory / manifest['archive']['name'])], check=True)
    for service, image in manifest['images'].items():
        expected = f'{IMAGE_PREFIX}{service}:{args.version}'
        actual = inspect(expected)
        configuration = {field: actual['Config'].get(field) or None for field in CONFIG_FIELDS}
        if image['tag'] != expected or actual['RootFS']['Layers'] != image['layers'] or configuration != image['configuration']:
            raise RuntimeError('Loaded image differs from the validated archive: ' + service)
        if (actual['Config']['Labels']['org.opencontainers.image.revision'] != source
                or image['application_revision'] != source or actual['Os'] + '/' + actual['Architecture'] != manifest['platform']):
            raise RuntimeError('Image source label differs from candidate')
    subprocess.run(['docker', 'login', 'ghcr.io', '-u', os.environ['GITHUB_ACTOR'], '--password-stdin'], input=os.environ['GH_TOKEN'].encode(), check=True)
    receipts = {'source': source, 'version': args.version, 'images': {}}
    try:
        publish_images(manifest, receipts['images'])
    finally:
        (args.directory / 'publication.json').write_text(json.dumps(receipts, indent=2) + '\n', encoding='utf-8')
        subprocess.run(['docker', 'logout', 'ghcr.io'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    sub = parser.add_subparsers(dest='command', required=True)
    preflight = sub.add_parser('check-version')
    preflight.add_argument('--notes', type=Path, required=True)
    local = sub.add_parser('seal')
    local.add_argument('--notes', type=Path, required=True)
    for service in SERVICES:
        local.add_argument('--' + service, required=True)
    local.add_argument('--sources', type=Path, required=True)
    local.add_argument('--output', type=Path, required=True)
    publish = sub.add_parser('promote')
    publish.add_argument('--directory', type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'v\d+\.\d+\.\d+', args.version):
        parser.error('version must be vX.Y.Z')
    if args.command == 'check-version':
        verify_release_version(ROOT, args.version, args.notes.read_text(encoding='utf-8-sig'))
    else:
        {'seal': seal, 'promote': promote}[args.command](args)


if __name__ == '__main__':
    main()
