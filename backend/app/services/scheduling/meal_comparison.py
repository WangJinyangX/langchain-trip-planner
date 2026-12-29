"""Explain omitted meals against the exact day model, without more provider calls."""
from datetime import datetime, timezone
from time import monotonic

from ..execution import remaining
from ..route_facts import current, instant
from .constraints import effective_locks, fact_current


def _over_budget(request, cents):
    total = request.budget_total
    limit = request.planning_input.budget_cents
    return (total is not None and cents > total * 100) or (limit is not None and cents > limit)


def validate_meal_preview(plan, request, quality, allowed_days, requested_meal):
    from ...core.exceptions import BizException
    index = next(iter(allowed_days))
    day = plan.days[index]
    if not any(row["activity_id"] == requested_meal and row["kind"] == "meal" for row in day.timeline):
        raise BizException("未能保留指定餐次，请调整要求后再预览", status_code=409, code="MEAL_UNAVAILABLE")
    limit = request.constraints.max_inter_stop_walking_km
    walking = quality["day_checks"][index]["inter_stop_walking_km"]
    if (_over_budget(request, quality["cost_summary"]["known_total_cents"])
            or (limit is not None and (walking is None or walking > limit))
            or not quality["rules_passed"] or any(not check["met"] for check in quality.get("attraction_count_checks", []))):
        raise BizException("保餐提案未满足行程约束，请调整要求后再预览", status_code=409, code="MEAL_CONSTRAINT_UNMET")


def lock_requested_meal(plan, request, instruction, allowed_days):
    """The editable one-day proposal asks for a meal, never a client-supplied POI."""
    from ...core.exceptions import BizException
    if len(allowed_days) != 1:
        return None
    labels = {"早餐": "breakfast", "午餐": "lunch", "晚餐": "dinner", "小吃": "snack"}
    kind = next((kind for label, kind in labels.items() if instruction.startswith(f"优先安排{label}，")), None)
    if not kind:
        return None
    day = plan.days[next(iter(allowed_days))]
    meal = next((m for m in day.meals if m.type == kind and m.poi_id and m.location), None)
    if not meal:
        raise BizException("本次未取得指定餐次的可信候选，请调整要求后再预览", status_code=409, code="MEAL_UNAVAILABLE")
    if not any(lock.get("activity_id") == meal.activity_id for lock in effective_locks(request.planning_input)):
        request.planning_input._execution_locks.append({"activity_id": meal.activity_id, "mode": "content"})
    return meal.activity_id


def meal_gaps(day, request):
    from ..plan_quality import expected_meal_types
    expected = expected_meal_types(request, day.day_index, day.date)
    covered = {fact["type"] for fact in request.planning_input.meal_resolutions
               if fact.get("day_index") == day.day_index and fact_current(fact, "verification")}
    candidates = [m for m in day.meals if m.type in expected - covered and m.poi_id]
    missing = [{"type": kind, "activity_id": "", "reason": "no_candidate",
                "action": "请补充餐厅或确认自理用餐"}
               for kind in sorted(expected - covered - {m.type for m in candidates})]
    return candidates, missing


def _selection(solver, nodes, presence, starts):
    return {node["activity_id"]: solver.value(starts[i])
            for i, node in enumerate(nodes) if solver.value(presence[i])}


def _difference(day, request, nodes, before, after, instant_at):
    cost = {m.activity_id: m.estimated_cost for m in day.meals}
    cost.update({a.activity_id: a.ticket_price or (80 if a.price_source == "unknown" else 0)
                 for a in day.attractions})
    kinds = {m.activity_id: m.type for m in day.meals}
    changes = []
    for node in nodes:
        key = node["activity_id"]
        if before.get(key) == after.get(key):
            continue
        changes.append(dict(activity_id=key, title=node["title"], type=kinds.get(key, node["kind"]),
                            before=instant_at(before[key]) if key in before else None,
                            after=instant_at(after[key]) if key in after else None))
    delta = sum(cost.get(key, 0) * (int(key in after) - int(key in before)) for key in cost)
    return dict(changes=changes, estimated_delta_cents=delta * request.traveler_count * 100)


