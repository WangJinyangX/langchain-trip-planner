"""LangGraph 数据节点并行回归：避免景点、天气、酒店查询退回串行。"""

from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

from app.agents.trip_planner_agent import MultiAgentTripPlanner
from app.models.schemas import TripPlan, TripRequest


def test_data_nodes_run_in_parallel_before_generation():
    planner = object.__new__(MultiAgentTripPlanner)
    completed = []
    parallel = Barrier(4)

    def delayed_node(name, payload):
        def node(_state):
            parallel.wait(timeout=3)
            completed.append(name)
            return payload
        return node

    planner._search_attractions = delayed_node("attractions", {"attraction_pois": []})
    planner._get_weather = delayed_node("weather", {"weather_info": [], "weather_notice": ""})
    planner._search_hotels = delayed_node("hotels", {"hotel_pois": []})
    planner._search_restaurants = delayed_node("restaurants", {"restaurant_pois": []})
    def rag_context(state):
        assert "attractions" in completed
        assert state["attraction_pois"] == []
        completed.append("rag")
        return {"rag_context": ""}
    planner._build_rag_context = rag_context
    planner._generate_trip_plan = lambda state: {
        "trip_plan": TripPlan(
            city=state["request"].city,
            start_date=state["request"].start_date,
            end_date=state["request"].end_date,
            days=[],
            overall_suggestions="测试",
        ),
        "error": False,
    }
    graph = planner._build_graph()
    request = TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-01", travel_days=1,
        transportation="公共交通", accommodation="经济型酒店",
    )

    result = graph.invoke({"request": request})

    assert set(completed) == {"attractions", "weather", "hotels", "restaurants", "rag"}
    assert result["trip_plan"].city == "北京"


def test_attraction_fallback_queries_run_in_parallel_and_do_not_rebuild_city_index(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    calls = []
    fallback = Barrier(3)

    class Amap:
        def search_poi(self, keyword, _city):
            if keyword != "历史文化":
                fallback.wait(timeout=3)
            # Failed provider calls are caught by the planner. Only count completed lookups.
            calls.append(keyword)
            return []

    rag = SimpleNamespace(get_knowledge_attractions=Mock(return_value=[]))
    monkeypatch.setattr("app.services.rag_service.get_rag_service", lambda: rag)
    planner.amap_service = Amap()
    planner._emit_progress = lambda *args: None
    request = TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-01", travel_days=1,
        transportation="公共交通", accommodation="经济型酒店", preferences=["历史文化"],
    )

    result = planner._search_attractions({"request": request})

    assert result == {"attraction_pois": []}
    assert set(calls) == {"历史文化", "景点", "博物馆", "公园"}
    rag.get_knowledge_attractions.assert_called_once_with("北京", ensure_city=False)


def test_avoided_knowledge_name_is_not_sent_to_map(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    keywords = []
    planner.amap_service = SimpleNamespace(search_poi=lambda name, city: keywords.append(name) or [])
    rag = SimpleNamespace(get_knowledge_attractions=lambda *a, **kw: ["北海公园", "故宫博物院"])
    monkeypatch.setattr("app.services.rag_service.get_rag_service", lambda: rag)
    request = TripRequest(city="北京", start_date="2026-08-01", end_date="2026-08-01", travel_days=1,
                          transportation="步行", accommodation="经济型酒店", constraints={"avoid": ["北海公园"]})
    planner._search_attractions({"request": request})
    assert "北海公园" not in keywords and keywords.count("故宫博物院") == 1


def test_first_attraction_lookup_timeout_keeps_existing_candidate_searches(monkeypatch):
    from app.models.schemas import Location, POIInfo

    planner = object.__new__(MultiAgentTripPlanner)
    trusted = POIInfo(id="recovered", name="北海公园", type="公园", address="北京",
                      location=Location(longitude=116.39, latitude=39.93))

    def search(keyword, city):
        assert city == "北京"
        if keyword == "城市观光":
            raise TimeoutError("provider timed out")
        return [trusted] if keyword == "公园" else []

    planner.amap_service = SimpleNamespace(search_poi=search)
    monkeypatch.setattr("app.services.rag_service.get_rag_service",
                        lambda: SimpleNamespace(get_knowledge_attractions=lambda city, ensure_city: []))
    request = TripRequest(city="北京", start_date="2026-12-06", end_date="2026-12-06",
                          travel_days=1, transportation="步行", accommodation="不需要住宿",
                          preferences=["城市观光"])

    result = planner._search_attractions({"request": request})

    assert result == {"attraction_pois": [trusted]}


def test_resume_refreshes_empty_attraction_checkpoint(monkeypatch):
    from app.models.schemas import Location, POIInfo

    planner = object.__new__(MultiAgentTripPlanner)
    trusted = POIInfo(id="recovered", name="北海公园", type="公园", address="北京",
                      location=Location(longitude=116.39, latitude=39.93))
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: [trusted])
    monkeypatch.setattr("app.services.rag_service.get_rag_service",
                        lambda: SimpleNamespace(get_knowledge_attractions=lambda city, ensure_city: []))
    monkeypatch.setattr("app.services.durable_execution.read_checkpoint",
                        lambda stage, digest: {"attraction_pois": []})
    request = TripRequest(city="北京", start_date="2026-12-06", end_date="2026-12-06",
                          travel_days=1, transportation="步行", accommodation="不需要住宿")

    assert planner._search_attractions({"request": request}) == {"attraction_pois": [trusted]}
