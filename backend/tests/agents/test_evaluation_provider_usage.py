import asyncio
import json

import httpx
import pytest

from app.evals import provider_usage
from app.services.call_budget import CallBudgetExceeded, amap_request, async_hooks, hooks
from app.storage.database import StorageUnavailable
from app.storage.ledger import EvaluationAttempt, LIMIT_NANO, LedgerConflict
from ledger_fixture import budget_campaign, install_database


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    fake = install_database(monkeypatch)
    campaign = "eval-fixture"
    card = tmp_path / "rates.json"
    card.write_text(json.dumps({"as_of": "2026-12-10", "models": {
        "text-v": {"input": 2, "output": 10, "cached_input": 0.1, "cache_write": 2.5},
        "embedding-v": {"input": 0.13, "output": 0, "cached_input": 0.13, "cache_write": 0.13},
    }}), encoding="utf-8")
    monkeypatch.setenv("TRIP_EVAL_USAGE_CAMPAIGN", campaign)
    monkeypatch.setenv("TRIP_EVAL_RATE_CARD", str(card))
    ledger = provider_usage.configured_ledger()
    ledger.create()
    return campaign, card, fake


REQUEST = {"model": "text-v", "messages": [{"role": "user", "content": "synthetic"}], "max_completion_tokens": 100}
URL = "https://offline.invalid/v1/chat/completions"
USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40},
         "completion_tokens_details": {"reasoning_tokens": 11}}


def test_json_returns_provider_usage_and_prices_reasoning_only_once(ledger):
    response = httpx.Response(200, json={"model": "text-v-returned", "usage": USAGE}, headers={"X-Request-ID": "upstream-1"})
    with provider_usage.case_usage("case-a", phase="paired", attempt="A.1", operation="research"):
        with httpx.Client(transport=httpx.MockTransport(lambda _: response), event_hooks=hooks("text")) as client:
            assert client.post(URL, json=REQUEST).json()["usage"] == USAGE
    row, = provider_usage.read_usage(ledger[0], phase="paired")
    assert (row["case_id"], row["attempt"], row["operation"], row["provider_request_id"]) == (
        "case-a", "A.1", "research", "upstream-1")
    assert (row["input_tokens"], row["output_tokens"], row["cached_input_tokens"], row["reasoning_tokens"]) == (100, 20, 40, 11)
    assert row["model_requested"] == "text-v"
    assert row["model_returned"] == "text-v-returned"
    assert row["estimated_usd"] == pytest.approx(0.000324)
    assert row["reserved_usd"] > row["estimated_usd"]


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def test_stream_fragmentation_keeps_sdk_bytes_and_deduplicates_usage(ledger, monkeypatch):
    from app.services import durable_execution

    reports = []
    monkeypatch.setattr(durable_execution, "reserve_outbound", lambda *_, **__: {"request_key": "java-id", "run_id": ""})
    monkeypatch.setattr(durable_execution, "report_outbound_usage", lambda receipt, usage: reports.append((receipt, usage)))
    first = b'data: {"model":"text-v","choices":[{"delta":{"content":"answer"}}]}\r\n\r\n'
    billed = b"data: " + json.dumps({"model": "text-v", "usage": USAGE, "choices": []}).encode() + b"\n\n"
    raw = first + billed + billed + b"data: [DONE]\n\n"

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Chunks([raw[:12], raw[12:118], raw[118:]]),
            headers={"content-type": "text/event-stream"}))
        async with httpx.AsyncClient(transport=transport, event_hooks=async_hooks("text")) as client:
            async with client.stream("POST", URL, json=REQUEST) as response:
                assert await response.aread() == raw

    with provider_usage.case_usage("case-b", phase="paired", attempt="B.2"):
        asyncio.run(run())
    row, = provider_usage.read_usage(ledger[0])
    assert row["status"] == "completed"
    assert row["ttft_seconds"] >= 0
    assert row["elapsed_seconds"] >= row["ttft_seconds"]
    assert row["java_request_key"] == "java-id"
    assert row["output_tokens"] == 20
    assert reports == [({"request_key": "java-id", "run_id": ""}, USAGE)]


