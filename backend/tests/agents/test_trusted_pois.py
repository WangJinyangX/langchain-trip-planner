"""旅行规划的真实 POI 边界测试，不依赖真实高德或 LLM。"""

from unittest.mock import MagicMock, patch
from threading import Barrier

import pytest

from app.agents.trip_planner_agent import MultiAgentTripPlanner
from app.agents.day_completion import _restaurant_open_for_meal
from app.core.exceptions import BizException
from app.models.schemas import Attraction, DayPlan, DayPlanDraft, Location, POIInfo, TripPlan, TripRequest
from app.services.plan_quality import evaluate_plan
from app.services.call_budget import CallBudgetExceeded


def _request() -> TripRequest:
    return TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-01", travel_days=1,
        transportation="公共交通", accommodation="经济型酒店",
    )


def _candidate() -> POIInfo:
    return POIInfo(
        id="B000A8UIN9", name="故宫博物院", address="景山前街4号", type="风景名胜",
        location=Location(longitude=116.397, latitude=39.918),
    )


def _day(poi_id: str) -> DayPlan:
    return DayPlan(
        date="2026-08-01", day_index=0, description="测试", transportation="公共交通", accommodation="经济型酒店",
        attractions=[Attraction(
            poi_id=poi_id, name="模型改写的名称", address="模型地址",
            location=Location(longitude=0, latitude=0), visit_duration=120, description="测试",
        )],
        meals=[],
    )


def test_valid_poi_id_overwrites_model_fact_fields():
    planner = object.__new__(MultiAgentTripPlanner)
    day = _day("B000A8UIN9")
    MultiAgentTripPlanner._validate_attractions_against_pois(
        day, {"attraction_pois": [_candidate()]}
    )
    attraction = day.attractions[0]
    assert attraction.name == "故宫博物院"
    assert attraction.address == "景山前街4号"
    assert attraction.location.longitude == 116.397
    assert attraction.poi_id == "B000A8UIN9"


def test_unknown_poi_id_is_removed():
    day = _day("unknown")
    MultiAgentTripPlanner._validate_attractions_against_pois(
        day, {"attraction_pois": [_candidate()]}
    )
    assert day.attractions == []


def test_known_late_opening_restaurant_is_not_presented_as_breakfast():
    restaurant = POIInfo(
        id="late", name="午晚餐厅", address="北京", type="餐饮",
        location=Location(longitude=116.4, latitude=39.9),
        opening_hours="周一至周日 11:00-14:00,16:00-20:30",
    )
    draft = DayPlanDraft.model_validate({
        "description": "测试", "theme": "测试", "attractions": [{"poi_id": "B000A8UIN9", "visit_duration": 120}],
        "meals": [{"type": "breakfast", "poi_id": "late", "estimated_cost": 30}],
    })
    day = MultiAgentTripPlanner._build_day_plan_from_draft(
        draft, 0, "2026-08-01", _request(),
        {"attraction_pois": [_candidate()], "restaurant_pois": [restaurant]},
    )
    assert not any(meal.type == "breakfast" for meal in day.meals)
    assert any(meal.type == "lunch" and meal.poi_id == "late" for meal in day.meals)
    assert _restaurant_open_for_meal(restaurant.opening_hours, "breakfast") is False
    assert _restaurant_open_for_meal(restaurant.opening_hours, "dinner") is True
    assert "meal_pois_unavailable" in evaluate_plan(
        TripPlan(city="北京", start_date="2026-08-01", end_date="2026-08-01", days=[day], overall_suggestions="测试"), 1
    ).data_gaps


def test_fallback_day_never_invents_attractions_without_candidates():
    planner = object.__new__(MultiAgentTripPlanner)
    day = planner._fallback_day(_request(), 0, "2026-08-01", {"attraction_pois": []})
    assert day.attractions == []


