from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from ...core.exceptions import BizException
from ..planning_semantics import FACT_TTLS
from ..route_facts import instant as route_instant


RULE_VERSION = "time-windows-v13-meal-comparison"


def confirmed(commitment):
    return commitment.get("status") in {None,"confirmed"}


def effective_locks(inputs):
    return [*inputs.locks,*inputs._execution_locks]


def fact_expiry(fact, kind="opening", now=None):
    now = now or datetime.now(timezone.utc)
    try:
        observed = route_instant(fact["observed_at"])
        if not fact.get("source") or not fact.get("confirmed") or observed > now:
            return None
        limit = observed + timedelta(seconds=FACT_TTLS[kind])
        if fact.get("expires_at"):
            limit = min(limit, route_instant(fact["expires_at"]))
        return limit
    except (KeyError, ValueError, TypeError):
        return None


def fact_current(fact, kind="opening", now=None):
    """A claimed confirmation cannot override missing provenance/date/freshness."""
    now = now or datetime.now(timezone.utc)
    expiry = fact_expiry(fact, kind, now)
    return expiry is not None and expiry > now


def day_fact_expiry(day, inputs, now):
    pois = {activity.poi_id for activity in [*day.attractions, *day.meals]}
    dated = lambda fact: fact.get("date") == day.date and fact.get("poi_id") in pois
    relevant = [
        *(("opening", fact) for fact in inputs.opening_windows if dated(fact)),
        *(("verification", fact) for fact in inputs.reservation_facts if dated(fact)),
        *(("verification", fact) for fact in inputs.hotel_stays if fact.get("day_index") in {day.day_index - 1, day.day_index}),
        *(("verification", fact) for fact in inputs.meal_resolutions if fact.get("day_index") == day.day_index),
        *(("verification", fact) for fact in inputs.poi_relations if {fact.get("parent_poi_id"), fact.get("child_poi_id")} & pois),
    ]
    # Also checked when reading a saved timeline, which knows the exact trip IDs.
    relevant.extend(("verification", fact) for fact in inputs.transport_buffers)
    return min((expiry for kind, fact in relevant
                if (expiry := fact_expiry(fact, kind, now)) is not None and expiry > now), default=None)


def ensure_activity_ids(plan):
    seen = set()
    for day in plan.days:
        for attraction in day.attractions:
            if not attraction.activity_id:
                attraction.activity_id = f"poi:{day.day_index}:{attraction.poi_id}"
        for meal in day.meals:
            if not meal.activity_id:
                meal.activity_id = f"meal:{day.day_index}:{meal.type}:{meal.poi_id or 'unknown'}"
        for item in [*day.attractions, *day.meals]:
            if item.activity_id in seen:
                raise BizException("活动标识重复，无法安全规划", status_code=422, code="DUPLICATE_ACTIVITY_ID")
            seen.add(item.activity_id)


def city_for_day(request, index):
    return next((s.city for s in request.planning_input.city_segments if s.start_day <= index <= s.end_day), request.city)


def scope_days(request, fallback=None):
    scope = request.planning_input.revision_scope
    return set(scope.day_indices or ([fallback] if fallback is not None else [])) if scope else (
        {fallback} if fallback is not None else set(range(request.travel_days)))


def _eligible(original_day, scope):
    ids = set(scope.activity_ids) if scope else set()
    if scope and scope.start_at:
        timed_ids=set()
        intervals = {row.get("activity_id"): row for row in original_day.timeline}
        for item in [*original_day.attractions, *original_day.meals]:
            row = intervals.get(item.activity_id)
            if not row:
                continue
            try:
                start, end = (datetime.fromisoformat(row[key]) for key in ("start_at", "end_at"))
                if start >= scope.start_at and end <= scope.end_at:
                    timed_ids.add(item.activity_id)
            except (KeyError, ValueError, TypeError):
                pass
        ids = ids & timed_ids if scope.activity_ids else timed_ids
        if not ids:
            raise BizException("所选时段没有可安全定位的活动", status_code=409, code="SCOPE_UNRESOLVED")
    return ids