def test_transport_failure_counts_and_missing_usage_never_becomes_zero_cost(ledger, monkeypatch):
    meter = provider_usage.configured_ledger()
    for i in range(30):
        meter.reserve(EvaluationAttempt(
            f"seed-{i}", "diagnostics", "seed-case", "1", "chat_completions",
            "text", "text-v", None, 0, 1000.0,
        ))
    sent = []

    def transport(request):
        sent.append(request)
        if len(sent) == 1:
            raise httpx.ReadTimeout("provider disconnected")
        return httpx.Response(429, json={"error": "rate limited"})

    with provider_usage.case_usage("case-c", phase="diagnostics", attempt="1"):
        with httpx.Client(transport=httpx.MockTransport(transport), event_hooks=hooks("text")) as client:
            with pytest.raises(httpx.ReadTimeout):
                client.post(URL, json=REQUEST)
            assert client.post(URL, json=REQUEST).status_code == 429
    with provider_usage.case_usage("case-c", phase="diagnostics", attempt="2"):
        with httpx.Client(transport=httpx.MockTransport(transport), event_hooks=hooks("text")) as new_client:
            with pytest.raises(CallBudgetExceeded):
                new_client.post(URL, json=REQUEST)
    rows = provider_usage.read_usage(ledger[0])
    assert len(rows) == 32
    rows = rows[-2:]
    assert [row["status"] for row in rows] == ["outcome_unknown", "http_error"]
    assert [row["estimated_usd"] for row in rows] == [None, None]
    assert provider_usage.summarize_usage(rows)["cost_known"] == 0
    assert len(sent) == 2


def test_global_cost_and_rate_card_drift_are_checked_before_send(ledger, monkeypatch):
    sent = []
    provider_usage.configured_ledger().reserve(EvaluationAttempt(
        "seed-cost", "diagnostics", "seed-case", "1", "chat_completions",
        "text", "text-v", None, LIMIT_NANO - 13_000_000, 1000.0,
    ))
    transport = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={}))
    with httpx.Client(transport=transport, event_hooks=hooks("text")) as client:
        with provider_usage.case_usage("first", phase="diagnostics", attempt="1"):
            client.post(URL, json=REQUEST)
        with provider_usage.case_usage("second", phase="paired", attempt="1"):
            with pytest.raises(CallBudgetExceeded):
                client.post(URL, json=REQUEST)
            before = ledger[1].read_text(encoding="utf-8")
            ledger[1].write_text(before.replace("2026-12-10", "2026-12-11"), encoding="utf-8")
            with pytest.raises(LedgerConflict, match="frozen rate"):
                client.post(URL, json=REQUEST)
    assert len(sent) == 1


def test_map_and_embedding_prohibited_in_model_comparison_but_accounted_in_live(ledger, monkeypatch):
    with provider_usage.case_usage("test", phase="paired", attempt="1"):
        with pytest.raises(CallBudgetExceeded), amap_request("maps_weather"):
            pytest.fail("A comparison attempted a paid map send")
    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    with amap_request("maps_weather", map_protocol="mcp"):
        pass
    response = httpx.Response(200, json={"model": "embedding-v", "usage": {"prompt_tokens": 10, "total_tokens": 10}})
    with httpx.Client(transport=httpx.MockTransport(lambda _: response), event_hooks=hooks("embedding")) as client:
        client.post("https://offline.invalid/v1/embeddings", json={"model": "embedding-v", "input": ["synthetic"]})
    amap, embedding = provider_usage.read_usage(ledger[0])
    assert (amap["phase"], amap["kind"], amap["operation"], amap["estimated_usd"]) == ("live", "amap", "maps_weather", None)
    assert embedding["output_tokens"] == 0
    assert embedding["estimated_usd"] == pytest.approx(0.0000013)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("usage", [USAGE, None])
def test_ordinary_stream_reports_only_observed_usage_to_java(monkeypatch, asynchronous, usage):
    from app.services import durable_execution

    install_database(monkeypatch)
    reports = []

    def journal(method, path, payload, **kwargs):
        assert method == "POST"
        if path.endswith("/reserve"):
            return {"run_id": "test"}
        assert path.endswith("/report")
        reports.append(payload)
        return {}

    monkeypatch.setenv("OUTBOUND_LEDGER_REQUIRED", "true")
    monkeypatch.setattr(durable_execution, "_call", journal)
    raw = b"data: " + json.dumps({"usage": usage, "choices": []}).encode() + b"\r\n\r\ndata: [DONE]\n\n"

    def respond(request):
        assert request.headers["Accept-Encoding"] == "identity"
        chunks = [raw[:12], raw[12:-10], raw[-10:]]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              **({"stream": Chunks(chunks)} if asynchronous else {"content": iter(chunks)}))

    transport = httpx.MockTransport(respond)

    async def run():
        async with httpx.AsyncClient(transport=transport, event_hooks=async_hooks("text")) as client:
            async with client.stream("POST", URL, json={**REQUEST, "stream": True}) as response:
                assert await response.aread() == raw
                return response.request.extensions["trip.reservation"]

    if asynchronous:
        receipt = asyncio.run(run())
    else:
        with httpx.Client(transport=transport, event_hooks=hooks("text")) as client:
            with client.stream("POST", URL, json={**REQUEST, "stream": True}) as response:
                assert response.read() == raw
                receipt = response.request.extensions["trip.reservation"]
    assert reports == ([{**receipt, "input_tokens": 100, "output_tokens": 20}] if usage else [])


