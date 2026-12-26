"""Transactional Agent-owned acceptance counters and evaluation accounting.

Explicit initialization/import is separate from consumption. These methods
never send provider requests. A transaction error must stop the caller before
send; a committed reservation is never refunded, even after an unknown result.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
import math
import re
import struct
from typing import Any, Iterable, Mapping, Sequence

from .database import StorageUnavailable, TransactionDatabase


CALL_KINDS = ("text", "vision", "embedding", "amap")
TEXT_LIMITS = {"diagnostics": 32, "paired": 52, "live": 12}
LIVE_LIMITS = {"amap": 80, "embedding": 8}
NANO_PER_USD = 1_000_000_000
LIMIT_NANO = 5 * NANO_PER_USD
_MAX_BIGINT = 2**63 - 1
_COMPLETE_STATUSES = frozenset({
    "completed", "response_without_usage", "http_error", "stream_incomplete", "map_error",
})


class LedgerConflict(StorageUnavailable):
    """Missing, changed, or inconsistent durable accounting identity."""


class LedgerExhausted(RuntimeError):
    """The caller must translate this to its existing outbound budget error."""


def _text(value: Any, field: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or (not optional and not value) or chr(0) in value:
        raise ValueError(f"Invalid {field}")
    # PostgreSQL text must round-trip UTF-8. Do not normalize historic values.
    value.encode("utf-8")
    return value


def _count(value: Any, *, optional: bool = False) -> int | None:
    if optional and value is None:
        return None
    if type(value) is not int or not 0 <= value <= _MAX_BIGINT:
        raise ValueError("Expected a nonnegative bigint")
    return value


def _seconds(value: Any, *, optional: bool = False) -> float | None:
    if optional and value is None:
        return None
    if type(value) not in (int, float):
        raise ValueError("Expected finite nonnegative seconds")
    try:
        value = float(value)
    except OverflowError:
        raise ValueError("Expected finite nonnegative seconds") from None
    if not math.isfinite(value) or value < 0:
        raise ValueError("Expected finite nonnegative seconds")
    return value


def _limits(values: Mapping[str, int]) -> dict[str, int]:
    if not isinstance(values, Mapping) or set(values) != set(CALL_KINDS):
        raise ValueError("All four outbound call limits are required")
    return {kind: _count(values[kind]) for kind in CALL_KINDS}


def _initial_counts(values: Mapping[str, int], limits: Mapping[str, int]) -> dict[str, int]:
    if not isinstance(values, Mapping) or set(values) - set(CALL_KINDS):
        raise ValueError("Unknown imported call category")
    counts = {kind: _count(values.get(kind, 0)) for kind in CALL_KINDS}
    if any(counts[kind] > limits[kind] for kind in CALL_KINDS):
        raise LedgerConflict("Imported budget already exceeds the specified limits")
    return counts


class PostgresBudgetLedger:
    """A named opt-in campaign with the original four independent call limits."""

    def __init__(self, database: TransactionDatabase, campaign_id: str, limits: Mapping[str, int]):
        self.database = database
        self.campaign_id = _text(campaign_id, "campaign id")
        self._limits = _limits(limits)

    def _campaign(self, connection, *, lock: bool) -> dict[str, int]:
        sql = "SELECT limits FROM agent_storage.budget_campaign WHERE campaign_id=%s"
        if lock:
            sql += " FOR UPDATE"
        campaign = connection.execute(sql, (self.campaign_id,)).fetchone()
        try:
            if not campaign or _limits(campaign["limits"]) != self._limits:
                raise LedgerConflict("Budget campaign missing or limits differ")
            rows = connection.execute(
                "SELECT kind, used, call_limit FROM agent_storage.budget_counter WHERE campaign_id=%s",
                (self.campaign_id,),
            ).fetchall()
            if len(rows) != len(CALL_KINDS) or {row["kind"] for row in rows} != set(CALL_KINDS):
                raise LedgerConflict("Budget counters missing or unexpected")
            counts = {}
            for row in rows:
                kind, used = row["kind"], _count(row["used"])
                if _count(row["call_limit"]) != self._limits[kind] or used > self._limits[kind]:
                    raise LedgerConflict("Budget counters disagree with the frozen limits")
                counts[kind] = used
            return counts
        except (KeyError, TypeError, ValueError):
            raise LedgerConflict("Budget campaign metadata is invalid") from None

    def _create(self, connection, counts: Mapping[str, int]) -> bool:
        inserted = connection.execute(
            "INSERT INTO agent_storage.budget_campaign(campaign_id, limits) VALUES (%s,%s) "
            "ON CONFLICT(campaign_id) DO NOTHING RETURNING campaign_id",
            (self.campaign_id, self.database.jsonb(self._limits)),
        ).fetchone()
        if inserted:
            for kind in CALL_KINDS:
                connection.execute(
                    "INSERT INTO agent_storage.budget_counter(campaign_id,kind,used,call_limit) VALUES (%s,%s,%s,%s)",
                    (self.campaign_id, kind, counts[kind], self._limits[kind]),
                )
        return bool(inserted)

    def create(self) -> bool:
        """Explicit new campaign, or verify an existing campaign without resetting it."""
        with self.database.transaction() as connection:
            created = self._create(connection, {kind: 0 for kind in CALL_KINDS})
            self._campaign(connection, lock=True)
            return created

    def import_counts(self, rows: Mapping[str, int]) -> bool:
        """Import old counters once; missing old categories meant zero in SQLite.

        Exact retry is harmless. A changed target (including a consumed campaign)
        is never reset to the older snapshot.
        """
        counts = _initial_counts(rows, self._limits)
        with self.database.transaction() as connection:
            created = self._create(connection, counts)
            if self._campaign(connection, lock=True) != counts:
                raise LedgerConflict("Existing budget does not match the imported snapshot")
            return created

    def counts(self) -> dict[str, int]:
        with self.database.transaction(read_only=True) as connection:
            return self._campaign(connection, lock=False)

    def reserve(self, kind: str) -> int:
        """Consume one call before transport. No refund or replay on uncertain commit."""
        if kind not in CALL_KINDS:
            raise ValueError("Unknown outbound call category")
        with self.database.transaction() as connection:
            counts = self._campaign(connection, lock=True)
            if counts[kind] >= self._limits[kind]:
                raise LedgerExhausted("Acceptance call budget exhausted")
            row = connection.execute(
                "UPDATE agent_storage.budget_counter SET used=used+1 "
                "WHERE campaign_id=%s AND kind=%s AND used=%s AND used<call_limit RETURNING used",
                (self.campaign_id, kind, counts[kind]),
            ).fetchone()
            if not row or row["used"] != counts[kind] + 1:
                raise LedgerConflict("Budget counter update disagrees with locked state")
            return row["used"]


def _phase_limit(phase: str, kind: str) -> int:
    if phase not in TEXT_LIMITS or kind not in CALL_KINDS:
        raise ValueError("Unknown evaluation phase or call category")
    return TEXT_LIMITS[phase] if kind == "text" else LIVE_LIMITS.get(kind, 0) if phase == "live" else 0


@dataclass(frozen=True, slots=True)
class EvaluationOutcome:
    status: str
    http_status: int | None = None
    provider_request_id: str | None = None
    model_returned: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    estimated_nano: int | None = None
    ttft_seconds: float | None = None
    elapsed_seconds: float | None = None

    def __post_init__(self):
        if self.status not in _COMPLETE_STATUSES and self.status != "outcome_unknown":
            raise ValueError("Unknown evaluation outcome")
        if self.http_status is not None and (
            type(self.http_status) is not int or not 100 <= self.http_status <= 599
        ):
            raise ValueError("Invalid HTTP status")
        for value in (self.provider_request_id, self.model_returned):
            _text(value, "evaluation response identity", optional=True)
        for value in (
            self.input_tokens, self.output_tokens, self.cached_input_tokens,
            self.cache_write_tokens, self.reasoning_tokens, self.estimated_nano,
        ):
            _count(value, optional=True)
        for field in ("ttft_seconds", "elapsed_seconds"):
            object.__setattr__(self, field, _seconds(getattr(self, field), optional=True))
        if self.status == "outcome_unknown" and any(
            value is not None for name, value in asdict(self).items() if name != "status"
        ):
            raise ValueError("An unknown outcome cannot carry observed completion fields")


@dataclass(frozen=True, slots=True)
class EvaluationAttempt:
    request_id: str
    phase: str
    case_id: str
    attempt: str
    operation: str
    kind: str
    model_requested: str | None
    java_request_key: str | None
    reserved_nano: int
    reserved_at_unix: float

    def __post_init__(self):
        for name in ("request_id", "case_id", "attempt", "operation"):
            _text(getattr(self, name), name)
        _phase_limit(self.phase, self.kind)
        _text(self.model_requested, "requested model", optional=self.kind == "amap")
        _text(self.java_request_key, "Java request identity", optional=True)
        _count(self.reserved_nano)
        object.__setattr__(self, "reserved_at_unix", _seconds(self.reserved_at_unix))


@dataclass(frozen=True, slots=True)
class EvaluationRecord:
    ordinal: int
    attempt: EvaluationAttempt
    outcome: EvaluationOutcome

    def __post_init__(self):
        if _count(self.ordinal) == 0:
            raise ValueError("Evaluation ordinal must be positive")
        if not isinstance(self.attempt, EvaluationAttempt) or not isinstance(self.outcome, EvaluationOutcome):
            raise ValueError("Invalid evaluation record")


# Fixed columns, not user-provided SQL identifiers. Ordinal is explicitly bound
# while the campaign is locked, so imported SQLite rowids retain their ordering.
_ATTEMPT_FIELDS = tuple(EvaluationAttempt.__dataclass_fields__)
_OUTCOME_FIELDS = tuple(EvaluationOutcome.__dataclass_fields__)
_RECORD_FIELDS = ("ordinal",) + _ATTEMPT_FIELDS + _OUTCOME_FIELDS
_SELECT_FIELDS = ", ".join(_RECORD_FIELDS)
_INSERT = (
    "INSERT INTO agent_storage.eval_request(campaign_id, " + _SELECT_FIELDS + ") VALUES ("
    + ", ".join(["%s"] * (len(_RECORD_FIELDS) + 1)) + ")"
)


def _record(row: Mapping[str, Any]) -> EvaluationRecord:
    try:
        return EvaluationRecord(
            row["ordinal"],
            EvaluationAttempt(**{field: row[field] for field in _ATTEMPT_FIELDS}),
            EvaluationOutcome(**{field: row[field] for field in _OUTCOME_FIELDS}),
        )
    except (KeyError, TypeError, ValueError):
        raise LedgerConflict("Invalid evaluation ledger row") from None


def _values(record: EvaluationRecord) -> tuple:
    return (record.ordinal,) + tuple(getattr(record.attempt, field) for field in _ATTEMPT_FIELDS) + tuple(
        getattr(record.outcome, field) for field in _OUTCOME_FIELDS
    )


def _exact_record_values(record: EvaluationRecord) -> tuple:
    # SQLite REAL to PostgreSQL double precision must preserve the actual
    # finite IEEE-754 value, including the sign of zero. Never compare using
    # Python's numerical equality alone during an import readback.
    return tuple(struct.pack("!d", value) if type(value) is float else value for value in _values(record))


class PostgresEvaluationLedger:
    """Persistent fixed-rate opt-in accounting; unknown outcomes still consume budget."""

    def __init__(self, database: TransactionDatabase, campaign_id: str, rate_card_sha256: str, as_of: date):
        self.database = database
        self.campaign_id = _text(campaign_id, "campaign id")
        if not isinstance(rate_card_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", rate_card_sha256):
            raise ValueError("Invalid rate-card identity")
        if type(as_of) is not date:
            raise ValueError("A fixed rate-card date is required")
        self.rate_card_sha256 = rate_card_sha256
        self.as_of = as_of

    def _campaign(self, connection, *, lock: bool) -> None:
        sql = "SELECT rate_card_sha256, as_of, cost_limit_nano FROM agent_storage.eval_campaign WHERE campaign_id=%s"
        if lock:
            sql += " FOR UPDATE"
        row = connection.execute(sql, (self.campaign_id,)).fetchone()
        if not row or row["rate_card_sha256"] != self.rate_card_sha256 or row["as_of"] != self.as_of or (
            type(row["cost_limit_nano"]) is not int or row["cost_limit_nano"] != LIMIT_NANO
        ):
            raise LedgerConflict("Evaluation campaign missing or frozen rate/limit differs")

    def _create(self, connection) -> bool:
        row = connection.execute(
            "INSERT INTO agent_storage.eval_campaign(campaign_id,rate_card_sha256,as_of,cost_limit_nano) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT(campaign_id) DO NOTHING RETURNING campaign_id",
            (self.campaign_id, self.rate_card_sha256, self.as_of, LIMIT_NANO),
        ).fetchone()
        return bool(row)

    def _rows(self, connection) -> tuple[EvaluationRecord, ...]:
        rows = connection.execute(
            "SELECT " + _SELECT_FIELDS + " FROM agent_storage.eval_request WHERE campaign_id=%s ORDER BY ordinal",
            (self.campaign_id,),
        ).fetchall()
        records = tuple(_record(row) for row in rows)
        self._validate_records(records)
        return records

    @staticmethod
    def _validate_records(records: Sequence[EvaluationRecord]) -> None:
        seen_ids, seen_ordinals, counts = set(), set(), {}
        total = 0
        previous = 0
        for row in records:
            if not isinstance(row, EvaluationRecord) or row.ordinal <= previous:
                raise LedgerConflict("Invalid or unordered evaluation ordinals")
            attempt = row.attempt
            if row.ordinal in seen_ordinals or attempt.request_id in seen_ids:
                raise LedgerConflict("Duplicate evaluation identity")
            seen_ordinals.add(row.ordinal)
            seen_ids.add(attempt.request_id)
            previous = row.ordinal
            key = (attempt.phase, attempt.kind)
            counts[key] = counts.get(key, 0) + 1
            total += attempt.reserved_nano
            if counts[key] > _phase_limit(*key) or total > LIMIT_NANO:
                raise LedgerConflict("Evaluation ledger exceeds frozen campaign limits")

    def create(self) -> bool:
        with self.database.transaction() as connection:
            created = self._create(connection)
            self._campaign(connection, lock=True)
            self._rows(connection)
            return created

    def insert_legacy(self, records: Iterable[EvaluationRecord]) -> bool:
        """Explicit all-or-nothing import including original SQLite rowids.

        The same snapshot can be retried only while the target is byte/value
        equivalent. Never append, overwrite, or lower a live campaign.
        """
        supplied = tuple(records)
        if any(not isinstance(record, EvaluationRecord) for record in supplied):
            raise ValueError("Evaluation import records are required")
        candidate = tuple(sorted(supplied, key=lambda record: record.ordinal))
        self._validate_records(candidate)
        with self.database.transaction() as connection:
            created = self._create(connection)
            self._campaign(connection, lock=True)
            if created:
                for row in candidate:
                    connection.execute(_INSERT, (self.campaign_id,) + _values(row))
            actual = self._rows(connection)
            if tuple(map(_exact_record_values, actual)) != tuple(map(_exact_record_values, candidate)):
                raise LedgerConflict("Existing evaluation does not match the imported snapshot")
            return created

    def reserve(self, attempt: EvaluationAttempt) -> EvaluationRecord:
        if not isinstance(attempt, EvaluationAttempt):
            raise ValueError("Evaluation attempt required")
        with self.database.transaction() as connection:
            self._campaign(connection, lock=True)
            rows = self._rows(connection)
            if any(row.attempt.request_id == attempt.request_id for row in rows):
                # A repeated request ID may have been sent already. Never grant another send.
                raise LedgerConflict("Evaluation request identity already reserved")
            used = sum((row.attempt.phase, row.attempt.kind) == (attempt.phase, attempt.kind) for row in rows)
            reserved = sum(row.attempt.reserved_nano for row in rows)
            if used >= _phase_limit(attempt.phase, attempt.kind) or reserved + attempt.reserved_nano > LIMIT_NANO:
                raise LedgerExhausted("Evaluation count or cost budget exhausted")
            ordinal = (rows[-1].ordinal if rows else 0) + 1
            record = EvaluationRecord(ordinal, attempt, EvaluationOutcome("outcome_unknown"))
            connection.execute(_INSERT, (self.campaign_id,) + _values(record))
            return record

    def complete(self, request_id: str, outcome: EvaluationOutcome) -> bool:
        """The first observed completion wins; repeated callbacks do not replace it."""
        _text(request_id, "request id")
        if not isinstance(outcome, EvaluationOutcome) or outcome.status == "outcome_unknown":
            raise ValueError("An observed completion is required")
        with self.database.transaction() as connection:
            self._campaign(connection, lock=True)
            rows = self._rows(connection)
            previous = next((row for row in rows if row.attempt.request_id == request_id), None)
            if previous is None:
                raise LedgerConflict("Evaluation request is not reserved")
            if previous.outcome.status != "outcome_unknown":
                return False
            row = connection.execute(
                "UPDATE agent_storage.eval_request SET " + ", ".join(field + "=%s" for field in _OUTCOME_FIELDS)
                + " WHERE campaign_id=%s AND request_id=%s AND status='outcome_unknown' RETURNING request_id",
                tuple(getattr(outcome, field) for field in _OUTCOME_FIELDS) + (self.campaign_id, request_id),
            ).fetchone()
            if not row or row["request_id"] != request_id:
                raise LedgerConflict("Evaluation completion disagrees with locked state")
            return True

    def records(self) -> tuple[EvaluationRecord, ...]:
        with self.database.transaction(read_only=True) as connection:
            self._campaign(connection, lock=False)
            return self._rows(connection)

    def read_usage(self, *, phase: str | None = None) -> list[dict[str, Any]]:
        """Original public report fields/order; retain exact integer nano amounts internally."""
        if phase is not None and phase not in TEXT_LIMITS:
            raise ValueError("Unknown evaluation phase")
        result = []
        for record in self.records():
            if phase is not None and record.attempt.phase != phase:
                continue
            row = {**asdict(record.attempt), **asdict(record.outcome)}
            row["reserved_usd"] = row.pop("reserved_nano") / NANO_PER_USD
            amount = row.pop("estimated_nano")
            row["estimated_usd"] = None if amount is None else amount / NANO_PER_USD
            result.append(row)
        return result
