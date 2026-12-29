"""Read-only source acquisition for the exact APK identities and verified Temurin source in this candidate."""
from collections import defaultdict
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import runpy
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit
from threading import RLock
import zipfile

sys.path.insert(0, str(Path.cwd()))
from tools.release import container_sources as sources

BASE = Path(__file__).resolve().parent
CATALOG_SHA = 'af5ddc59c40b95b65367402c3da298b83e3aee0051d8ee22d600717d85dc9826'
PAYLOAD_SHA = 'e0bbc64fe3f1c012fb7b6d6cea8a950d3c7d829de93518737c21e9b7a109192b'
PREVIOUS_ZIP = '545dffd1406bb49ff2344a8968ab1d7e079106c41fd2bcda608fa2dfdf443bd6'
PREVIOUS_INDEX = '6b813c0dc285f15fab841cbd514c66d6c813c16e04552dd3bee3adb5fbf754ac'
FIELDS = ('P','V','o','c','L','A','C')
ORIGINAL_INVENTORY = sources.apk_inventory


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git_oid(kind, data):
    return hashlib.sha1(kind + b' ' + str(len(data)).encode() + b'\0' + data).hexdigest()


def key_for(origin, commit):
    return f'alpine/recipes/{origin}-{commit}.tar.gz'


def gitlab_url(row):
    commit = row['commit']
    return (f'https://gitlab.alpinelinux.org/alpine/aports/-/archive/{commit}/'
            f'aports-{commit}.tar.gz?path={row["section"]}/{row["origin"]}')


def assert_tree(raw, row):
    if len(raw) != row['bytes'] or digest(raw) != row['sha256']:
        raise ValueError('Source archive does not match the accepted member')
    entries = {}; links = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as source:
        names = set()
        for member in source:
            parts = member.name.split('/')
            if (member.name in names or any(p in ('','.','..') or '\\' in p for p in parts)):
                raise ValueError('Unexpected package source path')
            names.add(member.name)
            if member.isdir():
                continue
            if len(parts) != 4 or parts[1:3] != [row['section'],row['origin']]:
                raise ValueError('Unexpected package recipe directory')
            name = parts[-1]
            if member.issym():
                target = member.linkname
                if target in ('','.','..') or '/' in target or '\\' in target:
                    raise ValueError('Unexpected recipe symlink target')
                data = target.encode(); mode = '120000'; links.append(target)
            elif member.isreg():
                data = source.extractfile(member).read()
                mode = '100755' if member.mode & 0o111 else '100644'
            else:
                raise ValueError('Unexpected file type in package source')
            if name in entries:
                raise ValueError('Duplicate recipe file')
            entries[name] = (mode, git_oid(b'blob', data))
    if (len(entries) != row['members'] or 'APKBUILD' not in entries
            or any(entries.get(t, ('',))[0] not in ('100644','100755') for t in links)):
        raise ValueError('Incomplete source tree or unbound symlink')
    body = b''.join(mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(oid)
                    for name,(mode,oid) in sorted(entries.items()))
    if git_oid(b'tree', body) != row['subtree']:
        raise ValueError('Member bytes, filenames or modes differ from the exact upstream Git tree')


def load_inputs(base):
    cat_path, data_path = base/'previous-aports.json', base/'previous-aports.zip'
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size > (1 << 20) for p in (cat_path,data_path)):
        raise ValueError('Invalid closed-set source files')
    raw, zipped = cat_path.read_bytes(), data_path.read_bytes()
    if digest(raw) != CATALOG_SHA or digest(zipped) != PAYLOAD_SHA:
        raise ValueError('Changed closed-set catalogue or payload')
    doc = json.loads(raw); rows = doc['recipes']
    if (doc['previous_source_index_sha256'] != PREVIOUS_INDEX or doc['previous_zip_sha256'] != PREVIOUS_ZIP
            or tuple(doc['package_identity_fields']) != FIELDS or len(rows) != 103):
        raise ValueError('Unexpected previous source receipt')
    with zipfile.ZipFile(io.BytesIO(zipped)) as z:
        want = {Path(k).name for k in rows}
        if len(want) != len(rows) or len(z.infolist()) != len(rows) or set(z.namelist()) != want or z.testzip():
            raise ValueError('Source input member set or CRC differs')
        files = {}
        for key,row in rows.items():
            if (key != key_for(row['origin'],row['commit']) or not row['package_identities']
                    or any(p[2:4] != [row['origin'],row['commit']] for p in row['package_identities'])):
                raise ValueError('Unbound archive-to-package identity')
            raw = z.read(Path(key).name); assert_tree(raw,row); files[key] = raw
    return rows,files



