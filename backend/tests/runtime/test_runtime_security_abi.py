"""Targeted Linux candidate checks for the reviewed native library updates."""
import ctypes
import importlib.metadata
import importlib.util
from io import BytesIO
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import zlib

import pytest


pytestmark = pytest.mark.skipif(platform.system() != 'Linux' or os.environ.get('TRIP_RUNTIME_ABI_CHECK') != '1',
                               reason='Explicit reviewed Debian runtime image ABI check only')


def test_exact_native_library_revisions_keep_zlib_and_acl_abi_compatible():
    revisions = subprocess.check_output(
        ['dpkg-query', '-W', '-f=${Package}\t${Version}\n', 'libacl1', 'zlib1g', 'libsqlite3-0'], text=True)
    assert dict(line.split('\t') for line in revisions.splitlines()) == {
        'libsqlite3-0': '3.55.0-1+trip3', 'libacl1': '2.4.0-1', 'zlib1g': '1:1.3.dfsg+really1.3.2-4'}
    library = ctypes.CDLL('libz.so.1')
    library.zlibVersion.restype = ctypes.c_char_p
    assert library.zlibVersion().decode() == zlib.ZLIB_RUNTIME_VERSION == '1.3.2'
    payload = bytes(range(256)) * 1024
    compressed = zlib.compress(payload, level=9)
    assert len(compressed) < len(payload)
    assert zlib.decompress(compressed) == payload
    acl = ctypes.CDLL('libacl.so.1')
    acl.acl_from_text.argtypes = [ctypes.c_char_p]
    acl.acl_from_text.restype = ctypes.c_void_p
    acl.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ssize_t)]
    acl.acl_to_text.restype = ctypes.c_void_p
    acl.acl_free.argtypes = [ctypes.c_void_p]
    value = acl.acl_from_text(b'user::rw-,group::r--,other::---')
    assert value
    text = None
    try:
        size = ctypes.c_ssize_t()
        text = acl.acl_to_text(value, ctypes.byref(size))
        assert text and b'user::rw-' in ctypes.string_at(text, size.value)
    finally:
        if text:
            acl.acl_free(text)
        acl.acl_free(value)


def test_unused_perl_modules_and_interpreters_are_absent():
    for path in ('/usr/bin/perl', '/usr/bin/perl5.40.1'):
        assert not Path(path).exists()
    for module in ('File/Path.pm', 'Module/Load.pm'):
        assert not any(Path('/usr').rglob(module))


def test_python_sqlite_loads_fixed_library_and_queries_fts5_prefix():
    assert sqlite3.sqlite_version == '3.55.0'
    db = sqlite3.connect(':memory:')
    try:
        assert db.execute("PRAGMA integrity_check").fetchone() == ('ok',)
        assert db.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone() == (1,)
        db.execute("CREATE VIRTUAL TABLE places USING fts5(name, detail=none)")
        db.executemany("INSERT INTO places(rowid, name) VALUES (?, ?)", [(-1, 'museum'), (1, 'music')])
        assert db.execute("SELECT rowid FROM places WHERE places MATCH 'mus*' ORDER BY rowid").fetchall() == [(-1,), (1,)]
        db.execute("CREATE VIRTUAL TABLE guides USING fts5(body)")
        db.execute("INSERT INTO guides(body) VALUES ('visit city museum')")
        assert db.execute(
            "SELECT highlight(guides, 0, '[', ']') FROM guides WHERE guides MATCH 'NEAR(city museum)'"
        ).fetchall() == [('visit [city] [museum]',)]
        db.execute("SAVEPOINT edit")
        db.execute("INSERT INTO guides(body) VALUES ('museum closed')")
        db.execute("ROLLBACK TO edit")
        db.execute("RELEASE edit")
        db.execute("INSERT INTO guides(body) VALUES ('city gallery')")
        db.commit()
        assert db.execute(
            "SELECT body FROM guides WHERE guides MATCH 'museum' ORDER BY rank"
        ).fetchall() == [('visit city museum',)]
        db.execute("INSERT INTO guides(guides) VALUES ('integrity-check')")
    finally:
        db.close()


