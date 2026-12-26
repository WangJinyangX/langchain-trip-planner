"""Synthetic SQLite-to-PG ledger migration on the dedicated import fixture.

No daily ledger, provider, production environment, or database creation is
involved. Reuse the explicit AGENT_DB_IMPORT_TEST_* guard and the reviewed
legacy_pending fixture from test_legacy_import_integration. The index import
may already have run; all four accounting tables must be empty before this
test. The fixture owner retires the isolated DB after acceptance.
"""

from contextlib import closing
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile

import pytest

from app.services.call_budget import LIMITS
from app.storage.database import PostgresDatabase, StorageUnavailable, schema_sha256
from app.storage.ledger import LedgerConflict, PostgresBudgetLedger, PostgresEvaluationLedger
from test_legacy_import_integration import _settings

_SPEC = spec_from_file_location(
    "_trip_ledger_pg_migration_fixture",
    Path(__file__).resolve().parents[2] / "scripts" / "migrate_agent_ledgers.py",
)
command = module_from_spec(_SPEC)
sys.modules[_SPEC.name] = command
_SPEC.loader.exec_module(command)

_BUDGET_ID = "synthetic-pg-budget"
_EVAL_ID = "synthetic-pg-eval"
_BUDGET_COUNTS = {"text": 7, "vision": 0, "embedding": 0, "amap": 2}
_RATE_DATE = "2026-12-10"
_SOURCE_ORDINALS = [3, 8, 21, 25]
_RESERVED_NANO = 28_010_000
_ESTIMATED_NANO_KNOWN = 325_300
_FIELDS = (
    "ordinal", "request_id", "phase", "case_id", "attempt", "operation", "kind",
    "model_requested", "model_returned", "java_request_key", "provider_request_id",
    "status", "http_status", "reserved_nano", "estimated_nano", "input_tokens",
    "output_tokens", "cached_input_tokens", "cache_write_tokens", "reasoning_tokens",
    "ttft_seconds", "elapsed_seconds", "reserved_at_unix",
)
_SELECT_FIELDS = ", ".join(_FIELDS)
_EVAL_SQL = """CREATE TABLE eval_rate_card (
    id INTEGER PRIMARY KEY CHECK (id = 1), sha256 TEXT NOT NULL, as_of TEXT NOT NULL);
CREATE TABLE eval_requests (
    request_id TEXT PRIMARY KEY, phase TEXT NOT NULL, case_id TEXT NOT NULL,
    attempt TEXT NOT NULL, operation TEXT NOT NULL, kind TEXT NOT NULL,
    model_requested TEXT, model_returned TEXT, java_request_key TEXT,
    provider_request_id TEXT, status TEXT NOT NULL DEFAULT 'outcome_unknown',
    http_status INTEGER, reserved_nano INTEGER NOT NULL, estimated_nano INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER,
    cache_write_tokens INTEGER, reasoning_tokens INTEGER, ttft_seconds REAL,
    elapsed_seconds REAL, reserved_at_unix REAL NOT NULL);"""


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")


def _source_identity(root):
    return {
        path.name: (_digest(path), path.stat().st_size, path.stat().st_mtime_ns)
        for path in root.iterdir()
    }


def _exact_row(row):
    # Compare actual SQLite and PostgreSQL values, including finite REAL bits;
    # never assume SQLite preserves a supplied signed zero when storing REAL.
    return tuple(
        struct.pack("!d", row[name]) if type(row[name]) is float else row[name]
        for name in _FIELDS
    )


