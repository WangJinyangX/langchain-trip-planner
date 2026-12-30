"""Bounded deterministic repair and an auditable, versioned quality report.

Only inter-attraction routes are measured. Meals and buffer are allowances,
not verified appointments. Missing upstream facts never become zero distances.
"""
from datetime import datetime
from itertools import permutations
from math import isfinite
import httpx

from ..models.schemas import TripPlan, TripRequest
from .plan_quality import evaluate_plan, recalculate_budget, transport_to_route_type
from .amap_mcp_client import AmapMCPError
from .execution import remaining

POLICY_VERSION = "constraints-v2"
MEAL_MINUTES = 90
BUFFER_MINUTES = 30


def name_key(value):
    return value.strip().casefold()


def _sync_day_summary(day, city, *, from_timeline=False, attractions_changed=True):
    if attractions_changed:
        day.theme = f"{city}景点游览" if day.attractions else f"{city}行程待调整"
    if from_timeline:
        items = []
        for row in day.timeline:
            if row["kind"] in {"attraction", "meal", "commitment"}:
                start = datetime.fromisoformat(row["start_at"]).strftime("%H:%M")
                end = datetime.fromisoformat(row["end_at"]).strftime("%H:%M")
                items.append(f"{start}–{end} {row['title']}")
        day.description = (f"时间轴安排：{'，'.join(items)}。" if items
                           else "当前没有已排入时间轴的游览、用餐或预约活动，请查看行程核验结果。")
    else:
        names = [attraction.name for attraction in day.attractions]
        day.description = f"本日最终安排：{'、'.join(names)}。" if names else "当前约束下未安排景点，请调整要求后重新核验。"
    # Free-form activity suggestions may still refer to removed or moved POIs.
    day.activities = []


def enforce_revision_reduction(plan, original, request, instruction, allowed_days):
    """Apply explicit quantity changes after restoring all protected activities."""
    from .assistant_intent import attraction_reduction
    from .attraction_names import resolve_name
    from .scheduling.constraints import effective_locks, confirmed
    from ..core.exceptions import BizException

    reduction = attraction_reduction(instruction)
    if reduction is None:
        return []
    inputs = request.planning_input
    protected = set(inputs.completed_activity_ids) | {lock.get("activity_id") for lock in effective_locks(inputs)}
    commitments = [c for c in inputs.commitments if confirmed(c)]
    protected |= {c.get("activity_id") for c in commitments}
    reserved_pois = {c.get("poi_id") for c in commitments if c.get("poi_id")}
    repairs = []
    for index in sorted(allowed_days):
        day = plan.days[index]
        limit = len(original.days[index].attractions) - reduction
        required = {a.poi_id for name in request.constraints.must_visit
                    if (a := resolve_name(name, day.attractions, day.city or plan.city)) is not None}
        removable = sorted((a for a in reversed(day.attractions)
            if a.optional and a.activity_id not in protected and a.poi_id not in required | reserved_pois),
            key=lambda a: a.priority)
        count = max(0, len(day.attractions) - limit)
        if limit < 1 or count > len(removable):
            raise BizException("无法按要求减少景点：需保留至少一个景点，以及必去、预约、锁定和范围外的活动",
                status_code=409, code="REVISION_CONSTRAINT_CONFLICT")
        for attraction in removable[:count]:
            day.attractions.remove(attraction)
            repairs.append({"day_index": index, "removed_poi_id": attraction.poi_id,
                "reason": "user_requested_attraction_reduction"})
        if count:
            _sync_day_summary(day, day.city or plan.city)
    return repairs


