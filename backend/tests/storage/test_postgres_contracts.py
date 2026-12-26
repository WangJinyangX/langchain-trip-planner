"""Dependency-free contracts for the PostgreSQL persistence boundary.

These tests inspect calls and transaction effects, not actual PostgreSQL behavior.
"""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from app.storage.database import DatabaseSettings, PostgresDatabase, StorageUnavailable, schema_sha256, validate_conninfo
from app.storage.postgres_index import (
    IndexStateError, PostgresIndexRepository, StaleGeneration, _distance, _metadata_from_row,
)
from app.storage.contracts import DistanceMetric, canonical_json


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "dsn"
        self.settings = DatabaseSettings(self.file, "synthetic-dataset", "isolated-pg", 5432,
                                         "trip_agent_test", "trip_agent_runtime_test")
        self.parameters = {"host": "isolated-pg", "port": "5432", "dbname": "trip_agent_test",
                           "user": "trip_agent_runtime_test", "password": "synthetic-only"}

    def test_dsn_file_is_explicit_and_single_line(self):
        with self.assertRaises(StorageUnavailable):
            self.settings.read_dsn()
        self.file.write_text("synthetic conninfo", encoding="utf-8")
        self.assertEqual(self.settings.read_dsn(), "synthetic conninfo")
        self.file.write_text("first\nsecond", encoding="utf-8")
        with self.assertRaises(StorageUnavailable):
            self.settings.read_dsn()

    def test_exact_target_and_no_ambient_options(self):
        validate_conninfo(self.settings, self.parameters)
        for changed in ({"host": "different"}, {"port": "5433"}, {"dbname": "business"},
                        {"user": "admin"}, {"password": ""}, {"service": "other"},
                        {"options": "synthetic"}, {"hostaddr": "127.0.0.1"}):
            with self.subTest(changed=tuple(changed)):
                with self.assertRaises(StorageUnavailable):
                    validate_conninfo(self.settings, {**self.parameters, **changed})

    def test_no_plaintext_env_dsn_or_business_role(self):
        with self.assertRaises(StorageUnavailable):
            DatabaseSettings.from_env({"AGENT_DB_DSN": "synthetic"})
        with self.assertRaises(ValueError):
            DatabaseSettings(self.file, "id", "isolated-pg", 5432, "business", "trip_agent_runtime")
        with self.assertRaises(ValueError):
            DatabaseSettings(self.file, "id", "isolated-pg", 5432, "trip_agent", "admin")


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.file=Path.cwd()/"synthetic-not-opened.dsn"
        self.runtime=DatabaseSettings(self.file,"synthetic","isolated",5432,"trip_agent_test","trip_agent_runtime_test")
        self.migration=DatabaseSettings(self.file,"synthetic","isolated",5432,"trip_agent_test","trip_agent_migrator_test",purpose="migration")

    def connection(self,settings,state,*,wrong_schema=False,receipt=None):
        connection=Mock()
        identity={"database_name":settings.database,"role_name":settings.role,"server_version":170012,"vector_version":"1.0.0"}
        marker={"dataset_id":settings.dataset_id,"schema_version":1,"enrollment_state":state,
                "source_manifest_sha256":"a"*64 if state=="legacy_verified" else None}
        result1=Mock();result1.fetchone.return_value=identity
        result2=Mock();result2.fetchone.return_value=marker
        result3=Mock();result3.fetchone.return_value={"source_sha256":"b"*64 if wrong_schema else schema_sha256()}
        result4=Mock();result4.fetchall.return_value=receipt or []
        connection.execute.side_effect=[result1,result2,result3,result4]
        return connection

    def test_runtime_rejects_legacy_pending_but_explicit_migration_can_read(self):
        with self.assertRaises(StorageUnavailable):
            PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"legacy_pending"))
        PostgresDatabase(self.migration)._assert_identity(self.connection(self.migration,"legacy_pending"))
        with self.assertRaises(ValueError):
            DatabaseSettings(self.file,"synthetic","isolated",5432,"trip_agent_test","trip_agent_migrator_test")

    def test_exact_schema_and_explicit_enrollment_required(self):
        PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"fresh_ready"))
        with self.assertRaises(StorageUnavailable):
            PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"fresh_ready",wrong_schema=True))
        with self.assertRaises(StorageUnavailable):
            PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"legacy_verified"))
        from hashlib import sha256
        def wrapped(record):
            content=canonical_json(record)
            return {"import_id":"legacy-synthetic","receipt_sha256":sha256(content).hexdigest(),
                    "receipt_canonical":content,"source_manifest_sha256":"a"*64}
        # A self-hashed arbitrary object cannot serve as a current migration receipt.
        with self.assertRaises(StorageUnavailable):
            PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"legacy_verified",
                receipt=[wrapped({"synthetic":True})]))
        value={"format":1,"purpose":"trip-agent-legacy-storage-final-reconciliation-v1",
            "dataset_id":"synthetic","import_id":"legacy-synthetic","source_manifest_sha256":"a"*64,
            "source_bundle_sha256":"b"*64,"source_tree_sha256":"c"*64,"ledger_plan_sha256":"d"*64,
            "ledger_manifest_sha256":"e"*64,"schema_sha256":schema_sha256(),"postgres":"17.12",
            "pgvector":"1.0.0","mutation_revision":1,"java_revision":"1","java_fingerprint":"f"*64,
            "authority_versions_sha256":"2"*64,"index":{"manifest_sha256":"a"*64,"collections":2,
              "rows":0,"scoped_history":0,"commands":0,"erasure_marks":0,
              "exact_pg_binary_and_typed_scopes":True,"ordered_and_unordered_manifests":True},
            "ledgers":{"manifest_sha256":"e"*64,"budget_counter_count":0,"budget_counts_sha256":None,
              "evaluation_record_count":0,"evaluation_records_sha256":None,"exact_source_counts_rates_and_ordered_usage":True},
            "independent_review_required":True,"source_only_read":True,"no_model_requests":True}
        receipt=wrapped(value)
        PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"legacy_verified",receipt=[receipt]))
        for invalid in ({**value,"import_id":"different"},{**value,"dataset_id":"different"},
                        {**value,"source_manifest_sha256":"9"*64},{**value,"no_model_requests":False},
                        {**value,"ledgers":{**value["ledgers"],"budget_counter_count":4}}):
            with self.subTest(invalid=set(invalid)),self.assertRaises(StorageUnavailable):
                PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"legacy_verified",
                    receipt=[wrapped(invalid)]))
        with self.assertRaises(StorageUnavailable):
            PostgresDatabase(self.runtime)._assert_identity(self.connection(self.runtime,"legacy_verified",receipt=[
                {**receipt,"receipt_canonical":b"other"}]))

