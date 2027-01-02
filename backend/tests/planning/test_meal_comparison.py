from datetime import datetime, timezone

import pytest

from app.models.schemas import Meal
from app.services import durable_execution
from app.services.planning_constraints import finalize_plan
from app.services.time_planner import solve_day
from test_time_planner import Routes, scenario


def competing():
    request, plan = scenario([["A"]])
    day = plan.days[0]
    request.planning_input.day_start = "09:00"
    request.planning_input.day_end = "13:00"
    day.attractions[0].visit_duration = 105
    day.meals = [
        Meal(type="breakfast", activity_id="early", name="早餐店", poi_id="e", estimated_cost=60,
             location={"longitude": 116.7, "latitude": 39.9}),
        Meal(type="lunch", activity_id="noon", name="午餐店", poi_id="n", estimated_cost=20,
             location={"longitude": 116.6, "latitude": 39.9}),
    ]
    for meal in day.meals:
        request.planning_input.opening_windows.append({
            "poi_id": meal.poi_id, "date": day.date, "windows": [{"start": "08:00", "end": "14:00"}],
            "confirmed": True, "source": "fixture", "observed_at": datetime.now(timezone.utc).isoformat()})
    return request, plan


class Directed(Routes):
    def plan_route_by_locations(self, left, right, **kwargs):
        self.calls += 1
        return {"duration": 1200 if right.longitude == 116.7 else 600,
                "distance": 1000, "walking_distance": 100}


def test_locked_meal_uses_existing_directed_matrix_and_preserves_main_solution():
    request, plan = competing()
    routes = Directed()
    day = plan.days[0]
    request.planning_input.locks = [{"activity_id": day.attractions[0].activity_id, "mode": "content"}]
    _, report, order = solve_day(day, request, routes)
    assert routes.calls == 12
    assert order == [day.attractions[0].activity_id, "noon"]
    gap, = report["unmet_meals"]
    assert gap["reason"] == "feasible_tradeoff" and gap["facts_complete"]
    diff = gap["alternative"]
    assert diff["estimated_delta_cents"] == 4000 and diff["route_delta_minutes"] == 10
    changes = {row["activity_id"]: row for row in diff["changes"]}
    assert changes["early"]["after"][11:16] == "09:20"
    assert changes["noon"]["after"] is None
    assert changes[day.attractions[0].activity_id]["after"][11:16] == "10:00"


@pytest.mark.parametrize("last_entry, fits", [("09:15", False), ("09:20", True)])
def test_breakfast_last_entry_applies_to_comparison_and_locked_schedule(last_entry, fits):
    request, plan = competing()
    day = plan.days[0]
    opening = next(f for f in request.planning_input.opening_windows if f["poi_id"] == "e")
    opening["last_entry"] = last_entry
    _, report, _ = solve_day(day, request, Directed())
    gap, = report["unmet_meals"]
    if fits:
        assert gap["reason"] == "feasible_tradeoff" and gap["facts_complete"]
        breakfast = next(row for row in gap["alternative"]["changes"] if row["activity_id"] == "early")
        assert breakfast["after"][11:16] == "09:20"
    else:
        assert gap["solver_status"] == "INFEASIBLE"
        assert gap["reason"] == "candidate_conflict" and "alternative" not in gap

    request.planning_input.locks = [{"activity_id": "early", "mode": "content"}]
    timeline, report, order = solve_day(day, request, Directed())
    if fits:
        assert next(row for row in timeline if row["activity_id"] == "early")["start_at"][11:16] == "09:20"
    else:
        assert report["solver_status"] == "INFEASIBLE" and not timeline and order is None


@pytest.mark.parametrize("missing", [False, True])
def test_only_complete_infeasible_trial_can_claim_conflict(missing):
    request, plan = competing()
    day = plan.days[0]
    request.planning_input.locks = [{"activity_id": day.attractions[0].activity_id, "mode": "time",
                                     "start_at": day.date+"T09:10:00+08:00", "end_at": day.date+"T10:55:00+08:00"}]
    if missing:
        request.planning_input.opening_windows.pop(1)
    timeline, report, _ = solve_day(day, request, Directed())
    assert next(row for row in timeline if row["kind"] == "attraction")["start_at"][11:16] == "09:10"
    gap, = report["unmet_meals"]
    assert gap["solver_status"] == "INFEASIBLE" and "alternative" not in gap
    assert gap["reason"] == ("insufficient_facts" if missing else "candidate_conflict")