# Both exact upstream members were acquired and fully verified in the prior R9
# candidate. The old application was never published; these are independent
# upstream materials, not a previous formal product or a new HTTP response.
TEMURIN_CATALOG_SHA = '5777db5d2feea85f992cef74ce9a2c0cc6a5117b6658b1953a7221302d2a40ab'
TEMURIN_PAYLOAD_SHA = '8dc45e22c280cdcd54afec96822f7accd95234e5c2b0937879bab5e6ccff12e1'
TEMURIN_COMMIT = '1cf43d7a3e77886bfea7d550a902e151a87d724d'
TEMURIN_TREE = '993b2e52c4a4c6a01caa9202220ae5d41880d789'
TEMURIN_IDENTITY = 'indexes/temurin-build-' + TEMURIN_COMMIT + '.json'
TEMURIN_ARCHIVE = 'runtimes/temurin-build-' + TEMURIN_COMMIT + '.tar.gz'
TEMURIN_URLS = {
    TEMURIN_IDENTITY: 'https://api.github.com/repos/adoptium/temurin-build/commits/' + TEMURIN_COMMIT,
    TEMURIN_ARCHIVE: 'https://codeload.github.com/adoptium/temurin-build/tar.gz/' + TEMURIN_COMMIT,
}
TEMURIN_BYTES = {
    TEMURIN_IDENTITY: (32049, '82a3e2636295cdab0408ac4dd074f15da0f5b797a5f1c268a8f2d48e1130ba85', False),
    TEMURIN_ARCHIVE: (625385, 'f524e42fdb6480934dae49e59b07bd979763dfb413046f73b8cbceefe5b08591', True),
}
TEMURIN_RUNTIME = {
    'IMPLEMENTOR_VERSION': 'Temurin-21.0.13+9', 'SOURCE': '.:git:2ab10ca20c19',
    'BUILD_SOURCE': 'git:' + TEMURIN_COMMIT,
    'BUILD_SOURCE_REPO': 'https://github.com/adoptium/temurin-build.git',
}
TEMURIN_LICENSES = {
    'LICENSE':'6b9522191b8cb7126b2d214edd7f782d2ccd83c467e9c03b8af9e0bf903b49b4',
    'NOTICE':'af830a6ca6ad0a57f357dc0435f9d8b5770704bbe0cf99a9fd82c97bfb0b3ca9',
}
TEMURIN_PRIOR = {
    'run':52134377813, 'control':'67499ca08a1d9f22ac7dae9f1c5f20712230ee83',
    'source':'6248112d4d44002299242b2ccbdecdde48766e54',
    'status':'independently verified historical candidate source materials; application never formally published',
    'official_sealed_artifact_id':17988336381,
    'official_sealed_artifact_sha256':'3c0c9d1ea0995f0156e39523d4e1dbc356327f97d3dea857f68'+'04e312584d174',
    'source_archive_sha256':'13781c95f38acb1ec410630293d4ec0f10f06ff67ed3a0513dda4e3e83ee6642',
    'source_archive_bytes':1743589486,
    'source_manifest_sha256':'0d0fde24022b9b3dc4e72a2d4f878083022247e2c4dd6c703ce54ea0e261d532',
    'source_dossier_sha256':'cb73d818577c1c83a659546f35da6e52eb13b6980f173768d0952f3d590b3452',
    'sums_sha256':'1747104f20d086bf6c4103692af771e508bdd15165c7d1623087dca71e57e6e3',
}
TEMURIN_INVENTORY_SHA='9adc3a953a6812460c90281131c3b9cb614626d944eba8989dca8ee063a81c9c'
TEMURIN_INPUT_TREES={'business-backend':'4fd5948fffea44a33c29d8e27e34f5727d419170',
                     'tools/release':'6312138e636c27da7129ecbe68bdb7cdea4828c6',
                     'deploy/docker':'3c1586a033710c237477adc4a27965afe0e92be4'}


def checked_temurin_runtime(release):
    if not isinstance(release,str):
        raise ValueError('Unexpected actual Java release')
    actual={}
    for line in release.splitlines():
        key,sep,value=line.partition('=')
        if key in TEMURIN_RUNTIME:
            if not sep or key in actual or not (value.startswith('"') and value.endswith('"')):
                raise ValueError('Ambiguous actual Java release field')
            actual[key]=value[1:-1]
    if actual!=TEMURIN_RUNTIME:
        raise ValueError('Actual Java runtime does not match the verified source material')


