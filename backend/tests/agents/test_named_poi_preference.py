from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agents.candidates import split_pois_for_days
from app.agents.trip_planner_agent import MultiAgentTripPlanner
from app.models.schemas import DayPlanDraft, POIInfo, TripRequest
from app.services.assistant_intent import named_attraction_preference
from app.services.durable_execution import checkpoint_compatible
from app.services.planning_constraints import finalize_plan


def park(poi_id, name, city="杭州", longitude=120.13):
    return POIInfo(id=poi_id, name=name, type="公园", address=city, city=city,
                   location={"longitude": longitude, "latitude": 30.20})


@pytest.mark.parametrize(("condition", "expected"), [
    ("available", "hupao"),
    ("closed", "forest"),
    ("required_conflict", "forest"),
    ("excluded", "forest"),
    ("ambiguous", "forest"),
    ("wrong_city", "forest"),
])
def test_named_preference_survives_model_omission_only_when_feasible(monkeypatch, condition, expected):
    preferred = park("hupao", "虎跑公园", longitude=120.14)
    forest = park("forest", "森林公园-亲水平台")
    broad = [forest, *[park(f"other-{i}", f"备选公园{i}", longitude=longitude)
                       for i, longitude in enumerate((120.11, 120.12, 120.15, 120.16))]]
    matches = ({"ambiguous": [preferred, park("hupao-2", "虎跑公园")],
                "wrong_city": [park("other-city", "虎跑公园", "宁波")]}
               .get(condition, [preferred]))
    queries = []

    def search(keyword, city):
        assert city == "杭州"
        queries.append(keyword)
        return matches if keyword == "虎跑公园" else broad

    planner = object.__new__(MultiAgentTripPlanner)
    planner.amap_service = SimpleNamespace(
        search_poi=search,
        plan_route_by_locations=lambda *_args, **_kwargs: {"duration": 600, "distance": 800, "walking_distance": 800},
    )
    monkeypatch.setattr("app.services.rag_service.get_rag_service",
                        lambda: SimpleNamespace(get_knowledge_attractions=lambda *_args, **_kwargs: []))
    monkeypatch.setattr(planner, "_build_day_base_info", lambda *_args: "")
    date = "2026-12-07"
    request = TripRequest(
        city="杭州", start_date=date, end_date=date, travel_days=1,
        transportation="步行", accommodation="不住宿", preferences=["自然风光"],
        free_text_input="只安排1个景点，优先去虎跑公园。",
        constraints={"must_visit": [forest.name] if condition == "required_conflict" else [],
                     "avoid": [preferred.name] if condition == "excluded" else []},
        planning_input={"day_start": "13:00", "day_end": "16:00",
                        "attraction_count": {"scope": "daily", "mode": "exact", "count": 1}},
    )
    if condition == "closed":
        request.planning_input.opening_windows.append({
            "poi_id": preferred.id, "date": date, "closed": True, "source": "official_fixture",
            "observed_at": datetime.now(timezone.utc).isoformat(), "confirmed": True,
        })

    seen = []

    def generate(query, index, current_date, req, state):
        seen.append(query)
        # Keep model output deliberately fixed so the test exercises production completion.
        draft = DayPlanDraft(attractions=[{"poi_id": forest.id}])
        return planner._build_day_plan_from_draft(draft, index, current_date, req, state)

    monkeypatch.setattr(planner, "_generate_one_day", generate)
    request_state = {"request": request}
    candidates = planner._search_attractions(request_state)
    plan = planner._generate_trip_plan({**request_state, **candidates})["trip_plan"]
    quality = finalize_plan(plan, request, planner.amap_service, enhanced=True)

    assert [p.poi_id for p in plan.days[0].attractions] == [expected]
    assert quality["attraction_count_checks"][0]["met"] is True
    assert plan.days[0].attractions[0].optional is True
    if condition == "available":
        assert "poi_id=hupao |" in seen[0]
        assert queries.count("虎跑公园") == 1
    elif condition == "excluded":
        assert "虎跑公园" not in queries


def test_preferred_place_is_allocated_to_a_day_when_it_is_not_known_closed():
    preferred = park("hupao", "虎跑公园")
    alternate = park("forest", "森林公园-亲水平台", longitude=120.12)
    request = TripRequest(city="杭州", start_date="2026-12-07", end_date="2026-12-08", travel_days=2,
                          transportation="步行", accommodation="不住宿")
    request.planning_input.opening_windows.append({
        "poi_id": preferred.id, "date": request.start_date, "closed": True, "source": "official_fixture",
        "observed_at": datetime.now(timezone.utc).isoformat(), "confirmed": True,
    })

    days = split_pois_for_days([preferred, alternate], 2, request=request, preferred_id=preferred.id)

    assert days == [[alternate], [preferred]]


@pytest.mark.parametrize(("text", "expected"), [
    ("希望优先去「虎跑公园」。", "虎跑公园"),
    ("优先去虎跑公园，但不要去虎跑公园。", None),
    ("优先去虎跑公园，首选净慈寺。", None),
    ("不必优先去虎跑公园。", None),
])
def test_only_unambiguous_positive_preference_dispatches_named_search(text, expected):
    assert named_attraction_preference(text) == expected


@pytest.mark.parametrize(("stage", "compatible"), [
    ("attractions:digest", False), ("day_draft:2026-12-07", False), ("draft", False), ("schedule", False),
    ("routes", True), ("hotels:digest", True), ("restaurants:digest", True), ("weather:digest", True),
])
def test_preference_policy_recomputes_dependent_checkpoints_but_preserves_raw_facts(stage, compatible):
    prior = {"rules": "time-windows-v12-fact-recovery", "generation": "day-candidates-v3-single-day-count",
             "model": "fixture", "prompt": "same", "schema": "planning-v1"}
    current = {**prior, "generation": "day-candidates-v4-named-preference"}

    assert checkpoint_compatible(stage, prior, current) is compatible
    assert not checkpoint_compatible(stage, prior, {**current, "model": "different"})


@pytest.mark.parametrize(("stage", "compatible"), [
    ("attractions:digest", True), ("hotels:digest", True), ("restaurants:digest", True), ("weather:digest", True),
    ("day_draft:2026-12-07", False), ("draft", False), ("routes", False), ("schedule", False),
])
def test_meal_policy_preserves_provider_results_not_old_candidate_filtered_draft(stage, compatible):
    old = {"rules": "time-windows-v12-fact-recovery", "generation": "day-candidates-v4-named-preference",
           "model": "fixture", "prompt": "same", "schema": "planning-v1"}
    new = {**old, "generation": "day-candidates-v5-meal-coverage"}
    assert checkpoint_compatible(stage, old, new) is compatible
    assert not checkpoint_compatible(stage, old, {**new, "model": "different"})