def _synthetic_source(root, dataset):
    budget = root / "budget.sqlite"
    evaluation = root / "evaluation.sqlite"
    card = root / "rates.json"
    plan = root / "migration-plan.json"
    _write_json(card, {"as_of": _RATE_DATE, "models": {
        "fixture-text": {"input": 2, "output": 10, "cached_input": 0.1, "cache_write": 2.5},
        "fixture-embedding": {"input": 0.13, "output": 0, "cached_input": 0.13,
                              "cache_write": 0.13},
    }})
    with closing(sqlite3.connect(budget)) as conn, conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        conn.execute("CREATE TABLE calls(kind TEXT PRIMARY KEY, used INTEGER NOT NULL CHECK(used>=0))")
        conn.executemany("INSERT INTO calls VALUES(?,?)", (("amap", 2), ("text", 7)))
    with closing(sqlite3.connect(evaluation)) as conn, conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        conn.executescript(_EVAL_SQL)
        conn.execute("INSERT INTO eval_rate_card VALUES(1,?,?)", (_digest(card), _RATE_DATE))
        # Deliberately write rows out of ordinal order. Keep gaps, original
        # reservations and genuine unknown/zero costs distinguishable.
        rows = (
            (25, "synthetic-embedding", "embedding", "fixture-embedding", "live", 10_000),
            (8, "synthetic-completed", "text", "fixture-text", "paired", 14_000_000),
            (3, "synthetic-unknown", "text", "fixture-text", "diagnostics", 14_000_000),
            (21, "synthetic-map", "amap", None, "live", 0),
        )
        for ordinal, identity, kind, model, phase, reserved in rows:
            conn.execute("""INSERT INTO eval_requests
                (rowid,request_id,phase,case_id,attempt,operation,kind,model_requested,
                 java_request_key,reserved_nano,reserved_at_unix) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (ordinal, identity, phase, "synthetic-case", "1", "synthetic-operation", kind,
                 model, None if kind == "amap" else "synthetic-java", reserved, 1234.125))
        conn.execute("""UPDATE eval_requests SET status='completed',http_status=200,
            provider_request_id='synthetic-provider',model_returned='fixture-text',
            input_tokens=100,output_tokens=20,cached_input_tokens=40,reasoning_tokens=11,
            estimated_nano=324000,ttft_seconds=0.25,elapsed_seconds=1.625 WHERE rowid=8""")
        conn.execute("UPDATE eval_requests SET status='map_error',elapsed_seconds=0.5 WHERE rowid=21")
        conn.execute("""UPDATE eval_requests SET status='completed',http_status=200,
            model_returned='fixture-embedding',input_tokens=10,output_tokens=0,
            estimated_nano=1300,elapsed_seconds=0.5 WHERE rowid=25""")
    _write_json(plan, {"format": 1, "dataset_id": dataset,
        "budget": {"present": True, "path": budget.name, "sha256": _digest(budget),
                   "campaign_id": _BUDGET_ID, "limits": LIMITS.copy()},
        "evaluation": {"present": True, "path": evaluation.name, "sha256": _digest(evaluation),
                       "campaign_id": _EVAL_ID, "rate_card_path": card.name,
                       "rate_card_sha256": _digest(card)},
    })
    assert {path.name for path in root.iterdir()} == {
        budget.name, evaluation.name, card.name, plan.name,
    }
    with closing(sqlite3.connect(evaluation.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        expected = tuple(_exact_row(row) for row in conn.execute(
            "SELECT rowid AS ordinal, * FROM eval_requests ORDER BY rowid"
        ))
    snapshot = command.snapshot_from_plan(root, plan, _digest(plan))
    return snapshot, expected


def _assert_source_contract(snapshot, expected):
    assert LIMITS == {"text": 12, "vision": 1, "embedding": 40, "amap": 120}
    assert snapshot.budget_rows == {"amap": 2, "text": 7}
    assert snapshot.budget_limits == LIMITS
    assert [record.ordinal for record in snapshot.records] == _SOURCE_ORDINALS
    assert [row[0] for row in expected] == _SOURCE_ORDINALS
    assert [record.outcome.status for record in snapshot.records] == [
        "outcome_unknown", "completed", "map_error", "completed",
    ]
    assert [record.outcome.estimated_nano for record in snapshot.records] == [
        None, 324_000, None, 1300,
    ]
    unknown = snapshot.records[0]
    assert unknown.attempt.reserved_nano == 14_000_000
    assert unknown.outcome.input_tokens is None and unknown.outcome.elapsed_seconds is None
    assert snapshot.records[2].attempt.reserved_nano == 0
    manifest = snapshot.source_manifest
    assert manifest["evaluation"]["reserved_nano"] == _RESERVED_NANO
    assert manifest["evaluation"]["known_estimates"] == 2
    assert manifest["evaluation"]["estimated_nano_known"] == _ESTIMATED_NANO_KNOWN
    snapshot.verify_sources()


def test_ledger_fixture_actual_standalone_sqlite_contract_without_pg():
    # This test does not open a PostgreSQL connection; it is separately reported.
    with tempfile.TemporaryDirectory(prefix="trip-pg-ledger-synthetic-source-") as location:
        root = Path(location)
        snapshot, expected = _synthetic_source(root, "synthetic-trip-agent-import-test:local")
        identities = _source_identity(root)
        _assert_source_contract(snapshot, expected)
        assert _source_identity(root) == identities


def _target_state(conn):
    return conn.execute("""SELECT mutation_revision,enrollment_state,source_manifest_sha256,
        (SELECT count(*) FROM agent_storage.budget_campaign) AS budgets,
        (SELECT count(*) FROM agent_storage.budget_counter) AS counters,
        (SELECT count(*) FROM agent_storage.eval_campaign) AS evaluations,
        (SELECT count(*) FROM agent_storage.eval_request) AS requests,
        (SELECT count(*) FROM agent_storage.index_generation) AS generations,
        (SELECT count(*) FROM agent_storage.index_chunk) AS chunks,
        (SELECT count(*) FROM agent_storage.legacy_import) AS imports,
        (SELECT count(*) FROM agent_storage.legacy_migration_receipt) AS receipts
        FROM agent_storage.dataset WHERE singleton""").fetchone()


def _read_target(database):
    with database.transaction(read_only=True) as conn:
        state = _target_state(conn)
        rows = conn.execute(
            "SELECT " + _SELECT_FIELDS + ", xmin::text AS txid "
            "FROM agent_storage.eval_request WHERE campaign_id=%s ORDER BY ordinal",
            (_EVAL_ID,),
        ).fetchall()
        counters = conn.execute(
            "SELECT kind, used, call_limit, xmin::text AS txid FROM agent_storage.budget_counter "
            "WHERE campaign_id=%s ORDER BY kind", (_BUDGET_ID,),
        ).fetchall()
        campaigns = conn.execute(
            "SELECT campaign_id,limits,xmin::text AS txid FROM agent_storage.budget_campaign"
        ).fetchall()
        evaluations = conn.execute(
            "SELECT campaign_id,rate_card_sha256,as_of,cost_limit_nano,xmin::text AS txid "
            "FROM agent_storage.eval_campaign"
        ).fetchall()
        return state, rows, counters, campaigns, evaluations


def _assert_runtime_pending(database):
    with pytest.raises(
        StorageUnavailable, match="Legacy Agent storage migration is not independently verified"
    ):
        with database.transaction(read_only=True):
            pytest.fail("A pending legacy fixture must not admit runtime accounting")


class SyntheticSecondLedgerFailure(RuntimeError):
    pass


def test_real_pg_ledger_migration_rolls_back_both_and_retries_without_recharging(monkeypatch):
    configured = _settings(os.environ)
    if configured is None:
        pytest.skip("Explicit disposable synthetic AGENT_DB_IMPORT_TEST_* fixture not supplied")
    migration, runtime, version = configured
    database, runtime_db = PostgresDatabase(migration), PostgresDatabase(runtime)
    with database.transaction(read_only=True) as conn:
        actual = conn.execute("""SELECT current_setting('server_version_num')::integer AS server_version,
            (SELECT extversion FROM pg_catalog.pg_extension WHERE extname='vector') AS vector_version,
            (SELECT source_sha256 FROM agent_storage.schema_migration WHERE version=1) AS migration_sha
        """).fetchone()
        assert actual == {
            "server_version": 170012, "vector_version": version, "migration_sha": schema_sha256(),
        }
        baseline = _target_state(conn)
    assert baseline["enrollment_state"] == "legacy_pending"
    assert baseline["source_manifest_sha256"] is None and baseline["receipts"] == 0
    assert all(baseline[key] == 0 for key in ("budgets", "counters", "evaluations", "requests"))
    _assert_runtime_pending(runtime_db)
    with tempfile.TemporaryDirectory(prefix="trip-pg-ledger-synthetic-source-") as location:
        root = Path(location)
        snapshot, expected = _synthetic_source(root, migration.dataset_id)
        _assert_source_contract(snapshot, expected)
        identities = _source_identity(root)
        insert_legacy = PostgresEvaluationLedger.insert_legacy
        reached = []

        def fail_after_second_ledger(self, records):
            # Execute the real second ledger insert and verification, not a
            # fake repository. The command binds both ledgers to its one outer
            # PostgreSQL transaction. Observe both actual sets before a
            # deterministic synthetic failure, then verify from a new connection.
            assert insert_legacy(self, records) is True
            with self.database.transaction(read_only=True) as conn:
                state = _target_state(conn)
                assert tuple(state[key] for key in ("budgets", "counters", "evaluations", "requests")) == (
                    1, 4, 1, 4,
                )
                rows = conn.execute(
                    "SELECT " + _SELECT_FIELDS + " FROM agent_storage.eval_request ORDER BY ordinal"
                ).fetchall()
                assert tuple(_exact_row(row) for row in rows) == expected
            reached.append(True)
            raise SyntheticSecondLedgerFailure("synthetic failure after both actual ledger writes")

        with monkeypatch.context() as injection:
            injection.setattr(PostgresEvaluationLedger, "insert_legacy", fail_after_second_ledger)
            with pytest.raises(SyntheticSecondLedgerFailure):
                command.migrate(database, snapshot)
        assert reached == [True]
        assert _read_target(database) == (baseline, [], [], [], [])
        assert _source_identity(root) == identities
        _assert_runtime_pending(runtime_db)

        first = command.migrate(database, snapshot)
        assert first["inserted"] and first["single_transaction"] and first["all_target_records_exact"]
        assert first["no_activation"] and first["dataset_remains_legacy_pending"]
        assert first["source_bytes_and_identity_reverified_before_commit"]
        assert first["target_budget"]["counter_count"] == 4
        assert first["target_evaluation"]["record_count"] == 4
        assert first["target_evaluation"]["records_sha256"] == snapshot.source_manifest["evaluation"]["records_sha256"]
        state, rows, counters, campaigns, evaluations = committed = _read_target(database)
        assert state == {**baseline, "budgets": 1, "counters": 4, "evaluations": 1, "requests": 4}
        assert tuple(_exact_row(row) for row in rows) == expected
        assert {row["kind"]: row["used"] for row in counters} == _BUDGET_COUNTS
        assert {row["kind"]: row["call_limit"] for row in counters} == LIMITS
        assert len(campaigns) == len(evaluations) == 1
        assert {key: campaigns[0][key] for key in ("campaign_id", "limits")} == {
            "campaign_id": _BUDGET_ID, "limits": LIMITS,
        }
        assert evaluations[0]["campaign_id"] == _EVAL_ID
        assert evaluations[0]["rate_card_sha256"] == snapshot.rate_sha256
        assert evaluations[0]["as_of"] == snapshot.rate_date
        assert evaluations[0]["cost_limit_nano"] == 5_000_000_000
        assert sum(row["reserved_nano"] for row in rows) == _RESERVED_NANO
        assert sum(row["estimated_nano"] for row in rows if row["estimated_nano"] is not None) == _ESTIMATED_NANO_KNOWN

        retry = command.migrate(database, snapshot)
        assert not retry["inserted"] and retry["exact_existing_retry"]
        assert retry["manifest_sha256"] == first["manifest_sha256"]
        assert retry["target_budget"] == first["target_budget"]
        assert retry["target_evaluation"] == first["target_evaluation"]
        # xmin also verifies exact replay did not rewrite the same rows.
        assert _read_target(database) == committed

        budget = PostgresBudgetLedger(database, _BUDGET_ID, LIMITS)
        evaluation = PostgresEvaluationLedger(database, _EVAL_ID, snapshot.rate_sha256, snapshot.rate_date)
        assert budget.counts() == _BUDGET_COUNTS
        with pytest.raises(LedgerConflict, match="already reserved"):
            evaluation.reserve(snapshot.records[0].attempt)
        report = evaluation.read_usage()
        assert [row["request_id"] for row in report] == [row["request_id"] for row in rows]
        assert report[0]["reserved_usd"] == 0.014 and report[0]["estimated_usd"] is None
        assert report[2]["reserved_usd"] == 0.0 and report[2]["estimated_usd"] is None
        assert _read_target(database) == committed
        _assert_runtime_pending(runtime_db)
        snapshot.verify_sources()
        assert _source_identity(root) == identities