def assert_temurin_tree(raw):
    root={}; paths=set(); licenses={}; files=0; top='temurin-build-'+TEMURIN_COMMIT
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as source:
        if source.pax_headers.get('comment')!=TEMURIN_COMMIT:
            raise ValueError('Source archive Git commit differs')
        for member in source:
            parts=member.name.split('/')
            if parts[0]!=top or any(p in ('','.','..') or '\\' in p or '\x00' in p for p in parts) or member.name in paths:
                raise ValueError('Unexpected Temurin source path')
            paths.add(member.name)
            if member.isdir():
                continue
            if not member.isreg() or len(parts)<2:
                raise ValueError('Unexpected Temurin source member type')
            data=source.extractfile(member).read()
            if len(data)!=member.size:
                raise ValueError('Incomplete Temurin source member')
            if len(parts)==2 and parts[1] in TEMURIN_LICENSES:
                licenses[parts[1]]=digest(data)
            dest=root
            for part in parts[1:-1]:
                dest=dest.setdefault(part,{})
                if not isinstance(dest,dict):
                    raise ValueError('Temurin source file/directory collision')
            if parts[-1] in dest:
                raise ValueError('Duplicate Temurin source file')
            dest[parts[-1]]=('100755' if member.mode & 0o111 else '100644',git_oid(b'blob',data))
            files+=1
    def tree_oid(node):
        body=[]
        for name,value in sorted(node.items(),key=lambda item:item[0].encode()+(b'/' if isinstance(item[1],dict) else b'')):
            mode,oid=('40000',tree_oid(value)) if isinstance(value,dict) else value
            body.append(mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(oid))
        return git_oid(b'tree',b''.join(body))
    if len(paths)!=203 or files!=153 or licenses!=TEMURIN_LICENSES or tree_oid(root)!=TEMURIN_TREE:
        raise ValueError('Temurin source tree, members, or retained license differs')


def verify_temurin_material(relative, raw):
    if relative not in TEMURIN_BYTES:
        raise ValueError('Unexpected Temurin source member')
    size,sha,_=TEMURIN_BYTES[relative]
    if len(raw)!=size or digest(raw)!=sha:
        raise ValueError('Temurin source member hash or length differs')
    if relative==TEMURIN_IDENTITY:
        identity=json.loads(raw)
        if (identity['sha']!=TEMURIN_COMMIT or identity['commit']['tree']['sha']!=TEMURIN_TREE
                or identity['url']!=TEMURIN_URLS[relative]
                or identity['html_url']!='https://github.com/adoptium/temurin-build/commit/'+TEMURIN_COMMIT):
            raise ValueError('Temurin official prior Git identity differs')
    else:
        assert_temurin_tree(raw)


def temurin_original_record(relative):
    size,sha,immutable=TEMURIN_BYTES[relative]
    return {'url':TEMURIN_URLS[relative],'bytes':size,'sha256':sha,
            'upstream_checksum':None,'algorithm':None,'immutable_reference':immutable}


def load_temurin(base):
    cat_path,data_path=base/'previous-temurin.json',base/'previous-temurin.zip'
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size>(1<<20) for p in (cat_path,data_path)):
        raise ValueError('Invalid prior Temurin proof files')
    raw,payload=cat_path.read_bytes(),data_path.read_bytes()
    if digest(raw)!=TEMURIN_CATALOG_SHA or digest(payload)!=TEMURIN_PAYLOAD_SHA:
        raise ValueError('Prior Temurin proof changed')
    doc=json.loads(raw)
    if (doc['schema']!='verified-prior-candidate-temurin-source-v1'
            or doc['upstream_repository']!='https://github.com/adoptium/temurin-build'
            or doc['upstream_commit']!=TEMURIN_COMMIT or doc['upstream_tree']!=TEMURIN_TREE
            or doc['archive_regular_files']!=153 or doc['archive_all_members']!=203
            or doc['license']!='Apache-2.0' or doc['license_member_sha256']!=TEMURIN_LICENSES
            or doc['reviewed_runtime_release_fields']!=TEMURIN_RUNTIME
            or doc['prior_candidate']!=TEMURIN_PRIOR or doc['java_inventory_sha256_lf']!=TEMURIN_INVENTORY_SHA
            or doc['reviewed_unchanged_java_inputs']!=TEMURIN_INPUT_TREES
            or doc['members']!={n:temurin_original_record(n) for n in TEMURIN_BYTES}):
        raise ValueError('Prior Temurin provenance/content receipt differs')
    # The archived proof retains its original trees. Only the Pillow source
    # inventory in container_sources.py changed in the reviewed v0.4.2 tools.
    current_trees={**TEMURIN_INPUT_TREES, 'tools/release':'5d8925d2aabc5a79a45a082a2d923ea3a4923c20'}
    if any(sources.run('git','rev-parse','HEAD:'+name).decode().strip()!=oid for name,oid in current_trees.items()):
        raise ValueError('Current immutable Java source/build inputs differ')
    inventory=(sources.ROOT/'tools/release/container-java-dependencies.json').read_bytes().replace(b'\r\n',b'\n')
    if digest(inventory)!=TEMURIN_INVENTORY_SHA:
        raise ValueError('Current reviewed Java inventory differs')
    runtime=json.loads(inventory)['runtime_source']
    if runtime['implementor_version']!=TEMURIN_RUNTIME['IMPLEMENTOR_VERSION'] or not runtime['source_commit'].startswith(TEMURIN_RUNTIME['SOURCE'].split(':')[-1]):
        raise ValueError('Current reviewed Java source differs')
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        if len(z.infolist())!=2 or set(z.namelist())!=set(TEMURIN_BYTES) or z.testzip():
            raise ValueError('Prior Temurin ZIP members or CRC differ')
        actual={}
        for name in TEMURIN_BYTES:
            data=z.read(name);verify_temurin_material(name,data);actual[name]=data
    return doc,actual