def refresh_saved_quality(plan, request, previous):
    """Upgrade name/display checks using saved route evidence; never rewrite a user's trip."""
    route_evidence = {}
    checks = {d["day_index"]: d for d in previous.get("day_checks", [])}
    for day in plan.days:
        legs = checks.get(day.day_index, {}).get("routes", [])
        for (left, right), leg in zip(zip(day.attractions, day.attractions[1:]), legs):
            if leg.get("from") != left.name or leg.get("to") != right.name:
                continue
            if leg.get("minutes") is None or leg.get("distance_km") is None:
                continue
            key = (left.location.longitude, left.location.latitude, right.location.longitude, right.location.latitude)
            route_evidence[key] = {"duration": leg["minutes"] * 60, "distance": leg["distance_km"] * 1000,
                "walking_distance": None if leg.get("walking_km") is None else leg["walking_km"] * 1000,
                "route_type": leg.get("route_type", transport_to_route_type(request.transportation))}

    class SavedRoutes:
        def plan_route_by_locations(self, left, right, **kwargs):
            return route_evidence.get((left.longitude, left.latitude, right.longitude, right.latitude), {})

    report = finalize_plan(plan, request, SavedRoutes(), repair=False)
    report["repairs"] = previous.get("repairs", [])
    if "usage" in previous:
        report["usage"] = previous["usage"]
    report["route_evidence_source"] = "saved_query"
    explanations = ("attraction_adjustments", "attraction_targets")
    if any(field in previous for field in explanations):
        report.update({field: previous[field] for field in explanations if field in previous})
        from .result_policy import classify
        return classify(plan, request, report)
    return report