class StoredRepresentationTests(unittest.TestCase):
    def test_canonical_numeric_types_and_negative_zero(self):
        original = {"a": 1, "b": 1.0, "c": -0.0}
        result = _metadata_from_row({"metadata_canonical": canonical_json(original)})
        self.assertIs(type(result["a"]), int)
        self.assertIs(type(result["b"]), float)
        self.assertEqual(canonical_json(result), canonical_json(original))
        with self.assertRaises(IndexStateError):
            _metadata_from_row({"metadata_canonical": b'{"b": 1, "a": 2}'})

    def test_distance_conversions_and_invalid_values(self):
        self.assertEqual(_distance(DistanceMetric.L2, 3), 9)
        self.assertEqual(_distance(DistanceMetric.COSINE, 0.25), 0.25)
        self.assertEqual(_distance(DistanceMetric.INNER_PRODUCT, -0.5), 0.5)
        for metric, value in ((DistanceMetric.L2, -1), (DistanceMetric.COSINE, float("nan")),
                              (DistanceMetric.INNER_PRODUCT, float("inf"))):
            with self.subTest(metric=metric):
                with self.assertRaises(IndexStateError):
                    _distance(metric, value)


class TransactionBoundaryTests(unittest.TestCase):
    def test_dataset_lock_must_exist(self):
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = None
        with self.assertRaises(IndexStateError):
            PostgresIndexRepository._lock_dataset(connection)
        self.assertIn("FOR UPDATE", connection.execute.call_args.args[0])

    def test_dataset_bump_must_update_exact_marker(self):
        connection = Mock()
        connection.execute.return_value.rowcount = 0
        with self.assertRaises(IndexStateError):
            PostgresIndexRepository._bump_dataset(connection)

    def test_completed_or_older_commands_do_not_apply(self):
        from app.storage.contracts import IndexCommand
        command = Mock(spec=IndexCommand)
        command.identity = "synthetic-command"
        command.version = 7
        connection = Mock()
        for row in (None, {"version": 8, "complete": False}, {"version": 7, "complete": True}):
            connection.execute.return_value.fetchone.return_value = row
            self.assertFalse(PostgresIndexRepository._pending_command(connection, command))
        connection.execute.return_value.fetchone.return_value = {"version": 7, "complete": False}
        self.assertTrue(PostgresIndexRepository._pending_command(connection, command))
        self.assertIn("FOR UPDATE", connection.execute.call_args.args[0])

    def test_acknowledgement_requires_exact_pending_version(self):
        command = Mock(identity="synthetic-command", version=7)
        connection = Mock()
        connection.execute.return_value.rowcount = 0
        with self.assertRaises(IndexStateError):
            PostgresIndexRepository._finish_command(connection, command)
        sql, params = connection.execute.call_args.args
        self.assertIn("NOT complete", sql)
        self.assertEqual(params, (command.identity, command.version))


if __name__ == "__main__":
    unittest.main()

def test_locked_pgvector_adapter_accepts_repository_fp32_tuple_without_losing_bits():
    """Real pinned driver codec, no PostgreSQL connection or mocked Vector."""
    import importlib.metadata
    import struct
    import pytest
    psycopg=pytest.importorskip("psycopg")
    pgvector=pytest.importorskip("pgvector")
    assert importlib.metadata.version("psycopg")=="3.3.10"
    assert psycopg.pq.__impl__=="python"
    assert importlib.metadata.version("pgvector")=="0.5.1"
    from app.storage.database import PostgresDatabase
    subnormal=struct.unpack("<f",bytes.fromhex("01000000"))[0]
    values=(1.,-0.,subnormal,0.,-subnormal)+(0.,)*3067
    # No DSN is present or read. Use the identical adapter invoked by
    # actual pgvector inserts and nearest-neighbor predicates.
    codec=PostgresDatabase(None).vector(values)
    assert isinstance(codec,pgvector.Vector)
    expected=struct.pack(">HH",3072,0)+struct.pack(">3072f",*values)
    assert codec.to_binary()==expected
    assert expected[8:24]==bytes.fromhex("80000000000000010000000080000001")