def temurin_reuse_record(relative):
    return dict(temurin_original_record(relative),
                source_kind='prior-verified-official-temurin-candidate',
                acquisition='Reuse exact independently verified upstream bytes from historical nonpublished R9 candidate; no new HTTP response',
                requested_origin_url=TEMURIN_URLS[relative],
                previous_candidate=TEMURIN_PRIOR,
                upstream_git_commit=TEMURIN_COMMIT,upstream_root_tree=TEMURIN_TREE)


def verify_temurin_output(manifest_path):
    # Real post-collection boundary: the original Java collector validated the
    # actual image, classpath and downloaded OpenJDK/Maven materials. The two
    # source reuse records must be present and truthful in this new output.
    load_temurin(BASE)
    manifest=json.loads(manifest_path.read_bytes())
    checked_temurin_runtime(manifest['java']['release'])
    for relative in TEMURIN_BYTES:
        path=manifest_path.parent/relative
        if path.is_symlink() or not path.is_file() or manifest['downloads'][relative]!=temurin_reuse_record(relative):
            raise ValueError('Expected real Temurin reuse output/provenance absent')
        verify_temurin_material(relative,path.read_bytes())
    # Original locked upstream OpenJDK source still must be acquired normally.
    inv=json.loads((sources.ROOT/'tools/release/container-java-dependencies.json').read_bytes())
    jdk=inv['runtime_source']['archive'];row=manifest['downloads']['runtimes/'+jdk['name']]
    if (row['url']!=jdk['browser_download_url'] or row['bytes']!=jdk['size']
            or row['sha256']!=jdk['digest'].removeprefix('sha256:')
            or row['upstream_checksum']!=jdk['digest'].removeprefix('sha256:')
            or row['algorithm']!='sha256' or 'source_kind' in row):
        raise ValueError('Original verified upstream OpenJDK source output differs')



# Exact old official raw sources only; fixed requests/roles proven against the
# same Git blobs, the unchanged current source locks and the new actual output.
RAW_CATALOG_SHA='1e94dc623a79f9a9012be55c78aa381949dda6e9f0c8d66bc29bd0014e8a6859'
RAW_PAYLOAD_SHA='cc171af50678aa23eae023d6b824ff9e49fd17c75bd98c0c4ccef19b7a2a92f7'
RAW_ROOTS={
    ('google/or-tools','551ad10d94835c99e5e1e684500d3db398c0e345'):'8f746840b74f32ce4b9d3ff0231ed2cabbd5072d',
    ('spdx/license-list-data','31846481de7ea17d92f2f46fad76abe58b2e9bb0'):'ebe733f22729b7438336d4087af86220b17945a9',
    ('eclipse-ee4j/expressly','28cb234b8df944c3e5fe4df0808a2ac78bb191f6'):'272bf3badb48acc7e4b47956c078bf601fdeb507',
}
RAW_CURRENT_LOCKS={
    'tools/release/container-wheel-sources.json':'9053df0115b6b3684b98f8501da6d7ddf0545e8b6ebfeb8ad6210f17427dbedf',
    'backend/requirements-lock.txt':'407143ceb905e2cdb80a530741d300e79d3235e174e5a08ef55831a9cae1e975',
    'tools/release/container_license_supplements.py':'76afd951dc4d4c5dc83a7ecce67749ef4af9b0e68ec0214c936ec684d4ba184d',
    'tools/release/container-java-dependencies.json':TEMURIN_INVENTORY_SHA,
}
RAW_PG_UNCHANGED=sorted('postgres-source/recipe/'+n for n in ('Dockerfile','LICENSE','docker-ensure-initdb.sh','docker-entrypoint.sh'))
RAW_NOTICE_OUTPUT={
    'notices/google-or-tools/551ad10d94835c99e5e1e684500d3db398c0e345/LICENSE':'licenses/official-fixed-raw/google-or-tools/LICENSE',
    'notices/eclipse-ee4j-expressly/28cb234b8df944c3e5fe4df0808a2ac78bb191f6/NOTICE.md':'licenses/official-fixed-raw/eclipse-ee4j-expressly/NOTICE.md',
}


