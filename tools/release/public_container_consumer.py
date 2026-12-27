"""Anonymous release/source/image acquisition; no provider calls or deployment."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import shutil
import tempfile
import subprocess
import tarfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

if __package__:
    from . import container_sources
    from .container_release import CONFIG_FIELDS, registry_image_checks, release_assets, source_access_text, manifest_profile, services_for_profile
    from .container_sources import private_source_path, required_project_files, verify_material_inventory, verify_project_bytes, source_profile, LEGACY_PYTHON_PROFILE, PGVECTOR_PYTHON_PROFILE, verify_python_source_profile
else:
    import container_sources
    from container_release import CONFIG_FIELDS, registry_image_checks, release_assets, source_access_text, manifest_profile, services_for_profile
    from container_sources import private_source_path, required_project_files, verify_material_inventory, verify_project_bytes, source_profile, LEGACY_PYTHON_PROFILE, PGVECTOR_PYTHON_PROFILE, verify_python_source_profile

REPOSITORY = 'WangJinyangX/langchain-trip-planner'
SERVICES = ('agent', 'backend', 'frontend')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def request(url):
    # Deliberately no Authorization header or credential environment lookup.
    try:
        return urlopen(Request(url, headers={'User-Agent': 'trip-anonymous-consumer'}), timeout=120)
    except (HTTPError, URLError) as error:
        parsed = urlsplit(url)
        raise RuntimeError(f'Anonymous HTTP acquisition failed: {parsed.netloc}{parsed.path} ({type(error).__name__})') from None


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def checksum_entries(content):
    result = {}
    for line in content.decode('utf-8').splitlines():
        match = re.fullmatch(r'([a-f0-9]{64})  (.+)', line)
        require(bool(match), 'Malformed checksum entry')
        name = match[2]
        path = PurePosixPath(name)
        require(not path.is_absolute() and '..' not in path.parts and '\\' not in name
                and path.parts and path.as_posix() == name and name not in result, 'Unsafe/duplicate checksum path: ' + name)
        result[name] = match[1]
    return result


def check_zip_types(archive, *, directories):
    for item in archive.infolist():
        directory = item.is_dir()
        kind = stat.S_IFMT(item.external_attr >> 16)
        require((not directory or directories) and kind in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                and not (item.external_attr & 0x10 and not directory), 'Unexpected ZIP file type')


def public_api(path):
    with request('https://api.github.com/' + path) as response:
        return json.load(response)


def verify_current_source_dossier(archive, source, manifest, actual_core_rows, *, root):
    """Compare the *original* rootless canonical source ZIP, not a re-compressed approximation."""
    candidate = source['final_source_dossier']
    expected = manifest['source_dossier_sha256']
    raw = container_sources.canonical_dossier_bytes(candidate)
    require(hashlib.sha256(raw).hexdigest() == expected, 'Published exact source dossier SHA256 differs')
    name = 'runtime-provenance/current/canonical-git-source.zip'
    git_archive = candidate['source']['archive']
    require(name in actual_core_rows and actual_core_rows[name] == {
        'bytes': git_archive['bytes'], 'sha256': git_archive['sha256']},
        'Original canonical full Git source archive is missing or differs')
    # This exact outer member has already passed the original inner checksum
    # and CRC checks. Verify all actual inner Git mode/blob identities as well.
    with tempfile.TemporaryDirectory(prefix='trip-public-git-source-') as folder:
        path = Path(folder).resolve() / 'source.zip'
        with archive.open(name) as stream, path.open('xb') as output:
            shutil.copyfileobj(stream, output)
        current_source = container_sources.verify_full_git_source_archive(
            path, manifest['source'], candidate['source']['tree'], root=root)
    core = container_sources.source_core_identity_from_rows(actual_core_rows, source, revision=manifest['source'])
    receipt = 'runtime-provenance/postgres/gosu-signature-receipt.json'
    require(receipt in actual_core_rows and 0 < archive.getinfo(receipt).file_size <= 65536,
            'Exact bounded independent signature receipt required')
    return container_sources.verify_public_dossier_binding(
        raw, expected, current_source=current_source, current_core=core,
        released_images=manifest['images'], source_manifest=source,
        signature_receipt_raw=archive.read(receipt))


def verify_source_bundle(path, manifest, project_archive):
    with zipfile.ZipFile(path) as archive, zipfile.ZipFile(io.BytesIO(project_archive)) as tag:
        check_zip_types(archive, directories=False)
        names = archive.namelist()
        require(len(names) == len(set(names)), 'Duplicate source ZIP member')
        require(not any(private_source_path(name) for name in names), 'Private/runtime path in source ZIP')
        require(archive.testzip() is None, 'Source ZIP CRC failed')
        sums = checksum_entries(archive.read('SHA256SUMS'))
        require(set(names) == set(sums) | {'SHA256SUMS'}, 'Source ZIP and inner checksum members differ')
        actual_rows = {}
        for name, expected in sums.items():
            with archive.open(name) as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                require(digest == expected, 'Source member hash differs: ' + name)
            if name != 'manifest.json':
                actual_rows[name] = {'bytes': archive.getinfo(name).file_size, 'sha256': digest}
        source = json.loads(archive.read('manifest.json'))
        profile=manifest_profile(manifest)
        require(source_profile(source.get('profile',LEGACY_PYTHON_PROFILE))==profile and
                set(source['images'])==set(services_for_profile(profile)),
                'Corresponding-source profile or actual image role inventory differs')
        if profile==PGVECTOR_PYTHON_PROFILE:
            verify_python_source_profile(source,archive.read('project/backend/requirements-lock.txt'))
        for service in services_for_profile(profile):
            require(source['images'][service]['id'] == manifest['images'][service]['base_id']
                    and source['images'][service]['layers'] == manifest['images'][service]['base_layers'],
                    'Source material describes a different application base: ' + service)
        for name, row in source['downloads'].items():
            require(sums.get(name) == row['sha256'], 'Source download record differs from bundled bytes: ' + name)
        project = [name for name in names if PurePosixPath(name.casefold()).parts[:1] == ('project',)]
        require(all(name.startswith('project/') for name in project), 'Noncanonical project source prefix')
        require(bool(project), 'Source bundle contains no project rebuild materials')
        tag_names = {item.filename for item in tag.infolist() if not item.is_dir()}
        # Older releases predate the generated material inventory and public guide.
        if 'tools/release/container_sources.py' in tag_names:
            expected = {'project/' + name for name in required_project_files(tag_names, profile=profile, revision=manifest['source'])}
            require(set(project) == expected, 'Different project rebuild inventory')
            other = {name: digest for name, digest in sums.items()
                     if name != 'manifest.json' and name not in expected}
            if profile == PGVECTOR_PYTHON_PROFILE:
                verify_material_inventory(source, other, scope='current-core-integrity-only')
            else:
                verify_material_inventory(source, other)
            require(json.loads(archive.read('licenses/REVIEW-SUPPLEMENTS.json')) == source['review_supplements'],
                    'Review supplement differs from manifest')
        if 'AGENTS.md' in tag_names:
            require('project/AGENTS.md' in project, 'Missing public developer guide')
        normalized = []
        for name in project:
            relative = name.removeprefix('project/')
            message = 'Bundled project source differs from the canonical Tag: ' + relative
            require(not private_source_path(relative), 'Private/runtime path in project source')
            require(relative in tag_names, message)
            bundled, committed = archive.read(name), tag.read(relative)
            if verify_project_bytes(bundled, committed, relative):
                normalized.append(relative)
        result = {'members': len(names), 'source_downloads': len(source['downloads']),
                  'all_inner_hashes_verified': True, 'zip_crc_passed': True, 'project_files_match_tag': True,
                  'project_comparison': 'exact_bytes_or_utf8_non_nul_crlf_to_lf',
                  'project_crlf_normalized_files': normalized}
        if profile == PGVECTOR_PYTHON_PROFILE:
            require('tools/release/container_sources.py' in tag_names, 'Current profile requires exact project source inventory')
            result['current_source_dossier'] = verify_current_source_dossier(
                archive, source, manifest, actual_rows, root=Path(__file__).resolve().parents[2])
        return result


def compare_tag_archive(raw, local):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        check_zip_types(archive, directories=True)
        names = archive.namelist()
        require(len(names) == len(set(names)), 'Duplicate hosted source archive member')
        require(archive.testzip() is None, 'Hosted source archive CRC failed')
        roots = {name.split('/')[0] for name in names}
        require(len(roots) == 1, 'Hosted source archive has multiple roots')
        require(all('/' in name and not name.startswith('/') and '..' not in PurePosixPath(name).parts
                    and '\\' not in name for name in names), 'Unsafe hosted source archive path')
        files = {name.split('/', 1)[1]: archive.read(name) for name in names if not name.endswith('/')}
    with zipfile.ZipFile(io.BytesIO(local)) as archive:
        expected = {name: archive.read(name) for name in archive.namelist() if not name.endswith('/')}
    require(files == expected, 'Hosted source archive differs from canonical git archive bytes')
    require(not any(private_source_path(name) for name in files), 'Private/runtime path present in hosted source')
    require({'LICENSE', 'THIRD_PARTY_NOTICES.md'} <= files.keys(), 'Project source license/notice missing')
    return {'source_files': len(files), 'all_file_contents_match_commit': True,
            'private_paths_present': False, 'archive_root': next(iter(roots)),
            'comparison_uses_canonical_git_line_endings': True}


def image_licenses(command, image):
    container = subprocess.check_output([*command, 'create', '--network', 'none', image], text=True).strip()
    try:
        files = {}
        with subprocess.Popen([*command, 'cp', container + ':/licenses/.', '-'], stdout=subprocess.PIPE) as copy:
            with tarfile.open(fileobj=copy.stdout, mode='r|') as archive:
                for member in archive:
                    name = member.name.removeprefix('./')
                    if member.isdir():
                        continue
                    require(member.isfile() and name not in files, 'Unexpected image license entry')
                    files[name] = hashlib.file_digest(archive.extractfile(member), 'sha256').hexdigest()
            copy.stdout.read()
            require(copy.wait() == 0, 'Could not read image license materials')
        return files
    finally:
        subprocess.run([*command, 'rm', '--volumes', container], check=True, stdout=subprocess.DEVNULL)


def license_inventory(bundle, version):
    with zipfile.ZipFile(bundle) as archive:
        hashes = checksum_entries(archive.read('SHA256SUMS'))
    expected = {name.removeprefix('licenses/'): digest for name, digest in hashes.items()
                if name.startswith('licenses/')}
    for name, digest in hashes.items():
        if name.startswith('project/docs/licenses/'):
            expected['project/' + name.removeprefix('project/docs/licenses/')] = digest
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        expected[name] = hashes['project/' + name]
    access = source_access_text(version)
    if version == 'v0.3.1':
        # The historical wrapper predates the repository transfer.
        access = access.replace('github.com/WangJinyangX/', 'github.com/W205614/')
    expected['SOURCE-ACCESS.txt'] = hashlib.sha256(access.encode()).hexdigest()
    return expected


def pull_tag(service, version, sealed_tag):
    current = f'ghcr.io/{REPOSITORY.lower()}-{service}:{version}'
    archived = current.replace('/wangjinyangx/', '/w205614/') if version == 'v0.3.1' else current
    require(sealed_tag == archived, 'Unexpected application registry target')
    return current


def consume(args):
    args.output.mkdir(exist_ok=False)
    args.downloads.mkdir(exist_ok=False)
    evidence = {'passed': False, 'version': args.version, 'source': args.source,
                'boundary': 'Anonymous artifact/image acquisition and exact profile network-none command probes; not full-stack acceptance, provider verification or deployment.'}
    try:
        expected_names = {f'application-images-{args.version}.tar.gz', f'container-sources-{args.version}.zip',
                          'container-manifest.json', 'SHA256SUMS'}
        with request(f'https://api.github.com/repos/{REPOSITORY}/releases/tags/{args.version}') as response:
            release = json.load(response)
        require(not release['draft'] and not release['prerelease'] and release['target_commitish'] == args.source,
                'Expected a public stable Release bound to this source')
        require(release['tag_name'] == args.version, 'Release tag mismatch')
        assets = release_assets(release['id'], get=public_api)
        require(all(a['state'] == 'uploaded' for a in assets), 'Incomplete Release assets')
        require(len(assets) == 4 and {asset['name'] for asset in assets} == expected_names, 'Release must contain exactly four intended assets')
        hashes = {}
        for asset in assets:
            name = asset['name']
            require(bool(re.fullmatch(r'sha256:[a-f0-9]{64}', asset.get('digest') or '')), 'Release asset lacks SHA256: ' + name)
            target = args.downloads / name
            with request(asset['browser_download_url']) as response, target.open('xb') as stream:
                while block := response.read(1024 * 1024):
                    stream.write(block)
            require(target.stat().st_size == asset['size'] and 'sha256:' + sha(target) == asset['digest'], 'Full anonymous asset hash differs: ' + name)
            hashes[name] = asset['digest'].removeprefix('sha256:')
            print('Anonymous full asset hash verified: ' + name, flush=True)
        outer = checksum_entries((args.downloads / 'SHA256SUMS').read_bytes())
        require(set(outer) == expected_names - {'SHA256SUMS'} and all(hashes[name] == value for name, value in outer.items()),
                'Outer SHA256SUMS differs from public assets')
        manifest = json.loads((args.downloads / 'container-manifest.json').read_bytes())
        require(manifest['source'] == args.source and manifest['version'] == args.version,
                'Wrong candidate manifest/source/version')
        profile=manifest_profile(manifest)
        require(manifest['archive']['name'] == f'application-images-{args.version}.tar.gz'
                and manifest['archive']['sha256'] == hashes[manifest['archive']['name']], 'Image archive manifest mismatch')
        tag_object = subprocess.check_output(['git', 'rev-parse', 'refs/tags/' + args.version], text=True).strip()
        require(subprocess.check_output(['git', 'rev-parse', args.version + '^{}'], text=True).strip() == args.source,
                'Checked-out tag does not dereference to expected GITHUB_SHA')
        with request(f'https://api.github.com/repos/{REPOSITORY}/zipball/refs/tags/{args.version}') as response:
            raw = response.read()
        local = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive', '--format=zip', args.source])
        source_result = compare_tag_archive(raw, local)
        evidence['source_material'] = verify_source_bundle(args.downloads / f'container-sources-{args.version}.zip', manifest, local)
        source_result.update(passed=True, tag=args.version, commit=args.source, tag_object=tag_object,
                             zip_bytes=len(raw), zip_sha256=hashlib.sha256(raw).hexdigest())
        (args.output / 'source-archive-verification.json').write_text(json.dumps(source_result, indent=2) + '\n', encoding='utf-8')
        config = args.output / 'empty-docker-config'
        config.mkdir()
        (config / 'config.json').write_text('{"auths":{}}\n', encoding='ascii')
        prefix = ['docker', '--config', str(config.resolve())]
        licenses = license_inventory(args.downloads / f'container-sources-{args.version}.zip', args.version)
        images = {}
        for service in services_for_profile(profile):
            expected = manifest['images'][service]
            tag = pull_tag(service, args.version, expected['tag'])
            repository = tag.rsplit(':', 1)[0]
            subprocess.run(prefix + ['pull', tag], check=True)
            actual = json.loads(subprocess.check_output(prefix + ['image', 'inspect', tag]))[0]
            references = [value for value in actual['RepoDigests'] if value.startswith(repository + '@sha256:')]
            require(len(references) == 1, 'Ambiguous pulled registry digest: ' + service)
            reference = references[0]
            registry = json.loads(subprocess.check_output(prefix + ['buildx', 'imagetools', 'inspect', reference, '--raw']))
            registry_image_checks(actual, registry, expected, args.source, manifest['platform'])
            notices = image_licenses(prefix, reference)
            # The v0.3.1 Java base already contained five older notices below /licenses.
            if args.version == 'v0.3.1' and service == 'backend':
                require(licenses.items() <= notices.items() and len(notices) == len(licenses) + 5,
                        'Historical image license inventory differs')
            else:
                require(notices == licenses, 'Image license files differ from the bundle')
            if service == 'agent':
                command = ['python', '-c', "from pathlib import Path;print(Path('/licenses/SOURCE-ACCESS.txt').read_text());import app.agent_api.main;print('Agent import OK')"]
            elif service == 'backend':
                command = ['java', '-version']
            elif service == 'frontend':
                command = ['/docker-entrypoint.sh', 'nginx', '-t']
            elif service == 'postgres':
                # Verify the actual anonymous image has versioned PostgreSQL
                # tools and vector extension, not a tag referring to another DB.
                command=['/bin/sh','-ceu',
                         "test \"$(pg_config --version)\" = 'PostgreSQL 17.12'; "
                         "test -f \"$(pg_config --pkglibdir)/vector.so\"; "
                         "grep -Fx \"default_version = '1.0.0'\" \"$(pg_config --sharedir)/extension/vector.control\""]
            else:
                raise RuntimeError('Unknown application role')
            subprocess.run(prefix + ['run', '--rm', '--network', 'none', '--add-host', 'backend:127.0.0.1',
                                     '--entrypoint', command[0], reference, *command[1:]], check=True)
            images[service] = {'reference': reference, 'image_id': actual['Id'], 'anonymous_pull': True,
                               'layers_and_configuration_match': True, 'registry_config_digest_verified': True,
                               'runtime_command_passed': True, 'verified_license_files': len(licenses)}
        evidence.update(passed=True, assets=hashes, images=images, anonymous_release_assets_downloaded=True,
                        all_outer_and_inner_hashes_verified=True, no_account_credentials_used=True,
                        asset_http_authorization_header=False, docker_config_empty=True)
    except Exception as error:
        evidence['failure'] = {'type': type(error).__name__, 'message': str(error)}
        raise
    finally:
        (args.output / 'public-acquisition.json').write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument('--source', default=os.environ.get('GITHUB_SHA'))
    parser.add_argument('--output', type=Path, default=Path('consumer-evidence'))
    parser.add_argument('--downloads', type=Path, default=Path('consumer-downloads'))
    args = parser.parse_args()
    require(bool(re.fullmatch(r'v\d+\.\d+\.\d+', args.version)), 'Version must be vX.Y.Z')
    require(bool(re.fullmatch(r'[a-f0-9]{40}', args.source or '')), 'Expected full GITHUB_SHA/source commit')
    consume(args)


if __name__ == '__main__':
    main()
