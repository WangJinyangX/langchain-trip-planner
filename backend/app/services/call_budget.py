"""Optional durable acceptance budget. Reserve before sending; never refund failures.

This ledger contains only counters, not business data or credentials. A crashed
pre-send reservation may overcount, which is safer than exceeding the limit.
"""
import os
import json
import logging
import time
from asyncio import CancelledError
from contextlib import contextmanager
from .execution import remaining
from ..core.exceptions import BizException
from ..storage.database import DatabaseSettings, PostgresDatabase, StorageUnavailable
from ..storage.ledger import LedgerExhausted, PostgresBudgetLedger

LIMITS = {"text": 12, "vision": 1, "embedding": 40, "amap": 120}


class OutboundRejected(BizException, RuntimeError):
    """A local or business policy refused the call before provider dispatch."""


class CallBudgetExceeded(OutboundRejected):
    def __init__(self, detail: str, *, code: str = "OUTBOUND_BUDGET_EXHAUSTED"):
        super().__init__(detail, status_code=429, code=code)


def campaign_id() -> str | None:
    if os.environ.get("ACCEPTANCE_BUDGET_FILE"):
        raise StorageUnavailable(
            "ACCEPTANCE_BUDGET_FILE is retired; explicitly migrate the old ledger read-only "
            "and configure ACCEPTANCE_BUDGET_CAMPAIGN"
        )
    value = os.environ.get("ACCEPTANCE_BUDGET_CAMPAIGN")
    if value and not value.strip():
        raise StorageUnavailable("An explicit acceptance campaign identity is required")
    return value or None


def configured_ledger() -> PostgresBudgetLedger:
    identity = campaign_id()
    if identity is None:
        raise StorageUnavailable("ACCEPTANCE_BUDGET_CAMPAIGN must identify an existing campaign")
    return PostgresBudgetLedger(PostgresDatabase(DatabaseSettings.from_env()), identity, LIMITS)


def reserve(kind: str, *, reserved_tokens: int | None = None, map_protocol: str = "rest") -> dict | None:
    if kind not in LIMITS:
        raise ValueError("Unknown outbound call category")
    if kind=="amap" and map_protocol!="rest" and (os.getenv("FINAL_RUN_ID") or os.getenv("FINAL_ACCEPTANCE_RUN_ID")):
        raise CallBudgetExceeded("Fixed campaign requires AMAP_TRANSPORT=rest; MCP tool fan-out cannot be bounded as REST requests")
    # Reject obsolete settings before touching any accounting system.
    identity = campaign_id()
    from ..evals import provider_usage
    provider_usage.enabled()
    from .durable_execution import reserve_outbound
    remaining()
    receipt=reserve_outbound(kind, reserved_tokens=reserved_tokens,map_protocol=map_protocol)
    if identity is not None:
        try:
            ledger = configured_ledger()
            if ledger.campaign_id != identity:
                raise StorageUnavailable("Acceptance campaign changed during reservation")
            ledger.reserve(kind)
        except LedgerExhausted:
            raise CallBudgetExceeded(f"Acceptance {kind} budget exhausted; this category is stopped") from None
    return receipt


def request_token_reservation(request, kind: str) -> int:
    """Reserve actual serialized input plus a declared output bound, never actual billing."""
    return sum(_request_token_bounds(request, kind))


def _request_token_bounds(request, kind):
    if kind=="amap":
        return 0, 0
    try:
        content=request.content
        body=json.loads(content)
        if not isinstance(body,dict):raise ValueError()
        if kind=="embedding":return len(content)+4096, 0
        maximum=body.get("max_completion_tokens",body.get("max_tokens",body.get("max_output_tokens")))
        count=body.get("n",1)
        if type(maximum) is not int or not 1<=maximum<=200000 or type(count) is not int or not 1<=count<=16:
            raise ValueError()
        return len(content)+4096, maximum*count
    except Exception as exc:
        raise CallBudgetExceeded("Model request has no safe input/output token bound; send stopped") from exc


def hooks(kind: str):
    return {"request": [lambda request: _reserve_request(request,kind)],"response":[_report_response]}


def _report_response(response):
    receipt=response.request.extensions.get("trip.reservation")
    audit = response.request.extensions.get("trip.eval_usage")
    content_type = response.headers.get("content-type", "")
    if (receipt or audit) and response.is_success and "text/event-stream" in content_type:
        from ..evals.provider_stream import CompletionEvents, ObservedStream
        status_code = response.status_code
        request_id = response.headers.get("x-request-id")
        response.stream = ObservedStream(response.stream, CompletionEvents(audit.started if audit else time.perf_counter()),
            lambda events: _record_stream(audit, receipt, status_code, request_id, events))
    elif (receipt or audit) and response.is_success and "application/json" in content_type:
        response.read()
        _record_json(audit, receipt, response)
    elif audit:
        _record_eval(audit, status="response_without_usage" if response.is_success else "http_error",
                     http_status=response.status_code, provider_request_id=response.headers.get("x-request-id"))