def protect_revision(plan, original, request, fallback):
    """Restore content outside scope before any deterministic postprocessing.

    Missing legacy IDs are assigned on a detached original copy, then copied back
    only to touched days, preserving all other day serializations byte-for-byte.
    """
    original = original.model_copy(deep=True)
    allowed = scope_days(request, fallback)
    if not allowed or any(i < 0 or i >= len(original.days) for i in allowed):
        raise BizException("改排范围无效", status_code=422, code="INVALID_REVISION_SCOPE")
    preserved = {d.day_index: d.model_copy(deep=True) for d in original.days if d.day_index not in allowed}
    ensure_activity_ids(original)
    protected = set(request.planning_input.completed_activity_ids) | {
        str(lock.get("activity_id")) for lock in request.planning_input.locks}
    reserved = [c for c in request.planning_input.commitments if confirmed(c)]
    protected |= {c.get("activity_id") for c in reserved if c.get("activity_id")}
    reserved_pois = {c.get("poi_id") for c in reserved if c.get("poi_id")}
    protected |= {a.activity_id for d in original.days for a in [*d.attractions,*d.meals] if a.poi_id in reserved_pois}
    scope = request.planning_input.revision_scope
    for index, old_day in enumerate(original.days):
        if old_day.day_index not in allowed:
            plan.days[index] = preserved[old_day.day_index]
            continue
        day = plan.days[index]
        eligible = _eligible(old_day, scope)
        partial = bool(scope and (scope.activity_ids or scope.start_at))
        original_ids = {a.poi_id: a.activity_id for a in old_day.attractions}
        for attraction in day.attractions:
            attraction.activity_id = original_ids.get(attraction.poi_id, attraction.activity_id) or f"poi:{index}:{attraction.poi_id}"
        for meal in day.meals:
            old = next((m for m in old_day.meals if m.type == meal.type and m.poi_id == meal.poi_id), None)
            meal.activity_id = old.activity_id if old else (meal.activity_id or f"meal:{index}:{meal.type}:{meal.poi_id or 'unknown'}")
        for field in ("attractions", "meals"):
            old_items, new_items = getattr(old_day, field), getattr(day, field)
            fixed = {a.activity_id: a for a in old_items if a.activity_id in protected or (partial and a.activity_id not in eligible)}
            # Retain the original slots for fixed content; only consume generated
            # replacements for mutable slots. Extra generated items require a full-day scope.
            mutable = [a for a in new_items if a.activity_id not in fixed]
            merged = []
            for old in old_items:
                if old.activity_id in fixed:
                    merged.append(fixed[old.activity_id].model_copy(deep=True))
                elif mutable:
                    merged.append(mutable.pop(0))
            if not partial:
                merged.extend(mutable)
            setattr(day, field, merged)
        if partial:
            for field in ("description", "theme", "activities", "hotel"):
                setattr(day, field, getattr(old_day, field))
        # Existing timeline fixes immutable activities at their original times.
        fixed_ids = protected | ({a.activity_id for a in [*old_day.attractions, *old_day.meals]} - eligible if partial else set())
        outside_ids={a.activity_id for a in [*old_day.attractions,*old_day.meals]}-eligible if partial else set()
        request.planning_input._scope_mutable_ids.update(a.activity_id for a in [*day.attractions,*day.meals] if a.activity_id not in outside_ids)
        user_time_ids = {lock.get("activity_id") for lock in request.planning_input.locks if lock.get("mode") == "time"}
        time_fixed_ids = set(request.planning_input.completed_activity_ids) | user_time_ids
        if partial:
            time_fixed_ids |= {a.activity_id for a in [*old_day.attractions,*old_day.meals]} - eligible
        unknown_reservations = [c for c in reserved if not c.get("start_at") or not c.get("end_at")]
        time_fixed_ids |= {a.activity_id for a in [*old_day.attractions,*old_day.meals] if any(a.activity_id == c.get("activity_id") or a.poi_id == c.get("poi_id") for c in unknown_reservations)}
        extra_locks = list(request.planning_input._execution_locks)
        existing_locks = {lock.get("activity_id") for lock in [*request.planning_input.locks,*extra_locks]}
        extra_locks.extend({"activity_id":identity,"mode":"content"} for identity in fixed_ids if identity not in existing_locks)
        timeline_ids = {row.get("activity_id") for row in old_day.timeline}
        if (set(request.planning_input.completed_activity_ids) & {a.activity_id for a in [*old_day.attractions,*old_day.meals]}) - timeline_ids:
            raise BizException("已完成活动缺少原始时间轴，无法安全调整剩余时段",status_code=409,code="COMPLETED_TIME_UNKNOWN")
        for row in old_day.timeline:
            if row.get("activity_id") and row.get("kind") in {"attraction","meal"} and row.get("start_at"):
                request.planning_input._baseline_times[row["activity_id"]] = row["start_at"]
            if row.get("activity_id") in time_fixed_ids and row.get("activity_id") not in user_time_ids:
                extra_locks.append({"activity_id": row["activity_id"], "mode": "time", "start_at": row.get("start_at"), "end_at": row.get("end_at")})
        request.planning_input._execution_locks = extra_locks
    return allowed


def _minutes(value):
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def _local_minute(value, day, zone):
    instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("Timezone required")
    midnight = datetime.fromisoformat(day.date).replace(tzinfo=zone)
    return int((instant.astimezone(zone) - midnight).total_seconds() // 60)


def day_time_bounds(request, day_index, day_date):
    """Return effective start/end and the unclipped daily hard start/end in minutes."""
    inputs, zone = request.planning_input, ZoneInfo(request.planning_input.timezone)
    low, high = _minutes(inputs.day_start), _minutes(inputs.day_end)
    window = next((w for w in inputs.day_windows if w.day_index == day_index), None)
    if window:
        low, high = _minutes(window.start), _minutes(window.end)
    hard_start, hard_end = low, high
    midnight = datetime.fromisoformat(day_date).replace(tzinfo=zone)
    for value, arrival in ((inputs.arrival_at, True), (inputs.departure_at, False)):
        if value is not None:
            instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if instant.tzinfo is None:
                raise ValueError("Timezone required")
            minute = int((instant.astimezone(zone) - midnight).total_seconds() // 60)
            if arrival:
                low = max(low, minute)
            else:
                high = min(high, minute)
    return low, high, hard_start, hard_end


def mandatory_attractions(day, request):
    inputs = request.planning_input
    required_names = {name.casefold() for name in request.constraints.must_visit}
    required_ids = set(inputs.completed_activity_ids) | {lock.get("activity_id") for lock in effective_locks(inputs)}
    reservations = [item for item in inputs.commitments if confirmed(item)]
    required_ids.update(item.get("activity_id") for item in reservations)
    required_pois = {item.get("poi_id") for item in reservations}
    return {
        visit.activity_id for visit in day.attractions
        if not visit.optional or visit.activity_id in required_ids or visit.poi_id in required_pois
        or {visit.name.casefold(), *(name.casefold() for name in visit.requested_names)} & required_names
    }
