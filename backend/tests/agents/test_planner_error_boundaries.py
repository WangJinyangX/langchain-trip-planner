"""Exercise real planner error paths with only provider I/O replaced."""
from datetime import datetime, timedelta, timezone
from threading import Event

import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agents.trip_planner_agent import MultiAgentTripPlanner
from app.models.schemas import Location, POIInfo, TripRequest
from app.services.execution import cancellation_var, execution_deadline
from app.services.time_planner import _route
from app.services.planning_constraints import finalize_plan
from app.services.plan_quality import repair_plan_routes
from planning_fixtures import VALID_REQUEST, make_complete_trip_plan


@pytest.fixture
def daily(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    request = TripRequest(city="北京", start_date="2026-11-01", end_date="2026-11-01",
        travel_days=1, transportation="步行", accommodation="经济型酒店")
    poi = POIInfo(id="trusted", name="公园", type="公园", address="北京",
        location=Location(longitude=116.3, latitude=39.9))
    replies, calls = [], []

    def provider(_prompt, **kwargs):
        calls.append(_prompt)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(content=reply)

    monkeypatch.setattr("app.agents.day_generation.get_llm",
        lambda **kwargs: RunnableLambda(provider))
    return planner, request, {"request": request, "attraction_pois": [poi]}, replies, calls


@pytest.mark.parametrize("stage", ["model", "city_index", "query"])
def test_planning_stops_on_campaign_refusal_before_sdk_send(daily, rag, monkeypatch, stage):
    from app.services import durable_execution, llm_service
    from app.services.call_budget import OutboundRejected
    from app.services.retrieval.embeddings import _OpenAICompatEmbeddings
    from app.storage.contracts import IndexFamily
    from langchain_core.documents import Document

    planner, request, state, _, _ = daily
    attempts, sends = [], []
    monkeypatch.setenv("OUTBOUND_LEDGER_REQUIRED", "true")

    def reject(method, path, payload):
        attempts.append(payload["kind"])
        httpx.Response(409, json={"code": "CAMPAIGN_SAMPLE_NOT_REGISTERED"},
                       request=httpx.Request(method, "http://business-test" + path)).raise_for_status()

    async def transport(self, request):
        sends.append(request.url.path)
        raise AssertionError("Provider request after rejection")

    monkeypatch.setattr(durable_execution, "_call", reject)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    if stage == "model":
        model = llm_service.build_chat_model(model="test-model", api_key="offline",
            base_url="http://fixture.invalid", timeout=5, max_tokens=200,
            kind="text", reasoning_effort=None, temperature=0)
        monkeypatch.setattr("app.agents.day_generation.get_llm", lambda **kwargs: model)
    else:
        rag._embedding = _OpenAICompatEmbeddings("offline", "http://fixture.invalid")
        monkeypatch.setattr("app.services.rag_service.get_rag_service", lambda: rag)
        if stage == "query":
            rag.repository.seed(IndexFamily.KNOWLEDGE,
                [Document(page_content="攻略", metadata={"city": request.city})])
            state["attraction_pois"] = []

    usage_events = []
    with execution_deadline(None, usage_sink=lambda stats, before: usage_events.append((stats, before))) as usage, \
            pytest.raises(OutboundRejected) as error:
        if stage == "model":
            planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
        else:
            planner._build_rag_context(state)
    assert error.value.code == "CAMPAIGN_SAMPLE_NOT_REGISTERED"
    assert attempts == ["text" if stage == "model" else "embedding"]
    assert sends == []
    expected = {"calls": int(stage == "model"), "input_tokens": 0, "output_tokens": 0}
    assert usage == expected
    assert usage_events == ([(expected, True)] if stage == "model" else [])


@pytest.mark.parametrize("error", [AttributeError("construction bug"), ValueError("construction bug")])
def test_internal_day_construction_error_propagates_without_second_model_call(daily, monkeypatch, error):
    planner, request, state, replies, calls = daily
    replies.append('{"attractions":[{"poi_id":"trusted"}]}')

    def broken(*args):
        raise error

    monkeypatch.setattr(planner, "_build_day_plan_from_draft", broken)
    with pytest.raises(type(error), match="construction bug"):
        planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
    assert len(calls) == 1


def test_parallel_generation_does_not_replace_internal_error_with_whole_trip_fallback(daily, monkeypatch):
    planner, _, state, replies, calls = daily
    replies.append('{"attractions":[{"poi_id":"trusted"}]}')
    monkeypatch.setattr(planner, "_build_day_base_info", lambda *args: "测试")

    def broken(*args):
        raise AttributeError("construction bug")

    monkeypatch.setattr(planner, "_build_day_plan_from_draft", broken)
    with pytest.raises(AttributeError, match="construction bug"):
        planner._generate_trip_plan(state)
    assert len(calls) == 1


def test_malformed_provider_json_still_gets_one_correction(daily):
    planner, request, state, replies, calls = daily
    replies.extend(["bad JSON", '{"attractions":[{"poi_id":"trusted"}]}'])
    day = planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
    assert [a.poi_id for a in day.attractions] == ["trusted"]
    assert day.generation_mode == "llm"
    assert len(calls) == 2


def test_untrusted_provider_selection_has_bounded_visible_fallback(daily):
    planner, request, state, replies, calls = daily
    replies.extend(['{"attractions":[{"poi_id":"invented"}]}'] * 2)
    day = planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
    assert day.generation_mode == "fallback"
    assert day.fallback_reason == "invalid_response"
    assert [a.poi_id for a in day.attractions] == ["trusted"]
    assert len(calls) == 2


def test_day_without_candidates_does_not_call_model(daily):
    planner, request, state, _, calls = daily
    state["attraction_pois"] = []

    day = planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)

    assert day.attractions == []
    assert day.generation_mode == "fallback"
    assert day.fallback_reason == "no_trusted_pois"
    assert calls == []


