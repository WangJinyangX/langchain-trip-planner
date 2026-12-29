"""Persistent, opt-in provider accounting for one approved evaluation campaign."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_CEILING
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from ..storage.database import DatabaseSettings, PostgresDatabase, StorageUnavailable
from ..storage.ledger import (
    EvaluationAttempt, EvaluationOutcome, LedgerExhausted, PostgresEvaluationLedger,
    TEXT_LIMITS, LIVE_LIMITS, NANO_PER_USD,
)


_PRICE_FIELDS = ("input", "output", "cached_input", "cache_write")
_scope = ContextVar("eval_provider_case", default=None)


def campaign_id() -> str | None:
    if os.environ.get("TRIP_EVAL_USAGE_LEDGER"):
        raise StorageUnavailable(
            "TRIP_EVAL_USAGE_LEDGER is retired; explicitly migrate the old ledger read-only "
            "and configure TRIP_EVAL_USAGE_CAMPAIGN"
        )
    value = os.environ.get("TRIP_EVAL_USAGE_CAMPAIGN")
    if value and not value.strip():
        raise StorageUnavailable("An explicit evaluation campaign identity is required")
    return value or None


def enabled() -> bool:
    return campaign_id() is not None


@contextmanager
def case_usage(case_id: str, *, phase: str, attempt: str, operation: str = ""):
    if phase not in TEXT_LIMITS or not case_id or not str(attempt):
        raise ValueError("Invalid evaluation phase, case or attempt")
    token = _scope.set((phase, case_id, str(attempt), operation))
    try:
        yield
    finally:
        _scope.reset(token)


def _config_path(name: str) -> Path:
    path = Path(os.environ.get(name, ""))
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    return path


def _rate_card(path: Path):
    raw = path.read_bytes()
    data = json.loads(raw, parse_float=Decimal)
    if not isinstance(data, dict) or set(data) != {"as_of", "models"}:
        raise ValueError("Expected a dated evaluation rate card")
    date.fromisoformat(data["as_of"])
    models = data["models"]
    if not isinstance(models, dict) or not models:
        raise ValueError("Evaluation rate card has no models")
    for name, prices in models.items():
        if not name or not isinstance(prices, dict) or set(prices) != set(_PRICE_FIELDS):
            raise ValueError("Expected input, output, cached_input and cache_write rates")
        if any(type(value) not in {int, Decimal} or not Decimal(value).is_finite() or value < 0
               for value in prices.values()) or prices["input"] == 0:
            raise ValueError("Evaluation rates must be finite, nonnegative and have positive input price")
    return hashlib.sha256(raw).hexdigest(), data["as_of"], models


def _configured_meter():
    identity = campaign_id()
    if identity is None:
        raise StorageUnavailable("TRIP_EVAL_USAGE_CAMPAIGN must identify an existing campaign")
    rate_hash, as_of, models = _rate_card(_config_path("TRIP_EVAL_RATE_CARD"))
    ledger = PostgresEvaluationLedger(
        PostgresDatabase(DatabaseSettings.from_env()), identity, rate_hash, date.fromisoformat(as_of)
    )
    return ledger, models


def configured_ledger() -> PostgresEvaluationLedger:
    return _configured_meter()[0]


def _nano_cost(token_rates):
    # USD/1M to nano USD per token. Round each request upward before summing.
    return int(sum((Decimal(tokens) * rate * 1000 for tokens, rate in token_rates), Decimal(0))
               .to_integral_value(rounding=ROUND_CEILING))


def _request_scope(operation):
    scope = _scope.get()
    if scope is not None:
        phase, case_id, attempt, scoped_operation = scope
        return phase, case_id, attempt, scoped_operation or operation
    if os.environ.get("TRIP_EVAL_USAGE_PHASE") != "live":
        raise ValueError("An evaluation case scope is required for provider sends")
    from ..services.durable_execution import outbound_execution_var, outbound_operation_var
    identity = outbound_execution_var.get() or outbound_operation_var.get() or "live"
    return "live", str(identity), "1", operation


@dataclass(frozen=True)
class Reservation:
    ledger: PostgresEvaluationLedger
    identity: str
    started: float
    prices: dict | None
    kind: str


def reserve(kind, *, model, input_bound, output_bound, operation, java_request_key=None):
    if not enabled():
        return None
    from ..services.call_budget import CallBudgetExceeded
    phase, case_id, attempt, operation = _request_scope(operation)
    if kind == "text":
        limit = TEXT_LIMITS[phase]
    else:
        limit = LIVE_LIMITS.get(kind, 0) if phase == "live" else 0
    if not limit:
        raise CallBudgetExceeded(f"Evaluation phase {phase} excludes {kind} sends")
    ledger, models = _configured_meter()
    prices = models.get(model)
    if kind != "amap" and (prices is None or input_bound is None or output_bound is None):
        raise CallBudgetExceeded("No bounded request and frozen price for this evaluation model")
    if kind == "text" and input_bound > 272_000:
        raise CallBudgetExceeded("Evaluation exceeds the frozen short-context price tier")
    if kind == "embedding" and prices["output"] != 0:
        raise CallBudgetExceeded("Embedding model rates must have zero output price")
    reserved_nano = 0 if prices is None else _nano_cost((
        (input_bound, max(prices[field] for field in ("input", "cached_input", "cache_write"))),
        (output_bound, prices["output"]),
    ))
    identity = str(uuid4())
    attempt_record = EvaluationAttempt(
        identity, phase, case_id, attempt, operation, kind, model, java_request_key,
        reserved_nano, time.time(),
    )
    try:
        ledger.reserve(attempt_record)
    except LedgerExhausted:
        raise CallBudgetExceeded(f"Evaluation {phase} {kind} count or cost budget exhausted") from None
    return Reservation(ledger, identity, time.perf_counter(), prices, kind)


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _tokens(usage, kind):
    usage = usage if isinstance(usage, dict) else {}
    input_total = _count(usage.get("prompt_tokens", usage.get("input_tokens")))
    output_total = _count(usage.get("completion_tokens", usage.get("output_tokens", 0 if kind == "embedding" else None)))
    input_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    output_details = usage.get("completion_tokens_details") or usage.get("output_tokens_details")
    input_details = input_details if isinstance(input_details, dict) else {}
    output_details = output_details if isinstance(output_details, dict) else {}
    return (input_total, output_total, _count(input_details.get("cached_tokens")),
            _count(input_details.get("cache_write_tokens", input_details.get("cache_creation_input_tokens"))),
            _count(output_details.get("reasoning_tokens")))


def _estimate(tokens, prices, kind):
    input_total, output_total, cached, cache_write, _ = tokens
    if prices is None or input_total is None or output_total is None:
        return None
    if cached is None and kind == "text" and prices["cached_input"] != prices["input"]:
        return None
    if (cached or 0) + (cache_write or 0) > input_total:
        return None
    return _nano_cost(((input_total - (cached or 0) - (cache_write or 0), prices["input"]),
                       (cached or 0, prices["cached_input"]), (cache_write or 0, prices["cache_write"]),
                       (output_total, prices["output"])))


def complete(reservation, *, status, http_status=None, provider_request_id=None, model=None, usage=None, ttft=None):
    if reservation is None:
        return
    tokens = _tokens(usage, reservation.kind)
    reservation.ledger.complete(reservation.identity, EvaluationOutcome(
        status=status, http_status=http_status, provider_request_id=provider_request_id,
        model_returned=model, input_tokens=tokens[0], output_tokens=tokens[1],
        cached_input_tokens=tokens[2], cache_write_tokens=tokens[3], reasoning_tokens=tokens[4],
        estimated_nano=_estimate(tokens, reservation.prices, reservation.kind),
        ttft_seconds=ttft, elapsed_seconds=time.perf_counter() - reservation.started,
    ))


def read_usage(campaign: str, *, phase: str | None = None):
    ledger = configured_ledger()
    if campaign != ledger.campaign_id:
        raise StorageUnavailable("Evaluation report campaign differs from configured campaign")
    return ledger.read_usage(phase=phase)


def summarize_usage(rows):
    # A cancellation or transport failure can leave a reservation without a response.
    counts = dict.fromkeys(("text", "embedding", "amap"), 0)
    responses = counts.copy()
    for row in rows:
        kind = row["kind"]
        counts[kind] += 1
        if row.get("http_status") is not None or row.get("status") == "completed":
            responses[kind] += 1
    models = [row for row in rows if row["kind"] in {"text", "embedding"}]
    known = [row for row in models if row["estimated_usd"] is not None]
    with_tokens = [row for row in models if row["input_tokens"] is not None and row["output_tokens"] is not None]
    return {
        "reservation_counts": counts,
        "response_counts": responses,
        "unconfirmed_counts": {kind: counts[kind] - responses[kind] for kind in counts},
        "reserved_usd": round(sum(row["reserved_usd"] for row in models), 9),
        "known_estimated_usd": round(sum(row["estimated_usd"] for row in known), 9),
        "model_reservations": len(models), "usage_known": len(with_tokens), "cost_known": len(known),
        "input_tokens_known_total": sum(row["input_tokens"] for row in with_tokens),
        "output_tokens_known_total": sum(row["output_tokens"] for row in with_tokens),
    }