def compare_meals(day, request, candidates, report, model, solver, nodes, presence, starts,
                  literals, travels, edge_keys, connections, cache, incomplete, deadline, instant_at, expiry):
    from ortools.sat.python import cp_model

    before = _selection(solver, nodes, presence, starts)
    indices = {n["activity_id"]: i for i, n in enumerate(nodes)}
    facts = [cache["_route_facts"][key] for key in set(edge_keys.values()) | connections if key]
    expiry = min([instant(f["expires_at"]) for f in facts if f.get("observed_at")] +
                 ([expiry] if expiry else []), default=None)
    for meal in candidates:
        if meal.activity_id not in report["omitted_activity_ids"]:
            continue
        row = dict(activity_id=meal.activity_id, type=meal.type, title=meal.name,
                   reason="insufficient_facts", action="该餐厅未安排，需就近用餐并重新核验")
        report["unmet_meals"].append(row)
        budget = min(remaining(), deadline - monotonic(), 0.2)
        if budget <= 0:
            row.update(reason="solver_timeout", solver_status="UNKNOWN")
            continue
        # Empty windows were eliminated before forming the circuit. Forcing such
        # a candidate contradicts that exact presolve decision.
        trial = model.clone()
        index = indices.get(meal.activity_id)
        trial.add(presence[index] == 1 if index is not None else False)
        alt = cp_model.CpSolver()
        alt.parameters.num_search_workers = 1
        alt.parameters.random_seed = 0
        alt.parameters.max_time_in_seconds = budget
        status = alt.solve(trial)
        remaining()
        row["solver_status"] = alt.status_name(status)
        if status == cp_model.UNKNOWN:
            row["reason"] = "solver_timeout"
            continue
        if expiry and expiry <= datetime.now(timezone.utc):
            continue
        row["expires_at"] = expiry.isoformat() if expiry else None
        complete = not incomplete and all(known for _, known in travels.values()) and all(current(f) for f in facts)
        if status == cp_model.INFEASIBLE and complete:
            row["reason"] = "candidate_conflict"
        if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            continue
        after = _selection(alt, nodes, presence, starts)
        visits = sorted((i+1 for i, n in enumerate(nodes) if n["kind"] == "attraction"
                         and n["activity_id"] in after), key=lambda i: after[nodes[i-1]["activity_id"]])
        limit = request.constraints.max_inter_stop_walking_km
        if limit is not None:
            legs = [(left, right) for left, right in zip(visits, visits[1:])]
            legs = [cache["_route_facts"][edge_keys[pair]] for pair in legs if edge_keys[pair]]
            if any(not current(f) or "walking_distance" not in f for f in legs):
                continue
            if sum(f["walking_distance"] for f in legs) > limit * 1000:
                row["reason"] = "walking_exceeded"
                continue
        diff = _difference(day, request, nodes, before, after, instant_at)
        diff["attraction_count"] = len(visits)
        diff["route_delta_minutes"] = sum(travels[key][0] * (alt.value(lit) - solver.value(lit))
                                          for key, lit in literals.items())
        last = next(i for i in range(1, len(nodes)+1) if alt.value(literals[i, 0]))
        diff["finish_at"] = instant_at(alt.value(starts[last-1]) + nodes[last-1]["duration"] + travels[last, 0][0])
        row.update(reason="feasible_tradeoff", facts_complete=complete, alternative=diff)


def check_trip_limits(plan, request, schedules, allowed_days, total_cents):
    """Filter each independent day comparison once the final trip cost is known."""
    count = request.planning_input.attraction_count
    visits = sum(len(day.attractions) for day in plan.days)
    rows = []
    for day, schedule in zip(plan.days, schedules):
        meals = [dict(row) for row in schedule.get("unmet_meals", [])]
        for meal in meals:
            if meal.get("expires_at") and instant(meal["expires_at"]) <= datetime.now(timezone.utc):
                meal.pop("alternative", None)
                meal.update(reason="insufficient_facts", action="对比事实已过期，请重新核验")
            diff = meal.get("alternative")
            if diff:
                new_count = diff["attraction_count"]
                if count and count.scope == "trip":
                    new_count += visits - len(day.attractions)
                if getattr(day, "schedule_stale", False) or schedule["status"] not in {"feasible", "unverified"}:
                    meal["reason"] = "insufficient_facts"
                elif _over_budget(request, total_cents + diff["estimated_delta_cents"]):
                    meal["reason"] = "budget_exceeded"
                elif count and (new_count > count.count or (count.mode == "exact" and new_count != count.count)):
                    meal["reason"] = "count_conflict"
                if meal["reason"] != "feasible_tradeoff":
                    meal.pop("alternative")
            rows.append({"day_index": day.day_index, **meal})
        if meals:
            schedule["unmet_meals"] = meals
            if day.day_index in allowed_days:
                day.feasibility["unmet_meals"] = meals
    return rows