def test_sqlite_search_and_generated_columns_in_runtime():
    db = sqlite3.connect(':memory:')
    try:
        db.execute("CREATE VIRTUAL TABLE titles USING fts3(title)")
        db.execute("INSERT INTO titles VALUES ('city guide')")
        assert db.execute("SELECT title FROM titles WHERE titles MATCH 'guide'").fetchall() == [('city guide',)]
        db.execute("CREATE VIRTUAL TABLE notes USING fts5(body)")
        db.execute("INSERT INTO notes VALUES ('museum guide museum')")
        db.execute("CREATE VIRTUAL TABLE terms USING fts5vocab(notes, 'row')")
        assert db.execute("SELECT doc, cnt FROM terms WHERE term='museum'").fetchone() == (1, 2)
        db.execute("CREATE VIRTUAL TABLE stops USING rtree(id, min_x, max_x, min_y, max_y)")
        db.executemany("INSERT INTO stops VALUES (?, ?, ?, ?, ?)", [(1, 2, 3, 4, 5), (2, 7, 8, 9, 10)])
        assert db.execute("SELECT id FROM stops WHERE min_x<=3 AND max_y>=4").fetchall() == [(1,)]
        db.execute("CREATE TABLE trips(data TEXT, days AS (json_array_length(data)))")
        db.execute("""INSERT INTO trips(data) VALUES ('["park","museum"]')""")
        assert db.execute(
            "SELECT days, value FROM trips, json_each(data) ORDER BY key"
        ).fetchall() == [(2, 'park'), (2, 'museum')]
        db.execute("DELETE FROM trips WHERE days=2")
        assert db.execute("SELECT count(*) FROM trips").fetchone() == (0,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ('ok',)
    finally:
        db.close()


def test_native_image_and_planning_consumers_still_load_without_provider_calls():
    from PIL import Image
    from ortools.sat.python import cp_model
    output = BytesIO()
    Image.new('RGB', (4, 4), (25, 50, 75)).save(output, format='PNG')
    output.seek(0)
    with Image.open(output) as image:
        image.load()
        assert image.getpixel((0, 0)) == (25, 50, 75)
    model = cp_model.CpModel()
    decision = model.new_int_var(0, 1, 'native_abi_fixture')
    model.maximize(decision)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    assert solver.solve(model) == cp_model.OPTIMAL
    assert solver.value(decision) == 1

def test_pgvector_runtime_uses_exact_pure_driver_and_downstream_system_libpq():
    import psycopg
    import pgvector
    import math
    import struct
    # Chroma's old dependency closure is absent only in the explicit new
    # current runtime profile, not in preserved historical release evidence.
    for package,module in (("chromadb","chromadb"),("onnxruntime","onnxruntime"),
                           ("psycopg-binary","psycopg_binary"),("psycopg-c","psycopg_c")):
        with pytest.raises(importlib.metadata.PackageNotFoundError):
            importlib.metadata.version(package)
        assert importlib.util.find_spec(module) is None
    assert psycopg.__version__ == "3.3.10"
    assert importlib.metadata.version("pgvector") == "0.5.1"
    assert psycopg.pq.__impl__ == "python"
    revision=subprocess.check_output(
        ["dpkg-query","-W","-f="+chr(36)+"{Version}","libpq5"],text=True).strip()
    assert revision == "17.12-0+deb13u1+trip1"
    dependencies = subprocess.check_output(
        ["ldd", "/usr/lib/x86_64-linux-gnu/libpq.so.5"], text=True)
    assert "not found" not in dependencies
    # readelf checks libpq's four direct dependencies at build time. ldd also
    # resolves the two compression libraries loaded through Debian libcrypto.
    assert {line.split()[0] for line in dependencies.splitlines() if "=>" in line} == {
        "libc.so.6", "libcrypto.so.3", "libm.so.6", "libssl.so.3", "libz.so.1", "libzstd.so.1"}

    library=ctypes.CDLL("libpq.so.5")
    library.PQlibVersion.restype=ctypes.c_int
    assert library.PQlibVersion() == psycopg.pq.version() == 170012
    # Codec-level roundtrip is not a live database or retrieval test. Actual
    # PostgreSQL vector_Send and independent 3072-dimensional fixture follow.
    original=struct.pack(">HHfff",3,0,-0.0,1.5,math.ldexp(1.0,-149))
    assert pgvector.Vector.from_binary(original).to_binary() == original