def test_java_local_eval_reservations_precede_send_and_unknown_remains(ledger, monkeypatch):
    from app.services import durable_execution
    fake = ledger[2]
    local = budget_campaign(monkeypatch, fake)
    order = []

    def java_reserve(*_args, **_kwargs):
        order.append("java")
        assert local.counts()["text"] == 0
        assert provider_usage.read_usage(ledger[0]) == []
        return {"request_key": "java-order"}

    def send(request):
        order.append("send")
        assert local.counts()["text"] == 1
        row, = provider_usage.read_usage(ledger[0])
        assert row["status"] == "outcome_unknown"
        assert row["java_request_key"] == "java-order"
        raise httpx.ReadTimeout("synthetic transport failure")

    monkeypatch.setattr(durable_execution, "reserve_outbound", java_reserve)
    with provider_usage.case_usage("order-case", phase="live", attempt="1"):
        with httpx.Client(transport=httpx.MockTransport(send), event_hooks=hooks("text")) as client:
            with pytest.raises(httpx.ReadTimeout):
                client.post(URL, json=REQUEST)
    assert order == ["java", "send"]
    assert local.counts()["text"] == 1
    assert provider_usage.read_usage(ledger[0])[0]["status"] == "outcome_unknown"


@pytest.mark.parametrize("legacy,new_campaign", [
    ("TRIP_EVAL_USAGE_LEDGER", "TRIP_EVAL_USAGE_CAMPAIGN"),
    ("ACCEPTANCE_BUDGET_FILE", "ACCEPTANCE_BUDGET_CAMPAIGN"),
])
def test_old_file_setting_blocks_before_java_or_transport(ledger, monkeypatch, tmp_path, legacy, new_campaign):
    from app.services import durable_execution
    path = tmp_path / "old.sqlite3"
    path.write_bytes(b"old synthetic data")
    monkeypatch.setenv(legacy, str(path))
    monkeypatch.setenv(new_campaign, "explicit")
    calls = []
    monkeypatch.setattr(durable_execution, "reserve_outbound", lambda *_, **__: calls.append("java"))
    with provider_usage.case_usage("case", phase="live", attempt="1"):
        with httpx.Client(transport=httpx.MockTransport(lambda _: calls.append("send")), event_hooks=hooks("text")) as client:
            with pytest.raises(StorageUnavailable, match="explicitly migrate"):
                client.post(URL, json=REQUEST)
    assert calls == []
    assert path.read_bytes() == b"old synthetic data"


def test_missing_eval_campaign_and_commit_unknown_stop_send(ledger, monkeypatch):
    fake = ledger[2]
    sends = []
    transport = httpx.MockTransport(lambda _: sends.append("send"))
    with provider_usage.case_usage("case", phase="live", attempt="1"):
        with httpx.Client(transport=transport, event_hooks=hooks("text")) as client:
            monkeypatch.setenv("TRIP_EVAL_USAGE_CAMPAIGN", "absent")
            with pytest.raises(LedgerConflict):
                client.post(URL, json=REQUEST)
            assert "absent" not in fake.campaigns
            monkeypatch.setenv("TRIP_EVAL_USAGE_CAMPAIGN", ledger[0])
            fake.commit_error = True
            with pytest.raises(RuntimeError, match="synthetic commit"):
                client.post(URL, json=REQUEST)
            fake.commit_error = False
    assert sends == []
    row, = provider_usage.read_usage(ledger[0])
    assert row["status"] == "outcome_unknown"