def _record_eval(audit, **details):
    from ..evals.provider_usage import complete
    try:
        complete(audit, **details)
    except (StorageUnavailable, ValueError):
        # The pre-send row remains unknown. Do not turn an accounting write
        # failure into a provider retry or a discarded business response.
        logging.getLogger(__name__).warning("Evaluation usage completion failed; reservation retained")


def _record_json(audit, receipt, response):
    from .durable_execution import report_outbound_usage
    try:
        data = response.json()
    except ValueError:
        data = None
    usage = data.get("usage") if isinstance(data, dict) else None
    if audit:
        model = data.get("model") if isinstance(data, dict) else None
        _record_eval(audit, status="completed" if isinstance(usage, dict) else "response_without_usage",
                     http_status=response.status_code, provider_request_id=response.headers.get("x-request-id"),
                     model=model if isinstance(model, str) else None, usage=usage)
    report_outbound_usage(receipt, usage)


def _record_stream(audit, receipt, status_code, request_id, events):
    from .durable_execution import report_outbound_usage
    if audit:
        status = "completed" if events.usage is not None else "response_without_usage"
        _record_eval(audit, status=status if events.done else "stream_incomplete", http_status=status_code,
                     provider_request_id=request_id, model=events.model,
                     usage=events.usage, ttft=events.ttft)
    report_outbound_usage(receipt, events.usage)


def _reserve_request(request,kind):
    from ..evals import provider_usage
    try:
        input_bound, output_bound = _request_token_bounds(request,kind)
        tokens = input_bound + output_bound
    except CallBudgetExceeded:
        if provider_usage.enabled() or os.getenv("FINAL_RUN_ID") or os.getenv("FINAL_ACCEPTANCE_RUN_ID") or campaign_id():
            raise
        # Preserve ordinary compatibility. A campaign known only to Java still
        # rejects this missing bound before any provider send.
        tokens=None
    receipt = reserve(kind,reserved_tokens=tokens)
    request.extensions["trip.reservation"] = receipt
    if provider_usage.enabled():
        payload = json.loads(request.content)
        model = payload.get("model")
        if payload.get("service_tier") not in {None, "default"} or payload.get("prompt_cache_retention") is not None:
            raise CallBudgetExceeded("Evaluation requires the frozen standard service and cache rates")
        request.extensions["trip.eval_usage"] = provider_usage.reserve(kind,
            model=model if isinstance(model, str) else None, input_bound=input_bound, output_bound=output_bound,
            operation="embeddings" if kind == "embedding" else "chat_completions",
            java_request_key=receipt.get("request_key") if receipt else None)
    if receipt or "trip.eval_usage" in request.extensions:
        # Preserve parseable raw SSE at the transport boundary.
        request.headers["Accept-Encoding"] = "identity"
    # Reservation may block on storage. Never refund it or send after cancellation.
    remaining()


def async_hooks(kind: str):
    async def before_send(request):
        import asyncio
        await request.aread()
        _reserve_request(request,kind)
        await asyncio.sleep(0)
        remaining()
    async def after_response(response):
        import asyncio
        receipt = response.request.extensions.get("trip.reservation")
        audit = response.request.extensions.get("trip.eval_usage")
        content_type = response.headers.get("content-type", "")
        if (receipt or audit) and response.is_success and "text/event-stream" in content_type:
            from ..evals.provider_stream import CompletionEvents, ObservedAsyncStream
            status_code = response.status_code
            request_id = response.headers.get("x-request-id")

            async def finish(events):
                await asyncio.to_thread(_record_stream, audit, receipt, status_code, request_id, events)

            response.stream = ObservedAsyncStream(response.stream, CompletionEvents(audit.started if audit else time.perf_counter()), finish)
        elif (receipt or audit) and response.is_success and "application/json" in content_type:
            await response.aread()
            await asyncio.to_thread(_record_json, audit, receipt, response)
        elif audit:
            _report_response(response)
    return {"request": [before_send],"response":[after_response]}


@contextmanager
def amap_request(operation, *, map_protocol="rest"):
    from ..evals import provider_usage
    receipt = reserve("amap", map_protocol=map_protocol)
    audit = provider_usage.reserve("amap", model=None, input_bound=None, output_bound=None,
        operation=operation, java_request_key=receipt.get("request_key") if receipt else None)
    response = {}
    try:
        remaining()
        yield response
    except (Exception, CancelledError):
        if audit:
            _record_eval(audit, status="map_error", **response)
        raise
    else:
        if audit:
            _record_eval(audit, status="completed", **response)
