"""历史行程增量改排的候选隔离与预算回算测试。"""

from app.agents.trip_planner_agent import MultiAgentTripPlanner
from app.models.schemas import Attraction, DayPlan, Location, Meal, POIInfo, TripPlan, TripRequest


def _request() -> TripRequest:
    return TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-02", travel_days=2,
        transportation="公共交通", accommodation="经济型酒店", preferences=["历史文化"],
    )


def _attraction(poi_id: str, name: str) -> Attraction:
    return Attraction(
        poi_id=poi_id, name=name, address="北京", location=Location(longitude=116.3, latitude=39.9),
        visit_duration=120, description="测试", ticket_price=10,
    )


def _plan() -> TripPlan:
    return TripPlan(
        city="北京", start_date="2026-08-01", end_date="2026-08-02", overall_suggestions="测试",
        days=[
            DayPlan(date="2026-08-01", day_index=0, description="第一天", transportation="公共交通", accommodation="酒店", attractions=[_attraction("old", "旧景点")], meals=[]),
            DayPlan(date="2026-08-02", day_index=1, description="第二天", transportation="公共交通", accommodation="酒店", attractions=[_attraction("other", "其它日期景点")], meals=[]),
        ],
    )


def test_revise_trip_day_excludes_other_days_and_recalculates_budget(monkeypatch):
    """改排候选不能复用其它日期的 POI，且写回后预算不保留旧总额。"""
    agent = object.__new__(MultiAgentTripPlanner)
    fresh = [
        POIInfo(id="other", name="其它日期景点", type="景点", address="北京", location=Location(longitude=116.31, latitude=39.91)),
        POIInfo(id="new", name="新博物馆", type="景点", address="北京", location=Location(longitude=116.32, latitude=39.92)),
    ]
    monkeypatch.setattr(agent, "_search_attractions", lambda _state: {"attraction_pois": fresh})
    captured = {}

    def _generate(_query, day_index, current_date, request, state):
        captured["candidate_ids"] = [poi.id for poi in state["attraction_pois"]]
        return DayPlan(
            date=current_date, day_index=day_index, description="室内改排", transportation=request.transportation,
            accommodation=request.accommodation, attractions=[_attraction("new", "新博物馆")],
            meals=[Meal(type="breakfast", name="早", estimated_cost=20), Meal(type="lunch", name="午", estimated_cost=40), Meal(type="dinner", name="晚", estimated_cost=60)],
        )

    monkeypatch.setattr(agent, "_generate_one_day", _generate)
    plan = _plan()
    plan.budget = None
    revised = agent.revise_trip_day(_request(), plan, 0, "下雨改室内", user_id=7)

    assert captured["candidate_ids"] == ["old", "new"]
    assert revised.days[0].attractions[0].poi_id == "new"
    assert revised.days[1].attractions[0].poi_id == "other"
    assert revised.budget is not None
    assert revised.budget.total_meals == 120


def test_day_preferences_reach_map_and_planner_without_changing_original_request(monkeypatch):
    from types import SimpleNamespace

    planner = object.__new__(MultiAgentTripPlanner)
    request = _request()
    queries = []
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: queries.append((keyword, city)) or [])
    monkeypatch.setattr(planner, "_search_attractions", lambda state: {"attraction_pois": []})
    plan = _plan()

    def generate(query, index, date, original, state):
        assert "留出休息时间" in query
        assert "优先安排火锅" in query
        assert "无匹配不得声称已满足" in query
        return plan.days[index]

    monkeypatch.setattr(planner, "_generate_one_day", generate)
    planner.revise_trip_day(request, plan, 1, "第二天别太累，想吃火锅，备注不要发到地图", user_id=7)
    assert queries == [("火锅 餐厅", "北京")]
    assert request.preferences == ["历史文化"]


def test_only_target_day_windows_decide_restaurant_dispatch(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    request, plan = _request(), _plan()
    request.planning_input = type(request.planning_input).model_validate({
        "day_windows": [{"day_index": 0, "start": "14:30", "end": "17:00"}]})
    monkeypatch.setattr(planner, "_search_attractions", lambda state: {"attraction_pois": []})
    calls = []
    monkeypatch.setattr(planner, "_search_restaurants", lambda state: calls.append(state) or {})
    monkeypatch.setattr(planner, "_generate_one_day", lambda *args: plan.days[0].model_copy(deep=True))
    planner.revise_trip_day(request, plan, 0, "第一天只调整游览节奏")
    assert not calls


def test_explicit_hotel_change_on_single_day_needs_a_real_replacement(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from app.core.exceptions import BizException
    from app.models.schemas import Hotel

    planner = object.__new__(MultiAgentTripPlanner)
    request, plan = _request(), _plan()
    request.travel_days = 1
    request.end_date = plan.end_date = request.start_date
    plan.days = plan.days[:1]
    plan.days[0].hotel = Hotel(name="原酒店")
    candidates = []
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: candidates)
    monkeypatch.setattr(planner, "_search_attractions", lambda state: {"attraction_pois": []})
    monkeypatch.setattr(planner, "_search_restaurants", lambda state: {})
    monkeypatch.setattr(planner, "_generate_one_day", lambda *args: plan.days[0].model_copy(deep=True))
    with pytest.raises(BizException, match="替代酒店"):
        planner.revise_trip_day(request, plan, 0, "第一天换酒店")
    assert plan.days[0].hotel.name == "原酒店"
    candidates.append(POIInfo(id="new", name="新酒店", type="酒店", address="北京",
                              location=Location(longitude=116.3, latitude=39.9)))
    planner.revise_trip_day(request, plan, 0, "第一天换酒店")
    assert plan.days[0].hotel.name == "新酒店"