def test_completion_storage_failure_does_not_retry_or_discard_response(ledger, monkeypatch):
    from app.storage.ledger import PostgresEvaluationLedger
    sends = []
    def fail(*args, **kwargs):
        raise StorageUnavailable("synthetic completion unavailable")
    monkeypatch.setattr(PostgresEvaluationLedger, "complete", fail)
    def respond(request):
        sends.append(request)
        return httpx.Response(200, json={"usage": USAGE})
    with provider_usage.case_usage("case", phase="live", attempt="1"):
        with httpx.Client(transport=httpx.MockTransport(respond), event_hooks=hooks("text")) as client:
            assert client.post(URL, json=REQUEST).json()["usage"] == USAGE
    assert len(sends) == 1
    row, = provider_usage.read_usage(ledger[0])
    assert row["status"] == "outcome_unknown"

def test_paid_cli_retains_interrupted_attempts_and_binds_report_campaign(ledger, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import config
    from app.evals import agent_benchmark
    from app.services import durable_execution
    dataset, _ = agent_benchmark.load_dataset()
    case = next(case for case in dataset["cases"] if case["split"] == "paired")
    meter = provider_usage.configured_ledger()
    for i, (_, model, attempt) in enumerate(agent_benchmark.trials([case], "diagnostics", 1)):
        meter.reserve(EvaluationAttempt(
            f"prior-attempt-{i}", "diagnostics", case["id"], attempt, "chat_completions",
            "text", model, None, 1, 1000.0,
        ))
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
        llm_api_key="synthetic-never-sent", llm_base_url="https://api.openai.com/v1"))
    monkeypatch.setattr(durable_execution, "compatibility", lambda: "fixture")
    monkeypatch.setattr(agent_benchmark.logging, "disable", lambda _: None)
    executed = []
    monkeypatch.setattr(agent_benchmark, "run_case", lambda *a, **kw: executed.append(kw))
    output = tmp_path / "report.json"
    argv = ["--mode", "paired", "--budget-phase", "diagnostics", "--case", case["id"], "--output", str(output)]
    assert agent_benchmark.main(argv) == 0
    report = json.loads(output.read_bytes())
    assert report["usage_campaign"] == ledger[0]
    assert report["rate_card_sha256"] == meter.rate_card_sha256
    assert report["total"] == 2 and report["passed"] == 0
    assert all(row["critical_checks"]["retained_interrupted_attempt"] is False for row in report["rows"])
    assert all(not row["critical_checks"]["expected_paid_calls"] for row in report["rows"])
    assert all(row["usage"]["unconfirmed_counts"]["text"] == 1 for row in report["rows"])
    assert len(meter.records()) == 2 and executed == []
    assert agent_benchmark.main([*argv, "--resume"]) == 0
    assert len(meter.records()) == 2 and executed == []
    original = output.read_bytes()
    monkeypatch.setenv("TRIP_EVAL_USAGE_CAMPAIGN", "different")
    provider_usage.configured_ledger().create()
    with pytest.raises(SystemExit):
        agent_benchmark.main([*argv, "--resume"])
    assert output.read_bytes() == original and executed == []


def test_paid_cli_missing_campaign_does_not_create_report(ledger, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import config
    from app.evals import agent_benchmark
    dataset, _ = agent_benchmark.load_dataset()
    case = next(case for case in dataset["cases"] if case["split"] == "paired")
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
        llm_api_key="synthetic-never-sent", llm_base_url="https://api.openai.com/v1"))
    monkeypatch.setenv("TRIP_EVAL_USAGE_CAMPAIGN", "missing")
    output = tmp_path / "report.json"
    with pytest.raises(LedgerConflict):
        agent_benchmark.main(["--mode", "paired", "--budget-phase", "diagnostics",
                              "--case", case["id"], "--output", str(output)])
    assert not output.exists() and "missing" not in ledger[2].campaigns