def test_expired_day_request_never_calls_provider(daily):
    planner, request, state, _, calls = daily
    with execution_deadline(datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)):
        with pytest.raises(TimeoutError, match="deadline"):
            planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
    assert calls == []


@pytest.mark.parametrize("error", [AttributeError("adapter bug"), RuntimeError("adapter bug")])
def test_route_adapter_programming_errors_propagate(error):
    class BrokenRoute:
        def plan_route_by_locations(self, *args, **kwargs):
            raise error

    with pytest.raises(type(error), match="adapter bug"):
        _route(Location(longitude=116.3, latitude=39.9),
            Location(longitude=116.4, latitude=39.9), BrokenRoute(), "北京", "walking", {}, set())


def test_cancelled_route_never_calls_provider_even_with_cached_route():
    class NoCalls:
        def plan_route_by_locations(self, *args, **kwargs):
            pytest.fail("cancelled task must not send requests")

    flag = Event()
    flag.set()
    token = cancellation_var.set(flag)
    try:
        with pytest.raises(TimeoutError, match="cancelled"):
            _route(Location(longitude=116.3, latitude=39.9),
                Location(longitude=116.4, latitude=39.9), NoCalls(), "北京", "walking", {}, set())
    finally:
        cancellation_var.reset(token)


def test_route_upstream_timeout_still_exposes_unverified_estimate():
    class UnavailableRoute:
        def plan_route_by_locations(self, *args, **kwargs):
            raise TimeoutError("upstream timeout")

    unknown = set()
    result = _route(Location(longitude=116.3, latitude=39.9),
        Location(longitude=116.4, latitude=39.9), UnavailableRoute(), "北京", "walking", {}, unknown)
    assert result == (30, False)
    assert "route_duration_estimated_30_minutes" in unknown


@pytest.mark.parametrize("timeout", [True, False])
def test_cancellation_during_route_call_propagates(timeout):
    flag = Event()

    class CancellingRoute:
        def plan_route_by_locations(self, *args, **kwargs):
            flag.set()
            if timeout:
                raise TimeoutError("upstream timeout")
            return {"duration": 600}

    token = cancellation_var.set(flag)
    try:
        with pytest.raises(TimeoutError, match="cancelled"):
            _route(Location(longitude=116.3, latitude=39.9),
                Location(longitude=116.4, latitude=39.9), CancellingRoute(), "北京", "walking", {}, set())
    finally:
        cancellation_var.reset(token)