def verify_raw_member(relative, row, raw):
    original=row['original'];repo=row['repository'];commit=row['commit'];root=row['root_tree'];path=row['path']
    if (RAW_ROOTS.get((repo,commit))!=root
            or original['url']!=f'https://raw.githubusercontent.com/{repo}/{commit}/{path}'
            or any(x in ('','.','..') or '\\' in x for x in path.split('/'))
            or relative.startswith('postgres-source/')
            or len(raw)!=original['bytes'] or digest(raw)!=original['sha256']
            or git_oid(b'blob',raw)!=row['git_blob']):
        raise ValueError('Fixed raw source differs')
    if original['upstream_checksum'] is not None:
        if original['algorithm']!='sha256' or original['upstream_checksum']!=digest(raw):
            raise ValueError('Fixed raw upstream checksum differs')
    elif original['algorithm'] is not None:
        raise ValueError('Unexpected previously acquired raw algorithm')
    if type(original['immutable_reference']) is not bool:
        raise ValueError('Unexpected previously acquired raw flag')
    chain=row['chain'];parts=path.split('/')
    if len(chain)!=len(parts):
        raise ValueError('Fixed raw tree path length differs')
    current=root
    for i,(entry,name) in enumerate(zip(chain,parts)):
        if entry['parent_tree']!=current or entry['path']!=name or not len(entry['sha'])==40:
            raise ValueError('Fixed raw Git tree ancestry differs')
        if i+1<len(parts):
            if entry['type']!='tree' or entry['mode']!='040000':
                raise ValueError('Fixed raw expected directory')
        elif entry['type']!='blob' or entry['mode']!=row['mode'] or entry['mode'] not in ('100644','100755') or entry['sha']!=row['git_blob'] or entry['size']!=len(raw):
            raise ValueError('Fixed raw expected exact Git blob identity')
        current=entry['sha']


def load_fixed_raw(base):
    cat_path,data_path=base/'previous-fixed-raw.json',base/'previous-fixed-raw.zip'
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size>(1<<20) for p in (cat_path,data_path)):
        raise ValueError('Invalid fixed raw material inputs')
    raw,payload=cat_path.read_bytes(),data_path.read_bytes()
    if digest(raw)!=RAW_CATALOG_SHA or digest(payload)!=RAW_PAYLOAD_SHA:
        raise ValueError('Fixed raw catalogue/payload bytes differ')
    doc=json.loads(raw);rows=doc['members'];notice={}
    if (doc['schema']!='verified-prior-candidate-fixed-raw-source-v1'
            or doc['previous_candidate_run']!=TEMURIN_PRIOR['run']
            or doc['previous_candidate_source_manifest_sha256']!=TEMURIN_PRIOR['source_manifest_sha256']
            or doc['previous_candidate_source_archive_sha256']!=TEMURIN_PRIOR['source_archive_sha256']
            or doc['previous_candidate_source_dossier_sha256']!=TEMURIN_PRIOR['source_dossier_sha256']
            or doc['previous_candidate_status']!='historical independently verified source material; application never formally published'
            or doc['excluded_unchanged_independent_postgres_staging']!=RAW_PG_UNCHANGED
            or doc['original_raw_count']!=36 or doc['actual_closed_member_count']!=32 or len(rows)!=32
            or doc['actual_closed_member_bytes']!=212975
            or sum(v['original']['bytes'] for v in rows.values())!=212975
            or len({v['original']['url'] for v in rows.values()})!=29):
        raise ValueError('Fixed raw material receipt differs')
    roles=defaultdict(int)
    for member,row in rows.items():
        role=row['role'];roles[role]+=1
        expected_role=('ortools-python-wheel' if row['repository']=='google/or-tools' and member.startswith('wheel-libraries/ortools')
                       else 'java-expressly-license' if row['repository']=='eclipse-ee4j/expressly' and member=='licenses/java-terms/expressly-6.0.0-LICENSE.md'
                       else 'java-spdx-terms' if row['repository']=='spdx/license-list-data' and member.startswith('licenses/java-terms/')
                       else 'native-rust-spdx-supplement' if row['repository']=='spdx/license-list-data' and member.startswith('licenses/native-rust-terms/') else None)
        if role!=expected_role or role is None:
            raise ValueError('Wrong fixed raw dependency scope')
    if dict(roles)!={'java-expressly-license':1,'java-spdx-terms':6,'native-rust-spdx-supplement':10,'ortools-python-wheel':15}:
        raise ValueError('Wrong fixed raw role counts')
    if {(x['repository'],x['commit']):x['root_tree'] for x in doc['confirmed_public_upstream_notices']}!=RAW_ROOTS:
        raise ValueError('Fixed raw legal-source provenance differs')
    for repo in doc['confirmed_public_upstream_notices']:
        for name,entry in repo['notices'].items():
            if entry['repo_root_tree']!=repo['root_tree'] or entry['url']!=f'https://github.com/{repo["repository"]}/blob/{repo["commit"]}/{name}':
                raise ValueError('Fixed raw upstream legal identity differs')
            if entry['member'] not in rows:
                if entry['member'] not in RAW_NOTICE_OUTPUT:
                    raise ValueError('Unexpected newly included license notice')
                notice[entry['member']]=dict(entry,repository=repo['repository'],commit=repo['commit'],name=name)
        if repo['repository']=='spdx/license-list-data':
            proof=repo['provenance_readme']
            if (repo['notices'] or proof['git_blob']!='2b861e4f36d79209d032a534bd6d28b1d27d7cb9'
                    or proof['sha256']!='9d5e2eaa0daa05418074f90201d1e320fd3792018fe1a2ffdc3ebf69c9fffc44'):
                raise ValueError('Fixed SPDX data provenance differs')
    if set(notice)!=set(RAW_NOTICE_OUTPUT):
        raise ValueError('Required fixed raw legal notice set differs')
    for name,d in RAW_CURRENT_LOCKS.items():
        if digest((sources.ROOT/name).read_bytes().replace(b'\r\n',b'\n'))!=d:
            raise ValueError('Current exact fixed raw dependency input differs')
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        if len(z.infolist())!=34 or set(z.namelist())!=set(rows)|set(notice) or z.testzip():
            raise ValueError('Fixed raw payload member set or CRC differs')
        data={}
        for name in rows:
            b=z.read(name);verify_raw_member(name,rows[name],b);data[name]=b
        for name,entry in notice.items():
            b=z.read(name)
            if len(b)!=entry['bytes'] or digest(b)!=entry['sha256'] or git_oid(b'blob',b)!=entry['git_blob']:
                raise ValueError('Fixed raw original legal notice bytes differ')
            data[name]=b
    return rows,notice,data