def test_real_graph_budget_rejection_never_reaches_model_or_broad_search(monkeypatch, caplog):
    from types import SimpleNamespace
    planner = object.__new__(MultiAgentTripPlanner)
    attempts = []
    def stopped(keyword, _city):
        attempts.append(keyword)
        raise CallBudgetExceeded("Acceptance amap budget exhausted")
    planner.amap_service = SimpleNamespace(search_poi=stopped, get_weather=lambda _city: [])
    planner._build_rag_context = lambda _state: {"rag_context": ""}
    monkeypatch.setattr("app.agents.day_generation.get_llm", lambda **kw: pytest.fail("Budget rejection must stop before LLM"))
    planner.graph = planner._build_graph()
    request = _request().model_copy(update={"preferences": ["历史文化"]})
    with pytest.raises(CallBudgetExceeded) as error:
        planner.plan_trip(request)
    assert error.value.code == "OUTBOUND_BUDGET_EXHAUSTED"
    assert set(attempts) <= {"历史文化", request.accommodation, "当地美食 餐厅"}
    assert attempts.count("历史文化") == 1
    assert "缺少可验证坐标" not in caplog.text


def test_broad_search_budget_rejection_is_not_a_partial_candidate_result(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    planner.amap_service = MagicMock()
    def search(keyword, _city):
        if keyword == "历史文化": return []
        raise CallBudgetExceeded("Acceptance amap budget exhausted")
    planner.amap_service.search_poi.side_effect = search
    request = _request().model_copy(update={"preferences": ["历史文化"]})
    with pytest.raises(CallBudgetExceeded):
        planner._search_attractions({"request": request})
    assert planner.amap_service.search_poi.call_count <= 4


def test_plan_rejects_one_empty_day_even_when_other_days_have_verified_pois():
    planner = object.__new__(MultiAgentTripPlanner)
    request = TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-02", travel_days=2,
        transportation="公共交通", accommodation="经济型酒店",
    )
    verified = _day("B000A8UIN9")
    verified.date = "2026-08-01"
    empty = DayPlan(
        date="2026-08-02", day_index=1, description="测试", transportation="公共交通",
        accommodation="经济型酒店", attractions=[], meals=[],
    )
    planner.graph = MagicMock()
    planner.graph.invoke.return_value = {
        "trip_plan": TripPlan(
            city="北京", start_date="2026-08-01", end_date="2026-08-02",
            days=[verified, empty], overall_suggestions="测试",
        ),
        "attraction_pois": [_candidate()],
    }

    with pytest.raises(BizException) as exc:
        planner.plan_trip(request)

    assert exc.value.code == "TRUSTED_POI_UNAVAILABLE"


def test_daily_timeout_uses_real_poi_fallback_without_retry(monkeypatch, caplog):
    from langchain_core.runnables import RunnableLambda

    planner = object.__new__(MultiAgentTripPlanner)

    class _TimeoutLLM:
        def bind(self, **_kwargs):
            def _raise_timeout(_input):
                raise TimeoutError("request timeout")
            return RunnableLambda(_raise_timeout)

    monkeypatch.setattr(
        "app.agents.day_generation.get_llm", lambda **_kwargs: _TimeoutLLM()
    )
    trace = []
    day = planner._generate_one_day(
        "测试",
        0,
        "2026-08-01",
        _request(),
        {
            "attraction_pois": [_candidate()],
            "trace_callback": lambda event, payload: trace.append((event, payload)),
        },
    )

    assert day.generation_mode == "fallback"
    assert day.fallback_reason == "timeout"
    assert [item.poi_id for item in day.attractions] == ["B000A8UIN9"]
    plan = TripPlan(
        city="北京", start_date="2026-08-01", end_date="2026-08-01", days=[day], overall_suggestions="测试"
    )
    assert evaluate_plan(plan, 1).degraded_days == [0]
    result = next(payload for event, payload in trace if event == "llm_day_result")
    assert result["day_index"] == 0
    assert result["outcome"] == "fallback"
    assert result["reason"] == "timeout"
    assert result["error_type"] == "TimeoutError"
    assert "error_type=TimeoutError" in caplog.text


