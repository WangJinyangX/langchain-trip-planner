"""Opt-in legacy-import integration on a second, exclusive synthetic PG17 DB.

The fixture owner provisions the actual reviewed migration, schema identity,
pgvector and two test roles. No test creates a DB, opens a real legacy snapshot,
writes a receipt or finalizes enrollment. A failed gate cannot be replaced by
changing the runtime role or editing the dataset marker. The fixture owner
retires this unique synthetic DB after the test.

Explicit AGENT_DB_IMPORT_TEST_* settings:
  DISPOSABLE=1, HOST=127.0.0.1 or ::1, PORT=<isolated loopback port>,
  NAME=trip_agent_import_test_<nonce>, DATASET_ID=synthetic-trip-agent-import-test:<nonce>,
  MIGRATOR_ROLE=trip_agent_migrator_test_<nonce>,
  RUNTIME_ROLE=trip_agent_runtime_test_<nonce>,
  MIGRATOR_DSN_FILE and RUNTIME_DSN_FILE=<separate absolute fixture secret files>,
  PGVECTOR_VERSION=<actual fixed extension version>.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import os
from pathlib import Path
import re
import struct
from typing import Mapping

import pytest

from app.storage.contracts import (
    DistanceMetric, EmbeddingSpace, GenerationRef, IndexDocument, IndexFamily,
    canonical_json, manifest_digest, ordered_manifest_digest,
)
from app.storage.database import DatabaseSettings, PostgresDatabase, StorageUnavailable, schema_sha256
from app.storage.legacy_import import LegacyCommand, LegacyGeneration, LegacyImporter, LegacySnapshot
from app.storage.postgres_index import IndexStateError, StaleGeneration


_PREFIX = "AGENT_DB_IMPORT_TEST_"
_KEYS = tuple(_PREFIX + key for key in (
    "DISPOSABLE", "HOST", "PORT", "NAME", "DATASET_ID", "MIGRATOR_ROLE", "RUNTIME_ROLE",
    "MIGRATOR_DSN_FILE", "RUNTIME_DSN_FILE", "PGVECTOR_VERSION",
))
_K = IndexFamily.KNOWLEDGE
_H = IndexFamily.HISTORY
_DIMENSIONS = 3072
_SPACE = EmbeddingSpace("compatible", "https://example.invalid/v1", "synthetic-import-3072",
                        _DIMENSIONS, DistanceMetric.L2)
_SUBNORMAL = struct.unpack("<f", bytes.fromhex("01000000"))[0]
_VECTOR = (1.0, -0.0, _SUBNORMAL, 0.0, -_SUBNORMAL) + (0.0,) * (_DIMENSIONS - 5)


def _digest(value):
    return sha256(value).hexdigest()


def _settings(env: Mapping[str, str]):
    if not any(env.get(key) for key in _KEYS):
        return None
    if not all(env.get(key) for key in _KEYS):
        raise ValueError("All explicit import fixture settings are required")
    get = lambda key: env[_PREFIX + key]
    if get("DISPOSABLE") != "1":
        raise ValueError("An explicitly disposable synthetic import fixture is required")
    name = get("NAME")
    match = re.fullmatch(r"trip_agent_import_test_([a-z0-9][a-z0-9_]{0,31})", name)
    if not match:
        raise ValueError("Expected a separate, unique import fixture database")
    nonce = match.group(1)
    dataset = get("DATASET_ID")
    migrator, runtime = get("MIGRATOR_ROLE"), get("RUNTIME_ROLE")
    if (dataset, migrator, runtime) != (
        f"synthetic-trip-agent-import-test:{nonce}", f"trip_agent_migrator_test_{nonce}",
        f"trip_agent_runtime_test_{nonce}",
    ):
        raise ValueError("Import database, role and synthetic dataset nonce must match")
    host = get("HOST")
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError("Synthetic import fixture must be local loopback")
    files = [Path(get(key)) for key in ("MIGRATOR_DSN_FILE", "RUNTIME_DSN_FILE")]
    if files[0] == files[1] or any(not path.is_absolute() or path.name.lower().startswith(".env") for path in files):
        raise ValueError("Use separate explicit test DSN files, never .env")
    pgvector_version = get("PGVECTOR_VERSION")
    if pgvector_version != "1.0.0":
        raise ValueError("Exact provisioned pgvector extension version required")
    port = int(get("PORT"))
    return (
        DatabaseSettings(files[0], dataset, host, port, name, migrator,
                         statement_timeout_ms=20000, purpose="migration"),
        DatabaseSettings(files[1], dataset, host, port, name, runtime,
                         statement_timeout_ms=20000, purpose="runtime"),
        pgvector_version,
    )


def test_import_fixture_guard_is_separate_and_never_reads_dsn():
    assert _settings({}) is None
    unused = Path(__file__).resolve().parent
    values = dict(zip(_KEYS, ("1", "127.0.0.1", "19582", "trip_agent_import_test_fixture",
        "synthetic-trip-agent-import-test:fixture", "trip_agent_migrator_test_fixture",
        "trip_agent_runtime_test_fixture", str(unused / "unused-migrator.dsn"),
        str(unused / "unused-runtime.dsn"), "1.0.0")))
    migration, runtime, version = _settings(values)
    assert migration.dataset_id == runtime.dataset_id
    assert migration.role != runtime.role and migration.dsn_file != runtime.dsn_file
    assert migration.purpose == "migration" and runtime.purpose == "runtime"
    assert version == "1.0.0"
    for changed in (
        {"HOST": "example.invalid"}, {"NAME": "trip_agent_test_fixture"}, {"NAME": "trip_agent"},
        {"MIGRATOR_ROLE": "trip_agent_runtime_test_fixture"}, {"DATASET_ID": "synthetic-trip-agent-test:fixture"},
        {"RUNTIME_DSN_FILE": str(unused / ".env")}, {"RUNTIME_DSN_FILE": str(unused / "unused-migrator.dsn")},
        {"DISPOSABLE": "0"}, {"PGVECTOR_VERSION": ""},
    ):
        with pytest.raises(ValueError):
            _settings({**values, **{_PREFIX + key: value for key, value in changed.items()}})
    with pytest.raises(ValueError):
        _settings({_PREFIX + "MIGRATOR_DSN_FILE": str(unused / "unused-migrator.dsn")})


@dataclass(frozen=True)
class _Harness:
    importer: LegacyImporter
    runtime: PostgresDatabase
    dataset_id: str


def _state(importer):
    with importer.database.transaction(read_only=True) as conn:
        return conn.execute(
            "SELECT mutation_revision,enrollment_state,source_manifest_sha256,"
            "(SELECT count(*) FROM agent_storage.index_generation) AS generations,"
            "(SELECT count(*) FROM agent_storage.active_index) AS active,"
            "(SELECT count(*) FROM agent_storage.index_chunk) AS chunks,"
            "(SELECT count(*) FROM agent_storage.index_command) AS commands,"
            "(SELECT count(*) FROM agent_storage.index_erasure) AS erasures,"
            "(SELECT count(*) FROM agent_storage.legacy_import) AS imports,"
            "(SELECT count(*) FROM agent_storage.legacy_migration_receipt) AS receipts "
            "FROM agent_storage.dataset WHERE singleton"
        ).fetchone()


def _runtime_pending(runtime):
    # A real authenticated test-runtime role must specifically fail closed for
    # pending enrollment. A bad password or generic connectivity error is not
    # an acceptable substitute for the enrollment boundary.
    with pytest.raises(StorageUnavailable, match="Legacy Agent storage migration is not independently verified"):
        with runtime.transaction(read_only=True):
            pytest.fail("Pending import must not permit application runtime operations")


@pytest.fixture(scope="module")
def isolated_import():
    configured = _settings(os.environ)
    if configured is None:
        pytest.skip("Explicit disposable synthetic AGENT_DB_IMPORT_TEST_* fixture not supplied")
    migration, runtime, version = configured
    database = PostgresDatabase(migration)
    importer = LegacyImporter(database)
    # Normal PostgresDatabase checks exact parsed connection identity,
    # dataset marker, actual migration source hash and enrollment before yield.
    with database.transaction(read_only=True) as conn:
        actual = conn.execute(
            "SELECT current_setting('server_version_num')::integer AS server_version,"
            "(SELECT extversion FROM pg_catalog.pg_extension WHERE extname='vector') AS vector_version,"
            "(SELECT source_sha256 FROM agent_storage.schema_migration WHERE version=1) AS migration_sha"
        ).fetchone()
        assert actual["server_version"] == 170012
        assert actual["vector_version"] == version
        assert actual["migration_sha"] == schema_sha256()
    assert _state(importer) == {
        "mutation_revision": 0, "enrollment_state": "legacy_pending", "source_manifest_sha256": None,
        "generations": 0, "active": 0, "chunks": 0, "commands": 0, "erasures": 0, "imports": 0, "receipts": 0,
    }
    runtime_db = PostgresDatabase(runtime)
    _runtime_pending(runtime_db)
    return _Harness(importer, runtime_db, migration.dataset_id)


def _public(id_, version, vector_id):
    return IndexDocument.checked(
        _K, _SPACE, vector_id, "合成公开来源",
        {"city": "合成城市", "source": "synthetic-legacy-guide", "page": 3, "chunk_id": vector_id,
         "document_id": id_, "document_version": version, "exact_metadata": [1, 1.0, -0.0]},
        _VECTOR,
    )


def _history(user, version, vector_id, *, legacy=False, include_version=True):
    metadata = {"city": "合成城市", "user_id": user, "record_id": 42}
    if include_version:
        metadata["record_version"] = version
    return IndexDocument.checked(
        _H, _SPACE, vector_id, "合成历史记录", metadata, _VECTOR, legacy_import=legacy,
    )


def _collection(ref, name, state, documents):
    docs = tuple(documents)
    return LegacyGeneration(
        ref, name, state, _digest(b"synthetic-fixture-metric-l2"),
        _digest(b"synthetic-fixture-embedding-3072"), len(docs),
        manifest_digest(docs, ref.space)[1], ordered_manifest_digest(docs, ref.space)[1], docs,
    )


def _source(dataset_id):
    # These are invented test export records, not a claim about actual legacy
    # Chroma or SQLite material. Retain identical original IDs across generations
    # and equal record IDs owned by different explicitly typed users.
    items = (
        _collection(GenerationRef("old-active", _K, _SPACE, 0), "trip_knowledge", "active",
                    [_public(5, 3, "doc-z"), _public(6, 2, "doc-a")]),
        _collection(GenerationRef("old-active", _H, _SPACE, 0), "trip_history", "active",
                    [_history(7, 2, "h7"), _history(8, 3, "h8"), _history(7.0, 2, "orphan-float", legacy=True)]),
        _collection(GenerationRef("old-retained", _K, _SPACE, 0), "trip_knowledge_retained", "retained",
                    [_public(5, 2, "doc-z")]),
        _collection(GenerationRef("old-retained", _H, _SPACE, 0), "trip_history_retained", "retained",
                    [_history(7, 1, "h7"), _history(8, 2, "h8")]),
        _collection(GenerationRef("old-building", _H, _SPACE, 0), "trip_history_building", "building",
                    [_history(7, 2, "h7"), _history(8, 3, "h8")]),
        _collection(GenerationRef("old-abandoned", _K, _SPACE, 0), "trip_knowledge_abandoned", "abandoned",
                    [_public(6, 1, "doc-a")]),
    )
    authority = {"document:5": 3, "document:6": 2, "history:7:42": 2, "history:8:42": 3}
    commands = (
        LegacyCommand("document:5", 3, True),
        LegacyCommand("history:7:42", 11, False),
        LegacyCommand("history:8:42", 8, True),
        LegacyCommand("document:999", 5, True),
        LegacyCommand("history:9:42", 7, False),
    )
    return LegacySnapshot(
        "synthetic-import-one", dataset_id, _digest(b"synthetic-frozen-tree"), "synthetic-java-revision",
        _digest(b"synthetic-current-java-source"), _digest(canonical_json(authority)), True,
        _digest(b"synthetic-command-ledger-source"), items, commands,
    ), authority


def _import(harness, snapshot, authority, *, revision=None, fingerprint=None):
    return harness.importer.import_snapshot(
        snapshot, java_revisions=authority,
        confirmed_java_revision=snapshot.java_revision if revision is None else revision,
        confirmed_java_fingerprint=snapshot.java_fingerprint if fingerprint is None else fingerprint,
    )


def _with_collection_documents(snapshot, selected, docs):
    items = tuple(_collection(item.generation, item.collection_name, item.source_state, docs)
                  if item is selected else item for item in snapshot.generations)
    return replace(snapshot, generations=items)


def _assert_exact_import(harness, snapshot):
    repository = harness.importer
    count = sum(item.source_count for item in snapshot.generations)
    # Not enrolled yet: successful data import does not give runtime access.
    assert _state(repository) == {
        "mutation_revision": 1, "enrollment_state": "legacy_pending", "source_manifest_sha256": None,
        "generations": 6, "active": 2, "chunks": count, "commands": 5, "erasures": 2,
        "imports": 1, "receipts": 0,
    }
    with repository.database.transaction(read_only=True) as conn:
        imported = conn.execute(
            "SELECT import_id,manifest_sha256,state,manifest_canonical FROM agent_storage.legacy_import "
            "WHERE import_id=%s", (snapshot.import_id,),
        ).fetchone()
        assert imported["state"] == "activated"
        assert bytes(imported["manifest_canonical"]) == snapshot.manifest()
        assert imported["manifest_sha256"] == _digest(snapshot.manifest())
        commands = conn.execute("SELECT identity,version,complete FROM agent_storage.index_command ORDER BY identity").fetchall()
        expected_commands = [dict(identity=c.identity, version=c.version, complete=c.complete)
                             for c in sorted(snapshot.commands, key=lambda c: c.identity)]
        assert commands == expected_commands
        erasures = conn.execute("SELECT identity,version,reason FROM agent_storage.index_erasure ORDER BY identity").fetchall()
        # Historical operations cannot be inferred from the old command ledger.
        # Only the actual absence in the supplied current Java authority is proven.
        assert erasures == [
            {"identity": "document:999", "version": 5, "reason": "legacy_authoritative_absence"},
            {"identity": "history:9:42", "version": 7, "reason": "legacy_authoritative_absence"},
        ]
        active = conn.execute("SELECT family,generation_id FROM agent_storage.active_index ORDER BY family").fetchall()
        assert {row["family"]: row["generation_id"] for row in active} == {_K.value: "old-active", _H.value: "old-active"}
        for item in snapshot.generations:
            ref = item.generation
            record = conn.execute(
                "SELECT collection_name,state,embedding_identity,embedding_key,metric,dimensions,"
                "expected_count,write_offset,manifest_sha256,ordered_manifest_sha256 "
                "FROM agent_storage.index_generation WHERE generation_id=%s AND family=%s",
                (ref.generation_id, ref.family.value),
            ).fetchone()
            assert record == {
                "collection_name": item.collection_name, "state": item.source_state,
                "embedding_identity": ref.space.identity, "embedding_key": ref.space.key,
                "metric": ref.space.metric.value, "dimensions": _DIMENSIONS,
                "expected_count": item.source_count, "write_offset": item.source_count,
                "manifest_sha256": item.manifest_sha256, "ordered_manifest_sha256": item.ordered_sha256,
            }
            rows = conn.execute(
                "SELECT ordinal,vector_id,content,metadata_canonical,history_user_id,history_record_id,"
                "embedding_fp32_sha256,public.vector_send(embedding) AS vector_binary "
                "FROM agent_storage.index_chunk WHERE generation_id=%s AND family=%s ORDER BY ordinal",
                (ref.generation_id, ref.family.value),
            ).fetchall()
            assert len(rows) == len(item.documents)
            for ordinal, (row, doc) in enumerate(zip(rows, item.documents, strict=True), 1):
                assert row["ordinal"] == ordinal and row["vector_id"] == doc.vector_id
                assert row["content"] == doc.content
                assert bytes(row["metadata_canonical"]) == doc.metadata_canonical
                assert row["embedding_fp32_sha256"] == _digest(struct.pack(f"<{_DIMENSIONS}f", *_VECTOR))
                expected_binary = struct.pack(">HH", _DIMENSIONS, 0) + struct.pack(f">{_DIMENSIONS}f", *_VECTOR)
                assert bytes(row["vector_binary"]) == expected_binary
                expected_scope = {"h7": (7, 42), "h8": (8, 42)}.get(doc.vector_id, (None, None))
                assert (row["history_user_id"], row["history_record_id"]) == expected_scope
    _runtime_pending(harness.runtime)


class _SyntheticImportFailure(RuntimeError):
    """Test-only interruption after actual transactional DB writes."""


def test_real_pg_legacy_import_rollback_exact_replay_and_old_source_denial(isolated_import, monkeypatch):
    harness = isolated_import
    repo = harness.importer
    snapshot, authority = _source(harness.dataset_id)
    before = _state(repo)

    with pytest.raises(StaleGeneration):
        _import(harness, snapshot, authority, revision="advanced-authority")
    forgotten = {key: value for key, value in authority.items() if key != "history:7:42"}
    with pytest.raises(StaleGeneration):
        _import(harness, snapshot, forgotten)
    # Even with an independently matching authority-map digest for this
    # synthetic scenario, an erased record within an old snapshot is refused.
    missing_authority = replace(snapshot, authority_versions_sha256=_digest(canonical_json(forgotten)))
    with pytest.raises(IndexStateError):
        _import(harness, missing_authority, forgotten)
    history = snapshot.generations[1]
    future = _with_collection_documents(snapshot, history, [_history(7, 3, "h7"), *history.documents[1:]])
    with pytest.raises(IndexStateError):
        _import(harness, future, authority)
    blank = _with_collection_documents(
        snapshot, history, [_history(7, 2, "h7", legacy=True, include_version=False), *history.documents[1:]],
    )
    with pytest.raises(IndexStateError):
        _import(harness, blank, authority)
    assert _state(repo) == before

    reached = []
    def fail_after_all_inserts(conn):
        inside = conn.execute(
            "SELECT (SELECT count(*) FROM agent_storage.legacy_import) AS imports,"
            "(SELECT count(*) FROM agent_storage.index_generation) AS generations,"
            "(SELECT count(*) FROM agent_storage.active_index) AS active,"
            "(SELECT count(*) FROM agent_storage.index_command) AS commands,"
            "(SELECT count(*) FROM agent_storage.index_erasure) AS erasures"
        ).fetchone()
        assert inside == {"imports": 1, "generations": 6, "active": 2, "commands": 5, "erasures": 2}
        reached.append(True)
        raise _SyntheticImportFailure("controlled interruption at final mutation revision")
    # Interruption at the end of real writes must roll back both families,
    # imported ledger, and the one-time import record together.
    with monkeypatch.context() as patch:
        patch.setattr(repo, "_bump_dataset", fail_after_all_inserts)
        with pytest.raises(_SyntheticImportFailure):
            _import(harness, snapshot, authority)
    assert reached == [True]
    assert _state(repo) == before
    _runtime_pending(harness.runtime)
    assert _import(harness, snapshot, authority) is True
    _assert_exact_import(harness, snapshot)
    # Identical already-activated source is a no-op, not a second enrollment.
    assert _import(harness, snapshot, authority) is False
    # Same ID with valid but differently identified source bytes, and another
    # ID with the same manifest, are distinct conflicts, not silent replaces.
    changed_source = replace(snapshot, source_tree_sha256=_digest(b"other-synthetic-tree"))
    with pytest.raises(IndexStateError):
        _import(harness, changed_source, authority)
    with pytest.raises(IndexStateError):
        _import(harness, replace(snapshot, import_id="same-content-other-key"), authority)
    backup = replace(changed_source, import_id="different-backup-on-occupied-db")
    with pytest.raises(IndexStateError):
        _import(harness, backup, authority)
    # Later current authority cannot be rolled back merely by replaying the old
    # snapshot: it is refused before the replay/no-op identifier check.
    with pytest.raises(StaleGeneration):
        _import(harness, snapshot, authority, revision="newer-java-revision")
    with pytest.raises(IndexStateError):
        _import(harness, missing_authority, forgotten)
    _assert_exact_import(harness, snapshot)