@pytest.mark.parametrize("operation", [finalize_plan, repair_plan_routes])
def test_legacy_route_quality_does_not_hide_internal_adapter_errors(operation):
    class BrokenRoute:
        def plan_route_by_locations(self, *args, **kwargs):
            raise AttributeError("adapter bug")

    plan = make_complete_trip_plan()
    plan.days[0].attractions.append(plan.days[1].attractions[0])
    with pytest.raises(AttributeError, match="adapter bug"):
        if operation is finalize_plan:
            operation(plan, TripRequest(**VALID_REQUEST), BrokenRoute())
        else:
            operation(plan, BrokenRoute(), "步行")


def test_invalid_day_after_deadline_does_not_launch_repair(daily, monkeypatch):
    import time
    from types import SimpleNamespace
    from app.agents import day_generation

    planner, request, state, replies, calls = daily
    now = [0.]
    monkeypatch.setattr(day_generation, "time", SimpleNamespace(monotonic=lambda: now[0], perf_counter=time.perf_counter))

    def expired(content):
        now[0] += 100000
        raise ValueError("malformed response")

    monkeypatch.setattr(planner, "_extract_json", expired)
    replies.append("bad JSON")
    with execution_deadline(None) as stats:
        day = planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
    assert stats["calls"] == len(calls) == 1
    assert day.generation_mode == "fallback" and day.fallback_reason == "timeout"


def test_empty_day_retains_usage_across_one_correction(daily, monkeypatch):
    planner, request, state, _, calls = daily
    replies = iter([("", 9, 3), ('{"attractions":[{"poi_id":"trusted"}]}', 11, 7)])

    def provider(_prompt, **kwargs):
        calls.append(_prompt)
        content, incoming, outgoing = next(replies)
        return AIMessage(content=content, usage_metadata={"input_tokens": incoming, "output_tokens": outgoing,
            "total_tokens": incoming + outgoing})

    monkeypatch.setattr("app.agents.day_generation.get_llm", lambda **kwargs: RunnableLambda(provider))
    with execution_deadline(None) as stats:
        day = planner._generate_one_day_uncached("测试", 0, request.start_date, request, state)
    assert stats == {"calls": 2, "input_tokens": 20, "output_tokens": 10}
    assert len(calls) == 2 and day.generation_mode == "llm"


def test_suppressed_hotel_search_does_not_poison_segment_checkpoint(daily, monkeypatch):
    from types import SimpleNamespace
    from app.services import durable_execution

    planner, request, state, _, calls = daily
    cache = {}
    monkeypatch.setattr(durable_execution, "read_checkpoint", lambda key, digest: cache.get((key, digest)))
    monkeypatch.setattr(durable_execution, "save_checkpoint", lambda key, digest, payload, ttl: cache.update({(key, digest): payload}))
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: calls.append(keyword) or [])
    assert planner._search_hotels(state) == {"hotel_pois": []}
    assert not calls
    request._include_last_night = True
    assert planner._search_hotels(state) == {"hotel_pois": []}
    assert calls == [request.accommodation]


def test_no_meal_search_for_afternoon_only(daily):
    from types import SimpleNamespace

    planner, request, state, _, calls = daily
    request.planning_input.day_start = "14:30"
    request.planning_input.day_end = "17:00"
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: calls.append(keyword) or [])
    assert planner._search_restaurants(state) == {"restaurant_pois": []}
    assert not calls


def test_cancelled_weather_is_not_reported_as_provider_degradation(daily):
    from types import SimpleNamespace

    planner, _, state, _, _ = daily
    cancelled = Event()

    def weather(city):
        cancelled.set()
        raise TimeoutError("provider")

    planner.amap_service = SimpleNamespace(get_weather=weather)
    token = cancellation_var.set(cancelled)
    try:
        with pytest.raises(TimeoutError, match="cancelled"):
            planner._get_weather(state)
    finally:
        cancellation_var.reset(token)
