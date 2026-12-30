"""Bounded CP-SAT scheduling over trusted places, never over LLM invented facts.

Required and locked visits are mandatory; omitted optional visits are reported.
An infeasibility result is only about this
finite candidate model; incomplete travel/opening facts produce unverified plans.
"""
from datetime import datetime, timezone
import os
import time
import json
from ..models.schemas import TripPlan, TripRequest
from .planning_semantics import CONTRACT
from .travel_facts import relation_pairs
from .route_facts import (
    EPOCH as ROUTE_EPOCH, observation as route_observation, current as route_current,
    instant as route_instant, bind_day as bind_route_day,
)
from .scheduling.constraints import (
    city_for_day, confirmed, day_fact_expiry, day_time_bounds,
    effective_locks, ensure_activity_ids, fact_current, fact_expiry, mandatory_attractions,
    protect_revision, scope_days,
)
from .scheduling.hotels import _fit_recommended_hotels, _hotel_candidate_request
from .scheduling.routes import _route, _route_key
from .scheduling.solver import _transport_buffer_gaps, solve_day


def attraction_limits(plan, request, allowed_days):
    target = request.planning_input.attraction_count
    if target is None:
        return {}
    days = [day for day in plan.days if day.day_index in allowed_days]
    if target.scope == "daily":
        return {day.day_index: target.count for day in days}
    limits = {day.day_index: len(mandatory_attractions(day, request)) for day in days}
    occupied = sum(len(day.attractions) for day in plan.days if day.day_index not in allowed_days)
    available = target.count - occupied - sum(limits.values())
    for _ in range(max(0, available)):
        day = min((day for day in days if limits[day.day_index] < len(day.attractions)),
                  key=lambda day: (limits[day.day_index], day.day_index), default=None)
        if day is None:
            break
        limits[day.day_index] += 1
    return limits


