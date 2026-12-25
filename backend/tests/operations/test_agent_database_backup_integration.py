"""Opt-in two-server synthetic Agent PG backup/restore rehearsal.

This is an independent PG sub-contract, not a backup of the owner's daily
deployment. The fixture owner must provision two *separate* disposable PG
servers, an ordinary legacy_pending source and pristine target, each on its
own internal network, and explicit narrowly scoped loopback connectivity.
This module creates no container, network, volume or host listener. No .env,
daily database, user data, real Java service, provider or model is accessed.
Without the complete AGENT_DB_BACKUP_TEST_* contract, the PG test skips.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest

_BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_BACKEND / "scripts"))
sys.path.insert(0, str(_BACKEND / "tests/storage"))
import backup_agent_database as backup
from app.storage.contracts import canonical_json, pgvector_binary_fp32_bytes
from app.storage.database import DatabaseSettings, PostgresDatabase, schema_sha256, verify_enrollment_receipt
from app.storage.legacy_import import LegacyImporter
from scripts import finalize_legacy_storage as finalize
from scripts import migrate_agent_ledgers as ledger_command
from test_finalize_legacy_integration import _prepare_sources, _source_hashes, _example_receipt
from test_legacy_import_integration import _runtime_pending


_PREFIX = "AGENT_DB_BACKUP_TEST_"
_FIELDS = (
    "DISPOSABLE", "SOURCE_NONCE", "TARGET_NONCE", "SOURCE_CONTAINER_ID",
    "TARGET_CONTAINER_ID", "IMAGE_ID", "HOST", "SOURCE_PORT", "TARGET_PORT",
    "DATASET_ID", "OWNER_ROLE", "PGVECTOR_VERSION", "FIXTURE_ROOT",
    "SOURCE_OWNER_DSN_FILE", "SOURCE_MIGRATION_DSN_FILE",
    "SOURCE_RUNTIME_DSN_FILE", "TARGET_OWNER_DSN_FILE",
)
_LABEL = "org.tripplanner.fixture"
_DSN_FILES = {
    "SOURCE_OWNER_DSN_FILE": "source-owner.dsn",
    "SOURCE_MIGRATION_DSN_FILE": "source-migration.dsn",
    "SOURCE_RUNTIME_DSN_FILE": "source-runtime.dsn",
    "TARGET_OWNER_DSN_FILE": "target-owner.dsn",
}
_TABLES = {
    "schema_migration", "dataset", "index_generation", "active_index",
    "index_chunk", "index_command", "index_erasure", "legacy_import",
    "legacy_migration_receipt", "budget_campaign", "budget_counter",
    "eval_campaign", "eval_request",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(value):
    return hashlib.sha256(value).hexdigest()


@dataclass(frozen=True)
class Server:
    nonce: str
    container_id: str
    name: str
    volume: str
    network: str
    port: int

    @property
    def label(self):
        return "agent-db-backup-" + self.nonce


@dataclass(frozen=True)
class Fixture:
    source: Server
    target: Server
    image: str
    dataset: str
    root: Path
    owner_file: Path
    migration_file: Path
    runtime_file: Path
    target_owner_file: Path


def settings(env):
    """Pure explicit identity validation; does not open DSNs or connect."""
    keys = [_PREFIX + field for field in _FIELDS]
    if not any(key in env for key in keys):
        return None
    require(all(isinstance(env.get(key), str) and env[key] for key in keys),
            "Complete explicit backup integration fixture needed")
    v = {field: env[_PREFIX + field] for field in _FIELDS}
    source, target = v["SOURCE_NONCE"], v["TARGET_NONCE"]
    require(v["DISPOSABLE"] == "1" and source != target and
            all(re.fullmatch(r"[a-f0-9]{12}", item) for item in (source, target)),
            "Two distinct disposable backup fixture nonces required")
    ids = [v["SOURCE_CONTAINER_ID"], v["TARGET_CONTAINER_ID"]]
    require(ids[0] != ids[1] and all(re.fullmatch(r"[a-f0-9]{64}", item) for item in ids),
            "Two distinct full Docker identities required")
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", v["IMAGE_ID"]) is not None,
            "An exact pre-approved PostgreSQL image identity is required")
    require(v["HOST"] == "127.0.0.1" and v["OWNER_ROLE"] == "trip" and
            v["PGVECTOR_VERSION"] == "1.0.0",
            "Only exact fixture loopback, trip owner and pgvector are accepted")
    require(all(re.fullmatch(r"[0-9]{1,5}", v[key]) for key in ("SOURCE_PORT", "TARGET_PORT")),
            "Explicit local ports needed")
    ports = [int(v["SOURCE_PORT"]), int(v["TARGET_PORT"])]
    require(ports[0] != ports[1] and all(1024 <= port <= 65535 for port in ports),
            "Two distinct fixture ports needed")
    require(v["DATASET_ID"] == "synthetic-trip-agent-backup-test:" + source,
            "Synthetic dataset must match source nonce")
    root = Path(v["FIXTURE_ROOT"])
    require(root.is_absolute() and ".local" in root.parts and
            root.name == f"trip-agent-backup-test-{source}-{target}" and ".." not in root.parts,
            "An exact private fixture directory is required")
    resolved_root = root.resolve(strict=False)
    require(resolved_root == root and ".local" in resolved_root.parts
            and resolved_root.name == f"trip-agent-backup-test-{source}-{target}",
            "Private fixture root cannot resolve to another location")
    root = resolved_root
    paths = {key: Path(v[key]) for key in _DSN_FILES}
    require(all(path.is_absolute() and ".." not in path.parts and path.name == _DSN_FILES[key]
                and path.resolve(strict=False) == root / _DSN_FILES[key] for key, path in paths.items()),
            "Distinct exact fixture DSN files only, never daily .env")
    # Previous hosted/local R3 cases must remain separate. This check is in
    # addition to full actual container/volume/server identity below.
    prior = {key: value for key, value in env.items()
             if key.startswith(("AGENT_DB_TEST_", "AGENT_DB_IMPORT_TEST_", "AGENT_DB_FINALIZE_TEST_"))
             and isinstance(value, str) and value}
    for key, value in prior.items():
        if key.endswith("_PORT"):
            require(value not in {str(port) for port in ports}, "Previous fixture port cannot be reused")
        if key.endswith("_DATASET_ID"):
            require(value != v["DATASET_ID"], "Previous fixture dataset cannot be reused")
        if key.endswith("_DSN_FILE"):
            require(Path(value).resolve(strict=False) not in predicted_paths(root),
                    "Previous fixture credentials cannot be reused")
    source_server = Server(
        source, ids[0], "trip-agent-backup-src-" + source,
        "trip-agent-backup-src-data-" + source, "trip-agent-backup-src-net-" + source, ports[0],
    )
    target_server = Server(
        target, ids[1], "trip-final-restore-pg-" + target,
        "trip-final-restore-data-" + target, "trip-final-restore-" + target, ports[1],
    )
    return Fixture(source_server, target_server, v["IMAGE_ID"], v["DATASET_ID"], root,
                   root / _DSN_FILES["SOURCE_OWNER_DSN_FILE"],
                   root / _DSN_FILES["SOURCE_MIGRATION_DSN_FILE"],
                   root / _DSN_FILES["SOURCE_RUNTIME_DSN_FILE"],
                   root / _DSN_FILES["TARGET_OWNER_DSN_FILE"])


def predicted_paths(root):
    return {root / name for name in _DSN_FILES.values()}


def pure_env(root):
    nonce, target = "001122334455", "66778899aabb"
    private = root / ".local" / f"trip-agent-backup-test-{nonce}-{target}"
    result = {
        "DISPOSABLE": "1", "SOURCE_NONCE": nonce, "TARGET_NONCE": target,
        "SOURCE_CONTAINER_ID": "1" * 64, "TARGET_CONTAINER_ID": "2" * 64,
        "IMAGE_ID": "sha256:" + "3" * 64, "HOST": "127.0.0.1",
        "SOURCE_PORT": "19597", "TARGET_PORT": "19598",
        "DATASET_ID": "synthetic-trip-agent-backup-test:" + nonce,
        "OWNER_ROLE": "trip", "PGVECTOR_VERSION": "1.0.0", "FIXTURE_ROOT": str(private),
        **{key: str(private / name) for key, name in _DSN_FILES.items()},
    }
    return {_PREFIX + key: value for key, value in result.items()}


def test_explicit_two_server_backup_fixture_guard_does_not_open_credentials(tmp_path):
    assert settings({}) is None
    good = pure_env(tmp_path)
    fixture = settings(good)
    assert fixture.source.nonce != fixture.target.nonce
    assert fixture.source.container_id != fixture.target.container_id
    assert fixture.source.port != fixture.target.port
    assert fixture.source.volume != fixture.target.volume
    assert fixture.source.network != fixture.target.network
    assert fixture.target.name == "trip-final-restore-pg-66778899aabb"
    assert not fixture.root.exists()
    for change in (
        {"DISPOSABLE": "0"}, {"TARGET_NONCE": fixture.source.nonce},
        {"TARGET_CONTAINER_ID": fixture.source.container_id},
        {"TARGET_PORT": str(fixture.source.port)}, {"SOURCE_PORT": "0"},
        {"HOST": "192.0.2.10"}, {"OWNER_ROLE": "postgres"},
        {"PGVECTOR_VERSION": "0.8.0"}, {"DATASET_ID": "daily-dataset"},
        {"FIXTURE_ROOT": str(tmp_path / "daily")},
        {"SOURCE_OWNER_DSN_FILE": str(fixture.root / ".env")},
        {"TARGET_OWNER_DSN_FILE": str(fixture.owner_file)},
        {"IMAGE_ID": "postgres:latest"},
    ):
        with pytest.raises(ValueError):
            settings({**good, **{_PREFIX + key: value for key, value in change.items()}})
    for old in (
        {"AGENT_DB_IMPORT_TEST_DATASET_ID": fixture.dataset},
        {"AGENT_DB_TEST_PORT": str(fixture.source.port)},
        {"AGENT_DB_FINALIZE_TEST_OWNER_DSN_FILE": str(fixture.target_owner_file)},
    ):
        with pytest.raises(ValueError):
            settings({**good, **old})
    with pytest.raises(ValueError):
        settings({_PREFIX + "DISPOSABLE": "1"})
    assert not fixture.root.exists()


def expected_receipt(args, index, accounting, authority):
    expected = _example_receipt(args, index, accounting, authority)
    expected["index"]["scoped_history"] = sum(
        doc.history_scope is not None for generation in index.generations for doc in generation.documents
    )
    return expected


def test_backup_rehearsal_source_is_only_the_independent_synthetic_fixture(tmp_path):
    fixture = settings(pure_env(tmp_path))
    folder = tmp_path / "pure-source"
    folder.mkdir()
    args, index, accounting, authority = _prepare_sources(folder, fixture.dataset)
    evidence = expected_receipt(args, index, accounting, authority)
    raw = canonical_json(evidence)
    assert verify_enrollment_receipt(raw, sha(raw), evidence["source_manifest_sha256"],
                                    fixture.dataset, index.import_id)
    assert len(index.generations) == 6
    assert {row.ordinal for row in accounting.records} == {3, 8, 21, 25}
    assert [row.outcome.estimated_nano for row in accounting.records] == [None, 324000, None, 1300]
    docs = [doc for generation in index.generations for doc in generation.documents]
    assert any(doc.history_scope is None and doc.vector_id == "orphan-float" for doc in docs)
    assert any(doc.history_scope == (7, 42) for doc in docs)
    assert any(doc.history_scope == (8, 42) for doc in docs)
    vector_bytes = struct.pack("<3072f", *docs[0].embedding)
    assert vector_bytes[4:8] == struct.pack("<I", 0x80000000)
    assert vector_bytes[8:12] == struct.pack("<I", 1)
    assert vector_bytes[16:20] == struct.pack("<I", 0x80000001)
    assert not args.receipt.exists()  # no claimed real finalization
    assert _source_hashes(args)


# The following helpers are invoked solely by the explicitly opted-in real
# synthetic test. They identify existing fixtures; they never provision,
# start, stop or remove Docker infrastructure.
def docker_read(*arguments):
    result = subprocess.run(["docker", *arguments], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    require(result.returncode == 0, "Read of the exact disposable Docker fixture failed")
    return result.stdout


def ordinary_path(path, root):
    require(path.is_absolute() and path.resolve(strict=True) == path and
            path.is_relative_to(root), "Fixture credential is not an exact ordinary path")
    for item in (path, *path.parents):
        info = item.lstat()
        reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        require(not item.is_symlink() and not reparse, "Fixture path cannot use links or junctions")
        if item == root:
            break
    info = path.stat()
    require(path.is_file() and 0 < info.st_size <= 16384, "Expected a bounded private fixture DSN")


def credentials(fixture):
    from psycopg.conninfo import conninfo_to_dict
    from app.storage.database import reject_ambient_connection_options
    reject_ambient_connection_options()
    files = (
        (fixture.owner_file, fixture.source, "trip_agent", "trip"),
        (fixture.migration_file, fixture.source, "trip_agent", "trip_agent_migrator"),
        (fixture.runtime_file, fixture.source, "trip_agent", "trip_agent_runtime"),
        (fixture.target_owner_file, fixture.target, "postgres", "trip"),
    )
    values = []
    for path, server, database, role in files:
        ordinary_path(path, fixture.root)
        raw = path.read_text(encoding="utf-8").strip()
        require(len(raw.splitlines()) == 1 and chr(0) not in raw, "Invalid fixture DSN file")
        try:
            parsed = conninfo_to_dict(raw)
        except Exception:
            raise ValueError("Invalid fixture DSN syntax") from None
        require(set(parsed) <= {"host", "port", "dbname", "user", "password", "sslmode"}
                and parsed.get("host") == "127.0.0.1"
                and parsed.get("port") == str(server.port)
                and parsed.get("dbname") == database and parsed.get("user") == role
                and bool(parsed.get("password")), "Fixture DSN identity differs")
        values.append((raw, parsed))
    require(len({row[1]["password"] for row in values}) == len(values),
            "Use independent private credentials for the two servers and source roles")
    return values


def inspect_server(server, image):
    entries = json.loads(docker_read("inspect", "--type", "container", server.container_id))
    require(len(entries) == 1, "Expected one designated existing fixture container")
    actual = entries[0]
    labels = actual["Config"].get("Labels") or {}
    require(actual["Id"] == server.container_id and actual["Name"] == "/" + server.name
            and actual["Image"] == image and actual["State"]["Running"]
            and labels.get(_LABEL) == server.label
            and not labels.get("com.docker.compose.project"),
            "Unexpected fixture container, owner label or immutable image")
    mounts = actual["Mounts"]
    require(len(mounts) == 1 and mounts[0]["Type"] == "volume"
            and mounts[0]["Name"] == server.volume and mounts[0]["RW"] is True
            and mounts[0]["Destination"] == "/var/lib/postgresql/data",
            "Fixture must own its sole independent PG data volume")
    volumes = json.loads(docker_read("volume", "inspect", server.volume))
    require(len(volumes) == 1 and volumes[0]["Name"] == server.volume
            and (volumes[0].get("Labels") or {}).get(_LABEL) == server.label,
            "Fixture volume identity differs")
    networks = actual["NetworkSettings"]["Networks"]
    require(set(networks) == {server.network}, "Fixture must have its own single internal network")
    observed = json.loads(docker_read("network", "inspect", server.network))
    require(len(observed) == 1 and observed[0]["Name"] == server.network and observed[0]["Internal"]
            and (observed[0].get("Labels") or {}).get(_LABEL) == server.label
            and set(observed[0].get("Containers") or {}) == {server.container_id}
            and networks[server.network]["NetworkID"] == observed[0]["Id"],
            "Unexpected fixture network or sharing")
    # Some internal networks use an explicitly provisioned *host* loopback
    # connection rather than Docker publishing. Never create one here. If a
    # binding exists, it too must be the exact supplied loopback port.
    bindings = actual["NetworkSettings"].get("Ports") or {}
    for service_port, bound in bindings.items():
        if bound:
            require(service_port == "5432/tcp" and all(
                entry["HostIp"] == "127.0.0.1" and entry["HostPort"] == str(server.port)
                for entry in bound), "Fixture must not expose a broad listener")
    return {"volume_id": server.volume, "network_id": observed[0]["Id"]}


def owner_identity(dsn, server, database):
    import psycopg
    from psycopg.rows import dict_row
    query = """SELECT current_database() AS database, current_user AS role,
        current_setting('server_version_num')::int AS postgres,
        (SELECT system_identifier::text FROM pg_catalog.pg_control_system()) AS cluster"""
    inside = json.loads(docker_read(
        "exec", server.container_id, "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
        "-U", "trip", "-d", database, "-c",
        "SELECT row_to_json(t) FROM (" + query + ") t",
    ))
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5) as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            outside = connection.execute(query).fetchone()
    except psycopg.Error:
        raise ValueError("The authorized host-loopback fixture connection failed") from None
    require(inside == outside and outside["database"] == database and outside["role"] == "trip"
            and outside["postgres"] == 170012 and bool(outside["cluster"]),
            "Loopback connection is not the exact designated Docker database")
    return outside["cluster"]


def virgin_target(dsn):
    import psycopg
    from psycopg.rows import dict_row
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5) as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            counts = connection.execute("""SELECT
                (SELECT count(*) FROM pg_database WHERE datname='trip_agent') AS db_count,
                (SELECT count(*) FROM pg_roles WHERE rolname IN ('trip_agent_runtime','trip_agent_migrator')) AS role_count
                """).fetchone()
            require(counts == {"db_count": 0, "role_count": 0},
                    "Pristine target cannot be reused or reset")
    except psycopg.Error:
        raise ValueError("Could not confirm the pristine disposable target") from None


def virgin_source(owner):
    # Exact normal production-style storage naming, but the independently
    # guarded source above is a dedicated, provisioned synthetic server.
    with finalize.owner_transaction(owner, False) as connection:
        marker = connection.execute("""SELECT dataset_id,schema_version,mutation_revision,
            enrollment_state,source_manifest_sha256 FROM agent_storage.dataset WHERE singleton""").fetchone()
        require(marker == {"dataset_id": owner.dataset_id, "schema_version": 1, "mutation_revision": 0,
                           "enrollment_state": "legacy_pending", "source_manifest_sha256": None},
                "Source is not a newly provisioned empty legacy fixture")
        names = {row["tablename"] for row in connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='agent_storage'").fetchall()}
        require(names == _TABLES == set(backup.ORDERS), "Source schema inventory differs")
        for table in sorted(_TABLES - {"schema_migration", "dataset"}):
            # Fixed schema names from the local static contract only.
            rows = connection.execute(f"SELECT count(*) AS n FROM agent_storage.{table}").fetchone()
            require(rows["n"] == 0, "Refusing to reuse an existing populated source fixture")


def actual_rows(database, index, accounting, receipt_bytes):
    """Independent ordinary-data readback against original synthetic source."""
    with database.transaction(read_only=True) as conn:
        for generation in index.generations:
            ref = generation.generation
            rows = conn.execute("""SELECT vector_id,ordinal,content,metadata_canonical,
                history_user_id,history_record_id,embedding_fp32_sha256,
                public.vector_send(embedding) AS binary
                FROM agent_storage.index_chunk WHERE generation_id=%s AND family=%s ORDER BY ordinal""",
                (ref.generation_id, ref.family.value)).fetchall()
            assert len(rows) == len(generation.documents)
            for ordinal, (row, doc) in enumerate(zip(rows, generation.documents, strict=True), 1):
                assert row["vector_id"] == doc.vector_id and row["ordinal"] == ordinal
                assert row["content"] == doc.content
                assert bytes(row["metadata_canonical"]) == doc.metadata_canonical
                assert (row["history_user_id"], row["history_record_id"]) == (doc.history_scope or (None, None))
                expected = struct.pack("<3072f", *doc.embedding)
                assert pgvector_binary_fp32_bytes(row["binary"], 3072) == expected
                assert row["embedding_fp32_sha256"] == sha(expected)
        active = conn.execute("SELECT family,generation_id FROM agent_storage.active_index ORDER BY family").fetchall()
        assert {row["family"]: row["generation_id"] for row in active} == {
            "trip_knowledge": "old-active", "trip_history": "old-active"}
        erased = conn.execute("SELECT identity,version,reason FROM agent_storage.index_erasure ORDER BY identity").fetchall()
        assert erased == [
            {"identity": "document:999", "version": 5, "reason": "legacy_authoritative_absence"},
            {"identity": "history:9:42", "version": 7, "reason": "legacy_authoritative_absence"},
        ]
        used = conn.execute("SELECT kind,used FROM agent_storage.budget_counter WHERE campaign_id=%s",
                            (accounting.budget_campaign,)).fetchall()
        assert {row["kind"]: row["used"] for row in used} == {"amap": 2, "text": 7, "vision": 0, "embedding": 0}
        records = conn.execute("""SELECT ordinal,request_id,reserved_nano,estimated_nano,status,input_tokens
            FROM agent_storage.eval_request WHERE campaign_id=%s ORDER BY ordinal""",
            (accounting.eval_campaign,)).fetchall()
        assert records == [dict(ordinal=row.ordinal, request_id=row.attempt.request_id,
                                reserved_nano=row.attempt.reserved_nano, estimated_nano=row.outcome.estimated_nano,
                                status=row.outcome.status, input_tokens=row.outcome.input_tokens)
                           for row in accounting.records]
        receipt = conn.execute("""SELECT import_id,receipt_sha256,receipt_canonical
            FROM agent_storage.legacy_migration_receipt""").fetchone()
        assert receipt["import_id"] == index.import_id and receipt["receipt_sha256"] == sha(receipt_bytes)
        assert bytes(receipt["receipt_canonical"]) == receipt_bytes
        # Verify ordinary role privileges as metadata, without attempting to
        # alter a dataset marker, role or receipt.
        grants = conn.execute("""SELECT has_table_privilege(current_user,'agent_storage.index_chunk','SELECT') AS r,
            has_table_privilege(current_user,'agent_storage.legacy_migration_receipt','INSERT') AS receipt_insert,
            has_column_privilege(current_user,'agent_storage.dataset','enrollment_state','UPDATE') AS marker_update""").fetchone()
        assert grants == {"r": True, "receipt_insert": False, "marker_update": False}


def test_real_pg_two_independent_servers_roundtrip_exact_agent_backup(monkeypatch):
    fixture = settings(os.environ)
    if fixture is None:
        pytest.skip("Explicit separately provisioned AGENT_DB_BACKUP_TEST_* fixture not supplied")
    source_ident = inspect_server(fixture.source, fixture.image)
    target_ident = inspect_server(fixture.target, fixture.image)
    require(source_ident["volume_id"] != target_ident["volume_id"] and
            source_ident["network_id"] != target_ident["network_id"], "Fixture infrastructure must be distinct")
    values = credentials(fixture)
    source_owner, _, _, target_owner = values
    source_cluster = owner_identity(source_owner[0], fixture.source, "trip_agent")
    target_cluster = owner_identity(target_owner[0], fixture.target, "postgres")
    require(source_cluster != target_cluster, "Two independent PostgreSQL clusters are required")
    virgin_target(target_owner[0])
    owner = SimpleNamespace(
        dataset_id=fixture.dataset, host="127.0.0.1", port=fixture.source.port,
        database="trip_agent", owner_role="trip", owner_dsn_file=fixture.owner_file,
        fixture=False, confirm_isolated_write_free_window=True,
    )
    virgin_source(owner)
    source_migration = PostgresDatabase(DatabaseSettings(
        fixture.migration_file, fixture.dataset, "127.0.0.1", fixture.source.port,
        "trip_agent", "trip_agent_migrator", statement_timeout_ms=60000, purpose="migration"))
    source_runtime = PostgresDatabase(DatabaseSettings(
        fixture.runtime_file, fixture.dataset, "127.0.0.1", fixture.source.port,
        "trip_agent", "trip_agent_runtime", statement_timeout_ms=60000, purpose="runtime"))
    _runtime_pending(source_runtime)
    # Only after independent container and DB identities and virgin state are
    # proven may this fixture be populated. No source data comes from a user.
    material = fixture.root / "test-materials"
    material.mkdir(mode=0o700, exist_ok=False)
    input_root = material / "synthetic-legacy-input"
    input_root.mkdir()
    source_args, index, accounting, authority = _prepare_sources(input_root, fixture.dataset)
    args = SimpleNamespace(**{**vars(owner), **vars(source_args)})
    hashes = _source_hashes(args)
    assert LegacyImporter(source_migration).import_snapshot(
        index, java_revisions=authority["authority_versions"],
        confirmed_java_revision=authority["java_revision"],
        confirmed_java_fingerprint=authority["java_fingerprint"],
    )
    assert ledger_command.migrate(source_migration, accounting)["inserted"]
    _runtime_pending(source_runtime)
    # Java authority is wholly synthesized and fixed by the unit-test input.
    # Real PG finalizer writes a real *synthetic test* receipt; comparing it to
    # the independently derived fixture contract is not a human approval or
    # evidence of the user's actual legacy migration.
    with monkeypatch.context() as patch:
        patch.setattr(finalize, "current_authority", lambda dataset: deepcopy(authority))
        inspected = finalize.run(args)
        raw = args.receipt.read_bytes()
        expected = expected_receipt(args, index, accounting, authority)
        assert raw == canonical_json(expected)
        assert inspected["review_receipt_sha256"] == sha(raw)
        assert not inspected["activation_committed"]
        activate = SimpleNamespace(**{**vars(args), "mode": "activate", "reviewed_receipt_sha256": sha(raw)})
        result = finalize.run(activate)
        assert result["activation_committed"] and result["ready_for_start"]
    assert _source_hashes(args) == hashes
    # Set up one non-default identity sequence value in this synthetic source
    # before freezing the backup comparison. Existing row ordinals remain exact.
    with finalize.owner_transaction(owner, True) as conn:
        seq = conn.execute("SELECT setval('agent_storage.eval_request_ordinal_seq',31,true) AS n").fetchone()
        assert seq["n"] == 31
    actual_rows(source_runtime, index, accounting, raw)

    # No Java/Agent application containers exist in this fixture: exercise the
    # actual PG backup layer and production readback/restore helpers, not a
    # fabricated daily service-stop result or the outer application's backup.
    out = material / "pg-backup"
    out.mkdir(mode=0o700)
    backup.require_no_other_agent_clients(fixture.source.container_id, "trip")
    before = backup.observe(fixture.source.container_id, "trip", fixture.dataset)
    assert set(before["fingerprints"]) == _TABLES
    counts = {name: item["rows"] for name, item in before["fingerprints"].items()}
    assert counts == {"schema_migration": 1, "dataset": 1, "index_generation": 6,
                      "active_index": 2, "index_chunk": sum(g.source_count for g in index.generations),
                      "index_command": 5, "index_erasure": 2, "legacy_import": 1,
                      "legacy_migration_receipt": 1, "budget_campaign": 1, "budget_counter": 4,
                      "eval_campaign": 1, "eval_request": 4}
    assert before["marker"]["enrollment_state"] == "legacy_verified"
    assert before["legacy_receipt_sha256"] == sha(raw)
    assert before["sequence"] == {"last_value": 31, "is_called": True}
    dump = out / "agent-database.dump"
    with dump.open("xb") as stream:
        process = subprocess.run(["docker", "exec", fixture.source.container_id, "pg_dump",
                                  "-U", "trip", "-d", "trip_agent", "-Fc", "--no-owner", "--no-acl"],
                                 stdout=stream, stderr=subprocess.PIPE, check=False)
    require(process.returncode == 0 and dump.stat().st_size > 0, "Actual isolated Agent pg_dump failed")
    backup.require_no_other_agent_clients(fixture.source.container_id, "trip")
    assert backup.observe(fixture.source.container_id, "trip", fixture.dataset) == before
    summary_path = out / "agent-database-summary.json"
    summary_path.write_bytes((json.dumps(before, sort_keys=True, indent=2) + "\n").encode())
    file_hashes = {dump.name: sha(dump.read_bytes()), summary_path.name: sha(summary_path.read_bytes())}
    record = {"profile": "pgvector-agent-v1", "database": "trip_agent",
              "dump": dump.name, "summary": summary_path.name, "table_count": 13,
              "dump_sha256": file_hashes[dump.name], "summary_sha256": file_hashes[summary_path.name]}
    manifest = {"agent_database": record, "sha256": file_hashes}
    # These are the genuine source artifacts of the independently tested PG
    # sub-contract, intentionally not a fake full Java/Flyway-AgentPG-v3 backup.
    (out / "agent-pg-subcontract.json").write_bytes(canonical_json(manifest))
    require(owner_identity(target_owner[0], fixture.target, "postgres") == target_cluster,
            "Target connection identity changed before restore")
    virgin_target(target_owner[0])
    report = backup.restore_data(out, manifest, fixture.target.container_id, "trip")
    assert report["all_binary_table_fingerprints_verified"] and report["table_count"] == 13
    assert report["rows_verified"] == sum(counts.values())
    assert report["role_grants_and_agent_startup_pending"]
    assert backup.observe(fixture.target.container_id, "trip", fixture.dataset) == before
    # Actual production role creation in this fresh synthetic clone only.
    # Credentials generated by the helper stay inside the private fixture.
    role_root = material / "restored-role-fixture"
    role_root.mkdir(mode=0o700)
    roles = backup.restore_roles(role_root, fixture.target.port, "trip", target_owner[1]["password"],
                                 fixture.target.name, fixture.dataset)
    assert roles["actual_runtime_and_migration_readonly_verified"]
    assert roles["agent_service_startup_verified"] is False
    for kind, role in (("runtime", "trip_agent_runtime"), ("migration", "trip_agent_migrator")):
        restored = PostgresDatabase(DatabaseSettings(
            role_root / f"agent-restored-{kind}-loopback.dsn", fixture.dataset,
            "127.0.0.1", fixture.target.port, "trip_agent", role,
            statement_timeout_ms=60000, purpose=kind))
        actual_rows(restored, index, accounting, raw)
    assert backup.observe(fixture.target.container_id, "trip", fixture.dataset) == before
    # Existing data must never be overwritten by a retry. Verification is
    # against this exact fixture database, not an external service or user DB.
    with pytest.raises(ValueError, match="already exists"):
        backup.restore_data(out, manifest, fixture.target.container_id, "trip")
    assert backup.observe(fixture.target.container_id, "trip", fixture.dataset) == before
    backup.require_no_other_agent_clients(fixture.source.container_id, "trip")
    assert backup.observe(fixture.source.container_id, "trip", fixture.dataset) == before
    assert _source_hashes(args) == hashes
    assert owner_identity(source_owner[0], fixture.source, "trip_agent") == source_cluster
    assert owner_identity(target_owner[0], fixture.target, "postgres") == target_cluster
    assert {path.name: sha(path.read_bytes()) for path in (dump, summary_path)} == file_hashes



def test_actual_resource_identity_guard_on_synthetic_metadata(tmp_path, monkeypatch):
    fixture = settings(pure_env(tmp_path))
    source = fixture.source
    template = {
        "container": [{
            "Id": source.container_id, "Name": "/" + source.name, "Image": fixture.image,
            "State": {"Running": True}, "Config": {"Labels": {_LABEL: source.label}},
            "Mounts": [{"Type": "volume", "Name": source.volume, "RW": True,
                         "Destination": "/var/lib/postgresql/data"}],
            "NetworkSettings": {
                "Networks": {source.network: {"NetworkID": "synthetic-network-ID"}},
                "Ports": {"5432/tcp": None},
            },
        }],
        "volume": [{"Name": source.volume, "Labels": {_LABEL: source.label}}],
        "network": [{"Name": source.network, "Id": "synthetic-network-ID", "Internal": True,
                     "Labels": {_LABEL: source.label}, "Containers": {source.container_id: {}}}],
    }
    def observe(data):
        def fake(*args):
            if args == ("inspect", "--type", "container", source.container_id):
                return json.dumps(data["container"]).encode()
            if args == ("volume", "inspect", source.volume):
                return json.dumps(data["volume"]).encode()
            if args == ("network", "inspect", source.network):
                return json.dumps(data["network"]).encode()
            raise AssertionError("Unexpected synthetic fixture lookup")
        monkeypatch.setattr(sys.modules[__name__], "docker_read", fake)
    observe(template)
    assert inspect_server(source, fixture.image) == {"volume_id": source.volume, "network_id": "synthetic-network-ID"}
    for case in ("wrong_volume", "external_network", "shared_network", "wrong_label", "broad_binding"):
        changed = deepcopy(template)
        if case == "wrong_volume":
            changed["container"][0]["Mounts"][0]["Name"] = fixture.target.volume
        elif case == "external_network":
            changed["network"][0]["Internal"] = False
        elif case == "shared_network":
            changed["network"][0]["Containers"][fixture.target.container_id] = {}
        elif case == "wrong_label":
            changed["container"][0]["Config"]["Labels"][_LABEL] = fixture.target.label
        else:
            changed["container"][0]["NetworkSettings"]["Ports"]["5432/tcp"] = [
                {"HostIp": "0.0.0.0", "HostPort": str(source.port)}
            ]
        observe(changed)
        with pytest.raises(ValueError):
            inspect_server(source, fixture.image)