@pytest.mark.parametrize("cents, yuan, fits", [(27999, None, False), (28000, None, True), (None, 279, False)])
def test_budget_applies_to_all_travelers_and_no_over_budget_offer(cents, yuan, fits):
    request, plan = competing()
    request.traveler_count = 2
    request.planning_input.budget_cents = cents
    request.budget_total = yuan
    quality = finalize_plan(plan, request, Directed(), enhanced=True)
    assert quality["cost_summary"]["known_total_cents"] == 20000
    for result in (quality, quality["schedule_checks"][0], plan.days[0].feasibility):
        gap, = result["unmet_meals"]
        assert gap["reason"] == ("feasible_tradeoff" if fits else "budget_exceeded")
        assert ("alternative" in gap) is fits
    assert quality["facts_complete"] is False


def test_comparison_deadline_and_absent_candidate_are_distinct(monkeypatch):
    request, plan = competing()
    monkeypatch.setattr("app.services.scheduling.meal_comparison.monotonic", lambda: float("inf"))
    _, report, _ = solve_day(plan.days[0], request, Directed())
    gap, = report["unmet_meals"]
    assert gap["reason"] == "solver_timeout" and "alternative" not in gap
    plan.days[0].meals.pop(0)
    _, report, _ = solve_day(plan.days[0], request, Directed())
    gap, = report["unmet_meals"]
    assert gap["reason"] == "no_candidate" and gap["type"] == "breakfast"


@pytest.mark.parametrize("rules", ["time-windows-v12-fact-recovery", "time-windows-v13-meal-comparison"])
def test_previous_rules_reuse_paid_facts_but_not_old_explanation(rules):
    current = durable_execution.compatibility()
    previous = {**current, "rules": rules}
    for stage in ("routes", "draft", "restaurants:abc"):
        assert durable_execution.checkpoint_compatible(stage, previous, current)
    assert not durable_execution.checkpoint_compatible("schedule_day:0:abc", previous, current)


def test_priority_preview_selects_breakfast_and_does_not_override_user_time_lock():
    from app.services.scheduling.meal_comparison import lock_requested_meal
    request, plan = competing()
    request.planning_input.locks = [{"activity_id": "early", "mode": "time",
                                    "start_at": plan.start_date+"T09:30:00+08:00",
                                    "end_at": plan.start_date+"T10:00:00+08:00"}]
    assert lock_requested_meal(plan, request, "优先安排早餐，尽量选择早餐店", {0}) == "early"
    timeline, _, order = solve_day(plan.days[0], request, Directed())
    assert "early" in order and "noon" not in order
    assert next(row["start_at"][11:16] for row in timeline if row["activity_id"] == "early") == "09:30"


def test_preview_locks_only_trusted_meal_on_requested_day():
    from app.core.exceptions import BizException
    from app.services.scheduling.meal_comparison import lock_requested_meal
    request, plan = competing()
    untouched = plan.model_dump(mode="json")
    assert lock_requested_meal(plan, request, "不要优先安排早餐，改为午餐", {0}) is None
    with pytest.raises(BizException, match="可信候选"):
        lock_requested_meal(plan, request, "优先安排晚餐，尽量选择店名", {0})
    lock_requested_meal(plan, request, "优先安排早餐，尽量选择早餐店", {0})
    _, _, order = solve_day(plan.days[0], request, Directed())
    assert order == ["early", plan.days[0].attractions[0].activity_id]
    assert plan.model_dump(mode="json") == untouched


def test_new_preview_checks_fresh_price_before_returning_the_proposal():
    from app.core.exceptions import BizException
    from app.services.scheduling.meal_comparison import lock_requested_meal, validate_meal_preview
    request, plan = competing()
    request.budget_total = 140
    requested = lock_requested_meal(plan, request, "优先安排早餐，其他不变", {0})
    quality = finalize_plan(plan, request, Directed(), enhanced=True, allowed_days={0})
    validate_meal_preview(plan, request, quality, {0}, requested)
    request.budget_total = 139
    with pytest.raises(BizException, match="行程约束"):
        validate_meal_preview(plan, request, quality, {0}, requested)


def test_expired_alternative_route_is_not_an_estimate():
    request, plan = competing()
    class Stale(Directed):
        def plan_route_by_locations(self, left, right, **kwargs):
            value = super().plan_route_by_locations(left, right, **kwargs)
            if right.longitude == 116.7:
                value["observed_at"] = "2001-01-01T00:00:00Z"
            return value
    _, report, _ = solve_day(plan.days[0], request, Stale())
    gap, = report["unmet_meals"]
    assert gap["reason"] == "insufficient_facts" and "alternative" not in gap