def plan_time_windows(plan: TripPlan, request: TripRequest, route_planner=None, allowed_days=None, route_evidence=None, recovery=None):
    from .durable_execution import input_hash, read_checkpoint, save_checkpoint
    started = time.monotonic()
    limit = max(1, min(120, float(os.getenv("PLANNER_TOTAL_SECONDS", "30"))))
    recovery = {} if recovery is None else recovery
    recovery.update(route_lookup_limit=max(1, int(os.getenv("PLANNER_ROUTE_LOOKUPS", "120"))),
                    solve_budget_seconds=limit, routes_reused=0, expired_rechecked=0, budget_unsent=0,
                    provider_dispatches=0, sent_failed=0, not_dispatched=0,
                    dispatch_outcome_unknown=0, schedule_days_reused=[])
    cache = {"_deadline": started + limit, "_recovery": recovery, "_route_outcomes": {},
             "_restored_current": set()}
    outcomes = cache["_route_outcomes"]
    digest = input_hash(request,plan,instruction=json.dumps({"baseline_times":request.planning_input._baseline_times,
        "scope_mutable_ids":sorted(request.planning_input._scope_mutable_ids),"execution_locks":request.planning_input._execution_locks},sort_keys=True))
    saved_routes = read_checkpoint("routes",digest)
    if saved_routes:
        for row in saved_routes["routes"]:
            key = tuple(row["key"])
            fact = route_observation(row)
            outcome = row.get("outcome", "observed" if row["verified"] else "lookup_failed")
            outcomes[key] = outcome
            cache.setdefault("_route_facts", {})[key] = fact
            verified = row["verified"] and route_current(fact)
            if not verified and outcome == "observed":
                cache.setdefault("_expired_route_facts", set()).add(key)
                if fact.get("observed_at"):
                    continue
            cache[key] = (row["minutes"], verified)
            if verified:
                cache.setdefault("_restored_current", set()).add(key)
            elif outcome == "dispatch_outcome_unknown":
                recovery["dispatch_outcome_unknown"] += 1
            elif not row["verified"]:
                cache.setdefault("_restored_unverified", set()).add(key)

    def persist_routes(pending=None):
        facts = cache.get("_route_facts", {})
        rows = []
        for key, outcome in outcomes.items():
            if outcome == "not_dispatched":
                continue
            if key == pending:
                rows.append({"key": list(key), "minutes": CONTRACT["unknown_route_minutes"],
                             "verified": False, "outcome": "dispatch_outcome_unknown"})
            elif key in cache and key not in cache.get("_deferred_routes", set()):
                minutes, verified = cache[key]
                rows.append({"key": list(key), "minutes": minutes, "verified": verified,
                             "outcome": outcome, **facts.get(key, {})})
            elif outcome == "observed" and key in prior_rows:
                # Retain time and duration for stale routes that this run has not queried.
                rows.append(prior_rows[key])
        snapshot = {**recovery, "dispatch_outcome_unknown":
                    recovery["dispatch_outcome_unknown"] + int(pending is not None)}
        # Keep the journal longer than provider evidence so expiry can be
        # distinguished from a route never queried.
        save_checkpoint("routes", digest, {"routes": rows}, ttl=86400, recovery=snapshot)

    prior_rows = {tuple(row["key"]): row for row in (saved_routes or {}).get("routes", [])}
    cache["_persist_routes"] = persist_routes
    persist_routes()
    allowed_days = set(range(len(plan.days))) if allowed_days is None else allowed_days
    hotel_options=_fit_recommended_hotels(plan,request,route_planner,cache,allowed_days)
    target = request.planning_input.attraction_count
    if target:
        for day in plan.days:
            if day.day_index in allowed_days:
                for visit in day.attractions:
                    if not visit.activity_id:
                        visit.activity_id = f"poi:{day.day_index}:{visit.poi_id}"
    limits = attraction_limits(plan, request, allowed_days)
    meal_pools = {}
    carry = 0
    for day in plan.days:
        if day.day_index not in allowed_days:
            continue
        attraction_limit = limits[day.day_index] + carry if target else None
        checkpoint_stage=f"schedule_day:{day.day_index}:{digest[:16]}"
        cached_day=read_checkpoint(checkpoint_stage,digest)
        now = datetime.now(timezone.utc)
        expiry = day_fact_expiry(day, request.planning_input, now)
        saved_expiry = cached_day.get("facts_expires_at") if cached_day else None
        if cached_day and not cache.get("_expired_route_facts") and (not saved_expiry or route_instant(saved_expiry) > now):
            from ..models.schemas import DayPlan
            restored=DayPlan.model_validate(cached_day["day"])
            route_expiry=getattr(restored,"route_fact_expires_at",None)
            try:route_fresh=bool(route_expiry and route_current({"observed_at":getattr(restored,"route_fact_observed_at",None),"expires_at":route_expiry}))
            except (ValueError,TypeError):route_fresh=False
            if route_fresh and restored.feasibility.get("status") in {"feasible","unverified"} and restored.timeline and not any(gap.startswith("route_") for gap in restored.feasibility.get("unknown",[])):
                buffer_gaps=_transport_buffer_gaps(restored.timeline,request.planning_input)
                if buffer_gaps:
                    restored.feasibility["unknown"]=sorted(set(restored.feasibility.get("unknown",[]))|buffer_gaps)
                    restored.feasibility["status"]="unverified"
                plan.days[plan.days.index(day)]=restored
                recovery["schedule_days_reused"].append(day.day_index)
                if target and target.scope == "trip":
                    carry = max(0, attraction_limit - len(restored.attractions))
                continue
        day.city = city_for_day(request, day.day_index)
        # Identity creation is scoped; untouched days are not serialized differently.
        for attraction in day.attractions:
            if not attraction.activity_id:
                attraction.activity_id = f"poi:{day.day_index}:{attraction.poi_id}"
        for meal in day.meals:
            if not meal.activity_id:
                meal.activity_id = f"meal:{day.day_index}:{meal.type}:{meal.poi_id or 'unknown'}"
        meal_pools[day.day_index] = list(day.meals)
        if time.monotonic()-started >= limit:
            day.feasibility = {"status":"not_found", "solver_status":"TOTAL_BUDGET_EXHAUSTED", "unknown":[], "conflicts":["Resume to continue scheduling remaining days"], "omitted_activity_ids":[]}
        else:
            previous_day=next((d for d in plan.days if d.day_index==day.day_index-1),None)
            timeline, report, order = solve_day(day, request, route_planner, cache, min(2, limit-(time.monotonic()-started)),previous_day, attraction_limit=attraction_limit)
            day.timeline, day.feasibility = timeline, report
            if day.day_index in hotel_options:
                day.feasibility["resolution_options"]=hotel_options[day.day_index]
            if timeline and report["status"] in {"feasible","unverified"}:
                day.__pydantic_extra__["schedule_stale"] = False
            if order is not None and (order or target):
                priority = {identity:i for i,identity in enumerate(order)}
                day.attractions[:] = [a for a in day.attractions if a.activity_id in priority]
                day.attractions.sort(key=lambda a:priority[a.activity_id])
                day.meals[:] = [m for m in day.meals if m.activity_id in priority]
                day.meals.sort(key=lambda a:priority[a.activity_id])
        if target and target.scope == "trip":
            carry = max(0, attraction_limit - len(day.attractions))
        bind_route_day(day)
        if day.timeline and day.feasibility.get("status") in {"feasible","unverified"}:
            save_checkpoint(checkpoint_stage, digest, {"day": day.model_dump(mode="json"),
                            "facts_expires_at": expiry.isoformat() if expiry else None})
        persist_routes()
    # Two bounded neighboring-day exchanges improve balance without moving any
    # fixed date, appointment or protected activity. Revision scope forbids this
    # global improvement pass even when several days were explicitly selected.
    fixed = set(request.planning_input.completed_activity_ids) | {l.get("activity_id") for l in request.planning_input.locks} | {c.get("activity_id") for c in request.planning_input.commitments if confirmed(c)}
    reserved_pois = {c.get("poi_id") for c in request.planning_input.commitments if confirmed(c)}
    def objective(days):
        return (sum(d.feasibility.get("status") in {"infeasible","not_found"} for d in days),
            sum(len(d.feasibility.get("omitted_activity_ids",[])) for d in days),
            sum(len(d.feasibility.get("unknown",[])) for d in days),
            sum(d.feasibility.get("route_minutes",10000) for d in days))
    # A resumed route stage reuses the paid matrix for the already selected
    # days. Optional cross-day exchanges would ask for new matrix edges; leave
    # that improvement to a fresh planning request rather than repeat spending.
    if not target and not saved_routes and request.planning_input.revision_scope is None and len(allowed_days) == len(plan.days):
        for _ in range(2):
            improved = False
            for index in range(len(plan.days)-1):
                if time.monotonic()-started >= limit:
                    break
                left,right = plan.days[index:index+2]
                if left.city != right.city:
                    continue
                movable = lambda d:[a for a in d.attractions if a.optional and a.activity_id not in fixed and a.poi_id not in reserved_pois and a.name not in request.constraints.must_visit][:2]
                pairs = [(a,b) for a in movable(left) for b in movable(right)][:2]
                for a,b in pairs:
                    if time.monotonic()-started >= limit:
                        break
                    trial = [left.model_copy(deep=True),right.model_copy(deep=True)]
                    trial[0].attractions[trial[0].attractions.index(a)] = b.model_copy(deep=True)
                    trial[1].attractions[trial[1].attractions.index(b)] = a.model_copy(deep=True)
                    for candidate in trial:
                        candidate.meals = list(meal_pools[candidate.day_index])
                        previous_day=next((d for d in [*trial,*plan.days] if d.day_index==candidate.day_index-1),None)
                        timeline,report,order = solve_day(candidate,request,route_planner,cache,min(.3,max(.01,limit-(time.monotonic()-started))),previous_day)
                        candidate.timeline,candidate.feasibility = timeline,report
                        bind_route_day(candidate)
                        if timeline and report["status"] in {"feasible","unverified"}:
                            candidate.__pydantic_extra__["schedule_stale"] = False
                        if order:
                            rank = {identity:i for i,identity in enumerate(order)}
                            candidate.attractions[:] = sorted([item for item in candidate.attractions if item.activity_id in rank], key=lambda item:rank[item.activity_id])
                            candidate.meals[:] = sorted([item for item in candidate.meals if item.activity_id in rank], key=lambda item:rank[item.activity_id])
                    if objective(trial) < objective([left,right]):
                        plan.days[index:index+2] = trial
                        left,right = trial
                        improved = True
                        break
            if not improved:
                break
    # A different POI ID, or a different date, does not make a nested visit
    # independent. Preserve out-of-scope days while flagging the changed day.
    selected=[a for day in plan.days for a in day.attractions]
    shared,_=relation_pairs(selected,request.planning_input,fact_current)
    owners={a.activity_id:(day,a) for day in plan.days for a in day.attractions}
    for left,right in shared:
        if left not in owners or right not in owners or owners[left][0].day_index==owners[right][0].day_index:
            continue
        ids={owners[left][1].poi_id,owners[right][1].poi_id}
        known=any({f.get("parent_poi_id"),f.get("child_poi_id")}==ids and f.get("relation")=="included" and fact_current(f,"verification") for f in request.planning_input.poi_relations)
        for identity in (left,right):
            day,_=owners[identity]
            if day.day_index not in allowed_days:
                continue
            if known:
                day.feasibility.setdefault("conflicts",[]).append("parent_child_duplicate_visit")
                day.feasibility["status"]="infeasible"
            else:
                day.feasibility.setdefault("unknown",[]).append("poi_relationship_unverified:"+":".join(sorted(ids)))
                if day.feasibility.get("status")=="feasible":day.feasibility["status"]="unverified"
    reports = [{"day_index":d.day_index,**d.feasibility} for d in plan.days if d.day_index in allowed_days]
    plan.planning_input = request.planning_input.model_copy(deep=True)
    persist_routes()
    if route_evidence is not None:
        route_evidence.update({key:value for key,value in cache.items() if isinstance(key,tuple)})
        route_evidence["_route_facts"] = cache.get("_route_facts", {})
    return reports