@pytest.mark.parametrize("kind", ["text", "embedding"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_cancellation_during_reservation_stops_the_actual_send(monkeypatch, ledger, kind, asynchronous):
    from threading import Event
    from app.services.execution import cancellation_var

    sent = []
    cancelled = Event()
    original = provider_usage.reserve

    def cancel_after_reserve(*args, **kwargs):
        receipt = original(*args, **kwargs)
        cancelled.set()
        return receipt

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    monkeypatch.setattr(provider_usage, "reserve", cancel_after_reserve)
    transport = httpx.MockTransport(lambda req: sent.append(req) or httpx.Response(200, json={}))
    payload = REQUEST if kind == "text" else {"model": "embedding-v", "input": ["synthetic"]}

    async def invoke():
        async with httpx.AsyncClient(transport=transport, event_hooks=async_hooks(kind)) as client:
            await client.post(URL, json=payload)

    token = cancellation_var.set(cancelled)
    try:
        with pytest.raises(TimeoutError, match="cancelled"):
            if asynchronous:
                asyncio.run(invoke())
            else:
                with httpx.Client(transport=transport, event_hooks=hooks(kind)) as client:
                    client.post(URL, json=payload)
    finally:
        cancellation_var.reset(token)
    assert sent == []
    row, = provider_usage.read_usage(ledger[0])
    assert row["kind"] == kind and row["status"] != "completed"
    usage = provider_usage.summarize_usage([row])
    assert usage["reservation_counts"][kind] == usage["model_reservations"] == 1
    assert usage["response_counts"][kind] == usage["cost_known"] == 0
    assert usage["unconfirmed_counts"][kind] == 1


@pytest.mark.parametrize("info,expected", [
    ("CUQPS_HAS_EXCEEDED_THE_LIMIT", ["map_error", "completed"]),
    ("INVALID_USER_KEY", ["map_error"]),
])
def test_map_business_errors_are_charged_to_the_right_attempt(ledger, monkeypatch, info, expected):
    from app.services import amap_service
    from types import SimpleNamespace

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    monkeypatch.setattr(amap_service, "get_settings", lambda: SimpleNamespace(amap_api_key="offline",
        amap_poi_cache_ttl_seconds=0, amap_weather_cache_ttl_seconds=0))
    monkeypatch.setattr(amap_service, "time", SimpleNamespace(monotonic=lambda: 1, sleep=lambda _: None))
    service = amap_service.AmapService()
    calls = []

    def respond(request):
        calls.append(request.url.path)
        body = {"status": "0", "info": info} if len(calls) == 1 else {"status": "1"}
        return httpx.Response(200, json=body)

    service.close()
    with httpx.Client(transport=httpx.MockTransport(respond)) as service.client:
        if len(expected) == 1:
            with pytest.raises(ValueError, match=info):
                service._get("/v3/place/text", {})
        else:
            assert service._get("/v3/place/text", {})["status"] == "1"
    assert calls == ["/v3/place/text"] * len(expected)
    attempts = provider_usage.read_usage(ledger[0])
    assert [row["status"] for row in attempts] == expected
    assert [row["http_status"] for row in attempts] == [200] * len(expected)
    usage = provider_usage.summarize_usage(attempts)
    assert usage["response_counts"]["amap"] == len(expected)
    assert usage["unconfirmed_counts"]["amap"] == 0


def test_cancelled_rest_queue_never_reserves_or_dispatches(ledger, monkeypatch):
    from threading import Event
    from app.services import amap_service
    from app.services.execution import cancellation_var
    from types import SimpleNamespace

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    service = amap_service.AmapService()
    cancelled = Event()
    service._last_requests["/v3/place/text"] = 1
    monkeypatch.setattr(amap_service, "time", SimpleNamespace(monotonic=lambda: 1, sleep=lambda _: cancelled.set()))
    monkeypatch.setattr(service.client, "get", lambda *a, **kw: pytest.fail("queued request was sent"))
    token = cancellation_var.set(cancelled)
    try:
        with pytest.raises(TimeoutError, match="cancelled"):
            service._get("/v3/place/text", {})
    finally:
        cancellation_var.reset(token)
        service.close()
    assert not provider_usage.read_usage(ledger[0])


def test_mcp_error_is_not_a_completed_tool(ledger, monkeypatch):
    from types import SimpleNamespace
    from app.services.amap_mcp_client import AmapMCPClient, AmapMCPError
    import anyio

    async def respond(*args, **kwargs):
        return SimpleNamespace(isError=True)

    async def invoke():
        client = AmapMCPClient("http://localhost/mcp", "test-key")
        client._call_lock = anyio.Lock()
        client._session = SimpleNamespace(call_tool=respond)
        await client._invoke("maps_weather", {}, anyio.current_time() + 3)

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    with pytest.raises(AmapMCPError):
        asyncio.run(invoke())
    row, = provider_usage.read_usage(ledger[0])
    assert (row["operation"], row["status"]) == ("maps_weather", "map_error")


def test_mcp_cancellation_only_stops_the_owned_call(ledger, monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    import anyio
    from anyio.from_thread import start_blocking_portal
    from app.services.amap_mcp_client import AmapMCPClient
    from app.services.execution import cancellation_var

    cancelled, stopped = Event(), Event()

    async def respond(name, *args, **kwargs):
        if name == "weather":
            cancelled.set()
            try:
                await anyio.sleep_forever()
            finally:
                stopped.set()
        return SimpleNamespace(isError=False, structuredContent={"status": "1"})

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    client = AmapMCPClient("http://localhost/mcp", "test-key", timeout=3)
    monkeypatch.setattr(client, "_connect", lambda *_: None)
    client._session = SimpleNamespace(call_tool=respond)
    client._tools = {name: SimpleNamespace(inputSchema={}) for name in ("weather", "poi")}
    with start_blocking_portal() as portal:
        client._portal = portal
        client._call_lock = portal.call(anyio.Lock)
        token = cancellation_var.set(cancelled)
        try:
            with pytest.raises(TimeoutError, match="cancelled"):
                client.call("weather", {})
        finally:
            cancellation_var.reset(token)
        assert stopped.wait(1)
        assert client.call("poi", {}) == {"status": "1"}
    assert [(r["operation"], r["status"]) for r in provider_usage.read_usage(ledger[0])] == [
        ("weather", "map_error"), ("poi", "completed")]


def test_queued_mcp_deadline_does_not_use_a_slot_or_reservation(ledger, monkeypatch):
    import time
    import anyio
    from app.services.amap_mcp_client import AmapMCPClient

    async def invoke():
        client = AmapMCPClient("http://localhost/mcp", "test-key")
        client._call_lock = anyio.Lock()
        last = anyio.current_time()
        client._last_calls["maps_weather"] = last
        with pytest.raises(TimeoutError):
            await client._invoke("maps_weather", {}, time.monotonic() + 0.05)
        assert client._last_calls == {"maps_weather": last}

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    asyncio.run(invoke())
    assert not provider_usage.read_usage(ledger[0])


def test_route_persistence_can_cancel_before_rest_send(ledger, monkeypatch):
    from threading import Event
    from app.services.amap_service import AmapService
    from app.services.execution import cancellation_var
    from app.services.route_facts import route_dispatch

    monkeypatch.setenv("TRIP_EVAL_USAGE_PHASE", "live")
    service = AmapService()
    monkeypatch.setattr(service.client, "get", lambda *a, **kw: pytest.fail("sent after cancellation"))
    cancelled = Event()
    token = cancellation_var.set(cancelled)
    record = route_dispatch.set(cancelled.set)
    try:
        with pytest.raises(TimeoutError, match="cancelled"):
            service._get("/v3/direction/walking", {})
    finally:
        route_dispatch.reset(record)
        cancellation_var.reset(token)
        service.close()
    row, = provider_usage.read_usage(ledger[0])
    assert row["status"] == "map_error"
    usage = provider_usage.summarize_usage([row])
    assert usage["reservation_counts"]["amap"] == usage["unconfirmed_counts"]["amap"] == 1
    assert usage["response_counts"]["amap"] == 0


@pytest.mark.parametrize("kind", ["text", "embedding"])
def test_local_deadline_covers_synchronous_http_reservation(monkeypatch, kind):
    from datetime import datetime, timedelta, timezone
    from app.services import durable_execution, execution
    from app.agents.day_generation import DayGeneration
    from app.services.retrieval.embeddings import _OpenAICompatEmbeddings

    clock = [datetime.now(timezone.utc)]

    class Clock:
        @staticmethod
        def now(tz):
            return clock[0]

    def delay(*args, **kwargs):
        clock[0] += timedelta(minutes=1)

    class Chain:
        async def astream(self, payload):
            transport = httpx.MockTransport(lambda _: pytest.fail("request sent after the daily deadline"))
            async with httpx.AsyncClient(transport=transport, event_hooks=async_hooks("text")) as client:
                yield await client.post(URL, json=REQUEST)

    monkeypatch.setattr(execution, "datetime", Clock)
    monkeypatch.setattr(durable_execution, "reserve_outbound", delay)
    async def unexpected(*args, **kwargs):
        pytest.fail("transport reached after local timeout")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    with execution.execution_deadline(clock[0].replace(tzinfo=None) + timedelta(minutes=3)):
        with pytest.raises(TimeoutError, match="deadline"):
            if kind == "text":
                DayGeneration._stream_day_response(Chain(), {}, lambda: None, timeout=10)
            else:
                _OpenAICompatEmbeddings("test", "https://api.openai.com/v1").embed_query("synthetic")
        assert execution.remaining() == 120
