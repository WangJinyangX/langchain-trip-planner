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


def test_new_meal_instruction_overrides_only_old_food_preferences(monkeypatch):
    from types import SimpleNamespace

    planner = object.__new__(MultiAgentTripPlanner)
    request, plan = _request(), _plan()
    request.preferences = ["火锅", "历史文化", "不吃海鲜，餐厅需无障碍"]
    queries = []
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: queries.append((keyword, city)) or [])
    monkeypatch.setattr("app.services.rag_service.get_rag_service",
                        lambda: SimpleNamespace(get_knowledge_attractions=lambda *a, **kw: []))

    def generate(query, index, date, effective, state):
        assert effective.preferences == ["历史文化", "不吃海鲜，餐厅需无障碍", "素食 餐厅"]
        assert "旅行偏好: 历史文化,不吃海鲜，餐厅需无障碍,素食 餐厅" in query and "火锅" not in query
        return plan.days[index].model_copy(deep=True)

    monkeypatch.setattr(planner, "_generate_one_day", generate)
    unchanged = plan.days[0].model_dump()
    planner.revise_trip_day(request, plan, 1, "第二天想吃素食，备注不要发到地图", user_id=7)
    assert ("素食 餐厅", "北京") in queries
    assert all("海鲜" not in keyword and "火锅" not in keyword and "备注" not in keyword for keyword, _ in queries)
    assert request.preferences == ["火锅", "历史文化", "不吃海鲜，餐厅需无障碍"]
    assert plan.days[0].model_dump() == unchanged


def test_revision_does_not_overflow_an_already_full_preference_list(monkeypatch):
    planner = object.__new__(MultiAgentTripPlanner)
    request, plan = _request(), _plan()
    request.preferences = [f"主题{i}" for i in range(12)]
    monkeypatch.setattr(planner, "_search_attractions", lambda state: {})
    monkeypatch.setattr(planner, "_search_restaurants", lambda state: {})

    def generate(query, index, date, effective, state):
        assert TripRequest.model_validate(effective.model_dump()).preferences == request.preferences
        assert "优先安排早茶" in query
        return plan.days[index].model_copy(deep=True)

    monkeypatch.setattr(planner, "_generate_one_day", generate)
    planner.revise_trip_day(request, plan, 1, "第二天想吃早茶")


def test_meal_correction_and_negation_only_use_the_current_positive_choice():
    from app.services.assistant_intent import revision_preferences
    for text in ("不要再安排火锅，想吃素食", "不想吃火锅，想吃素食", "第二天想吃火锅，改为想吃素食"):
        assert revision_preferences(text) == {"meal_keyword": "素食"}
    assert revision_preferences("不要再安排火锅") == {}
    assert revision_preferences("想吃火锅，不想吃火锅") == {}


def test_explicit_revision_with_only_a_negation_does_not_query_the_rejected_tag(monkeypatch):
    from types import SimpleNamespace

    planner = object.__new__(MultiAgentTripPlanner)
    request, plan = _request(), _plan()
    request.preferences = ["火锅", "不吃海鲜，餐厅需无障碍"]
    queries = []
    planner.amap_service = SimpleNamespace(search_poi=lambda keyword, city: queries.append(keyword) or [])
    monkeypatch.setattr("app.services.rag_service.get_rag_service",
                        lambda: SimpleNamespace(get_knowledge_attractions=lambda *a, **kw: []))

    def generate(query, index, date, effective, state):
        assert effective.preferences == ["不吃海鲜，餐厅需无障碍"]
        assert "<change_request>第二天不要再安排火锅</change_request>" in query
        return plan.days[index].model_copy(deep=True)

    monkeypatch.setattr(planner, "_generate_one_day", generate)
    planner.revise_trip_day(request, plan, 1, "第二天不要再安排火锅")
    assert "当地美食 餐厅" in queries
    assert all("火锅" not in key and "海鲜" not in key for key in queries)


def test_meal_drafts_use_new_identity_without_invalidating_unrelated_revisions():
    from types import SimpleNamespace
    from app.services.durable_execution import input_hash

    # Frozen v0.4.2 hashes for empty plan/request documents and the exact instructions below.
    document = SimpleNamespace(model_dump=lambda **kwargs: {})
    assert input_hash(document, document, "第二天想吃早茶", 1) != "9b235f603b157c233db9276e16cbcc81a563d0161fb673792d2d9fcfda0d46c5"
    assert input_hash(document, document, "不要再安排火锅", 1) != "b1b465327a7ac33ec03d2034e1c240457365467868b608915586edca9c4d0c38"
    assert input_hash(document, document, "第二天调整节奏", 1) == "2e6452b938b4f2c3f8c9edb54c9d60ee7841bb9c131e35fcd853dad22032b9a7"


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