def raw_request_matches(relative,url,expected,algorithm,immutable,rows):
    row=rows.get(relative)
    if row is None:return False
    original=row['original']
    return (url==original['url'] and expected==original['upstream_checksum']
            and algorithm==(original['algorithm'] or 'sha256') and immutable is original['immutable_reference'])


def raw_reuse_record(row):
    return dict(row['original'],source_kind='prior-verified-official-fixed-raw-candidate',
                acquisition='Exact historical independently verified upstream raw bytes, not a new HTTP response',
                requested_origin_url=row['original']['url'],previous_candidate=TEMURIN_PRIOR,
                upstream_repository=row['repository'],upstream_git_commit=row['commit'],
                upstream_root_tree=row['root_tree'],upstream_git_blob=row['git_blob'],
                upstream_git_path=row['path'],upstream_git_mode=row['mode'],dependency_scope=row['role'])


def fixed_notice_record(entry):
    return {'url':f'https://api.github.com/repos/{entry["repository"]}/git/blobs/{entry["git_blob"]}',
            'sha256':entry['sha256'],'bytes':entry['bytes'],'upstream_checksum':None,'algorithm':None,
            'immutable_reference':True,'acquisition':'Official public fixed-commit Git license/notice blob, decoded exact bytes',
            'upstream_git_commit':entry['commit'],'upstream_git_blob':entry['git_blob']}


def same_official_fetch(fetch,url,relative,expected,algorithm,immutable,*,sleep=time.sleep,now=lambda:datetime.now(timezone.utc)):
    # The original collector retains its existing transport retries, deadlines
    # and checksum behavior. Add at most two retries for actual HTTP503 only,
    # with the exact same HTTPS URL and arguments; never retry 403 or 429.
    for retry in range(3):
        try:return fetch(url,relative,expected,algorithm,immutable=immutable)
        except RuntimeError as error:
            cause=error.__cause__
            if retry==2 or not isinstance(cause,HTTPError) or cause.code!=503 or urlsplit(url).scheme!='https':
                raise
            header=(cause.headers.get('Retry-After') if cause.headers is not None else None)
            delay=(2,5)[retry]
            if header is not None:
                try:
                    if header.isdecimal():delay=int(header)
                    else:
                        until=parsedate_to_datetime(header)
                        if until.tzinfo is None:raise ValueError()
                        delay=max(0,(until-now()).total_seconds())
                except (ValueError,TypeError,OverflowError):
                    raise error
            if not 0<=delay<=120:
                raise
            print('Official source temporarily unavailable (HTTP503), bounded same-URL retry: '+relative,flush=True)
            sleep(delay)


