"""Real, opt-in PostgreSQL integration for the Agent index.

The fixture is an explicitly provisioned, fresh, uniquely named synthetic PG17
database, with the production migration and a dedicated test runtime role. This
module never creates a DB, loads .env, invokes Docker, embeds text, or connects to
an external host. The fixture owner disposes the isolated database after the run.
A normal offline pytest invocation skips DB cases; a configured but wrong fixture
fails before any test writes. Pure fixture guards run without PostgreSQL.

Required for the opt-in run (all explicitly set):
    AGENT_DB_TEST_DISPOSABLE=1
    AGENT_DB_TEST_DSN_FILE=<absolute dedicated test secret file>
    AGENT_DB_TEST_HOST=127.0.0.1 (or ::1)
    AGENT_DB_TEST_PORT=<explicit isolated local port>
    AGENT_DB_TEST_NAME=trip_agent_test_<nonce>
    AGENT_DB_TEST_ROLE=trip_agent_runtime_test_<same nonce>
    AGENT_DB_TEST_DATASET_ID=synthetic-trip-agent-test:<same nonce>
    AGENT_DB_TEST_PGVECTOR_VERSION=<actual provisioned extension version>
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct
from threading import Barrier
from typing import Mapping

import pytest

from app.storage.contracts import (
    DistanceMetric, EmbeddingSpace, GenerationRef, IndexCommand, IndexDocument,
    IndexFamily, IndexFilter, manifest_digest, ordered_manifest_digest,
)
from app.storage.database import DatabaseSettings, PostgresDatabase, StorageUnavailable
from app.storage.generations import GenerationRepository, StageSource
from app.storage.postgres_index import IndexStateError, StaleGeneration


_ENV_KEYS = (
    "AGENT_DB_TEST_DISPOSABLE", "AGENT_DB_TEST_DSN_FILE", "AGENT_DB_TEST_HOST",
    "AGENT_DB_TEST_PORT", "AGENT_DB_TEST_NAME", "AGENT_DB_TEST_ROLE",
    "AGENT_DB_TEST_DATASET_ID", "AGENT_DB_TEST_PGVECTOR_VERSION",
)
_DIMENSIONS = 3072
_K = IndexFamily.KNOWLEDGE
_H = IndexFamily.HISTORY
_SPACE = EmbeddingSpace("openai", "https://example.invalid/v1", "synthetic-3072", _DIMENSIONS, DistanceMetric.L2)
_SUBNORMAL = struct.unpack("<f", bytes.fromhex("01000000"))[0]


def _fixture_settings(env: Mapping[str, str]) -> tuple[DatabaseSettings, str] | None:
    supplied = [env.get(k) for k in _ENV_KEYS]
    if not any(supplied):
        return None
    if not all(supplied) or env["AGENT_DB_TEST_DISPOSABLE"] != "1":
        raise ValueError("All disposable synthetic fixture settings are required")
    database = env["AGENT_DB_TEST_NAME"]
    match = re.fullmatch(r"trip_agent_test_([a-z0-9][a-z0-9_]{0,31})", database)
    if match is None:
        raise ValueError("Expected an explicitly unique synthetic Agent test database")
    nonce = match.group(1)
    role = env["AGENT_DB_TEST_ROLE"]
    dataset_id = env["AGENT_DB_TEST_DATASET_ID"]
    if role != f"trip_agent_runtime_test_{nonce}" or dataset_id != f"synthetic-trip-agent-test:{nonce}":
        raise ValueError("Database/role/synthetic dataset nonce must match")
    host = env["AGENT_DB_TEST_HOST"]
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError("Synthetic PostgreSQL fixture must be local loopback")
    dsn_file = Path(env["AGENT_DB_TEST_DSN_FILE"])
    if not dsn_file.is_absolute() or dsn_file.name.lower().startswith(".env"):
        raise ValueError("Use only the explicit dedicated test DSN file, not .env")
    pgvector_version = env["AGENT_DB_TEST_PGVECTOR_VERSION"]
    if pgvector_version != "1.0.0":
        raise ValueError("The exact provisioned pgvector extension version is required")
    return (
        DatabaseSettings(
            dsn_file, dataset_id, host, int(env["AGENT_DB_TEST_PORT"]), database, role,
            connect_timeout=5, statement_timeout_ms=15000,
        ),
        pgvector_version,
    )


def test_fixture_guard_absent_or_dedicated_local_only():
    # A guard validates only configured path identity; no actual DSN is needed.
    unused_file = Path(__file__).resolve().parent / "test-only-not-opened.dsn"
    assert _fixture_settings({}) is None
    env = dict(zip(_ENV_KEYS, (
        "1", str(unused_file), "127.0.0.1", "19581",
        "trip_agent_test_fixture", "trip_agent_runtime_test_fixture",
        "synthetic-trip-agent-test:fixture", "1.0.0",
    )))
    settings, expected = _fixture_settings(env)
    assert settings.database == "trip_agent_test_fixture"
    assert settings.role == "trip_agent_runtime_test_fixture"
    assert settings.dataset_id == "synthetic-trip-agent-test:fixture"
    assert expected == "1.0.0"
    for changed in (
        {"AGENT_DB_TEST_HOST": "example.invalid"},
        {"AGENT_DB_TEST_NAME": "trip_agent"},
        {"AGENT_DB_TEST_ROLE": "trip_agent_runtime"},
        {"AGENT_DB_TEST_ROLE": "trip_agent_runtime_test_different"},
        {"AGENT_DB_TEST_DATASET_ID": "synthetic-trip-agent-test:different"},
        {"AGENT_DB_TEST_DSN_FILE": str(unused_file.with_name(".env"))},
        {"AGENT_DB_TEST_DISPOSABLE": "0"},
        {"AGENT_DB_TEST_PGVECTOR_VERSION": ""},
        {"AGENT_DB_TEST_PORT": "not-a-port"},
    ):
        with pytest.raises(ValueError):
            _fixture_settings({**env, **changed})
    with pytest.raises(ValueError):
        _fixture_settings({"AGENT_DB_TEST_DSN_FILE": str(unused_file)})


@pytest.fixture(scope="module")
def pg():
    configured = _fixture_settings(os.environ)
    if configured is None:
        pytest.skip("Explicit disposable synthetic AGENT_DB_TEST_* fixture not supplied")
    settings, expected_pgvector = configured
    database = PostgresDatabase(settings)
    repo = GenerationRepository(database)
    # PostgresDatabase checks parsed conninfo against the dedicated target before
    # connecting, then checks current_database/current_user and the persisted
    # dataset marker/schema version before yielding a transaction.
    with database.transaction(read_only=True) as conn:
        info = conn.execute(
            "SELECT current_setting('server_version_num')::integer AS server_version, "
            "(SELECT extversion FROM pg_catalog.pg_extension WHERE extname='vector') AS vector_version"
        ).fetchone()
        assert info["server_version"] == 170012
        assert info["vector_version"] == expected_pgvector
        marker = conn.execute(
            "SELECT dataset_id, schema_version, mutation_revision FROM agent_storage.dataset WHERE singleton"
        ).fetchone()
        assert marker == {"dataset_id": settings.dataset_id, "schema_version": 1, "mutation_revision": 0}
        # This is an exclusive disposable fixture, not a cleanup helper. Refuse
        # reused state in the actual runtime index/command tables. Do not require
        # new privileges to inspect separate legacy import or budget ledgers.
        counts = conn.execute(
            "SELECT (SELECT count(*) FROM agent_storage.index_generation) AS generations, "
            "(SELECT count(*) FROM agent_storage.active_index) AS active, "
            "(SELECT count(*) FROM agent_storage.index_chunk) AS chunks, "
            "(SELECT count(*) FROM agent_storage.index_command) AS commands, "
            "(SELECT count(*) FROM agent_storage.index_erasure) AS erasures"
        ).fetchone()
        assert counts == dict.fromkeys(("generations", "active", "chunks", "commands", "erasures"), 0)
    # No table truncation, DB drop or broad deletion here. The owner provisions
    # a unique empty database for this suite and retires that fixture externally.
    return repo


def _vector(first=1.0, *, signed=False):
    prefix = (first, -0.0, _SUBNORMAL, 0.0, -_SUBNORMAL) if signed else (first,)
    return prefix + (0.0,) * (_DIMENSIONS - len(prefix))


def _knowledge(doc_id, vector_id, *, first=1.0, version=1, city="合成城市", content="合成博物馆",
               signed=False, legacy=False):
    return IndexDocument.checked(
        _K, _SPACE, vector_id, content,
        {"city": city, "document_id": doc_id, "document_version": version,
         "source": "synthetic-guide", "source_tier": "synthetic", "page": 3,
         "chunk_id": vector_id, "poi_id": "fixture-poi", "entity_name": "合成博物馆",
         "typed_metadata": [1, 1.0, -0.0, True, None]},
        _vector(first, signed=signed), legacy_import=legacy,
    )


def _history(user, record, vector_id, *, version=1, first=1.0, legacy=False):
    return IndexDocument.checked(
        _H, _SPACE, vector_id, "独立合成行程",
        {"user_id": user, "record_id": record, "record_version": version, "city": "合成城市"},
        _vector(first), legacy_import=legacy,
    )


def _active(repo, family):
    return repo.active(family, _SPACE)


def _pair_now(repo):
    return {family: _active(repo, family) for family in (_K, _H)}


def _stage_row(repo, ref):
    with repo.database.transaction(read_only=True) as conn:
        return conn.execute(
            "SELECT state, write_offset, mutation_revision FROM agent_storage.index_generation "
            "WHERE generation_id=%s AND family=%s", (ref.generation_id, ref.family.value),
        ).fetchone()


def _identity_rows(repo, refs, user, record):
    # Verify only explicitly enumerated synthetic generation IDs and the
    # synthetic record. Retained/building rows are not exposed by public reads.
    with repo.database.transaction(read_only=True) as conn:
        return conn.execute(
            "SELECT generation_id, vector_id, history_user_id, history_record_id "
            "FROM agent_storage.index_chunk WHERE family='trip_history' "
            "AND generation_id=ANY(%s) AND history_user_id=%s AND history_record_id=%s "
            "ORDER BY generation_id, vector_id",
            ([ref.generation_id for ref in refs], user, record),
        ).fetchall()


@dataclass(frozen=True)
class _Stages:
    refs: dict[IndexFamily, GenerationRef]
    documents: dict[IndexFamily, list[IndexDocument]]
    fingerprint: str
    revision: str
    previous: dict[IndexFamily, GenerationRef | None]


def _new_stages(repo, label, knowledge, history):
    previous = _pair_now(repo)
    base = repo.dataset_revision()
    fingerprint = hashlib.sha256(("synthetic-fixture:" + label).encode()).hexdigest()
    revision = "synthetic-source:" + label
    docs = {_K: list(knowledge), _H: list(history)}
    refs = {}
    for family in (_K, _H):
        ref = GenerationRef(f"{label}-{family.value}", family, _SPACE, 0)
        repo.create(ref, StageSource(fingerprint, revision, base, len(docs[family])),
                    f"{label}-physical-{family.value}")
        refs[family] = ref
    return _Stages(refs, docs, fingerprint, revision, previous)


def _verify_stage(repo, ref, docs):
    repo.verify(ref, manifest_digest(docs, _SPACE), ordered_manifest_digest(docs, _SPACE))


def _ready(repo, stages):
    for family in (_K, _H):
        docs = stages.documents[family]
        if docs:
            assert repo.append(stages.refs[family], 0, docs, legacy_import=True) == len(docs)
        _verify_stage(repo, stages.refs[family], docs)
    return stages


def _activate(repo, stages, *, previous=None, fingerprint=None):
    repo.activate_pair(
        list(stages.refs.values()), source_fingerprint=stages.fingerprint if fingerprint is None else fingerprint,
        source_revision=stages.revision, previous=stages.previous if previous is None else previous,
    )


def _installed(repo, label, knowledge, history):
    stages = _ready(repo, _new_stages(repo, label, knowledge, history))
    _activate(repo, stages)
    return stages


def test_pg_import_fp32_metadata_order_and_typed_history_scope(pg):
    # Source order deliberately differs from lexical vector-ID order for equal
    # L2 hits. The signed zero and smallest FP32 subnormal are actual persisted
    # binary values, not a text/rounding or Python-only check.
    first = _knowledge(1001, "round-a", signed=True)
    tie_z = _knowledge(1002, "round-z", first=2.0)
    tie_b = _knowledge(1003, "round-b", first=2.0)
    other = _knowledge(1004, "round-other-city", city="另一合成城市", content="", legacy=True)
    good = _history(101, 100, "round-owned")
    other_user = _history(102, 100, "round-other-user")
    floating = _history(101.0, 100, "round-float", legacy=True)
    string = _history("101", 100, "round-string", legacy=True)
    missing = IndexDocument.checked(_H, _SPACE, "round-missing", "合成历史原件",
                                    {"record_id": 100}, _vector(), legacy_import=True)
    stages = _new_stages(pg, "roundtrip", [first, tie_z, tie_b, other],
                         [good, other_user, floating, string, missing])
    kref = stages.refs[_K]
    kdocs = stages.documents[_K]
    assert pg.append(kref, 0, [first], legacy_import=True) == 1
    with pytest.raises(IndexStateError):
        _verify_stage(pg, kref, kdocs)
    with pytest.raises(IndexStateError):
        pg.append(kref, 1, [first], legacy_import=True)
    with pytest.raises(IndexStateError):
        pg.append(kref, 0, [tie_z], legacy_import=True)
    assert _stage_row(pg, kref) == {"state": "building", "write_offset": 1, "mutation_revision": 0}
    assert pg.append(kref, 1, kdocs[1:], legacy_import=True) == len(kdocs)
    with pytest.raises(IndexStateError):
        pg.verify(kref, manifest_digest(kdocs, _SPACE), ordered_manifest_digest(list(reversed(kdocs)), _SPACE))
    assert _stage_row(pg, kref)["state"] == "building"
    _verify_stage(pg, kref, kdocs)
    hdocs = stages.documents[_H]
    href = stages.refs[_H]
    assert pg.append(href, 0, hdocs, legacy_import=True) == len(hdocs)
    _verify_stage(pg, href, hdocs)
    # A physical collection name is immutable; an import ledger must recognize
    # an exact replay upstream instead of creating another row under that name.
    duplicate = GenerationRef("roundtrip-duplicate-collection", _K, _SPACE, 0)
    with pytest.raises(StorageUnavailable):
        pg.create(duplicate, StageSource("f" * 64, "different-synthetic-source", pg.dataset_revision(), 0),
                  "roundtrip-physical-trip_knowledge")
    assert _stage_row(pg, duplicate) is None
    assert _stage_row(pg, kref)["state"] == "ready"
    with pg.database.transaction(read_only=True) as conn:
        stored = conn.execute(
            "SELECT metadata_canonical, embedding_fp32_sha256, public.vector_send(embedding) AS binary "
            "FROM agent_storage.index_chunk WHERE family=%s AND generation_id=%s AND vector_id=%s",
            (_K.value, kref.generation_id, first.vector_id),
        ).fetchone()
        typed = conn.execute(
            "SELECT vector_id, history_user_id, history_record_id FROM agent_storage.index_chunk "
            "WHERE family=%s AND generation_id=%s", (_H.value, href.generation_id),
        ).fetchall()
    expected_values = _vector(signed=True)
    expected_network = struct.pack(">HH", _DIMENSIONS, 0) + struct.pack(f">{_DIMENSIONS}f", *expected_values)
    expected_little = struct.pack(f"<{_DIMENSIONS}f", *expected_values)
    assert bytes(stored["binary"]) == expected_network
    assert stored["embedding_fp32_sha256"] == hashlib.sha256(expected_little).hexdigest()
    # Independent known IEEE-754 bits, including negative zero and subnormals.
    assert expected_little[4:20] == bytes.fromhex("00000080010000000000000001000080")
    canonical = json.dumps(first.metadata, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False).encode("utf-8")
    assert bytes(stored["metadata_canonical"]) == canonical
    scopes = {row["vector_id"]: (row["history_user_id"], row["history_record_id"]) for row in typed}
    assert scopes == {
        "round-owned": (101, 100), "round-other-user": (102, 100),
        "round-float": (None, None), "round-string": (None, None), "round-missing": (None, None),
    }
    _activate(pg, stages)
    assert [hit.vector_id for hit in pg.list_scope(kref, IndexFilter(city="合成城市"))] == [
        "round-a", "round-z", "round-b",
    ]
    hits = pg.nearest(kref, _vector(), IndexFilter(city="合成城市", poi_id="fixture-poi",
                      entity_name="合成博物馆", source="synthetic-guide"), limit=3)
    assert [hit.vector_id for hit in hits] == ["round-a", "round-z", "round-b"]
    assert [hit.distance for hit in hits] == pytest.approx([0.0, 1.0, 1.0], abs=1e-10)
    assert hits[0].metadata == first.metadata
    assert type(hits[0].metadata["typed_metadata"][0]) is int
    assert type(hits[0].metadata["typed_metadata"][1]) is float
    assert struct.pack("<d", hits[0].metadata["typed_metadata"][2]) == struct.pack("<d", -0.0)
    assert pg.list_scope(kref, IndexFilter(city="另一合成城市"))[0].content == ""
    assert [hit.vector_id for hit in pg.list_scope(href, IndexFilter(user_id=101))] == ["round-owned"]
    assert [hit.vector_id for hit in pg.list_scope(href, IndexFilter(user_id=102))] == ["round-other-user"]
    assert not pg.has_scope(href, IndexFilter(user_id=103))
    with pytest.raises(ValueError):
        pg.list_scope(href, IndexFilter(city="合成城市"))
    with pytest.raises(ValueError):
        IndexFilter(user_id=101.0)


class _SyntheticFault(RuntimeError):
    """Controlled test fault; SQL changes must be rolled back, not mocked."""


def test_pg_activation_pair_cas_atomic_rollback_and_generation_fence(pg, monkeypatch):
    old = _installed(pg, "cas-old", [_knowledge(2001, "cas-old-k")], [_history(201, 200, "cas-old-h")])
    new = _ready(pg, _new_stages(pg, "cas-new", [_knowledge(2002, "cas-new-k")],
                                     [_history(201, 200, "cas-new-h")]))
    building = _new_stages(pg, "cas-interrupted", [_knowledge(2003, "cas-late-k")],
                            [_history(201, 200, "cas-late-h")])
    before = pg.dataset_revision()
    old_active = _pair_now(pg)
    with pytest.raises(StaleGeneration):
        _activate(pg, new, previous={_K: old_active[_K], _H: None})
    with pytest.raises(StaleGeneration):
        _activate(pg, new, fingerprint="a" * 64)
    assert _pair_now(pg) == old_active
    assert pg.dataset_revision() == before
    # Activation actually changes both DB pointers/state inside its transaction.
    # Make the final revision increment fail after those changes, proving real
    # rollback of the earlier SQL statements on both families.
    def fail_final_revision(_connection):
        raise _SyntheticFault("synthetic revision interruption")
    with monkeypatch.context() as patch:
        patch.setattr(pg, "_bump_dataset", fail_final_revision)
        with pytest.raises(_SyntheticFault):
            _activate(pg, new)
    assert _pair_now(pg) == old_active
    assert pg.dataset_revision() == before
    for family in (_K, _H):
        assert _stage_row(pg, old.refs[family])["state"] == "active"
        assert _stage_row(pg, new.refs[family])["state"] == "ready"
    _activate(pg, new)
    assert _pair_now(pg) == new.refs
    assert pg.dataset_revision() == before + 1
    for family in (_K, _H):
        assert _stage_row(pg, old.refs[family])["state"] == "retained"
    with pytest.raises(StaleGeneration):
        pg.append(building.refs[_H], 0, building.documents[_H], legacy_import=True)
    assert _stage_row(pg, building.refs[_H])["write_offset"] == 0


def test_pg_history_erasure_covers_retained_active_building_and_old_backup(pg):
    user, other, record = 301, 302, 300
    docs = [_history(user, record, "erase-mine"), _history(other, record, "erase-other")]
    old = _installed(pg, "erase-history-old", [_knowledge(3001, "erase-history-old-k")], docs)
    active = _installed(pg, "erase-history-active", [_knowledge(3002, "erase-history-active-k")], docs)
    building = _new_stages(pg, "erase-history-building", [_knowledge(3003, "erase-history-build-k")], docs)
    b_ref = building.refs[_H]
    assert pg.append(b_ref, 0, docs, legacy_import=True) == 2
    refs = [old.refs[_H], active.refs[_H], b_ref]
    assert len(_identity_rows(pg, refs, user, record)) == 3
    assert len(_identity_rows(pg, refs, other, record)) == 3
    command = IndexCommand(_H, IndexFilter(user_id=user, record_id=record), 9)
    before = pg.dataset_revision()
    knowledge_before = _active(pg, _K)
    assert pg.begin_command(command)
    assert pg.apply_command_purge(command).applied
    assert pg.dataset_revision() == before + 1
    assert not _identity_rows(pg, refs, user, record)
    others = _identity_rows(pg, refs, other, record)
    assert len(others) == 3
    assert {r["generation_id"] for r in others} == {r.generation_id for r in refs}
    assert {r["vector_id"] for r in others} == {"erase-other"}
    assert _active(pg, _K) == knowledge_before
    with pytest.raises(StaleGeneration):
        pg.list_scope(active.refs[_H], IndexFilter(user_id=user))
    with pytest.raises(StaleGeneration):
        pg.append(b_ref, 0, [docs[0]], legacy_import=True)
    current = _active(pg, _H)
    assert not pg.has_scope(current, IndexFilter(user_id=user))
    assert [hit.vector_id for hit in pg.list_scope(current, IndexFilter(user_id=other))] == ["erase-other"]
    # A new restore/import stage taken after the erasure has a current dataset
    # revision but still cannot bring an erased historic identity back.
    stale_backup = _new_stages(pg, "erase-old-backup", [_knowledge(3004, "erase-backup-k")], docs)
    new_ref = stale_backup.refs[_H]
    with pytest.raises(IndexStateError):
        pg.append(new_ref, 0, docs, legacy_import=True)
    assert _stage_row(pg, new_ref)["write_offset"] == 0
    assert not _identity_rows(pg, [new_ref], other, record)
    assert not pg.begin_command(command)
    assert not pg.begin_command(IndexCommand(_H, command.target, 8))
    assert not pg.apply_command_purge(command).applied
    assert pg.dataset_revision() == before + 1


def _erasure_version(repo, identity):
    with repo.database.transaction(read_only=True) as conn:
        result = conn.execute("SELECT version FROM agent_storage.index_erasure WHERE identity=%s",
                              (identity,)).fetchone()
    return None if result is None else result["version"]


def test_pg_document_erase_version_and_failed_ack_rolls_back(pg, monkeypatch):
    doc_id = 4001
    original_doc = _knowledge(doc_id, "doc-before-erase", version=3)
    other_doc = _knowledge(4002, "doc-other", version=1)
    installed = _installed(pg, "doc-erase-base", [original_doc, other_doc], [_history(401, 400, "doc-erase-h")])
    old = installed.refs[_K]
    erase = IndexCommand(_K, IndexFilter(document_id=doc_id), 4)
    assert pg.begin_command(erase)
    # An incomplete same-version command may be retried, not consumed.
    assert pg.begin_command(erase)
    assert not pg.begin_command(IndexCommand(_K, erase.target, 3))
    before = pg.dataset_revision()
    def fail_ack(_connection, _command):
        raise _SyntheticFault("synthetic acknowledgement interruption")
    with monkeypatch.context() as patch:
        patch.setattr(pg, "_finish_command", fail_ack)
        with pytest.raises(_SyntheticFault):
            pg.apply_command_purge(erase)
    assert pg.dataset_revision() == before
    assert _active(pg, _K) == old
    assert [h.vector_id for h in pg.list_scope(old, IndexFilter(city="合成城市", document_id=doc_id))] == [
        "doc-before-erase",
    ]
    assert _erasure_version(pg, erase.identity) is None
    assert pg.begin_command(erase)
    assert pg.apply_command_purge(erase).applied
    assert _erasure_version(pg, erase.identity) == 4
    assert not pg.begin_command(erase)
    current = _active(pg, _K)
    assert not pg.has_scope(current, IndexFilter(city="合成城市", document_id=doc_id))
    assert pg.has_scope(current, IndexFilter(city="合成城市", document_id=4002))
    stale = _new_stages(pg, "old-doc-backup", [_knowledge(doc_id, "doc-old-backup", version=4)],
                        [_history(401, 400, "doc-backup-h")])
    with pytest.raises(IndexStateError):
        pg.append(stale.refs[_K], 0, stale.documents[_K], legacy_import=True)
    assert _stage_row(pg, stale.refs[_K])["write_offset"] == 0
    assert not pg.apply_command_replace(IndexCommand(_K, erase.target, 3), current, [original_doc]).applied
    newer = IndexCommand(_K, erase.target, 5)
    assert pg.begin_command(newer)
    # A newly delivered command cannot make the stale document version valid.
    with pytest.raises(IndexStateError):
        pg.apply_command_replace(newer, current, [original_doc])
    assert _active(pg, _K) == current
    assert pg.begin_command(newer)
    published = _knowledge(doc_id, "doc-new-authoritative-version", version=5)
    result = pg.apply_command_replace(newer, current, [published])
    assert result.applied and result.generation is not None
    assert [h.vector_id for h in pg.list_scope(result.generation, IndexFilter(city="合成城市", document_id=doc_id))] == [
        "doc-new-authoritative-version",
    ]
    assert _erasure_version(pg, erase.identity) == 4


def test_pg_concurrent_same_command_has_one_effect_and_newer_fences_older(pg):
    doc_id = 5001
    installed = _installed(pg, "command-base", [_knowledge(doc_id, "command-v1")],
                            [_history(501, 500, "command-h")])
    active = installed.refs[_K]
    cmd = IndexCommand(_K, IndexFilter(document_id=doc_id), 2)
    final = _knowledge(doc_id, "command-v2", version=2)
    assert pg.begin_command(cmd)
    assert pg.begin_command(cmd)
    before = pg.dataset_revision()
    barrier = Barrier(2, timeout=10)
    def apply():
        barrier.wait()
        return pg.apply_command_replace(cmd, active, [final])
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(apply) for _ in range(2)]
        results = [f.result(timeout=35) for f in futures]
    assert sorted(r.applied for r in results) == [False, True]
    assert pg.dataset_revision() == before + 1
    current = _active(pg, _K)
    assert current.mutation_revision == active.mutation_revision + 1
    assert [r.vector_id for r in pg.list_scope(current, IndexFilter(city="合成城市", document_id=doc_id))] == [
        "command-v2",
    ]
    assert not pg.begin_command(cmd)
    v3 = IndexCommand(_K, cmd.target, 3)
    v4 = IndexCommand(_K, cmd.target, 4)
    assert pg.begin_command(v3) and pg.begin_command(v4)
    before = pg.dataset_revision()
    assert not pg.apply_command_replace(v3, current, [_knowledge(doc_id, "command-v3", version=3)]).applied
    assert pg.dataset_revision() == before
    assert pg.apply_command_replace(v4, current, [_knowledge(doc_id, "command-v4", version=4)]).applied
    latest = _active(pg, _K)
    assert latest.mutation_revision == current.mutation_revision + 1
    assert [r.vector_id for r in pg.list_scope(latest, IndexFilter(city="合成城市", document_id=doc_id))] == [
        "command-v4",
    ]
    assert not pg.begin_command(v3) and not pg.begin_command(v4)
