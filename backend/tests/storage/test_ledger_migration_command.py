"""Actual synthetic standalone SQLite reads and fake PG transaction contracts."""
from contextlib import closing, redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.storage.ledger import LedgerConflict
from test_ledger_contracts import FakeDatabase, Rows

_SPEC = spec_from_file_location("_legacy_ledger_command_fixture",
    Path(__file__).resolve().parents[2] / "scripts" / "migrate_agent_ledgers.py")
command = module_from_spec(_SPEC)
sys.modules[_SPEC.name] = command
_SPEC.loader.exec_module(command)

LIMITS = {"text": 12, "vision": 1, "embedding": 40, "amap": 120}
BUDGET_SQL = "CREATE TABLE calls(kind TEXT PRIMARY KEY, used INTEGER NOT NULL CHECK(used>=0))"
EVAL_SQL = """CREATE TABLE eval_rate_card (
  id INTEGER PRIMARY KEY CHECK (id = 1), sha256 TEXT NOT NULL, as_of TEXT NOT NULL);
CREATE TABLE eval_requests (
  request_id TEXT PRIMARY KEY, phase TEXT NOT NULL, case_id TEXT NOT NULL,
  attempt TEXT NOT NULL, operation TEXT NOT NULL, kind TEXT NOT NULL,
  model_requested TEXT, model_returned TEXT, java_request_key TEXT, provider_request_id TEXT,
  status TEXT NOT NULL DEFAULT 'outcome_unknown', http_status INTEGER,
  reserved_nano INTEGER NOT NULL, estimated_nano INTEGER,
  input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER,
  cache_write_tokens INTEGER, reasoning_tokens INTEGER,
  ttft_seconds REAL, elapsed_seconds REAL, reserved_at_unix REAL NOT NULL)"""


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")


class TargetDouble(FakeDatabase):
    """Synthetic SQL repository double; this is not an actual PG transaction."""
    def __init__(self):
        super().__init__()
        self.dataset = {"dataset_id": "fixture-dataset", "enrollment_state": "legacy_pending"}
        self.dataset_locked = False
        self.on_eval_insert = None

    def execute(self, sql, values=()):
        if sql.startswith("SELECT dataset_id,enrollment_state"):
            self.events.append((sql, values))
            assert sql.endswith("FOR UPDATE")
            self.dataset_locked = True
            return Rows([self.dataset.copy()])
        if sql.startswith("SELECT campaign_id FROM agent_storage.budget_campaign"):
            self.events.append((sql, values))
            assert self.dataset_locked
            return Rows([{"campaign_id": key} for key in sorted(self.budgets)])
        if sql.startswith("SELECT campaign_id FROM agent_storage.eval_campaign"):
            self.events.append((sql, values))
            assert self.dataset_locked
            return Rows([{"campaign_id": key} for key in sorted(self.campaigns)])
        if sql.startswith("INSERT INTO agent_storage.eval_request") and self.on_eval_insert:
            self.on_eval_insert()
        return super().execute(sql, values)


class MigrationCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="trip-synthetic-ledgers-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.budget = self.root / "budget.sqlite"
        self.eval = self.root / "evaluation.sqlite"
        self.card = self.root / "rates.json"
        self.plan_path = self.root / "migration-plan.json"
        write_json(self.card, {"as_of": "2026-12-10", "models": {
            "fixture-text": {"input": 2, "output": 10, "cached_input": 0.1, "cache_write": 2.5},
            "fixture-embedding": {"input": 0.13, "output": 0, "cached_input": 0.13, "cache_write": 0.13},
        }})
        with closing(sqlite3.connect(self.budget)) as connection, connection:
            connection.execute(BUDGET_SQL)
            connection.executemany("INSERT INTO calls VALUES(?,?)", (("text", 7), ("amap", 2)))
        with closing(sqlite3.connect(self.eval)) as connection, connection:
            connection.executescript(EVAL_SQL)
            connection.execute("INSERT INTO eval_rate_card VALUES(1,?,?)", (digest(self.card), "2026-12-10"))
            for ordinal, identity, kind, model, phase, reserved in (
                (3, "synthetic-unknown", "text", "fixture-text", "diagnostics", 14_000_000),
                (8, "synthetic-completed", "text", "fixture-text", "paired", 14_000_000),
                (21, "synthetic-map", "amap", None, "live", 0),
                (25, "synthetic-embedding", "embedding", "fixture-embedding", "live", 10_000),
            ):
                connection.execute("""INSERT INTO eval_requests
                    (rowid,request_id,phase,case_id,attempt,operation,kind,model_requested,
                     java_request_key,reserved_nano,reserved_at_unix) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (ordinal, identity, phase, "fixture-case", "1", "fixture-operation", kind,
                     model, None if kind == "amap" else "synthetic-java", reserved, 1234.5))
            connection.execute("""UPDATE eval_requests SET status='completed',http_status=200,
                provider_request_id='synthetic-provider',model_returned='fixture-text',
                input_tokens=100,output_tokens=20,cached_input_tokens=40,reasoning_tokens=11,
                estimated_nano=324000,ttft_seconds=0.25,elapsed_seconds=1.5 WHERE rowid=8""")
            connection.execute("UPDATE eval_requests SET status='map_error',elapsed_seconds=0.5 WHERE rowid=21")
            connection.execute("""UPDATE eval_requests SET status='completed',http_status=200,
                model_returned='fixture-embedding',input_tokens=10,output_tokens=0,
                estimated_nano=1300,elapsed_seconds=0.5 WHERE rowid=25""")
        self.plan = {
            "format": 1, "dataset_id": "fixture-dataset",
            "budget": {"present": True, "path": self.budget.name, "sha256": digest(self.budget),
                       "campaign_id": "fixture-budget", "limits": LIMITS.copy()},
            "evaluation": {"present": True, "path": self.eval.name, "sha256": digest(self.eval),
                           "campaign_id": "fixture-eval", "rate_card_path": self.card.name,
                           "rate_card_sha256": digest(self.card)},
        }

    def snapshot(self):
        write_json(self.plan_path, self.plan)
        return command.snapshot_from_plan(self.root, self.plan_path, digest(self.plan_path))

    def mutate(self, source, sql, args=()):
        with closing(sqlite3.connect(source)) as connection, connection:
            connection.execute(sql, args)
        self.plan["budget" if source == self.budget else "evaluation"]["sha256"] = digest(source)

    def test_actual_source_sqlite_exact_readback_and_idempotent_both_ledgers(self):
        before = {path.name: (digest(path), path.stat().st_mtime_ns) for path in (self.budget, self.eval, self.card)}
        snapshot = self.snapshot()
        db = TargetDouble()
        first = command.migrate(db, snapshot)
        self.assertTrue(first["inserted"])
        self.assertTrue(first["all_target_records_exact"])
        self.assertTrue(first["dataset_remains_legacy_pending"])
        self.assertEqual(first["manifest"]["budget"]["original_rows"], 2)
        self.assertEqual(first["target_budget"]["counter_count"], 4)
        self.assertEqual(first["target_budget"]["counts_sha256"],
                         first["manifest"]["budget"]["normalized_counts_sha256"])
        self.assertEqual(first["target_evaluation"]["record_count"], 4)
        self.assertEqual(first["target_evaluation"]["records_sha256"],
                         first["manifest"]["evaluation"]["records_sha256"])
        self.assertEqual([record.ordinal for record in snapshot.records], [3, 8, 21, 25])
        self.assertEqual([record.outcome.status for record in snapshot.records],
                         ["outcome_unknown", "completed", "map_error", "completed"])
        self.assertEqual(first["manifest"]["evaluation"]["reserved_nano"], 28_010_000)
        self.assertEqual(first["manifest"]["evaluation"]["known_estimates"], 2)
        self.assertEqual(first["manifest"]["evaluation"]["estimated_nano_known"], 325300)
        self.assertEqual(sum(event == ("commit",) for event in db.events), 1)
        db.events.clear()
        retry = command.migrate(db, self.snapshot())
        self.assertFalse(retry["inserted"])
        self.assertTrue(retry["exact_existing_retry"])
        self.assertEqual(retry["manifest_sha256"], first["manifest_sha256"])
        self.assertFalse(any(event[0].startswith(("INSERT", "UPDATE", "DELETE")) for event in db.events))
        self.assertEqual(db.dataset["enrollment_state"], "legacy_pending")
        self.assertEqual(before, {path.name: (digest(path), path.stat().st_mtime_ns)
                                 for path in (self.budget, self.eval, self.card)})
        self.assertEqual({item.name for item in self.root.iterdir()},
                         {self.budget.name, self.eval.name, self.card.name, self.plan_path.name})

    def test_absence_is_explicit_and_no_empty_campaigns_are_created(self):
        self.plan["budget"] = {"present": False, "path": "no-budget.sqlite"}
        self.plan["evaluation"] = {"present": False, "path": "no-eval.sqlite"}
        result = command.migrate(TargetDouble(), self.snapshot())
        self.assertFalse(result["inserted"])
        self.assertIsNone(result["manifest"]["budget"]["source_sha256"])
        self.assertIsNone(result["target_budget"])
        self.assertIsNone(result["target_evaluation"])
        self.assertNotIn("campaign_id", result["manifest"]["evaluation"])
        (self.root / "no-budget.sqlite").write_bytes(b"synthetic unexpected")
        with self.assertRaisesRegex(ValueError, "absent"):
            self.snapshot()

    def test_one_present_one_absent_is_valid(self):
        self.plan["evaluation"] = {"present": False, "path": "no-eval.sqlite"}
        db = TargetDouble()
        result = command.migrate(db, self.snapshot())
        self.assertTrue(result["inserted"])
        self.assertEqual(set(db.budgets), {"fixture-budget"})
        self.assertEqual(db.campaigns, {})
        self.assertTrue(command.migrate(db, self.snapshot())["exact_existing_retry"])

    def test_dataset_pending_guard_and_unexpected_target(self):
        snapshot = self.snapshot()
        for changed in ({"dataset_id": "different", "enrollment_state": "legacy_pending"},
                        {"dataset_id": snapshot.dataset_id, "enrollment_state": "fresh_ready"},
                        {"dataset_id": snapshot.dataset_id, "enrollment_state": "legacy_verified"}):
            db = TargetDouble()
            db.dataset = changed
            with self.assertRaises(LedgerConflict):
                command.migrate(db, snapshot)
            self.assertEqual(db.budgets, {})
        db = TargetDouble()
        db.budgets["unexpected"] = {"limits": LIMITS}
        with self.assertRaises(LedgerConflict):
            command.migrate(db, snapshot)
        self.assertEqual(set(db.budgets), {"unexpected"})

    def test_partial_or_consumed_target_is_never_reset(self):
        snapshot = self.snapshot()
        db = TargetDouble()
        db.budgets["fixture-budget"] = {"limits": LIMITS}
        with self.assertRaises(LedgerConflict):
            command.migrate(db, snapshot)
        db = TargetDouble()
        command.migrate(db, snapshot)
        db.counters[("fixture-budget", "text")]["used"] += 1
        with self.assertRaises(LedgerConflict):
            command.migrate(db, snapshot)
        self.assertEqual(db.counters[("fixture-budget", "text")]["used"], 8)
        db.counters[("fixture-budget", "text")]["used"] -= 1
        db.requests[("fixture-eval", "synthetic-unknown")]["reserved_nano"] += 1
        with self.assertRaises(LedgerConflict):
            command.migrate(db, snapshot)

    def test_eval_insert_failure_rolls_back_both(self):
        snapshot = self.snapshot()
        db = TargetDouble()
        db.fail_statement = "INSERT INTO agent_storage.eval_request"
        with self.assertRaises(RuntimeError):
            command.migrate(db, snapshot)
        self.assertEqual((db.budgets, db.counters, db.campaigns, db.requests), ({}, {}, {}, {}))
        self.assertEqual(db.events[-1], ("rollback",))

    def test_commit_acknowledgement_unknown_then_exact_retry(self):
        snapshot = self.snapshot()
        db = TargetDouble()
        db.commit_error = True
        with self.assertRaises(RuntimeError):
            command.migrate(db, snapshot)
        db.commit_error = False
        result = command.migrate(db, snapshot)
        self.assertTrue(result["exact_existing_retry"])
        self.assertEqual(len(db.requests), 4)
        self.assertEqual(db.counters[("fixture-budget", "text")]["used"], 7)

    def test_source_change_during_target_transaction_rolls_back(self):
        snapshot = self.snapshot()
        db = TargetDouble()
        # Use an explicit timestamp difference to avoid FS granularity.
        import os
        first = self.budget.stat().st_mtime_ns
        db.on_eval_insert = lambda: os.utime(self.budget, ns=(first, first + 2_000_000_000))
        with self.assertRaisesRegex(ValueError, "identity"):
            command.migrate(db, snapshot)
        self.assertEqual((db.budgets, db.counters, db.campaigns, db.requests), ({}, {}, {}, {}))

    def test_sidecar_and_wal_header_rejected_without_opening_or_writing(self):
        sidecar = Path(str(self.eval) + "-wal")
        sidecar.write_bytes(b"synthetic sidecar")
        before = digest(self.eval)
        with self.assertRaisesRegex(ValueError, "sidecar"):
            self.snapshot()
        self.assertEqual(digest(self.eval), before)
        sidecar.unlink()
        with closing(sqlite3.connect(self.eval)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.plan["evaluation"]["sha256"] = digest(self.eval)
        with self.assertRaisesRegex(ValueError, "non-WAL"):
            self.snapshot()

    def test_wrong_source_hash_duplicate_plan_and_path_traversal(self):
        self.plan["budget"]["sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "bytes"):
            self.snapshot()
        self.plan["budget"]["sha256"] = digest(self.budget)
        self.plan["budget"]["path"] = "../outside.sqlite"
        with self.assertRaisesRegex(ValueError, "inventory name"):
            self.snapshot()
        self.plan_path.write_text('{"format":1,"format":1}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            command.snapshot_from_plan(self.root, self.plan_path, digest(self.plan_path))

    def test_linked_copy_rejected_and_source_not_written(self):
        import os
        linked = self.root / "linked-budget.sqlite"
        os.link(self.budget, linked)
        original = digest(self.budget)
        self.plan["budget"]["path"] = linked.name
        with self.assertRaisesRegex(ValueError, "independent regular"):
            self.snapshot()
        self.assertEqual(digest(linked), original)

    def test_present_empty_budget_has_an_explicit_campaign(self):
        self.mutate(self.budget, "DELETE FROM calls")
        self.plan["evaluation"] = {"present": False, "path": "absent.sqlite"}
        db = TargetDouble()
        result = command.migrate(db, self.snapshot())
        self.assertTrue(result["inserted"])
        self.assertEqual(result["manifest"]["budget"]["original_rows"], 0)
        self.assertEqual(result["target_budget"]["counter_count"], 4)
        self.assertTrue(all(row["used"] == 0 for row in db.counters.values()))

    def test_budget_unknown_and_over_limit_refused(self):
        self.mutate(self.budget, "UPDATE calls SET used=13 WHERE kind='text'")
        with self.assertRaisesRegex(ValueError, "out-of-limit"):
            self.snapshot()
        self.mutate(self.budget, "UPDATE calls SET used=7,kind='unexpected' WHERE kind='text'")
        with self.assertRaisesRegex(ValueError, "counter"):
            self.snapshot()

    def test_extra_fields_and_unexpected_schema_rejected(self):
        self.mutate(self.budget, "ALTER TABLE calls ADD COLUMN extra TEXT")
        with self.assertRaisesRegex(ValueError, "fields"):
            self.snapshot()

    def test_wrong_rate_date_estimate_and_unknown_status_metadata(self):
        self.mutate(self.eval, "UPDATE eval_rate_card SET as_of='2026-12-11'")
        with self.assertRaisesRegex(ValueError, "rate-card"):
            self.snapshot()
        self.mutate(self.eval, "UPDATE eval_rate_card SET as_of='2026-12-10'")
        self.mutate(self.eval, "UPDATE eval_requests SET estimated_nano=1 WHERE rowid=8")
        with self.assertRaisesRegex(ValueError, "observed cost"):
            self.snapshot()
        self.mutate(self.eval, "UPDATE eval_requests SET estimated_nano=324000 WHERE rowid=8")
        self.mutate(self.eval, "UPDATE eval_requests SET http_status=200 WHERE rowid=3")
        with self.assertRaisesRegex(ValueError, "unknown outcome"):
            self.snapshot()

    def test_in_memory_projection_mutation_and_unexpected_ordinal_rejected(self):
        snapshot = self.snapshot()
        snapshot.budget_rows["text"] = 0
        db = TargetDouble()
        with self.assertRaisesRegex(LedgerConflict, "snapshot changed"):
            command.migrate(db, snapshot)
        self.assertEqual(db.budgets, {})
        self.mutate(self.eval, "UPDATE eval_requests SET rowid=-1 WHERE rowid=3")
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_cli_exact_target_and_safe_small_receipt_no_raw_rows(self):
        self.snapshot()
        db = TargetDouble()
        output, errors = io.StringIO(), io.StringIO()
        args = ["--source-root", str(self.root), "--plan", str(self.plan_path),
                "--plan-sha256", digest(self.plan_path), "--dsn-file", str(self.root / "never-opened-fixture.dsn"),
                "--dataset-id", "fixture-dataset", "--database", "trip_agent_test_nonce",
                "--role", "trip_agent_migrator_test_nonce", "--host", "postgres", "--port", "5432"]
        with patch.object(command, "PostgresDatabase", return_value=db) as factory, redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(command.main(args), 0)
            self.assertEqual(factory.call_args.args[0].purpose, "migration")
        report = json.loads(output.getvalue())
        self.assertTrue(report["no_activation"])
        self.assertNotIn("synthetic-unknown", output.getvalue())
        self.assertNotIn(str(self.root), output.getvalue())
        output = io.StringIO()
        changed = args.copy()
        changed[changed.index("--dataset-id")+1] = "different"
        with patch.object(command, "PostgresDatabase") as factory, redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(command.main(changed), 1)
            factory.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn(str(self.root), errors.getvalue())


if __name__ == "__main__":
    unittest.main()


def test_legacy_fixed_limits_cannot_be_expanded_or_relaxed():
    import pytest
    from scripts.migrate_agent_ledgers import _limits
    from app.services.call_budget import LIMITS as EXPECTED
    assert _limits(dict(EXPECTED))==EXPECTED
    for altered in ({**EXPECTED,"text":EXPECTED["text"]+1},{**EXPECTED,"amap":EXPECTED["amap"]-1}):
        with pytest.raises(Exception,match="verified historical policy"):
            _limits(altered)