def verify_fixed_raw_output(manifest_path):
    rows,notice,data=load_fixed_raw(BASE)
    doc=json.loads(manifest_path.read_bytes())
    recorded={k for k,v in doc['downloads'].items() if v.get('source_kind')=='prior-verified-official-fixed-raw-candidate'}
    if recorded!=set(rows):
        raise ValueError('Actual fixed raw source usage differs from exact current closure')
    for k,row in rows.items():
        path=manifest_path.parent/k
        if path.is_symlink() or not path.is_file() or doc['downloads'][k]!=raw_reuse_record(row):
            raise ValueError('Actual fixed raw source provenance differs')
        b=path.read_bytes();verify_raw_member(k,row,b)
        if b!=data[k]:raise ValueError('Actual fixed raw source bytes differ')
    for k,entry in notice.items():
        relative=RAW_NOTICE_OUTPUT[k];path=manifest_path.parent/relative
        if path.is_symlink() or not path.is_file() or path.read_bytes()!=data[k] or doc['downloads'][relative]!=fixed_notice_record(entry):
            raise ValueError('Actual fixed raw redistribution notice differs')
    ortools=[p for p in doc['python']['packages'] if p['name'].lower()=='ortools']
    if len(ortools)!=1 or ortools[0]['version']!='9.15.6755' or ortools[0]['source_release']['commit']!='551ad10d94835c99e5e1e684500d3db398c0e345':
        raise ValueError('Actual fixed OR-Tools dependency differs')
    if not any(x=={'groupId':'org.glassfish.expressly','artifactId':'expressly','version':'6.0.0'} for x in doc['java']['packages']):
        raise ValueError('Actual fixed Expressly dependency differs')
    if not doc['review_supplements']['native_rust_source_locks'] or not doc['review_supplements']['crate_sources_and_notices']:
        raise ValueError('Actual native Rust original supplemental source closure absent')