def finalize_plan(plan: TripPlan, request: TripRequest, route_planner=None, *, repair=True, allowed_days=None,
                  enhanced=False, recovery=None, summarize_timeline=False):
    initial_generation = repair and allowed_days is None
    plan.departure_city = request.departure_city
    plan.traveler_count = request.traveler_count
    plan.room_count = request.room_count
    plan.constraints = request.constraints.model_copy(deep=True)
    constraints = request.constraints
    allowed_days = set(range(len(plan.days))) if allowed_days is None else set(allowed_days)
    original_attractions = {day.day_index: [(a.poi_id, a.name) for a in day.attractions]
        for day in plan.days if day.day_index in allowed_days}
    protected_ids = set(request.planning_input.completed_activity_ids) | {lock.get("activity_id") for lock in request.planning_input.locks}
    required = {name_key(n) for n in constraints.must_visit}
    avoided = {name_key(n) for n in constraints.avoid}
    repairs, violations, day_reports = [], [], []
    gaps = {"opening_hours_unavailable", "reservation_unverified", "in_attraction_walking_unknown",
            "hotel_and_meal_routes_unverified"}
    seen = set()
    route_type = transport_to_route_type(request.transportation)
    cache = {}
    day_routes = {}
    from .attraction_names import resolve_name
    attractions = [a for day in plan.days for a in day.attractions]
    for name in constraints.must_visit:
        matched = resolve_name(name, attractions, plan.city)
        if matched and any(matched is a for d in plan.days if d.day_index in allowed_days for a in d.attractions):
            matched.requested_names = list(dict.fromkeys([*matched.requested_names, name]))
    avoided_ids = {matched.poi_id for name in constraints.avoid
                   if (matched := resolve_name(name, attractions, plan.city)) is not None}
    schedules = None
    schedule_routes = {}
    if enhanced:
        from .time_planner import plan_time_windows
        schedules = plan_time_windows(plan, request, route_planner, allowed_days, schedule_routes, recovery)

    def remove(day, attraction, reason):
        day.attractions.remove(attraction)
        repairs.append({"day_index": day.day_index, "removed_poi_id": attraction.poi_id, "reason": reason})

    def route_for(left, right, city=None, mode=None):
        city = city or plan.city
        mode = mode or route_type
        key = (left.poi_id, right.poi_id, left.location.longitude, left.location.latitude,
               right.location.longitude, right.location.latitude, mode, city)
        if key not in cache:
            if enhanced:
                from .route_facts import current
                route_key = (left.location.longitude,left.location.latitude,right.location.longitude,right.location.latitude,city,mode)
                evidence = schedule_routes.get(route_key)
                fact = schedule_routes.get("_route_facts", {}).get(route_key, {})
                if left.location == right.location:
                    cache[key] = (0, 0, 0, mode)
                else:
                    cache[key] = (evidence[0], fact.get("distance"), fact.get("walking_distance"), fact.get("route_type", mode)) if evidence and evidence[1] and current(fact) else None
                if cache[key] is not None and (cache[key][1] is None or (mode != "driving" and cache[key][2] is None)):
                    gaps.add("route_distance_and_walking_unverified")
                return cache[key]
            remaining()
            try:
                route = route_planner.plan_route_by_locations(left.location, right.location,
                    route_type=mode, city=city) if route_planner else {}
            except (httpx.HTTPError, AmapMCPError, TimeoutError, ValueError):
                remaining()
                cache[key] = None
                return None
            try:
                duration, meters = float(route["duration"]), float(route["distance"])
                if not all(isfinite(v) and v >= 0 for v in (duration, meters)):
                    raise ValueError("Invalid route quantities")
                walk = meters if mode == "walking" else route.get("walking_distance")
                if walk is not None:
                    walk = float(walk)
                    if not isfinite(walk) or walk < 0:
                        raise ValueError("Invalid walking distance")
                cache[key] = (duration / 60, meters, walk, route.get("route_type", mode))
            except (KeyError, TypeError, ValueError):
                cache[key] = None
        return cache[key]

    def optimize_route_order(day):
        """Use the real directed route matrix for small daily candidate sets."""
        if not repair or enhanced or day.day_index not in allowed_days or protected_ids or route_planner is None or not 3 <= len(day.attractions) <= 6:
            return
        original = list(day.attractions)
        best = None
        for order in permutations(original):
            routes = [route_for(left, right, day.city or plan.city, transport_to_route_type(day.transportation or request.transportation)) for left, right in zip(order, order[1:])]
            if any(route is None for route in routes):
                continue
            cost = (sum(route[0] for route in routes), sum(route[1] for route in routes))
            if best is None or cost < best[0]:
                best = (cost, order)
        if best is not None and [a.poi_id for a in best[1]] != [a.poi_id for a in original]:
            day.attractions[:] = best[1]
            repairs.append({"day_index": day.day_index, "reason": "route_matrix_reordered",
                            "route_minutes": round(best[0][0], 1)})

    def measure(day):
        legs = []
        day_routes[day.day_index] = legs
        minutes, walking, distance, complete = 0.0, 0.0, 0.0, True
        for left, right in zip(day.attractions, day.attractions[1:]):
            route = route_for(left, right, day.city or plan.city, transport_to_route_type(day.transportation or request.transportation))
            legs.append({"from": left.name, "to": right.name, "route_type": route[3] if route else route_type,
                         "minutes": round(route[0], 1) if route else None,
                         "distance_km": round(route[1] / 1000, 2) if route and route[1] is not None else None,
                         "walking_km": round(route[2] / 1000, 2) if route and route[2] is not None else None})
            if route is None:
                complete = False
                gaps.add("route_duration_unavailable_fallback_to_straight_line")
                continue
            minutes += route[0]
            distance = None if route[1] is None else distance+route[1] if distance is not None else None
            if route[2] is None:
                walking = None
            elif walking is not None:
                walking += route[2]
        if not complete:
            return None, None, None
        return minutes, None if walking is None else walking / 1000, None if distance is None else distance / 1000

    for day in plan.days:
        day_repair = repair and day.day_index in allowed_days and not enhanced
        for attraction in list(day.attractions):
            reason = "excluded_attraction" if name_key(attraction.name) in avoided or attraction.poi_id in avoided_ids else (
                "duplicate_poi" if attraction.poi_id in seen else None)
            if reason and day_repair and attraction.activity_id not in protected_ids:
                remove(day, attraction, reason)
            else:
                if reason:
                    violations.append(f"第{day.day_index + 1}天：{reason} ({attraction.name})")
                seen.add(attraction.poi_id)

        optimize_route_order(day)

        while True:
            route_minutes, walking, distance = measure(day)
            visit = sum(max(0, a.visit_duration) for a in day.attractions)
            known_minutes = visit + MEAL_MINUTES + BUFFER_MINUTES
            total = None if route_minutes is None else known_minutes + route_minutes
            over_time = not enhanced and (total if total is not None else known_minutes) > constraints.daily_minutes
            over_walk = (walking is not None and constraints.max_inter_stop_walking_km is not None
                         and walking > constraints.max_inter_stop_walking_km)
            over_route = not enhanced and route_minutes is not None and route_minutes > 120
            removable = [a for a in day.attractions if not (
                {name_key(a.name), *(name_key(n) for n in a.requested_names)} & required) and a.activity_id not in protected_ids]
            if day_repair and (over_time or over_walk or over_route) and len(day.attractions) > 1 and removable:
                remove(day, min(reversed(removable), key=lambda attraction: attraction.priority),
                       "daily_time_exceeded" if over_time else (
                    "walking_limit_exceeded" if over_walk else "route_duration_exceeded"))
                continue
            if over_time:
                violations.append(f"第{day.day_index + 1}天：安排超过每日{constraints.daily_minutes}分钟上限")
            if over_walk:
                violations.append(f"第{day.day_index + 1}天：景点间步行超过{constraints.max_inter_stop_walking_km:g}公里上限")
            if over_route:
                violations.append(f"第{day.day_index + 1}天：景点间交通超过120分钟")
            if walking is None and constraints.max_inter_stop_walking_km is not None:
                gaps.add("inter_stop_walking_unverified")
            day_reports.append({"day_index": day.day_index, "visit_minutes": visit,
                "meal_allowance_minutes": MEAL_MINUTES, "buffer_minutes": BUFFER_MINUTES,
                "route_minutes": None if route_minutes is None else round(route_minutes, 1),
                "planned_minutes": None if total is None else round(total, 1),
                "inter_stop_walking_km": walking, "route_distance_km": distance})
            day_reports[-1]["routes"] = day_routes[day.day_index]
            day_reports[-1]["walking_status"] = "not_applicable" if transport_to_route_type(day.transportation or request.transportation) == "driving" else (
                "unavailable" if walking is None else "available")
            break

    names = {name_key(n) for day in plan.days for a in day.attractions for n in [a.name, *a.requested_names]}
    for name in constraints.must_visit:
        if name_key(name) not in names:
            violations.append(f"未满足必去景点：{name}（当前行程中未找到唯一对应景点，可补充所在区域或具体名称）")
    if plan.city != request.city or plan.start_date != request.start_date or plan.end_date != request.end_date:
        violations.append("行程目的地或日期与原始请求不一致")
    from datetime import date, timedelta
    for index, day in enumerate(plan.days):
        if day.day_index != index or day.date != (date.fromisoformat(request.start_date) + timedelta(days=index)).isoformat():
            violations.append(f"第{index + 1}天：日期或天序号错误")
        if any(a.visit_duration <= 0 for a in day.attractions):
            violations.append(f"第{index + 1}天：游览时长必须为正数")
    report = evaluate_plan(plan, request.travel_days, request=request).to_dict()
    gaps.update(report["data_gaps"])
    if all(a.opening_hours for day in plan.days for a in day.attractions):
        gaps.discard("opening_hours_unavailable")
        gaps.add("opening_hours_travel_date_unverified")
    if all(d["route_minutes"] is not None for d in day_reports):
        gaps.discard("route_duration_unavailable_fallback_to_straight_line")
    def total_if_known(field, decimals=0):
        values=[day[field] for day in day_reports]
        return round(sum(values),decimals) if values and all(value is not None for value in values) else None
    report["warnings"] += violations
    report.update(policy_version=POLICY_VERSION, passed=not report["warnings"],
        rules_passed=not report["warnings"], facts_complete=False,
        feasibility_status="violated" if report["warnings"] else "needs_verification",
        score=max(0, 100 - 15 * len(report["warnings"])), repairs=repairs,
        data_gaps=sorted(gaps), day_checks=day_reports,
        route_checked=all(d["route_minutes"] is not None for d in day_reports),
        actual_route_minutes=total_if_known("route_minutes"),
        actual_route_distance_km=total_if_known("route_distance_km",2))
    recalculate_budget(plan, estimate_missing=True, budget_limit=request.budget_total)
    if enhanced:
        from .scheduling.constraints import RULE_VERSION, confirmed
        from .route_facts import instant
        from datetime import timezone
        # The solver deliberately touches only allowed_days. Whole-trip quality
        # must also retain the evidence of every untouched day without rewriting
        # its persisted JSON. Legacy/stale schedules cannot imply feasibility.
        schedules = []
        for day in plan.days:
            saved = dict(day.feasibility)
            if saved.get("status") not in {"feasible", "unverified", "not_found", "infeasible"} or getattr(day, "schedule_stale", False):
                saved["status"] = "unverified"
                saved["unknown"] = sorted(set(saved.get("unknown", [])) | {"schedule_unknown_or_stale"})
            if any(row.get("kind") == "travel" and row.get("source") == "map" for row in day.timeline):
                try:
                    route_fresh = instant(getattr(day, "route_fact_expires_at", None)) > datetime.now(timezone.utc)
                except (ValueError, TypeError):
                    route_fresh = False
                if not route_fresh:
                    if saved.get("status") == "feasible":
                        saved["status"] = "unverified"
                    saved["unknown"] = sorted(set(saved.get("unknown", [])) | {"route_fact_expired_or_unobserved"})
            for field in ("unknown", "conflicts", "omitted_activity_ids"):
                saved.setdefault(field, [])
            schedules.append({**saved, "day_index": day.day_index})
        report["schedule_checks"] = schedules
        report["time_policy_version"] = RULE_VERSION
        from .scheduling.constraints import fact_current
        if all(len([f for f in request.planning_input.opening_windows
                    if f.get("poi_id") == a.poi_id and f.get("date") == day.date and fact_current(f)]) == 1
               for day in plan.days for a in day.attractions):
            report["data_gaps"] = [gap for gap in report["data_gaps"]
                if gap not in {"opening_hours_unavailable", "opening_hours_travel_date_unverified"}]
        if all(day.timeline and not any(gap.startswith(("route_", "hotel_endpoint_unknown", "meal_location_unknown", "schedule_unknown_or_stale"))
                for gap in schedule["unknown"]) for day, schedule in zip(plan.days, schedules)):
            report["data_gaps"] = [gap for gap in report["data_gaps"] if gap != "hotel_and_meal_routes_unverified"]
        if all(any(f.get("poi_id")==a.poi_id and f.get("date")==day.date and f.get("status") in {"confirmed","not_required"} and fact_current(f,"verification") for f in request.planning_input.reservation_facts) for day in plan.days for a in day.attractions):
            report["data_gaps"]=[gap for gap in report["data_gaps"] if gap!="reservation_unverified"]
        statuses = {s["status"] for s in schedules}
        report["feasibility_status"] = next((s for s in ("infeasible", "not_found", "unverified") if s in statuses), "feasible")
        report["facts_complete"] = bool(schedules) and all(not s["unknown"] for s in schedules)
        report["data_gaps"] = sorted(set(report["data_gaps"]) | {gap for s in schedules for gap in s["unknown"]})
        report["facts_complete"] = report["facts_complete"] and not report["data_gaps"]
        report["fact_status"] = "conflict" if any("conflict" in gap for gap in report["data_gaps"]) else "complete" if report["facts_complete"] else "unknown"
        for schedule in schedules:
            repairs.extend({"day_index":schedule["day_index"],"removed_activity_id":identity,"reason":"optional_activity_omitted_by_time_constraints"} for identity in schedule["omitted_activity_ids"])
            for conflict in schedule["conflicts"]:
                report["warnings"].append(f"第{schedule['day_index']+1}天：{conflict}")
            if schedule["status"] in {"infeasible", "not_found"} and not schedule["conflicts"]:
                reason = "当前候选的时间约束存在冲突" if schedule["status"] == "infeasible" else "计算预算内尚未找到可行安排，请检查草稿后恢复或调整要求"
                report["warnings"].append(f"第{schedule['day_index']+1}天：{reason}")
        report["passed"] = report["rules_passed"] = not report["warnings"]
        if report["warnings"] and report["feasibility_status"] == "feasible":
            report["feasibility_status"] = "not_found"
        confirmed_amount = sum(int(c.get("amount_cents") or 0) for c in request.planning_input.commitments if confirmed(c))
        unknown_costs = [str(c.get("id", "unknown")) for c in request.planning_input.commitments if confirmed(c) and c.get("amount_cents") is None]
        estimates = {a.activity_id:a.ticket_price*100*request.traveler_count for day in plan.days for a in day.attractions}
        estimates.update({a.activity_id:a.estimated_cost*100*request.traveler_count for day in plan.days for a in day.meals})
        replaced = sum(estimates.get(c.get("activity_id"),0) for c in request.planning_input.commitments if c.get("amount_cents") is not None and confirmed(c))
        estimated = max(0,(plan.budget.total*100 if plan.budget else 0)-replaced)
        report["cost_summary"] = {"confirmed_cents":confirmed_amount, "estimated_cents":estimated, "known_total_cents":confirmed_amount+estimated,
            "unknown_items":list(dict.fromkeys([*(plan.budget.unknown_items if plan.budget else []), *unknown_costs])), "limit_cents":request.planning_input.budget_cents}
        if request.planning_input.budget_mode == "confirmed" and estimated:
            report["cost_summary"]["unknown_items"].append("estimated_costs_not_confirmed")
        limit = request.planning_input.budget_cents
        from .scheduling.meal_comparison import check_trip_limits
        report["unmet_meals"] = check_trip_limits(plan, request, schedules, allowed_days, confirmed_amount + estimated)
        report["data_gaps"] = sorted(set(report["data_gaps"]) | {
            f"meal_candidate_unassigned:{meal['type']}:{meal['activity_id']}"
            for meal in report["unmet_meals"] if meal["activity_id"]})
        report["cost_summary"]["within_limit"] = False if limit is not None and confirmed_amount+estimated > limit else (
            None if report["cost_summary"]["unknown_items"] or limit is None else True)
        if report["cost_summary"]["within_limit"] is None and plan.budget:
            plan.budget.within_limit = None
        report["score"] = max(0,100-15*len(report["warnings"]))
    if repair:
        adjustments = []
        for day in plan.days:
            if day.day_index not in allowed_days:
                continue
            before = original_attractions[day.day_index]
            after = [(a.poi_id, a.name) for a in day.attractions]
            changed = before != after
            if not summarize_timeline and not changed:
                continue
            _sync_day_summary(day, day.city or plan.city, from_timeline=summarize_timeline, attractions_changed=changed)
            report["repairs"].append({"day_index": day.day_index,
                "reason": "summary_synced_to_final_timeline" if summarize_timeline else "summary_synced_to_final_attractions"})
            if len(after) < len(before):
                selected = {identity for identity, _ in after}
                adjustments.append({"day_index": day.day_index, "before_count": len(before),
                    "after_count": len(after), "reason": "schedule_or_constraint_adjustment",
                    "removed_attractions": [{"poi_id": identity, "name": name}
                        for identity, name in before if identity not in selected]})
        if adjustments and request.planning_input.attraction_count is None:
            report["attraction_adjustments"] = adjustments
    quantity = request.planning_input.attraction_count
    if quantity:
        scopes = ([("trip", sum(len(day.attractions) for day in plan.days))] if quantity.scope == "trip"
                  else [(f"day:{day.day_index}", len(day.attractions)) for day in plan.days])
        report["attraction_count_checks"] = [
            {"scope": scope, "mode": quantity.mode, "target_count": quantity.count, "actual_count": actual,
             "met": actual == quantity.count if quantity.mode == "exact" else actual <= quantity.count}
            for scope, actual in scopes
        ]
    elif initial_generation:
        from .assistant_intent import daily_attraction_target
        target = daily_attraction_target(request.free_text_input or "", request.travel_days)
        if target is not None:
            report["attraction_targets"] = [{"day_index": day.day_index, "target_count": target,
                "actual_count": len(day.attractions), "met": len(day.attractions) == target} for day in plan.days]
    from .result_policy import classify
    return classify(plan, request, report)
