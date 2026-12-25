"""Import exact frozen legacy acceptance/evaluation accounting copies.

Run only during explicit legacy enrollment against the dedicated migration
role. This command does not create a dataset, activate it, open live source
storage, checkpoint a WAL, or send provider requests. The operator must
first obtain independently verified, quiescent standalone SQLite backups.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evals.provider_usage import _estimate, _rate_card
from app.storage.database import DatabaseSettings, PostgresDatabase
from app.storage.ledger import (
    CALL_KINDS, LIVE_LIMITS, TEXT_LIMITS,
    EvaluationAttempt, EvaluationOutcome, EvaluationRecord,
    LedgerConflict, PostgresBudgetLedger, PostgresEvaluationLedger,
)

_SHA = re.compile(r"[0-9a-f]{64}")
_BUDGET_FIELDS = (("kind", "TEXT"), ("used", "INTEGER"))
_RATE_FIELDS = (("id", "INTEGER"), ("sha256", "TEXT"), ("as_of", "TEXT"))
_EVAL_FIELDS = (
    ("request_id", "TEXT"), ("phase", "TEXT"), ("case_id", "TEXT"), ("attempt", "TEXT"),
    ("operation", "TEXT"), ("kind", "TEXT"), ("model_requested", "TEXT"),
    ("model_returned", "TEXT"), ("java_request_key", "TEXT"), ("provider_request_id", "TEXT"),
    ("status", "TEXT"), ("http_status", "INTEGER"), ("reserved_nano", "INTEGER"),
    ("estimated_nano", "INTEGER"), ("input_tokens", "INTEGER"), ("output_tokens", "INTEGER"),
    ("cached_input_tokens", "INTEGER"), ("cache_write_tokens", "INTEGER"), ("reasoning_tokens", "INTEGER"),
    ("ttft_seconds", "REAL"), ("elapsed_seconds", "REAL"), ("reserved_at_unix", "REAL"),
)
_MAX_REQUESTS = sum(TEXT_LIMITS.values()) + sum(LIVE_LIMITS.values())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _check_sha(value):
    _require(isinstance(value, str) and _SHA.fullmatch(value), "Expected a fixed SHA-256")
    return value


def _text(value):
    _require(isinstance(value, str) and bool(value.strip()) and chr(0) not in value,
             "Explicit migration identity is required")
    value.encode("utf-8")
    return value


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _strict_json(raw):
    def pairs(entries):
        result = {}
        for key, value in entries:
            _require(key not in result, "Duplicate plan field")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("Invalid plan number")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid_constant)


def _ordinary(path, *, absent=False):
    """No symlink, reparse point or multiply-linked regular source."""
    _require(path.is_absolute(), "Explicit absolute frozen source path required")
    for item in (path, *path.parents):
        if not os.path.lexists(item):
            _require(absent, "Frozen source path is missing")
            continue
        info = item.lstat()
        _require(not stat.S_ISLNK(info.st_mode) and
                 not (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)),
                 "Frozen source paths cannot be links or reparse points")
        if item != path:
            _require(stat.S_ISDIR(info.st_mode), "Expected ordinary source directory ancestry")
    if absent:
        _require(not os.path.lexists(path), "Declared absent ledger actually exists")
    else:
        info = path.stat()
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Expected an independent regular frozen file")
    return path


def _root(path):
    _require(path.is_absolute() and path.is_dir(), "An explicit frozen copy directory is required")
    for item in (path, *path.parents):
        info = item.lstat()
        _require(stat.S_ISDIR(info.st_mode) and not
                 (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)),
                 "Frozen directory cannot be a link or reparse point")
    return path.resolve(strict=True)


def _relative(root, name):
    _require(isinstance(name, str) and "\\" not in name and ":" not in name and chr(0) not in name,
             "Expected ordinary relative frozen source name")
    parts = name.split("/")
    _require(all(part and part not in {".", ".."} and not part.endswith((".", " ")) for part in parts),
             "Invalid frozen source inventory name")
    rel = PurePosixPath(name)
    _require(not rel.is_absolute(), "Source inventory must be relative")
    return root.joinpath(*rel.parts)


def _file_identity(path, expected):
    _ordinary(path)
    before = path.stat()
    digest = sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
                 (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns),
                 "Frozen source identity changed on opening")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) and
             digest.hexdigest() == _check_sha(expected), "Frozen source bytes or identity differ")
    return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)


def _no_sidecars(path):
    for suffix in ("-wal", "-shm", "-journal"):
        _require(not os.path.lexists(Path(str(path) + suffix)),
                 "Standalone SQLite backup required; unverified sidecar present")


@dataclass(frozen=True)
class FileProof:
    path: Path
    expected_sha256: str | None
    original_identity: tuple | None
    sqlite: bool

    @classmethod
    def capture(cls, path, expected, *, sqlite=False):
        if sqlite:
            _no_sidecars(path)
        if expected is None:
            _ordinary(path, absent=True)
            return cls(path, None, None, sqlite)
        identity = _file_identity(path, expected)
        if sqlite:
            with path.open("rb") as file:
                header = file.read(100)
            # Reject WAL-format headers even if a sidecar was omitted. Require
            # a separately verified standalone backup in rollback-journal mode.
            _require(header[:16] == b"SQLite format 3\0" and header[18:20] == b"\x01\x01",
                     "Standalone non-WAL SQLite backup required")
        return cls(path, expected, identity, sqlite)

    def verify(self):
        if self.sqlite:
            _no_sidecars(self.path)
        if self.expected_sha256 is None:
            _ordinary(self.path, absent=True)
        else:
            _require(_file_identity(self.path, self.expected_sha256) == self.original_identity,
                     "Frozen copy identity changed")


@contextmanager
def _read_sqlite(proof):
    _require(proof.expected_sha256 is not None and proof.sqlite, "Missing SQLite source proof")
    proof.verify()
    # Immutable is permitted only on the separately frozen non-WAL copy;
    # mode=ro and query_only forbid ordinary changes, including schema creation.
    url = proof.path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(url, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        result = connection.execute("PRAGMA integrity_check").fetchall()
        _require(len(result) == 1 and result[0][0] == "ok", "Legacy SQLite integrity check failed")
        yield connection
    proof.verify()


def _tables(connection, expected):
    rows = connection.execute("SELECT type,name,sql FROM sqlite_master").fetchall()
    table_names = {row["name"] for row in rows if row["type"] == "table"}
    _require(table_names == set(expected), "Unexpected legacy table inventory")
    _require(all((row["type"] == "table" and isinstance(row["sql"], str) and
                  row["sql"].lstrip().upper().startswith("CREATE TABLE ")) or
                 (row["type"] == "index" and row["sql"] is None and row["name"].startswith("sqlite_autoindex_"))
                 for row in rows), "Unexpected legacy schema objects")
    for name, columns in expected.items():
        # All identifiers are checked against fixed source table names.
        _require(name in {"calls", "eval_rate_card", "eval_requests"}, "Unknown legacy table")
        actual = connection.execute("PRAGMA table_xinfo(" + name + ")").fetchall()
        _require(tuple((row["name"], row["type"].upper()) for row in actual) == columns and
                 all(row["hidden"] == 0 for row in actual), "Legacy table fields differ")


def _limits(limits):
    _require(isinstance(limits, dict) and set(limits) == set(CALL_KINDS) and
             all(type(value) is int and 0 <= value <= 2**63-1 for value in limits.values()),
             "An explicit four-category legacy budget limit map is required")
    # The historical acceptance ledger stored counters, not limits. The
    # previously enforced production LIMITS are the evidence for its bounds.
    # An arbitrary migration plan must not increase or relax those bounds.
    from app.services.call_budget import LIMITS as LEGACY_FIXED_LIMITS
    _require(limits == LEGACY_FIXED_LIMITS, "Legacy limits differ from the verified historical policy")
    return {kind: limits[kind] for kind in CALL_KINDS}


def _budget(proof, limits):
    with _read_sqlite(proof) as connection:
        _tables(connection, {"calls": _BUDGET_FIELDS})
        rows = connection.execute("SELECT kind,used FROM calls LIMIT 5").fetchall()
        result = {}
        for row in rows:
            kind, used = row["kind"], row["used"]
            _require(kind in limits and kind not in result and type(used) is int and 0 <= used <= limits[kind],
                     "Unexpected, duplicate, or out-of-limit budget counter")
            result[kind] = used
        _require(len(rows) <= len(CALL_KINDS), "Unexpected budget inventory")
    return result


def _records_digest(records):
    # Explicit IEEE-754 bits, so signed zero and exact REAL values are bound,
    # not merely numerically equal after JSON conversion.
    rows = []
    for row in records:
        values = {**asdict(row.attempt), **asdict(row.outcome), "ordinal": row.ordinal}
        for key in ("reserved_at_unix", "ttft_seconds", "elapsed_seconds"):
            if values[key] is not None:
                values[key] = struct.pack("!d", values[key]).hex()
        rows.append(values)
    return sha256(_canonical(rows)).hexdigest()


def _evaluation(proof, rate_proof):
    rate_proof.verify()
    digest, as_of, models = _rate_card(rate_proof.path)
    _require(digest == rate_proof.expected_sha256, "Original rate card bytes differ")
    rate_proof.verify()
    with _read_sqlite(proof) as connection:
        _tables(connection, {"eval_rate_card": _RATE_FIELDS, "eval_requests": _EVAL_FIELDS})
        cards = connection.execute("SELECT id,sha256,as_of FROM eval_rate_card LIMIT 2").fetchall()
        _require(len(cards) == 1 and dict(cards[0]) == {"id": 1, "sha256": digest, "as_of": as_of},
                 "Legacy campaign rate-card identity or date differs")
        rows = connection.execute("SELECT rowid AS ordinal,* FROM eval_requests ORDER BY rowid LIMIT ?",
                                  (_MAX_REQUESTS + 1,)).fetchall()
        _require(len(rows) <= _MAX_REQUESTS, "Legacy evaluation rows exceed fixed campaign limits")
        records = []
        for row in rows:
            attempt = EvaluationAttempt(**{field: row[field] for field in EvaluationAttempt.__dataclass_fields__})
            outcome = EvaluationOutcome(**{field: row[field] for field in EvaluationOutcome.__dataclass_fields__})
            _require(type(row["reserved_at_unix"]) is float and
                     all(row[key] is None or type(row[key]) is float for key in ("ttft_seconds", "elapsed_seconds")),
                     "Legacy REAL value type differs")
            prices = models.get(attempt.model_requested)
            _require((attempt.kind == "amap" and attempt.model_requested is None and attempt.reserved_nano == 0) or
                     (attempt.kind != "amap" and prices is not None), "Unproven original requested model or map cost")
            if attempt.kind == "embedding":
                _require(prices["output"] == 0, "Original embedding rate differs")
            # Original request bounds were not recorded. Preserve original
            # reserved_nano without inventing a new bound or refund; independently
            # recompute estimate only from observed counters and frozen rates.
            tokens = (outcome.input_tokens, outcome.output_tokens, outcome.cached_input_tokens,
                      outcome.cache_write_tokens, outcome.reasoning_tokens)
            expected_cost = _estimate(tokens, prices, attempt.kind)
            _require(outcome.estimated_nano == expected_cost, "Legacy observed cost differs from frozen rate")
            records.append(EvaluationRecord(row["ordinal"], attempt, outcome))
    records = tuple(records)
    # Exact validation of cap, phase, identity and ordered positive rowids by
    # the same repository contract, before a target transaction opens.
    PostgresEvaluationLedger._validate_records(records)
    return date.fromisoformat(as_of), records


@dataclass(frozen=True)
class LegacyLedgerSnapshot:
    dataset_id: str
    source_root: Path
    plan_sha256: str
    proofs: tuple[FileProof, ...]
    budget_campaign: str | None
    budget_limits: dict | None
    budget_rows: dict | None
    eval_campaign: str | None
    rate_sha256: str | None
    rate_date: date | None
    records: tuple[EvaluationRecord, ...]
    source_manifest: dict

    def verify_sources(self):
        for proof in self.proofs:
            proof.verify()


def snapshot_from_plan(source_root, plan_path, expected_plan_sha256):
    root = _root(source_root)
    plan = FileProof.capture(plan_path, _check_sha(expected_plan_sha256))
    _require(plan.original_identity[2] <= 65536, "Ledger migration plan is too large")
    raw = plan_path.read_bytes()
    _require(sha256(raw).hexdigest() == plan.expected_sha256, "Migration plan changed")
    plan.verify()
    data = _strict_json(raw)
    _require(isinstance(data, dict) and set(data) == {"format", "dataset_id", "budget", "evaluation"}
             and type(data["format"]) is int and data["format"] == 1, "Unexpected migration plan format")
    dataset_id = _text(data["dataset_id"])
    proofs = [plan]
    source_manifest = {"format": 1, "dataset_id": dataset_id, "plan_sha256": plan.expected_sha256}
    used_sources = {os.path.normcase(str(plan_path.resolve()))}

    def source(spec, key, present_fields):
        _require(isinstance(spec, dict) and type(spec.get("present")) is bool, "Explicit source presence required")
        fields = {"present", "path"} | (present_fields if spec["present"] else set())
        _require(set(spec) == fields, "Unexpected source inventory fields")
        path = _relative(root, spec["path"])
        # Do not resolve through a symlink before ordinary-path verification.
        proof = FileProof.capture(path, _check_sha(spec["sha256"]) if spec["present"] else None, sqlite=True)
        identity = os.path.normcase(str(path.resolve(strict=False)))
        _require(identity not in used_sources, "Source paths must be distinct")
        used_sources.add(identity)
        proofs.append(proof)
        source_manifest[key] = {"present": spec["present"], "source_sha256": proof.expected_sha256,
                                "standalone_no_sidecars": True,
                                "non_wal_header_verified": spec["present"],
                                "source_bytes": proof.original_identity[2] if proof.original_identity else None}
        return proof

    budget, evaluation = data["budget"], data["evaluation"]
    bproof = source(budget, "budget", {"sha256", "campaign_id", "limits"})
    eproof = source(evaluation, "evaluation", {"sha256", "campaign_id", "rate_card_path", "rate_card_sha256"})
    budget_id = budget_limits = budget_rows = None
    eval_id = rate_sha = rate_date = None
    records = ()
    if budget["present"]:
        budget_id, budget_limits = _text(budget["campaign_id"]), _limits(budget["limits"])
        budget_rows = _budget(bproof, budget_limits)
        source_manifest["budget"].update(
            campaign_id=budget_id, limits=budget_limits, original_rows=len(budget_rows),
            counts={kind: budget_rows.get(kind, 0) for kind in CALL_KINDS},
            original_rows_sha256=sha256(_canonical(budget_rows)).hexdigest(),
            normalized_counts_sha256=sha256(_canonical({kind: budget_rows.get(kind, 0) for kind in CALL_KINDS})).hexdigest(),
        )
    if evaluation["present"]:
        eval_id = _text(evaluation["campaign_id"])
        rate_path = _relative(root, evaluation["rate_card_path"])
        rate = FileProof.capture(rate_path, _check_sha(evaluation["rate_card_sha256"]))
        identity = os.path.normcase(str(rate_path.resolve(strict=False)))
        _require(identity not in used_sources, "Rate card must be a distinct frozen file")
        proofs.append(rate)
        rate_sha = rate.expected_sha256
        rate_date, records = _evaluation(eproof, rate)
        states = {}
        for row in records:
            states[row.outcome.status] = states.get(row.outcome.status, 0) + 1
        source_manifest["evaluation"].update(
            campaign_id=eval_id, rate_card_sha256=rate_sha, rate_date=rate_date.isoformat(),
            records=len(records), records_sha256=_records_digest(records), states=states,
            reserved_nano=sum(row.attempt.reserved_nano for row in records),
            estimated_nano_known=sum(row.outcome.estimated_nano or 0 for row in records),
            known_estimates=sum(row.outcome.estimated_nano is not None for row in records),
        )
    snapshot = LegacyLedgerSnapshot(dataset_id, root, plan.expected_sha256, tuple(proofs),
        budget_id, budget_limits, budget_rows, eval_id, rate_sha, rate_date, records, source_manifest)
    snapshot.verify_sources()
    return snapshot


class _BoundTransaction:
    """Use only the caller's one already-open transaction; no nested commits."""
    def __init__(self, database, connection):
        self.database, self.connection = database, connection

    @contextmanager
    def transaction(self, *, read_only=False, timeout_ms=None):
        yield self.connection

    def jsonb(self, value):
        return self.database.jsonb(value)