class PublishedCollector(sources.Collector):
    def __init__(self, root):
        super().__init__(root)
        self.rows, self.bytes = load_inputs(BASE)
        self.temurin_doc, self.temurin_bytes = load_temurin(BASE)
        self.fixed_raw, self.fixed_notice, self.fixed_raw_bytes = load_fixed_raw(BASE)
        self.seen = defaultdict(set); self.used = set(); self.lock = RLock()

    def observe(self, rows):
        with self.lock:
            for record in rows:
                key = key_for(record.get('o'),record.get('c'))
                if key not in self.rows:continue
                identity = tuple(record.get(f) for f in FIELDS)
                self.seen[key].add(identity)
                if key in self.used:
                    if list(identity) not in self.rows[key]['package_identities']:
                        raise ValueError('Later APK database differs for already acquired source: '+key)
                    self.downloads[key]['observed_package_identities'] = sorted(self.seen[key])

    def fetch(self, url, relative, expected=None, algorithm='sha256', *, immutable=False):
        if raw_request_matches(relative,url,expected,algorithm,immutable,self.fixed_raw):
            with self.lock:
                row=self.fixed_raw[relative];raw=self.fixed_raw_bytes[relative]
                verify_raw_member(relative,row,raw)
                with tempfile.TemporaryDirectory(prefix='exact-fixed-raw-source-') as tmp:
                    local=Path(tmp).resolve()/Path(relative).name;local.write_bytes(raw)
                    target=super().fetch(local.as_uri(),relative,row['original']['sha256'],immutable=immutable)
                verify_raw_member(relative,row,target.read_bytes())
                self.downloads[relative]=raw_reuse_record(row)
                # Keep original upstream redistribution notices with the source
                # bundle as well as with the reproducibility input payload.
                for name,entry in self.fixed_notice.items():
                    if entry['repository']!=row['repository']:continue
                    notice_path=RAW_NOTICE_OUTPUT[name];notice_raw=self.fixed_raw_bytes[name]
                    with tempfile.TemporaryDirectory(prefix='exact-fixed-source-notice-') as tmp:
                        notice_file=Path(tmp).resolve()/Path(name).name;notice_file.write_bytes(notice_raw)
                        staged=super().fetch(notice_file.as_uri(),notice_path,entry['sha256'],immutable=True)
                    if staged.read_bytes()!=notice_raw:raise ValueError('Fixed raw source legal notice differs')
                    self.downloads[notice_path]=fixed_notice_record(entry)
                return target
        if relative in TEMURIN_BYTES or url in TEMURIN_URLS.values():
            if (relative not in TEMURIN_BYTES or url!=TEMURIN_URLS[relative]
                    or expected is not None or algorithm!='sha256' or immutable is not TEMURIN_BYTES[relative][2]):
                raise ValueError('Not the exact prior Temurin source request')
            with self.lock:
                raw=self.temurin_bytes[relative]
                verify_temurin_material(relative,raw)
                with tempfile.TemporaryDirectory(prefix='exact-temurin-source-') as tmp:
                    local=Path(tmp).resolve()/Path(relative).name;local.write_bytes(raw)
                    target=super().fetch(local.as_uri(),relative,TEMURIN_BYTES[relative][1],immutable=immutable)
                verify_temurin_material(relative,target.read_bytes())
                self.downloads[relative]=temurin_reuse_record(relative)
                return target
        row = self.rows.get(relative)
        if row is None:
            return same_official_fetch(super().fetch,url,relative,expected,algorithm,immutable)
        if url != gitlab_url(row) or not immutable or expected is not None or algorithm != 'sha256':
            raise ValueError('Not the original verified package recipe request')
        with self.lock:
            seen = self.seen[relative]
            allowed = {tuple(v) for v in row['package_identities']}
            if not seen or not seen <= allowed:
                # A new version, architecture, license or package checksum never borrows old sources.
                return same_official_fetch(super().fetch,url,relative,expected,algorithm,immutable)
            raw=self.bytes[relative]
            with tempfile.TemporaryDirectory(prefix='exact-alpine-recipe-') as tmp:
                local=Path(tmp).resolve()/'recipe.tar.gz';local.write_bytes(raw)
                target=super().fetch(local.as_uri(),relative,row['sha256'],immutable=True)
            assert_tree(target.read_bytes(),row)
            self.used.add(relative)
            meta=self.downloads[relative]; kind=row['source_kind']
            method=('Restore exact upstream Git mode for bash.post-upgrade from audited original blob bytes'
                    if kind=='repacked-at-official-git-tree' else 'Reuse exact previously published archive bytes')
            meta.update(url=row['prior_url'],upstream_checksum=None,algorithm=None,
                        acquisition=method,source_kind=kind,requested_origin_url=url,
                        previous_release='v0.4.0',previous_asset_sha256=PREVIOUS_ZIP,
                        previous_member=relative,previous_member_sha256=row['previous_sha256'],
                        previous_source_index_sha256=PREVIOUS_INDEX,previous_acquisition=row['prior_acquisition'],
                        upstream_git_commit=row['commit'],upstream_root_tree=row['root_tree'],
                        upstream_recipe_tree=row['subtree'],observed_package_identities=sorted(seen))
            if 'correction' in row:meta['archive_correction']=row['correction']
            return target


def observed_inventory(collector, raw, service, database=None):
    # Run every original image/layer check first; never synthesize an installed package.
    rows = ORIGINAL_INVENTORY(collector,raw,service,database)
    collector.observe(rows)
    return rows


def run_original_licenses(args, *, runner=runpy.run_path):
    # Original script/code and its imports remain exact; a scoped alias makes
    # the original Collector import use the same strict source acquisition.
    script=sources.ROOT/'tools/release/container_license_supplements.py'
    if digest(script.read_bytes().replace(b'\r\n',b'\n'))!=RAW_CURRENT_LOCKS['tools/release/container_license_supplements.py']:
        raise ValueError('Original license supplement script differs')
    old_collector=sources.Collector;old_module=sys.modules.get('container_sources');old_args=sys.argv
    try:
        sources.Collector=PublishedCollector
        sys.modules['container_sources']=sources
        sys.argv=[str(script),*args]
        runner(str(script),run_name='__main__')
    finally:
        sources.Collector=old_collector;sys.argv=old_args
        if old_module is None:sys.modules.pop('container_sources',None)
        else:sys.modules['container_sources']=old_module


if __name__=='__main__':
    if sys.argv[1:]==['verify-input']:
        load_inputs(BASE)
        load_temurin(BASE)
        load_fixed_raw(BASE)
    elif len(sys.argv)==3 and sys.argv[1]=='verify-fixed-raw-output':
        verify_fixed_raw_output(Path(sys.argv[2]))
    elif len(sys.argv)>2 and sys.argv[1]=='run-licenses':
        run_original_licenses(sys.argv[2:])
    elif len(sys.argv)==3 and sys.argv[1]=='verify-temurin-output':
        verify_temurin_output(Path(sys.argv[2]))
    else:
        sources.Collector=PublishedCollector
        sources.apk_inventory=observed_inventory
        sources.main()
