"""Pure contract tests; fake transaction ordering is not PostgreSQL concurrency proof."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import date
import unittest

from app.storage.ledger import (
    CALL_KINDS,
    LIMIT_NANO,
    EvaluationAttempt,
    EvaluationOutcome,
    EvaluationRecord,
    LedgerConflict,
    LedgerExhausted,
    PostgresBudgetLedger,
    PostgresEvaluationLedger,
)


class Rows:
    def __init__(self, values=()):
        self.values = list(values)

    def fetchone(self):
        return self.values[0] if self.values else None

    def fetchall(self):
        return self.values


class FakeDatabase:
    """Small transaction fixture for contract/SQL-order assertions only."""

    def __init__(self):
        self.budgets = {}
        self.counters = {}
        self.campaigns = {}
        self.requests = {}
        self.events = []
        self.fail_statement = None
        self.commit_error = False
        self.lock = None

    @staticmethod
    def jsonb(value):
        return deepcopy(value)

    @contextmanager
    def transaction(self, *, read_only=False, timeout_ms=None):
        snapshot = deepcopy((self.budgets, self.counters, self.campaigns, self.requests))
        self.events.append(("begin", read_only))
        self.lock = None
        try:
            yield self
        except Exception:
            self.budgets, self.counters, self.campaigns, self.requests = snapshot
            self.events.append(("rollback",))
            raise
        else:
            self.events.append(("commit",))
            if self.commit_error:
                # Simulate an unknown commit result: the DB did commit.
                raise RuntimeError("synthetic commit acknowledgement failure")
        finally:
            self.lock = None

    def execute(self, sql, values=()):
        self.events.append((sql, values))
        if self.fail_statement and sql.startswith(self.fail_statement):
            raise RuntimeError("synthetic transaction failure")
        campaign = values[0] if values else None
        if sql.startswith("INSERT INTO agent_storage.budget_campaign"):
            if campaign in self.budgets:
                return Rows()
            self.budgets[campaign] = {"limits": deepcopy(values[1])}
            return Rows([{"campaign_id": campaign}])
        if sql.startswith("SELECT limits FROM agent_storage.budget_campaign"):
            if sql.endswith("FOR UPDATE"):
                self.lock = ("budget", campaign)
            row = self.budgets.get(campaign)
            return Rows([deepcopy(row)] if row else [])
        if sql.startswith("INSERT INTO agent_storage.budget_counter"):
            _, kind, used, limit = values
            self.counters[(campaign, kind)] = {"kind": kind, "used": used, "call_limit": limit}
            return Rows()
        if sql.startswith("SELECT kind, used, call_limit FROM agent_storage.budget_counter"):
            return Rows([deepcopy(row) for (cid, _), row in self.counters.items() if cid == campaign])
        if sql.startswith("UPDATE agent_storage.budget_counter"):
            assert self.lock == ("budget", campaign)
            _, kind, expected = values
            row = self.counters[(campaign, kind)]
            if row["used"] != expected or row["used"] >= row["call_limit"]:
                return Rows()
            row["used"] += 1
            return Rows([{"used": row["used"]}])
        if sql.startswith("INSERT INTO agent_storage.eval_campaign"):
            if campaign in self.campaigns:
                return Rows()
            _, digest, as_of, cap = values
            self.campaigns[campaign] = {
                "rate_card_sha256": digest, "as_of": as_of, "cost_limit_nano": cap,
            }
            return Rows([{"campaign_id": campaign}])
        if sql.startswith("SELECT rate_card_sha256, as_of, cost_limit_nano"):
            if sql.endswith("FOR UPDATE"):
                self.lock = ("eval", campaign)
            row = self.campaigns.get(campaign)
            return Rows([deepcopy(row)] if row else [])
        if sql.startswith("SELECT ordinal,"):
            rows = [deepcopy(row) for (cid, _), row in self.requests.items() if cid == campaign]
            return Rows(sorted(rows, key=lambda row: row["ordinal"]))
        if sql.startswith("INSERT INTO agent_storage.eval_request"):
            assert self.lock == ("eval", campaign)
            columns = sql.split("(", 1)[1].split(")", 1)[0].split(", ")
            row = dict(zip(columns, values, strict=True))
            assert self.requests.get((campaign, row["request_id"])) is None
            self.requests[(campaign, row["request_id"])] = row
            return Rows()
        if sql.startswith("UPDATE agent_storage.eval_request"):
            candidate_campaign, request_id = values[-2:]
            assert self.lock == ("eval", candidate_campaign)
            row = self.requests[(candidate_campaign, request_id)]
            if row["status"] != "outcome_unknown":
                return Rows()
            fields = [part.split("=")[0] for part in sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0].split(", ")]
            row.update(dict(zip(fields, values[:-2], strict=True)))
            return Rows([{"request_id": request_id}])
        raise AssertionError("Unexpected SQL contract")


LIMITS = {"text": 2, "vision": 1, "embedding": 3, "amap": 4}
DATE = date(2026, 12, 24)
RATE_SHA = "a" * 64


def attempt(key, *, phase="live", kind="text", reserved=10, number="1"):
    return EvaluationAttempt(
        key, phase, "fixture-case", number, "fixture-operation", kind, None if kind == "amap" else "fixture-model",
        "fixture-java-request", reserved, 1234.5,
    )


class BudgetContractTests(unittest.TestCase):
    def setUp(self):
        self.database = FakeDatabase()
        self.ledger = PostgresBudgetLedger(self.database, "fixture", LIMITS)

    def test_unknown_campaign_never_creates_or_consumes(self):
        with self.assertRaises(LedgerConflict):
            self.ledger.reserve("text")
        self.assertEqual(self.database.budgets, {})
        self.assertEqual(self.database.counters, {})
        self.assertEqual(self.database.events[-1], ("rollback",))

    def test_explicit_create_resume_and_locked_category_limit(self):
        self.assertTrue(self.ledger.create())
        self.assertEqual(self.ledger.reserve("text"), 1)
        self.assertEqual(self.ledger.reserve("amap"), 1)
        self.assertFalse(self.ledger.create())
        self.assertEqual(self.ledger.reserve("text"), 2)
        with self.assertRaises(LedgerExhausted):
            self.ledger.reserve("text")
        self.assertEqual(self.ledger.counts(), {"text": 2, "vision": 0, "embedding": 0, "amap": 1})
        lock_position = next(i for i, event in enumerate(self.database.events) if "FOR UPDATE" in event[0])
        update_position = next(i for i, event in enumerate(self.database.events) if event[0].startswith("UPDATE"))
        self.assertLess(lock_position, update_position)

    def test_frozen_limits_and_missing_counter_refuse_without_reset(self):
        self.ledger.create()
        self.ledger.reserve("vision")
        with self.assertRaises(LedgerConflict):
            PostgresBudgetLedger(self.database, "fixture", {**LIMITS, "vision": 3}).create()
        self.assertEqual(self.ledger.counts()["vision"], 1)
        del self.database.counters[("fixture", "embedding")]
        with self.assertRaises(LedgerConflict):
            self.ledger.reserve("amap")
        self.assertEqual(self.database.counters[("fixture", "amap")]["used"], 0)

    def test_import_is_exact_and_missing_old_categories_mean_zero(self):
        self.assertTrue(self.ledger.import_counts({"text": 1, "amap": 2}))
        self.assertFalse(self.ledger.import_counts({"text": 1, "amap": 2}))
        self.assertEqual(set(self.ledger.counts()), set(CALL_KINDS))
        self.ledger.reserve("text")
        with self.assertRaises(LedgerConflict):
            self.ledger.import_counts({"text": 1, "amap": 2})
        self.assertEqual(self.ledger.counts()["text"], 2)

    def test_invalid_import_and_failed_transaction_do_not_create_campaign(self):
        for counts in ({"text": 3}, {"text": True}, {"unexpected": 1}):
            with self.assertRaises((LedgerConflict, ValueError)):
                self.ledger.import_counts(counts)
        self.database.fail_statement = "INSERT INTO agent_storage.budget_counter"
        with self.assertRaises(RuntimeError):
            self.ledger.create()
        self.assertEqual(self.database.budgets, {})
        self.assertEqual(self.database.counters, {})

    def test_unknown_commit_outcome_is_not_refunded(self):
        self.ledger.create()
        self.database.commit_error = True
        with self.assertRaises(RuntimeError):
            self.ledger.reserve("text")
        self.database.commit_error = False
        self.assertEqual(self.ledger.counts()["text"], 1)


class EvaluationContractTests(unittest.TestCase):
    def setUp(self):
        self.database = FakeDatabase()
        self.ledger = PostgresEvaluationLedger(self.database, "fixture", RATE_SHA, DATE)

    def test_unknown_campaign_and_wrong_rate_refuse(self):
        with self.assertRaises(LedgerConflict):
            self.ledger.reserve(attempt("a"))
        self.assertTrue(self.ledger.create())
        for digest, when in (("b" * 64, DATE), (RATE_SHA, date(2026, 12, 25))):
            with self.assertRaises(LedgerConflict):
                PostgresEvaluationLedger(self.database, "fixture", digest, when).create()
        self.assertEqual(self.ledger.records(), ())

    def test_reservation_precedes_unknown_outcome_duplicate_refused(self):
        self.ledger.create()
        row = self.ledger.reserve(attempt("a"))
        self.assertEqual(row.ordinal, 1)
        self.assertEqual(row.outcome.status, "outcome_unknown")
        self.assertEqual(self.database.events[-1], ("commit",))
        self.assertFalse(self.ledger.create())
        with self.assertRaises(LedgerConflict):
            self.ledger.reserve(attempt("a"))
        self.assertEqual(self.ledger.records(), (row,))
        self.assertIsNone(self.ledger.read_usage()[0]["estimated_usd"])

    def test_phase_kind_and_total_cost_caps_keep_unknown_reserved(self):
        self.ledger.create()
        with self.assertRaises(LedgerExhausted):
            self.ledger.reserve(attempt("wrong", phase="paired", kind="embedding"))
        first = self.ledger.reserve(attempt("big", reserved=LIMIT_NANO))
        with self.assertRaises(LedgerExhausted):
            self.ledger.reserve(attempt("over", reserved=1))
        self.assertEqual(self.ledger.records(), (first,))

    def test_original_live_text_count_applies_even_for_zero_nano(self):
        self.ledger.create()
        for i in range(12):
            self.ledger.reserve(attempt(str(i), reserved=0))
        with self.assertRaises(LedgerExhausted):
            self.ledger.reserve(attempt("thirteenth", reserved=0))
        self.assertEqual(len(self.ledger.records()), 12)

    def test_completion_first_wins_preserves_tokens_and_nano(self):
        self.ledger.create()
        self.ledger.reserve(attempt("a", reserved=500))
        complete = EvaluationOutcome(
            "completed", 200, "fixture-response", "fixture-model", 7, 3, 2, None, 1, 250, 0.0, 1.25,
        )
        self.assertTrue(self.ledger.complete("a", complete))
        self.assertFalse(self.ledger.complete("a", EvaluationOutcome("http_error", 503)))
        row = self.ledger.records()[0]
        self.assertEqual(row.outcome, complete)
        self.assertEqual(row.attempt.reserved_nano, 500)
        report = self.ledger.read_usage()[0]
        self.assertEqual(report["reserved_usd"], 500 / 1_000_000_000)
        self.assertEqual(report["estimated_usd"], 250 / 1_000_000_000)
        self.assertNotIn("ordinal", report)
        self.assertEqual(self.ledger.read_usage(phase="paired"), [])

    def test_import_preserves_rowid_gaps_and_pending_outcome(self):
        older = EvaluationRecord(3, attempt("old", number="2"), EvaluationOutcome("completed", 200))
        unknown = EvaluationRecord(7, attempt("pending", kind="amap"), EvaluationOutcome("outcome_unknown"))
        self.assertTrue(self.ledger.insert_legacy((unknown, older)))
        self.assertFalse(self.ledger.insert_legacy((older, unknown)))
        self.assertEqual(self.ledger.records(), (older, unknown))
        new = self.ledger.reserve(attempt("new"))
        self.assertEqual(new.ordinal, 8)
        with self.assertRaises(LedgerConflict):
            self.ledger.insert_legacy((older, unknown))
        self.assertEqual(self.ledger.records(), (older, unknown, new))

    def test_import_exact_signed_zero_and_empty_observed_fields(self):
        row = EvaluationRecord(
            3, attempt("old"), EvaluationOutcome(
                "completed", 200, provider_request_id="", model_returned="", ttft_seconds=-0.0,
            ),
        )
        self.assertTrue(self.ledger.insert_legacy((row,)))
        self.assertFalse(self.ledger.insert_legacy((row,)))
        different = replace(row, outcome=replace(row.outcome, ttft_seconds=0.0))
        with self.assertRaises(LedgerConflict):
            self.ledger.insert_legacy((different,))
        self.assertEqual(self.ledger.read_usage()[0]["provider_request_id"], "")

    def test_distinct_campaigns_do_not_share_limits_or_ordinals(self):
        self.ledger.create()
        other = PostgresEvaluationLedger(self.database, "other-fixture", RATE_SHA, DATE)
        other.create()
        self.ledger.reserve(attempt("same", reserved=LIMIT_NANO))
        self.assertEqual(other.reserve(attempt("same", reserved=LIMIT_NANO)).ordinal, 1)
        self.assertEqual(len(self.ledger.records()), 1)
        self.assertEqual(len(other.records()), 1)

    def test_bad_import_duplicate_ordinal_or_request_and_excess_rejected(self):
        row = EvaluationRecord(1, attempt("same"), EvaluationOutcome("outcome_unknown"))
        for records in (
            (row, replace(row, attempt=attempt("other"))),
            (row, replace(row, ordinal=2)),
            (replace(row, attempt=attempt("large", reserved=LIMIT_NANO+1)),),
        ):
            with self.assertRaises(LedgerConflict):
                self.ledger.insert_legacy(records)
        self.assertEqual(self.database.campaigns, {})

    def test_failed_or_uncertain_reservation_and_completion_never_reset(self):
        self.ledger.create()
        self.database.fail_statement = "INSERT INTO agent_storage.eval_request"
        with self.assertRaises(RuntimeError):
            self.ledger.reserve(attempt("fail"))
        self.database.fail_statement = None
        self.assertEqual(self.ledger.records(), ())
        self.database.commit_error = True
        with self.assertRaises(RuntimeError):
            self.ledger.reserve(attempt("unknown"))
        self.database.commit_error = False
        self.assertEqual(self.ledger.records()[0].outcome.status, "outcome_unknown")
        with self.assertRaises(LedgerConflict):
            self.ledger.reserve(attempt("unknown"))
        self.database.fail_statement = "UPDATE agent_storage.eval_request"
        with self.assertRaises(RuntimeError):
            self.ledger.complete("unknown", EvaluationOutcome("map_error"))
        self.database.fail_statement = None
        self.assertEqual(self.ledger.records()[0].outcome.status, "outcome_unknown")
        with self.assertRaises(LedgerConflict):
            self.ledger.complete("missing", EvaluationOutcome("map_error"))

    def test_outcome_unknown_cannot_invent_usage(self):
        with self.assertRaises(ValueError):
            EvaluationOutcome("outcome_unknown", input_tokens=1)
        with self.assertRaises(ValueError):
            EvaluationOutcome("completed", estimated_nano=-1)
        with self.assertRaises(ValueError):
            EvaluationOutcome("completed", elapsed_seconds=float("nan"))


if __name__ == "__main__":
    unittest.main()
