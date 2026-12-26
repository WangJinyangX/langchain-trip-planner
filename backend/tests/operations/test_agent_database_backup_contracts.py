"""Pure synthetic current Agent backup/restore contracts.

Every Docker, subprocess and database action is replaced with a local fixture.
These tests do not replace a real isolated PostgreSQL dump/restore rehearsal.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import backup_agent_database as agent
import check_backup_retention as retention
import deployment_assets as assets
import joint_backup_point as joint
from app.storage.database import schema_sha256
from app.storage.contracts import canonical_json


DATASET = "synthetic-backup-fixture"
OWNER = "trip"
TABLES = {
    "schema_migration", "dataset", "index_generation", "active_index",
    "index_chunk", "index_command", "index_erasure", "legacy_import",
    "legacy_migration_receipt", "budget_campaign", "budget_counter",
    "eval_campaign", "eval_request",
}
MANIFEST_SCHEMA = "Java/Flyway-AgentPG-v3"


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def digest(label: str) -> str:
    return sha(label.encode())


def unexpected(*args, **kwargs):
    raise AssertionError("Unexpected real operation from pure contract test")


@pytest.fixture(autouse=True)
def prevent_external_operations(monkeypatch):
    # Initialize the real driver before guarding subprocesses: its pure
    # Python wrapper may use local libpq discovery helpers during import.
    # Importing the driver does not connect; all tested actions stay mocked.
    import psycopg

    # Most tests replace only the specific seam they exercise. Guard every
    # other Docker/db/process path so an accidental real action fails locally.
    monkeypatch.setattr(agent, "docker", unexpected)
    monkeypatch.setattr(agent, "inspect", unexpected)
    monkeypatch.setattr(agent.subprocess, "run", unexpected)
    monkeypatch.setattr(agent.subprocess, "Popen", unexpected)
    monkeypatch.setattr(assets, "docker", unexpected)
    monkeypatch.setattr(assets, "sql", unexpected)
    monkeypatch.setattr(psycopg, "connect", unexpected)
    monkeypatch.setattr(joint, "sql", unexpected)


def environment(*, modern=True):
    java = {"DATASET_ID": DATASET}
    runtime = {"DATASET_ID": DATASET}
    if modern:
        runtime.update(
            AGENT_DB_DSN_FILE="/run/secrets/agent_runtime_dsn",
            AGENT_DB_NAME="trip_agent",
            AGENT_DB_ROLE="trip_agent_runtime",
            AGENT_DB_HOST="postgres",
            AGENT_DB_PORT="5432",
        )
    services = {
        name: {
            "Id": "synthetic-" + name,
            "State": {"Running": False},
            "Config": {"Env": [f"{key}={val}" for key, val in values.items()]},
            "Mounts": [],
        }
        for name, values in (("backend", java), ("agent", runtime))
    }
    services["agent"]["Mounts"] = [
        {"Destination": "/run/secrets/agent_runtime_dsn", "RW": False}
    ]
    client = SimpleNamespace(
        container="synthetic-local-db",
        target={"local": True, "host": "postgres", "port": 5432,
                "database": "trip_java", "user": OWNER},
    )
    return services, client


def fresh_marker():
    return {
        "dataset_id": DATASET, "schema_version": 1, "enrollment_state": "fresh_ready",
        "source_manifest_sha256": None, "mutation_revision": 4,
    }


def summary():
    return {
        "format": 1, "postgres": "17.12", "pgvector": "1.0.0",
        "schema_sha256": schema_sha256(), "marker": fresh_marker(),
        "legacy_receipt_sha256": None, "sequence": {"last_value": 42, "is_called": True},
        "structure_sha256": digest("synthetic actual catalog"),
        "fingerprints": {
            name: {"rows": number, "bytes": 21 + number, "sha256": digest(name)}
            for number, name in enumerate(sorted(TABLES))
        },
        "binary_copy_exact": True,
    }


def legacy_receipt():
    """Fixture uses the actual canonical enrollment receipt contract."""
    source = digest("synthetic old source")
    import_id = "synthetic-import"
    ledger = digest("synthetic ledger")
    value = {
        "format": 1, "purpose": "trip-agent-legacy-storage-final-reconciliation-v1",
        "dataset_id": DATASET, "import_id": import_id, "source_manifest_sha256": source,
        "source_bundle_sha256": digest("bundle"), "source_tree_sha256": digest("tree"),
        "ledger_plan_sha256": digest("plan"), "ledger_manifest_sha256": ledger,
        "schema_sha256": schema_sha256(), "postgres": "17.12", "pgvector": "1.0.0",
        "mutation_revision": 1, "java_revision": "17", "java_fingerprint": digest("java"),
        "authority_versions_sha256": digest("java authority"),
        "index": {
            "manifest_sha256": source, "collections": 6, "rows": 8,
            "scoped_history": 4, "commands": 3, "erasure_marks": 1,
            "exact_pg_binary_and_typed_scopes": True,
            "ordered_and_unordered_manifests": True,
        },
        "ledgers": {
            "manifest_sha256": ledger, "budget_counter_count": 4,
            "budget_counts_sha256": digest("budget counters"),
            "evaluation_record_count": 2, "evaluation_records_sha256": digest("evaluate order"),
            "exact_source_counts_rates_and_ordered_usage": True,
        },
        "independent_review_required": True, "source_only_read": True,
        "no_model_requests": True,
    }
    raw = canonical_json(value)
    marker = {
        **fresh_marker(), "enrollment_state": "legacy_verified",
        "source_manifest_sha256": source,
    }
    row = {
        "import_id": import_id, "receipt_sha256": sha(raw), "receipt_hex": raw.hex(),
        "source_manifest_sha256": source, "import_manifest_sha256": source,
        "state": "activated",
    }
    return marker, row


def fake_observation(monkeypatch, *, marker=None, receipt=None, version=170012,
                     vector="1.0.0", names=None, sequence=None):
    marker = copy.deepcopy(marker if marker is not None else fresh_marker())
    structure = {
        "columns": [{"table_name": "eval_request", "ordinal": 3, "name": "ordinal",
                     "type": "bigint", "identity": "d", "notnull": True, "default_value": None}],
        "constraints": [{"table_name": "dataset", "name": "dataset_pkey", "definition": "PRIMARY KEY (singleton)"}],
        "indexes": [{"tablename": "dataset", "indexname": "dataset_pkey", "indexdef": "fixture definition"}],
        "sequences": [{"sequencename": "eval_request_ordinal_seq", "start_value": 1,
                       "increment_by": 1, "cache_size": 1}],
    }
    calls = []

    def query(container, database, user, sql):
        assert (container, database, user) == ("synthetic-local-db", "trip_agent", OWNER)
        calls.append(sql)
        if "current_setting('server_version_num')" in sql:
            return {"database": "trip_agent", "user": OWNER, "version": version,
                    "vector": vector, "db_owner": OWNER, "schema_owner": OWNER}
        if "json_agg(json_build_object('version'" in sql:
            return [{"version": 1, "source_sha256": schema_sha256()}]
        if "SELECT row_to_json(d)" in sql:
            return copy.deepcopy(marker)
        if "receipt_hex" in sql:
            return [] if receipt is None else [copy.deepcopy(receipt)]
        if "json_agg(tablename" in sql:
            return sorted(TABLES) if names is None else list(names)
        if "last_value" in sql and "eval_request_ordinal_seq" in sql:
            return sequence or {"last_value": 42, "is_called": True}
        if "'columns'" in sql and "'sequences'" in sql:
            return copy.deepcopy(structure)
        if sql.startswith("SELECT count(*) FROM agent_storage."):
            table = sql.rsplit(".", 1)[1]
            assert table in TABLES
            return 0 if table == "legacy_migration_receipt" and receipt is None else 1
        raise AssertionError("Unexpected synthetic SQL observation")

    fingerprints = []

    def binary(container, database, user, table):
        fingerprints.append(table)
        assert (container, database, user) == ("synthetic-local-db", "trip_agent", OWNER)
        return {"bytes": 21, "sha256": digest(table)}

    monkeypatch.setattr(agent, "_json", query)
    monkeypatch.setattr(agent, "_binary_copy_sha", binary)
    return calls, fingerprints


def test_profile_distinguishes_genuine_legacy_and_exact_stopped_current():
    services, client = environment(modern=False)
    assert agent.agent_source(services, client) is None
    services, client = environment()
    assert agent.agent_source(services, client) == DATASET
    services["agent"]["Config"]["Env"].append("AGENT_DB_NAME=trip_agent")
    with pytest.raises(ValueError, match="Ambiguous"):
        agent.agent_source(services, client)


@pytest.mark.parametrize("change", ["partial", "different_dataset", "running", "readonly_mount", "remote"])
def test_incomplete_or_wrong_source_is_not_legacy_backup(change):
    services, client = environment()
    if change in {"partial", "different_dataset"}:
        key = "AGENT_DB_NAME" if change == "partial" else "DATASET_ID"
        services["agent"]["Config"]["Env"] = [
            value for value in services["agent"]["Config"]["Env"] if not value.startswith(key + "=")
        ]
        if change == "different_dataset":
            services["agent"]["Config"]["Env"].append("DATASET_ID=another-synthetic-dataset")
    elif change == "running":
        services["backend"]["State"]["Running"] = True
    elif change == "readonly_mount":
        services["agent"]["Mounts"][0]["RW"] = True
    elif change == "remote":
        client.target["local"] = False
    with pytest.raises(ValueError):
        agent.agent_source(services, client)


def test_current_summary_has_all_13_tables_actual_structure_and_identity_sequence(monkeypatch):
    calls, fingerprints = fake_observation(monkeypatch)
    report = agent.observe("synthetic-local-db", OWNER, DATASET)
    declared = Path(__file__).resolve().parents[2] / "app/storage/migrations/001_agent_storage.sql"
    actual_tables = set(re.findall(r"^CREATE TABLE agent_storage\.([a-z_]+)\s*\(", declared.read_text(), re.M))
    assert actual_tables == set(agent.ORDERS) == TABLES
    assert set(report["fingerprints"]) == TABLES
    assert fingerprints == sorted(TABLES)
    assert len(fingerprints) == 13
    assert report["sequence"] == {"last_value": 42, "is_called": True}
    assert report["legacy_receipt_sha256"] is None
    assert len(report["structure_sha256"]) == 64
    assert report["marker"] == fresh_marker()
    assert report["binary_copy_exact"] is True
    assert any("pg_get_constraintdef" in query and "pg_sequences" in query for query in calls)


@pytest.mark.parametrize("change", ["postgres", "vector", "missing_receipt_table", "pending", "other_dataset"])
def test_wrong_version_identity_or_table_inventory_stops_before_binary_reads(monkeypatch, change):
    options = {}
    if change == "postgres":
        options["version"] = 170011
    elif change == "vector":
        options["vector"] = "0.8.4"
    elif change == "missing_receipt_table":
        options["names"] = TABLES - {"legacy_migration_receipt"}
    else:
        options["marker"] = fresh_marker()
        if change == "pending":
            options["marker"]["enrollment_state"] = "legacy_pending"
        else:
            options["marker"]["dataset_id"] = "another-synthetic-dataset"
    _, fingerprints = fake_observation(monkeypatch, **options)
    with pytest.raises(ValueError):
        agent.observe("synthetic-local-db", OWNER, DATASET)
    assert fingerprints == []


def test_verified_legacy_receipt_uses_actual_canonical_gate(monkeypatch):
    marker, receipt = legacy_receipt()
    fake_observation(monkeypatch, marker=marker, receipt=receipt)
    report = agent.observe("synthetic-local-db", OWNER, DATASET)
    assert report["legacy_receipt_sha256"] == receipt["receipt_sha256"]
    stale = {**receipt, "receipt_sha256": digest("different fixture receipt")}
    _, fingerprints = fake_observation(monkeypatch, marker=marker, receipt=stale)
    with pytest.raises(ValueError, match="receipt differs"):
        agent.observe("synthetic-local-db", OWNER, DATASET)
    assert fingerprints == []


def test_binary_copy_summary_keeps_source_bytes_including_float_bits(monkeypatch):
    header = b"PGCOPY\n\xff\r\n\0" + struct.pack(">II", 0, 0)
    vector = struct.pack(">HHfff", 3, 0, -0.0, 2**-149, 1.0)
    row = struct.pack(">hi", 1, len(vector)) + vector
    payload = header + row + b"\xff\xff"

    class FakeProcess:
        def __init__(self, content):
            self.stdout = io.BytesIO(content)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def wait(self):
            return 0

    def process(content):
        def run(arguments, **kwargs):
            assert arguments[:3] == ["docker", "exec", "synthetic-local-db"]
            assert "FORMAT binary" in arguments[-1]
            assert agent.ORDERS["index_chunk"] in arguments[-1]
            return FakeProcess(content)
        return run

    monkeypatch.setattr(agent.subprocess, "Popen", process(payload))
    assert agent._binary_copy_sha("synthetic-local-db", "trip_agent", OWNER, "index_chunk") == {
        "bytes": len(payload), "sha256": sha(payload),
    }
    monkeypatch.setattr(agent.subprocess, "Popen", process(payload[:-1]))
    with pytest.raises(ValueError, match="Incomplete"):
        agent._binary_copy_sha("synthetic-local-db", "trip_agent", OWNER, "index_chunk")


def test_backup_success_seals_actual_summary_and_does_not_claim_restore(tmp_path, monkeypatch):
    services, client = environment()
    before = summary()
    stopped, boundary, calls = [], [], []
    monkeypatch.setattr(agent, "actual_stopped", lambda *_: stopped.append(True) or True)
    monkeypatch.setattr(agent, "require_no_other_agent_clients", lambda *args: boundary.append(args))
    monkeypatch.setattr(agent, "observe", lambda *args: copy.deepcopy(before))

    def run(command, **kwargs):
        calls.append(command)
        kwargs["stdout"].write(b"synthetic custom dump")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agent.subprocess, "run", run)
    record = agent.backup(tmp_path, services, client)
    assert record["table_count"] == 13
    assert record["profile"] == "pgvector-agent-v1"
    assert record["dump_sha256"] == sha((tmp_path / record["dump"]).read_bytes())
    raw = (tmp_path / record["summary"]).read_bytes()
    assert record["summary_sha256"] == sha(raw)
    assert json.loads(raw) == before
    assert len(calls) == 1 and "pg_dump" in calls[0] and "--no-acl" in calls[0]
    assert stopped == [True, True] and len(boundary) == 2
    with pytest.raises(FileExistsError):
        agent.backup(tmp_path, services, client)
    assert len(calls) == 1


@pytest.mark.parametrize("difference", ["sequence", "row_digest", "stopped"])
def test_partial_backup_failure_never_writes_complete_summary(tmp_path, monkeypatch, difference):
    services, client = environment()
    first = summary()
    changed = copy.deepcopy(first)
    if difference == "sequence":
        changed["sequence"]["last_value"] += 1
    elif difference == "row_digest":
        changed["fingerprints"]["index_erasure"]["sha256"] = digest("different source contents")
    observed = iter([first, changed])
    stopped = iter([True, difference != "stopped"])
    monkeypatch.setattr(agent, "actual_stopped", lambda *_: next(stopped))
    monkeypatch.setattr(agent, "require_no_other_agent_clients", lambda *_: None)
    monkeypatch.setattr(agent, "observe", lambda *_: next(observed))

    def run(command, **kwargs):
        kwargs["stdout"].write(b"synthetic incomplete backup")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(agent.subprocess, "run", run)
    with pytest.raises(ValueError, match="source changed"):
        agent.backup(tmp_path, services, client)
    assert (tmp_path / "agent-database.dump").is_file()
    assert not (tmp_path / "agent-database-summary.json").exists()


def write_current_backup(folder):
    """Synthetic artifact bytes, never opened as a real PG dump or customer archive."""
    folder.mkdir()
    members = {
        "database.dump": b"synthetic Java dump",
        "database-summary.json": b'{"synthetic":"table"}',
        "database-columns.json": b'{"synthetic":["id"]}',
        "knowledge_uploads.tar": b"synthetic uploads archive",
        "chroma.tar": b"synthetic compatibility marker archive",
        "agent-runtime.tar": b"synthetic remaining runtime files",
        "runtime/backend.json": b"[]", "runtime/agent.json": b"[]", "runtime/postgres.json": b"[]",
        "private-configuration.tar": b"synthetic config archive -- no credentials",
        "agent-database.dump": b"synthetic Agent dump",
        "agent-database-summary.json": canonical_json(summary()),
    }
    for name, raw in members.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    # A current backup must bind both summary materials to one explicit,
    # non-distributed maintenance point. Construct the synthetic receipt
    # independently, without invoking the writer that we are validating.
    point = {
        "schema": "trip-java-agent-maintenance-point/v1",
        "cross_database_atomic": False, "requires_all_writers_quiescent": True,
        "source_cluster_sha256": digest("synthetic source cluster"),
        "java_authority": {
            "dataset_sha256": digest(DATASET), "evidence_revision": 23,
            "trip_count": 2, "trip_high_water": 43,
            "history_job_high_water": 17, "history_delete_high_water": 17,
            "knowledge_job_high_water": 8, "knowledge_document_high_water": 5,
        },
        "java_summary_sha256": sha(members["database-summary.json"]),
        "java_columns_sha256": sha(members["database-columns.json"]),
        "agent_summary_sha256": sha(members["agent-database-summary.json"]),
        "agent_mutation_revision": summary()["marker"]["mutation_revision"],
        "agent_enrollment_state": summary()["marker"]["enrollment_state"],
    }
    members[joint.FILENAME] = canonical_json(point) + b"\n"
    (folder / joint.FILENAME).write_bytes(members[joint.FILENAME])
    hashes = {name: sha(raw) for name, raw in members.items()}
    manifest = {
        "schema": MANIFEST_SCHEMA, "sha256": hashes,
        "joint_recovery": {"schema": joint.SCHEMA, "path": joint.FILENAME,
                           "sha256": hashes[joint.FILENAME]},
        "agent_database": {
            "profile": "pgvector-agent-v1", "database": "trip_agent",
            "dump": "agent-database.dump", "summary": "agent-database-summary.json",
            "dump_sha256": hashes["agent-database.dump"],
            "summary_sha256": hashes["agent-database-summary.json"],
            "table_count": 13,
        },
    }
    (folder / "manifest.json").write_bytes(canonical_json(manifest))
    return manifest


def test_current_manifest_and_retention_retain_legacy_semantics(tmp_path):
    current = tmp_path / "current"
    manifest = write_current_backup(current)
    assert assets.validate_manifest(current) == manifest
    old = tmp_path / "old"
    old.mkdir()
    names = ("database.dump", "database-summary.json", "knowledge_uploads.tar", "chroma.tar", "agent-runtime.tar")
    hashes = {}
    for name in names:
        (old / name).write_bytes(b"synthetic old fixture")
        hashes[name] = sha(b"synthetic old fixture")
    legacy = {"schema": "Java/Flyway-v2", "sha256": hashes}
    (old / "manifest.json").write_bytes(canonical_json(legacy))
    assert assets.validate_manifest(old) == legacy
    result = retention.inspect(tmp_path)
    assert len(result["backups"]) == 2 and all(row["valid"] for row in result["backups"])
    assert result["deleted"] == 0


@pytest.mark.parametrize("defect", ["missing_dump", "missing_receipt_summary", "missing_private_config",
                                    "checksum", "table_count", "undeclared_extra", "mixed_profile"])
def test_current_manifest_rejects_incomplete_or_mismatched_content(tmp_path, defect):
    current = tmp_path / "current"
    manifest = write_current_backup(current)
    if defect.startswith("missing_"):
        name = {"missing_dump": "agent-database.dump", "missing_receipt_summary": "agent-database-summary.json",
                "missing_private_config": "private-configuration.tar"}[defect]
        manifest["sha256"].pop(name)
        (current / name).unlink()
    elif defect == "checksum":
        (current / "agent-database.dump").write_bytes(b"truncated synthetic file")
    elif defect == "table_count":
        manifest["agent_database"]["table_count"] = 12
    elif defect == "undeclared_extra":
        (current / "unlisted-report.json").write_text("{}", encoding="utf-8")
    elif defect == "mixed_profile":
        manifest["schema"] = "Java/Flyway-v2"
    (current / "manifest.json").write_bytes(canonical_json(manifest))
    with pytest.raises(ValueError):
        assets.validate_manifest(current)
    # Mixed legacy profile is invalid for today's manifest validator. Require
    # retention to reach the same fail-closed decision when new profile files
    # are present rather than claim an incomplete/incorrect backup is valid.
    report = retention.inspect(tmp_path)
    assert report["deleted"] == 0 and len(report["backups"]) == 1
    assert not report["backups"][0]["valid"]


@pytest.mark.parametrize("outcome", ["exact", "existing_database", "dump_failed", "changed_sequence", "changed_table"])
def test_restore_mock_only_exact_fresh_clone_passes(tmp_path, monkeypatch, outcome):
    current = tmp_path / "current"
    manifest = write_current_backup(current)
    events = []
    target = "synthetic-isolated-postgres"

    def sql(container, database, query, user):
        assert (container, database, user) == (target, "postgres", OWNER)
        events.append("verify-empty-target")
        return "1" if outcome == "existing_database" else "0"

    def docker(*arguments):
        assert arguments == ("exec", target, "createdb", "-U", OWNER, "-T", "template0", "trip_agent")
        events.append("create-isolated-db")

    def run(command, **kwargs):
        assert command[:5] == ["docker", "exec", "-i", target, "pg_restore"]
        assert "--no-owner" in command and "--no-acl" in command and "--single-transaction" in command
        assert kwargs["stdin"].read() == b"synthetic Agent dump"
        events.append("import")
        return SimpleNamespace(returncode=1 if outcome == "dump_failed" else 0)

    def observe(container, user, identity):
        assert (container, user, identity) == (target, OWNER, DATASET)
        events.append("verify-all-bytes")
        actual = summary()
        if outcome == "changed_sequence":
            actual["sequence"]["is_called"] = False
        elif outcome == "changed_table":
            actual["fingerprints"]["index_chunk"]["sha256"] = digest("different synthetic vector bytes")
        return actual

    monkeypatch.setattr(assets, "sql", sql)
    monkeypatch.setattr(agent, "docker", docker)
    monkeypatch.setattr(agent.subprocess, "run", run)
    monkeypatch.setattr(agent, "observe", observe)
    if outcome == "exact":
        report = agent.restore_data(current, manifest, target, OWNER)
        assert report["all_binary_table_fingerprints_verified"] is True
        assert report["table_count"] == 13 and report["rows_verified"] == sum(range(13))
        assert report["daily_data_changed"] is False
        assert report["role_grants_and_agent_startup_pending"] is True
    else:
        with pytest.raises(ValueError):
            agent.restore_data(current, manifest, target, OWNER)
    expected = ["verify-empty-target"]
    if outcome != "existing_database":
        expected.extend(["create-isolated-db", "import"])
        if outcome != "dump_failed":
            expected.append("verify-all-bytes")
    assert events == expected


def test_restore_refuses_incomplete_input_before_target_operation(tmp_path):
    current = tmp_path / "current"
    manifest = write_current_backup(current)
    (current / "agent-database.dump").write_bytes(b"changed synthetic bytes")
    with pytest.raises(ValueError, match="differ"):
        agent.restore_data(current, manifest, "synthetic-isolated-postgres", OWNER)


@pytest.mark.parametrize("defect", [
    "missing_binding", "missing_receipt", "changed_receipt",
    "rehashed_wrong_java_summary", "rehashed_wrong_agent_mutation",
    "rehashed_wrong_dataset", "claims_atomic", "not_quiescent",
    "inconsistent_watermarks", "noncanonical", "legacy_relabels_joint",
])
def test_joint_manifest_and_retention_require_exact_common_point(tmp_path, defect):
    current = tmp_path / "current"
    manifest = write_current_backup(current)
    assert assets.validate_manifest(current) == manifest
    receipt_path = current / joint.FILENAME
    point = json.loads(receipt_path.read_bytes())
    if defect == "missing_binding":
        manifest.pop("joint_recovery")
    elif defect == "missing_receipt":
        receipt_path.unlink()
        manifest["sha256"].pop(joint.FILENAME)
    elif defect == "changed_receipt":
        receipt_path.write_bytes(b"different synthetic receipt")
    elif defect == "legacy_relabels_joint":
        manifest["schema"] = "Java/Flyway-v2"
        # Isolate the joint-profile misuse, independent of the existing Agent
        # profile validation. A genuine old v2 backup remains valid.
        manifest.pop("agent_database")
    else:
        if defect == "rehashed_wrong_java_summary":
            point["java_summary_sha256"] = digest("different synthetic Java summary")
        elif defect == "rehashed_wrong_agent_mutation":
            point["agent_mutation_revision"] += 1
        elif defect == "rehashed_wrong_dataset":
            point["java_authority"]["dataset_sha256"] = digest("different synthetic dataset")
        elif defect == "claims_atomic":
            point["cross_database_atomic"] = True
        elif defect == "not_quiescent":
            point["requires_all_writers_quiescent"] = False
        elif defect == "inconsistent_watermarks":
            point["java_authority"]["history_delete_high_water"] = point["java_authority"]["history_job_high_water"] + 1
        raw = (json.dumps(point, indent=2).encode() if defect == "noncanonical"
               else canonical_json(point) + b"\n")
        receipt_path.write_bytes(raw)
        # Ensure the semantic gate, rather than merely a bad outer checksum,
        # rejects malformed or incompatible synthetic point documents.
        manifest["sha256"][joint.FILENAME] = sha(raw)
        manifest["joint_recovery"]["sha256"] = sha(raw)
    (current / "manifest.json").write_bytes(canonical_json(manifest))
    with pytest.raises(ValueError):
        assets.validate_manifest(current)
    report = retention.inspect(tmp_path)
    assert report["deleted"] == 0 and len(report["backups"]) == 1
    assert not report["backups"][0]["valid"]