def migrate(database, snapshot):
    """One transaction for the two ledgers; exact retries are read-only."""
    snapshot.verify_sources()
    # The public dataclass contains ordinary dictionaries. Never trust an
    # externally mutated in-memory projection for database writes: rebuild
    # from precisely the same checked sealed source before applying it.
    prior = snapshot
    snapshot = snapshot_from_plan(prior.source_root, prior.proofs[0].path, prior.plan_sha256)
    if (snapshot.source_manifest != prior.source_manifest or snapshot.budget_rows != prior.budget_rows or
            snapshot.budget_limits != prior.budget_limits or _records_digest(snapshot.records) != _records_digest(prior.records)):
        raise LedgerConflict("Legacy source snapshot changed before transaction")
    with database.transaction() as connection:
        marker = connection.execute(
            "SELECT dataset_id,enrollment_state FROM agent_storage.dataset WHERE singleton FOR UPDATE"
        ).fetchone()
        if not marker or marker["dataset_id"] != snapshot.dataset_id or marker["enrollment_state"] != "legacy_pending":
            raise LedgerConflict("Legacy ledger import requires the exact pending dataset")
        targets = {
            "budget": {row["campaign_id"] for row in connection.execute(
                "SELECT campaign_id FROM agent_storage.budget_campaign ORDER BY campaign_id").fetchall()},
            "evaluation": {row["campaign_id"] for row in connection.execute(
                "SELECT campaign_id FROM agent_storage.eval_campaign ORDER BY campaign_id").fetchall()},
        }
        expected = {"budget": {snapshot.budget_campaign} if snapshot.budget_campaign is not None else set(),
                    "evaluation": {snapshot.eval_campaign} if snapshot.eval_campaign is not None else set()}
        empty = not targets["budget"] and not targets["evaluation"]
        if not empty and targets != expected:
            raise LedgerConflict("Target ledger campaign inventory is unexpected or partial")
        bound = _BoundTransaction(database, connection)
        target_budget = target_eval = None
        if snapshot.budget_campaign is not None:
            ledger = PostgresBudgetLedger(bound, snapshot.budget_campaign, snapshot.budget_limits)
            if empty and not ledger.import_counts(snapshot.budget_rows):
                raise LedgerConflict("Budget target changed before import")
            counts = ledger.counts()
            if counts != {kind: snapshot.budget_rows.get(kind, 0) for kind in CALL_KINDS}:
                raise LedgerConflict("Budget source and target counts differ")
            target_budget = {"counter_count": len(counts), "counts_sha256": sha256(_canonical(counts)).hexdigest()}
        if snapshot.eval_campaign is not None:
            ledger = PostgresEvaluationLedger(bound, snapshot.eval_campaign, snapshot.rate_sha256, snapshot.rate_date)
            if empty and not ledger.insert_legacy(snapshot.records):
                raise LedgerConflict("Evaluation target changed before import")
            records = ledger.records()
            if _records_digest(records) != _records_digest(snapshot.records):
                raise LedgerConflict("Evaluation source and target records differ")
            target_eval = {"record_count": len(records), "records_sha256": _records_digest(records)}
        # Any source identity/absence change before commit rolls the complete
        # ledger transaction back. Existing datasets remain unactivated.
        snapshot.verify_sources()
    manifest = snapshot.source_manifest
    return {
        "manifest": manifest,
        "manifest_sha256": sha256(_canonical(manifest)).hexdigest(),
        "target_budget": target_budget, "target_evaluation": target_eval,
        "all_target_records_exact": True,
        "dataset_remains_legacy_pending": True,
        "inserted": empty and any(expected.values()),
        "exact_existing_retry": not empty,
        "no_activation": True,
        "source_bytes_and_identity_reverified_before_commit": True,
        "single_transaction": True,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--dsn-file", type=Path, required=True)
    for name in ("dataset-id", "database", "role", "host"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        snapshot = snapshot_from_plan(args.source_root, args.plan, args.plan_sha256)
        _require(snapshot.dataset_id == args.dataset_id, "Source and explicitly selected target dataset differ")
        settings = DatabaseSettings(args.dsn_file, args.dataset_id, args.host, args.port, args.database,
                                    args.role, purpose="migration")
        receipt = migrate(PostgresDatabase(settings), snapshot)
        print(json.dumps(receipt, sort_keys=True, ensure_ascii=False))
    except Exception as exc:
        # Never disclose source paths, raw records, SQL/driver errors or DSNs.
        print("Ledger migration stopped: " + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
