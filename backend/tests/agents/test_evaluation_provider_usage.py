import asyncio
import json

import httpx
import pytest

from app.evals import provider_usage
from app.services.call_budget import CallBudgetExceeded, amap_request, async_hooks, hooks


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    db = tmp_path / "campaign.sqlite3"
    card = tmp_path / "rates.json"
    card.write_text(json.dumps({"as_of": "2026-12-10", "models": {
        "text-v": {"input": 2, "output": 10, "cached_input": 0.1, "cache_write": 2.5},
        "embedding-v": {"input": 0.13, "output": 0, "cached_input": 0.13, "cache_write": 0.13},
    }}), encoding="utf-8")
    monkeypatch.setenv("TRIP_EVAL_USAGE_LEDGER", str(db))
    monkeypatch.setenv("TRIP_EVAL_RATE_CARD", str(card))
    return db, card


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
    monkeypatch.setitem(provider_usage.TEXT_LIMITS, "diagnostics", 2)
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
    assert [row["status"] for row in rows] == ["outcome_unknown", "http_error"]
    assert [row["estimated_usd"] for row in rows] == [None, None]
    assert provider_usage.summarize_usage(rows)["cost_known"] == 0
    assert len(sent) == 2


def test_global_cost_and_rate_card_drift_are_checked_before_send(ledger, monkeypatch):
    sent = []
    monkeypatch.setattr(provider_usage, "LIMIT_NANO", 13_000_000)
    transport = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={}))
    with httpx.Client(transport=transport, event_hooks=hooks("text")) as client:
        with provider_usage.case_usage("first", phase="diagnostics", attempt="1"):
            client.post(URL, json=REQUEST)
        with provider_usage.case_usage("second", phase="paired", attempt="1"):
            with pytest.raises(CallBudgetExceeded):
                client.post(URL, json=REQUEST)
            before = ledger[1].read_text(encoding="utf-8")
            ledger[1].write_text(before.replace("2026-12-10", "2026-12-11"), encoding="utf-8")
            with pytest.raises(ValueError, match="Rate card differs"):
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

    monkeypatch.delenv("TRIP_EVAL_USAGE_LEDGER", raising=False)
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