def test_streamed_day_response_records_only_first_non_empty_token():
    from langchain_core.messages import AIMessageChunk

    class _Stream:
        @staticmethod
        async def astream(_payload):
            for chunk in [AIMessageChunk(content=""), AIMessageChunk(content="{"), AIMessageChunk(content="}")]:
                yield chunk

    first_tokens = []
    response = MultiAgentTripPlanner._stream_day_response(
        _Stream(), {"query": "测试"}, lambda: first_tokens.append("seen")
    )

    assert response.content == "{}"
    assert first_tokens == ["seen"]


def test_four_daily_tasks_start_concurrently(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "llm_concurrency", 4)
    planner = object.__new__(MultiAgentTripPlanner)
    planner._build_day_base_info = lambda *_args: "基础信息"
    barrier = Barrier(4)
    started = []

    def _generate(_query, index, current_date, request, _state):
        started.append(index)
        barrier.wait(timeout=1)
        return planner._fallback_day(
            request, index, current_date, {"attraction_pois": [_candidate()]}, fallback_reason="timeout"
        )

    planner._generate_one_day = _generate
    request = TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-04", travel_days=4,
        transportation="公共交通", accommodation="经济型酒店",
    )

    result = planner._generate_trip_plan({"request": request, "attraction_pois": [_candidate()]})

    assert sorted(started) == [0, 1, 2, 3]
    assert len(result["trip_plan"].days) == 4


def test_daily_rag_context_receives_current_user_id():
    planner = object.__new__(MultiAgentTripPlanner)
    rag = MagicMock()
    rag.build_rag_context.return_value = ""
    with patch("app.services.rag_service.get_rag_service", return_value=rag):
        result = planner._build_rag_context({"request": _request(), "user_id": 42})
    assert result == {"rag_context": ""}
    rag.build_rag_context.assert_called_once_with(
        _request(), top_k=2, max_chunk_chars=600, user_id=42, candidate_pois=[]
    )


def test_day_base_info_does_not_repeat_all_attraction_candidates():
    """每日候选已单独注入，公共 prompt 不应重复携带所有景点。"""
    planner = object.__new__(MultiAgentTripPlanner)
    with patch("app.services.rag_service.get_rag_service") as get_rag:
        get_rag.return_value.build_rag_context.return_value = ""
        base_info = planner._build_day_base_info(
            _request(),
            {
                "user_id": 42,
                "attraction_pois": [_candidate()],
                "hotel_pois": [],
                "weather_info": [],
            },
        )
    assert "故宫博物院" not in base_info


def test_attraction_search_broadens_narrow_preference_for_multi_day_plan(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    planner.amap_service = MagicMock()

    def poi(index: int) -> POIInfo:
        return POIInfo(id=f"B{index:04d}", name=f"景点{index}", city="北京", type="风景名胜",
            address=f"地址{index}", location=Location(longitude=116.3 + index / 1000, latitude=39.9))

    planner.amap_service.search_poi.side_effect = lambda keyword, _city: (
        [poi(1), poi(2)] if keyword == "历史文化" else [poi(index) for index in range(3, 9)]
    )
    rag = MagicMock()
    rag.get_knowledge_attractions.return_value = []
    monkeypatch.setattr("app.services.rag_service.get_rag_service", lambda: rag)
    request = TripRequest(city="北京", start_date="2026-08-01", end_date="2026-08-04", travel_days=4,
        transportation="公共交通", accommodation="经济型酒店", preferences=["历史文化"])

    result = planner._search_attractions({"request": request})

    assert len(result["attraction_pois"]) == 8
    assert planner.amap_service.search_poi.call_args_list[1].args == ("景点", "北京")
    assert all(planner._split_pois_for_days(result["attraction_pois"], 4))
