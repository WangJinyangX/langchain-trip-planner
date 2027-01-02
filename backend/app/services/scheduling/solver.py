from datetime import datetime, timedelta, timezone
import os
from time import monotonic
from zoneinfo import ZoneInfo
from ..planning_semantics import CONTRACT
from ..travel_facts import boarding_minutes, relation_pairs
from ..route_facts import current as route_current, instant as route_instant
from .hotels import _hotel_anchor
from .meal_comparison import compare_meals, meal_gaps
from .constraints import (
    _local_minute, _minutes, city_for_day, confirmed, day_time_bounds, effective_locks,
    day_fact_expiry, fact_current,
)
from .routes import _location, _route, _route_key, _route_notes


def _nodes(day, inputs, low, high, zone, unknown):
    nodes, conflicts = [], []
    locks = {lock.get("activity_id"): lock for lock in effective_locks(inputs)}
    for attraction in day.attractions:
        duration = max(1, attraction.visit_duration)
        intervals = [(low, high - duration)]
        matching = [fact for fact in inputs.opening_windows if fact.get("poi_id") == attraction.poi_id and fact.get("date") == day.date]
        valid = [fact for fact in matching if fact_current(fact)]
        if len(valid) == 1:
            fact = valid[0]
            if fact.get("closed"):
                intervals = []
            else:
                intervals = [(max(low, _minutes(w["start"])), min(high - duration, _minutes(w["end"]) - duration,
                    _minutes(fact["last_entry"]) if fact.get("last_entry") else high)) for w in fact.get("windows", [])]
        else:
            unknown.add(f"opening_{'conflict' if len(valid) > 1 else 'unknown_or_stale'}:{attraction.activity_id}")
        reservations=[fact for fact in inputs.reservation_facts if fact.get("poi_id")==attraction.poi_id and fact.get("date")==day.date and fact_current(fact,"verification")]
        statuses = {fact["status"] for fact in reservations}
        if not statuses:
            unknown.add(f"reservation_unverified:{attraction.activity_id}")
        elif len(statuses) > 1:
            unknown.add(f"reservation_conflict:{attraction.activity_id}")
        elif "unavailable" in statuses:
            intervals = []
        nodes.append(dict(activity_id=attraction.activity_id, title=attraction.name, kind="attraction", duration=duration,
            intervals=intervals, location=attraction.location, source=valid[0].get("source", "") if len(valid) == 1 else "", evidence_refs=[attraction.poi_id],
            optional=attraction.optional, priority=attraction.priority))
    from ..plan_quality import DEFAULT_MEAL_WINDOWS
    defaults = DEFAULT_MEAL_WINDOWS
    explicit_meal_types={window.get("type") for window in inputs.meal_windows}
    self_meals=[fact for fact in inputs.meal_resolutions if fact.get("day_index")==day.day_index and fact_current(fact,"verification")]
    for meal_type in explicit_meal_types-{meal.type for meal in day.meals}-{fact["type"] for fact in self_meals}:
        conflicts.append(f"required_meal_candidate_missing:{meal_type}")
    for fact in self_meals:
        default=defaults.get(fact["type"],("08:00","21:00",30))
        window=next((w for w in inputs.meal_windows if w.get("type")==fact["type"]),{})
        duration=window.get("duration_minutes",default[2]);start,end=_minutes(window.get("start",default[0])),_minutes(window.get("end",default[1]))
        meal_label={"breakfast":"早餐","lunch":"午餐","dinner":"晚餐","snack":"加餐"}[fact["type"]]
        nodes.append(dict(activity_id=f"self_meal:{day.day_index}:{fact['type']}",title=f"自理{meal_label}",kind="meal",duration=duration,
            intervals=[(max(low,start),min(high,end)-duration)],optional=False,priority=10,location=_location(fact["location"]),source=f"用户声明：{fact['source']}",evidence_refs=[]))
    for meal in day.meals:
        if meal.type in {fact["type"] for fact in self_meals}:
            continue
        default = defaults.get(meal.type, ("08:00", "21:00", 30))
        window = next((w for w in inputs.meal_windows if w.get("type") == meal.type), {})
        duration = int(window.get("duration_minutes", default[2]))
        meal_start,meal_end = _minutes(window.get("start",default[0])),_minutes(window.get("end",default[1]))
        intervals = [(max(low,meal_start),min(high,meal_end)-duration)]
        facts = [fact for fact in inputs.opening_windows if fact.get("poi_id") == meal.poi_id and fact.get("date") == day.date and fact_current(fact)]
        if len(facts) == 1:
            if facts[0].get("closed"):
                intervals=[]
            else:
                last_entry = _minutes(facts[0]["last_entry"]) if facts[0].get("last_entry") else high
                intervals = [
                    (max(low, meal_start, _minutes(w["start"])),
                     min(last_entry, min(high, meal_end, _minutes(w["end"])) - duration))
                    for w in facts[0].get("windows", [])
                ]
        else:
            unknown.add(f"meal_opening_{'conflict' if len(facts)>1 else 'unverified'}:{meal.activity_id}")
        nodes.append(dict(activity_id=meal.activity_id, title=meal.name, kind="meal", duration=duration,
            # AI restaurant selections are candidates, not user reservations.
            # Explicit meal windows and the protected IDs below remain hard.
            intervals=intervals,optional=meal.type not in explicit_meal_types,priority=10,
            location=meal.location, source=meal.fact_source, evidence_refs=[meal.poi_id] if meal.poi_id else []))
        if not meal.poi_id or not meal.location:
            unknown.add(f"meal_location_unknown:{meal.activity_id}")
    for commitment in inputs.commitments:
        if not confirmed(commitment):
            continue
        if commitment.get("day_index") == day.day_index and (not commitment.get("start_at") or not commitment.get("end_at")):
            unknown.add(f"commitment_time_unknown:{commitment.get('id','unknown')}")
            continue
        if commitment.get("category") in {"transport", "train", "flight"} and commitment.get("origin_city") and commitment.get("destination_city") and commitment["origin_city"] != commitment["destination_city"]:
            # Confirmed intercity transport is an external fixed bridge, not a
            # city-map edge and not a visit that the local solver may reorder.
            continue
        if commitment.get("day_index") != day.day_index or commitment.get("status") in {"cancelled", "canceled"}:
            continue
        if not commitment.get("start_at") or not commitment.get("end_at"):
            unknown.add(f"commitment_time_unknown:{commitment.get('id','unknown')}")
            continue
        try:
            start = _local_minute(commitment["start_at"], day, zone)
            end = _local_minute(commitment["end_at"], day, zone)
            if end <= start:
                raise ValueError("Invalid commitment duration")
            match = next((n for n in nodes if n["activity_id"] == commitment.get("activity_id") or (commitment.get("poi_id") and commitment.get("poi_id") in n["evidence_refs"])), None)
            if match:
                if commitment.get("time_mode") == "entry_window":
                    match["intervals"] = [(max(start,a),min(end,b)) for a,b in match["intervals"]]
                else:
                    # Fixed occupancy and allowed admission windows have distinct
                    # semantics; an entry deadline is not an exit deadline.
                    extension = max(0,end-start-match["duration"])
                    match.update(intervals=[(max(start,a),min(start,b-extension)) for a,b in match["intervals"]], duration=end-start)
            else:
                duration = int(commitment.get("duration_minutes",60)) if commitment.get("time_mode") == "entry_window" else end-start
                nodes.append(dict(activity_id=str(commitment.get("activity_id") or f"commitment:{commitment['id']}"), title=commitment.get("title", "固定安排"),
                    kind="commitment", duration=duration, intervals=[(start,end if commitment.get("time_mode") == "entry_window" else start)], location=_location(commitment.get("origin_location") or commitment.get("location")),
                    departure_location=_location(commitment.get("destination_location")), source="user_confirmed", evidence_refs=[str(commitment.get("id", ""))]))
        except (KeyError, ValueError, TypeError):
            conflicts.append(f"invalid_commitment:{commitment.get('id', 'unknown')}")
    for node in nodes:
        lock = locks.get(node["activity_id"])
        if lock and lock.get("mode") == "time":
            try:
                start = _local_minute(lock["start_at"], day, zone)
                end = _local_minute(lock["end_at"], day, zone)
                node["intervals"] = [(max(start, a), min(start, b)) for a, b in node["intervals"]]
                if end - start != node["duration"]:
                    conflicts.append(f"locked_duration_changed:{node['activity_id']}")
            except (KeyError, ValueError, TypeError):
                conflicts.append(f"invalid_time_lock:{node['activity_id']}")
        if inputs.revision_scope and inputs.revision_scope.start_at and node["activity_id"] in inputs._scope_mutable_ids:
            scope_start=_local_minute(inputs.revision_scope.start_at,day,zone)
            scope_end=_local_minute(inputs.revision_scope.end_at,day,zone)
            node["intervals"]=[(max(scope_start,a),min(scope_end-node["duration"],b)) for a,b in node["intervals"]]
        node["intervals"] = [(max(low, a), min(high-node["duration"], b)) for a, b in node["intervals"] if max(low, a) <= min(high-node["duration"], b)]
        if not node["intervals"]:
            conflicts.append(f"no_time_window:{node['activity_id']}")
    return nodes, conflicts


def _transport_buffer_gaps(timeline,inputs):
    """A confirmed departure time does not confirm boarding lead time."""
    gaps=set()
    note="接驳仅按用户输入的班次起止计算；提前到站、安检和检票要求尚未确认，请向承运方核实并预留时间，当前不能保证赶上班次。"
    for trip in inputs.commitments:
        if not confirmed(trip) or trip.get("category") not in {"transport","train","flight"}:
            continue
        identity=str(trip.get("activity_id") or f"commitment:{trip.get('id','unknown')}")
        if boarding_minutes(inputs,trip,fact_current) is not None:
            continue
        for row in timeline:
            if row.get("activity_id")==identity and row.get("kind")=="commitment":
                gaps.add(f"transport_predeparture_buffer_unverified:{trip.get('id','unknown')}")
                row["notes"]=list(dict.fromkeys([*row.get("notes",[]),note]))
    return gaps


def solve_day(day, request, route_planner=None, cache=None, seconds=None, previous_day=None, *, attraction_limit=None):
    from ortools.sat.python import cp_model
    from ..plan_quality import transport_to_route_type
    from ..execution import remaining
    inputs, zone = request.planning_input, ZoneInfo(request.planning_input.timezone)
    snapshot_expiry = day_fact_expiry(day, inputs, datetime.now(timezone.utc))
    low, high, hard_start, hard_end = day_time_bounds(request, day.day_index, day.date)
    city = city_for_day(request,day.day_index)
    unknown, cache = set(), cache if cache is not None else {}
    route_type = transport_to_route_type(day.transportation or request.transportation)
    night_anchor,night_city = _hotel_anchor(inputs,request,day.day_index,day)
    prior_anchor,prior_city = _hotel_anchor(inputs,request,day.day_index-1,previous_day) if day.day_index else (night_anchor,night_city)
    bridges, connections, connection_conflicts, inbound_anchor, outbound_anchor = [], [], [], None, None
    inbound_required, outbound_required = False, False
    connection_route_keys = set()
    connection_route_rows = []
    proven_connection_conflicts=set()
    connection_minutes = 0
    for commitment in inputs.commitments:
        if not confirmed(commitment) or commitment.get("category") not in {"transport","train","flight"} or not commitment.get("origin_city") or not commitment.get("destination_city") or commitment["origin_city"] == commitment["destination_city"]:
            continue
        try:
            departure = _local_minute(commitment["start_at"],day,zone)
            arrival = _local_minute(commitment["end_at"],day,zone)
            boarding=boarding_minutes(inputs,commitment,fact_current)
            buffer=boarding if boarding is not None else 0
            if city in {commitment["origin_city"],commitment["destination_city"]} and departure < 1440 and arrival > 0 and (departure < hard_start or arrival > hard_end):
                connection_conflicts.append(f"fixed_transport_outside_day_window:{commitment['id']}")
                proven_connection_conflicts.add(connection_conflicts[-1])
            if city == commitment["origin_city"] and 0 <= departure < 1440:
                outbound_required = True
                high = min(high,departure-buffer)
                outbound_anchor = _location(commitment.get("origin_location") or commitment.get("location"))
            if city == commitment["destination_city"] and 0 <= arrival < 1440:
                inbound_required = True
                low = max(low,arrival)
                inbound_anchor = _location(commitment.get("destination_location"))
                # The arrival-day solver starts at the arrival station. Account
                # separately for leaving the previous night's origin-city hotel,
                # even when the departure precedes the local sightseeing window.
                origin = _location(commitment.get("origin_location") or commitment.get("location"))
                if prior_city != commitment["origin_city"]:
                    unknown.add("origin_hotel_city_unverified")
                elif departure >= 0:
                    if prior_anchor is None:
                        unknown.add("origin_hotel_endpoint_unknown")
                    if origin is None:
                        unknown.add("origin_station_endpoint_unknown")
                    access,known = _route(prior_anchor,origin,route_planner,commitment["origin_city"],route_type,cache,unknown)
                    connection_key = _route_key(prior_anchor, origin, commitment["origin_city"], route_type)
                    if connection_key:
                        connection_route_keys.add(connection_key)
                    midnight = datetime.fromisoformat(day.date).replace(tzinfo=zone)
                    access_start = midnight+timedelta(minutes=departure-buffer-access)
                    if departure-buffer-access < hard_start or departure > hard_end:
                        connection_conflicts.append(f"origin_connection_outside_day_window:{commitment['id']}")
                        if known:
                            proven_connection_conflicts.add(connection_conflicts[-1])
                    if previous_day and previous_day.timeline:
                        try:
                            prior_finish=max(datetime.fromisoformat(r["end_at"]) for r in previous_day.timeline)
                            if prior_finish > access_start:
                                connection_conflicts.append("origin_hotel_connection_overlaps_previous_day")
                                if known:
                                    proven_connection_conflicts.add(connection_conflicts[-1])
                        except (KeyError,ValueError,TypeError):
                            unknown.add("previous_day_finish_unverified")
                    connections.append(dict(activity_id=f"connection:{commitment['id']}:origin",title="住宿前往跨城出发站",kind="travel",
                        start_at=access_start.isoformat(),end_at=(midnight+timedelta(minutes=departure-buffer)).isoformat(),status="confirmed" if known else "estimated",
                        source="map" if known else "conservative_allowance",evidence_refs=[str(commitment["id"])],
                        notes=_route_notes(access, known, unknown)))
                    connection_route_rows.append((connections[-1], connection_key, access))
                    connection_minutes += access
                else:
                    unknown.add("origin_hotel_connection_before_current_day_unverified")
            if city in {commitment["origin_city"],commitment["destination_city"]} and departure < 1440 and arrival > 0:
                if buffer:
                    bridges.append(dict(activity_id=f"boarding:{commitment['id']}",title="用户确认的提前到站时间",kind="waiting",start_at=(datetime.fromisoformat(commitment["start_at"])-timedelta(minutes=buffer)).isoformat(),end_at=commitment["start_at"],status="confirmed",source="user_declared",evidence_refs=[str(commitment["id"])],notes=["提前量来自用户提供的承运方要求，系统未代替承运方核实"]))
                bridges.append(dict(activity_id=str(commitment.get("activity_id") or f"commitment:{commitment['id']}"),title=commitment.get("title","跨城交通"),kind="commitment",start_at=commitment["start_at"],end_at=commitment["end_at"],status="confirmed",source="user_confirmed",evidence_refs=[str(commitment["id"])],notes=[]))
        except (KeyError,ValueError,TypeError):
            pass  # Input model rejects malformed times before this point.
    # Arrival moves the local sightseeing start, but must not restart the daily
    # clock after an already scheduled train/flight and its origin connection.
    # Keep a relaxed, proven bound too: an estimated access duration cannot by
    # itself prove that the user's hard daily limit is impossible.
    fixed_rows = [*bridges, *connections]
    budget_start = min([low, *[_local_minute(row["start_at"], day, zone) for row in fixed_rows]])
    known_budget_start = min([low, *[_local_minute(row["start_at"], day, zone) for row in fixed_rows if row["status"] == "confirmed"]])
    budget_end = budget_start + request.constraints.daily_minutes
    known_budget_end = known_budget_start + request.constraints.daily_minutes
    proof_high = min(high, known_budget_end)
    high = min(high, budget_end)
    for bridge in bridges:
        end = _local_minute(bridge["end_at"], day, zone)
        if end > budget_end:
            conflict = f"daily_duration_limit_exceeded:{bridge['activity_id']}"
            connection_conflicts.append(conflict)
            if end > known_budget_end:
                proven_connection_conflicts.add(conflict)
    if day.day_index > 0 and city_for_day(request,day.day_index-1) != city and not any(c.get("destination_city") == city and confirmed(c) and c.get("end_at") and 0 <= _local_minute(c["end_at"],day,zone) < 1440 for c in inputs.commitments):
        unknown.add("cross_city_confirmed_transport_missing")
    nodes, conflicts = _nodes(day, inputs, low, high, zone, unknown)
    shared_visits,relationship_unknown=relation_pairs(day.attractions,inputs,fact_current)
    unknown.update(relationship_unknown)
    # Prove window contradictions against the relaxed bound when access is
    # estimated. Closed/locked/appointment contradictions that survive it remain
    # independent of other missing facts.
    if high < proof_high:
        _, proof_conflicts = _nodes(day, inputs, low, proof_high, zone, set())
        proven_window_conflicts = set(proof_conflicts)
    else:
        proven_window_conflicts = set(conflicts)
    conflicts.extend(connection_conflicts)
    unknown.update(_transport_buffer_gaps(bridges,inputs))
    required_names = {n.casefold() for n in request.constraints.must_visit}
    required_ids = {a.activity_id for a in day.attractions if {a.name.casefold(), *(n.casefold() for n in a.requested_names)} & required_names}
    required_ids |= set(inputs.completed_activity_ids) | {lock.get("activity_id") for lock in effective_locks(inputs)}
    required_ids |= {c.get("activity_id") for c in inputs.commitments if confirmed(c)}
    required_pois = {c.get("poi_id") for c in inputs.commitments if confirmed(c)}
    avoided_names = {name.casefold() for name in request.constraints.avoid}
    excluded_ids = {a.activity_id for a in day.attractions if {a.name.casefold(),*(n.casefold() for n in a.requested_names)} & avoided_names}
    for node in nodes:
        node["optional"] = bool(node.get("optional")) and node["activity_id"] not in required_ids and not (set(node["evidence_refs"]) & required_pois)
        if node["activity_id"] in excluded_ids:
            if node["activity_id"] in required_ids or set(node["evidence_refs"]) & required_pois:
                conflicts.append(f"protected_activity_excluded:{node['activity_id']}")
            else:
                node["optional"],node["intervals"] = True,[]
    # Empty windows can only remove an explicitly optional stop. Hard activities
    # keep their conflict and cannot disappear to improve the objective.
    forced_omissions = [n["activity_id"] for n in nodes if not n["intervals"] and n["optional"]]
    conflicts = [c for c in conflicts if not any(c == f"no_time_window:{identity}" for identity in forced_omissions)]
    nodes = [n for n in nodes if n["activity_id"] not in forced_omissions]
    report = {"status": "unverified", "solver_status": "NOT_RUN", "unknown": [], "conflicts": conflicts, "omitted_activity_ids": [], "contract_version": CONTRACT["version"]}
    candidates, report["unmet_meals"] = meal_gaps(day, request)
    if conflicts or low >= high or (not nodes and attraction_limit is None):
        model_unknown=any(not gap.startswith("transport_predeparture_buffer_unverified:") for gap in unknown)
        proven = proven_connection_conflicts or proven_window_conflicts.intersection(conflicts) or low >= proof_high
        report.update(status="infeasible" if proven or not model_unknown else "unverified", solver_status="INVALID_WINDOWS", unknown=sorted(unknown))
        return [], report, None
    cap = max(1, min(40, int(os.getenv("PLANNER_MAX_DAILY_ACTIVITIES", "20"))))
    if len(nodes) > cap:
        report.update(status="not_found", solver_status="CANDIDATE_LIMIT", conflicts=["daily_candidate_limit_exceeded"], unknown=sorted(unknown))
        return [], report, None
    # A hotel change affects both directed endpoints. Never ask a city route
    # provider to connect a previous hotel in a different city as a local edge.
    arrival_today = bool(inputs.arrival_at and 0 <= _local_minute(inputs.arrival_at, day, zone) < 1440)
    departure_today = bool(inputs.departure_at and 0 <= _local_minute(inputs.departure_at, day, zone) < 1440)
    start_anchor = inbound_anchor if inbound_required else None if arrival_today else prior_anchor if prior_city == city else None
    end_anchor = outbound_anchor if outbound_required else None if departure_today else night_anchor if night_city == city else None
    needs_end_connection = bool(outbound_required or departure_today or day.hotel
        or day.day_index < request.travel_days - 1
        or any(h.get("day_index") == day.day_index for h in inputs.hotel_stays))
    if not inbound_anchor and prior_city != city:
        unknown.add("previous_hotel_in_other_city")
    if night_city != city:
        unknown.add("tonight_hotel_city_unverified")
    if start_anchor is None:
        unknown.add("arrival_endpoint_unknown" if inbound_required or arrival_today else
                    "hotel_endpoint_unknown" if day.day_index else "start_endpoint_unknown")
    if needs_end_connection and end_anchor is None:
        unknown.add("departure_endpoint_unknown" if outbound_required or departure_today else "hotel_endpoint_unknown")
    model = cp_model.CpModel()
    starts = [model.new_int_var_from_domain(cp_model.Domain.from_intervals(n["intervals"]), f"start_{i}") for i, n in enumerate(nodes)]
    presence = [model.new_bool_var(f"present_{i}") for i in range(len(nodes))]
    arcs, literals, travels = [], {}, {}
    for index,node in enumerate(nodes):
        if not node["optional"]:
            model.add(presence[index] == 1)
        arcs.append((index+1,index+1,presence[index].Not()))
    attraction_presence = [presence[i] for i,n in enumerate(nodes) if n["kind"] == "attraction"]
    for left_id,right_id in shared_visits:
        indices=[i for i,n in enumerate(nodes) if n["activity_id"] in {left_id,right_id}]
        if len(indices)==2:
            model.add(sum(presence[i] for i in indices)<=1)
    if attraction_limit is not None:
        # Mandatory visits win over the requested cap. The final report exposes the conflict.
        mandatory = sum(n["kind"] == "attraction" and not n["optional"] for n in nodes)
        model.add(sum(attraction_presence) <= max(mandatory, attraction_limit))
    elif attraction_presence:
        model.add(sum(attraction_presence) >= 1)
    # Verify both directions of the essential connections before spending the
    # shared lookup/time budget on discretionary pairs.
    endpoints = sorted(range(1, len(nodes)+1), key=lambda i: nodes[i-1]["kind"] != "attraction")
    edges = [(left, right) for index in endpoints for left, right in ((0, index), (index, 0))]
    edges.extend((left, right) for left in endpoints for right in endpoints if left != right)
    edge_unknown, edge_keys = {}, {}
    for left, right in edges:
        source = (nodes[left-1].get("departure_location") or nodes[left-1]["location"]) if left else start_anchor
        destination = nodes[right-1]["location"] if right else end_anchor
        edge_unknown[left, right] = set()
        if not right and not needs_end_connection:
            travel, known = 0, True
            edge_keys[left, right] = None
        else:
            travel, known = _route(source, destination, route_planner, city, route_type, cache, edge_unknown[left, right])
            edge_keys[left, right] = _route_key(source, destination, city, route_type)
        literal = model.new_bool_var(f"edge_{left}_{right}")
        arcs.append((left, right, literal))
        literals[left, right], travels[left, right] = literal, (travel, known)
        if left and right:
            model.add(starts[right-1] >= starts[left-1] + nodes[left-1]["duration"] + travel).only_enforce_if(literal)
        elif right:
            model.add(starts[right-1] >= low + travel).only_enforce_if(literal)
        else:
            model.add(starts[left-1] + nodes[left-1]["duration"] + travel <= high).only_enforce_if(literal)
    if attraction_limit is not None:
        # A day using no sightseeing slots can still have a station transfer or fixed train.
        direct = model.new_bool_var("no_local_activities")
        arc = (0, 0)
        arcs.append((0, 0, direct))
        for item in presence:
            model.add(item == 0).only_enforce_if(direct)
        edge_unknown[arc] = set()
        edge_keys[arc] = _route_key(start_anchor, end_anchor, city, route_type) if needs_end_connection else None
        travel, known = _route(start_anchor, end_anchor, route_planner, city, route_type, cache, edge_unknown[arc]) if needs_end_connection else (0, True)
        if travel > high - low:
            model.add(direct == 0)
        literals[arc], travels[arc] = direct, (travel, known)
    model.add_circuit(arcs)
    # Preserve relative order of immutable content. Explicit time locks above
    # additionally preserve arrival and finish times when a prior timeline exists.
    protected = set(inputs.completed_activity_ids) | {l.get("activity_id") for l in effective_locks(inputs)}
    # The content lists are grouped by kind, not chronological: attractions are
    # constructed before breakfast/lunch/dinner. Only attraction relative order
    # is a content invariant; meals and commitments already have time windows.
    fixed_indices = [i for i, n in enumerate(nodes) if n["kind"] == "attraction" and n["activity_id"] in protected]
    for left, right in zip(fixed_indices, fixed_indices[1:]):
        model.add(starts[right] >= starts[left] + nodes[left]["duration"])
    # Only optional visits carry omission penalties; hard constraints remain
    # logical constraints and can never be traded against a shorter route.
    changed,drift = [],[]
    for index,node in enumerate(nodes):
        if node["activity_id"] in inputs._baseline_times:
            previous = _local_minute(inputs._baseline_times[node["activity_id"]],day,zone)
            moved = model.new_bool_var(f"moved_{index}")
            deviation = model.new_int_var(0,2880,f"deviation_{index}")
            model.add(starts[index] == previous).only_enforce_if(moved.Not())
            model.add_abs_equality(deviation,starts[index]-previous)
            changed.append(moved)
            drift.append(deviation)
    exact = attraction_limit is not None and inputs.attraction_count.mode == "exact"
    model.minimize(sum((1-presence[i]) * (n.get("priority",50) + (300 if exact and n["kind"] == "attraction" else 0)) * 100_000_000_000_000 for i,n in enumerate(nodes) if n["optional"])
        + sum(changed)*10_000_000_000 + sum(drift)*10000
        + sum(literals[key] for key, (_, known) in travels.items() if not known) * 10_000_000
        + sum(travels[key][0] * literal for key, literal in literals.items()) * 100 + sum(starts))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = min(remaining(), seconds if seconds is not None else float(os.getenv("PLANNER_DAY_SECONDS", "2")))
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    deadline = min(cache.get("_deadline", float("inf")), monotonic() + solver.parameters.max_time_in_seconds)
    status = solver.solve(model)
    report.update(solver_status=solver.status_name(status), omitted_activity_ids=forced_omissions)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        unknown.update(gap for gaps in edge_unknown.values() for gap in gaps)
        if status == cp_model.UNKNOWN:
            report["unmet_meals"].extend(dict(activity_id=m.activity_id, title=m.name, type=m.type,
                                                reason="solver_timeout", solver_status="UNKNOWN") for m in candidates)
        report["unknown"] = sorted(unknown)
        model_unknown=any(not gap.startswith("transport_predeparture_buffer_unverified:") for gap in unknown)
        report["status"] = "infeasible" if status == cp_model.INFEASIBLE and not model_unknown else "not_found"
        report["conflicts"] = ["candidate_time_model_has_no_solution" if status == cp_model.INFEASIBLE else "solver_budget_exhausted"]
        return [], report, None
    midnight = datetime.fromisoformat(day.date).replace(tzinfo=zone)
    instant = lambda value: (midnight + timedelta(minutes=value)).isoformat()
    timeline, order, total_travel = [], [], 0
    previous, cursor = 0, low
    omitted = forced_omissions + [node["activity_id"] for i,node in enumerate(nodes) if not solver.value(presence[i])]
    incomplete = bool(unknown or any(edge_unknown.values()))
    unknown = {gap for gap in unknown if not any(gap.endswith(":"+identity) for identity in omitted)}
    selected_edges = [key for key, literal in literals.items() if solver.value(literal)]
    selected_facts = [cache["_route_facts"][key] for key in connection_route_keys]

    def attach_route_observation(row, key):
        fact = cache.get("_route_facts", {}).get(key, {})
        if fact.get("observed_at"):
            row["route_evidence"] = {field: fact[field] for field in ("source", "observed_at", "expires_at") if field in fact}

    for row, key, minutes in connection_route_rows:
        attach_route_observation(row, key)
        if key and not route_current(cache["_route_facts"][key]):
            unknown.add("route_fact_expired_or_unobserved")
            row.update(status="estimated", notes=_route_notes(minutes, False, {"route_fact_expired_or_unobserved"}))
    for edge in selected_edges:
        key = edge_keys[edge]
        if key:
            fact = cache["_route_facts"][key]
            selected_facts.append(fact)
            if not route_current(fact):
                edge_unknown[edge].add("route_fact_expired_or_unobserved")
                travels[edge] = (travels[edge][0], False)
        unknown.update(edge_unknown[edge])
    report["omitted_activity_ids"] = omitted
    if any(m.activity_id in omitted for m in candidates):
        compare_meals(day, request, candidates, report, model, solver, nodes, presence, starts,
                      literals, travels, edge_keys, connection_route_keys, cache, incomplete or bool(unknown),
                      deadline, instant, snapshot_expiry)
    unknown.update(f"meal_candidate_unassigned:{meal['type']}:{meal['activity_id']}"
                   for meal in report["unmet_meals"] if meal["activity_id"])
    report["unknown"]=sorted(unknown)
    for _ in nodes:
        following = next(right for (left, right), literal in literals.items() if left == previous and solver.value(literal))
        if following == 0:
            break
        node = nodes[following-1]
        travel, known = travels[previous, following]
        if travel:
            timeline.append(dict(activity_id=f"route:{previous}:{node['activity_id']}", title=f"前往{node['title']}", kind="travel",
                start_at=instant(cursor), end_at=instant(cursor+travel), status="confirmed" if known else "estimated", source="map" if known else "conservative_allowance", evidence_refs=[], notes=_route_notes(travel, known, edge_unknown[previous, following])))
            attach_route_observation(timeline[-1], edge_keys[previous, following])
        start = solver.value(starts[following-1])
        if start > cursor+travel:
            timeline.append(dict(activity_id=f"wait:{node['activity_id']}", title="等待", kind="waiting", start_at=instant(cursor+travel), end_at=instant(start), status="estimated", source="solver", evidence_refs=[], notes=[]))
        timeline.append(dict(activity_id=node["activity_id"], title=node["title"], kind=node["kind"], start_at=instant(start), end_at=instant(start+node["duration"]),
            status="unverified" if unknown else "confirmed", source=node["source"], evidence_refs=node["evidence_refs"], notes=[], location=node["location"].model_dump() if node["location"] else None))
        order.append(node["activity_id"])
        total_travel += travel
        cursor, previous = start+node["duration"], following
    travel, known = travels[previous, 0]
    if travel:
        title = "前往出发站" if outbound_anchor else "离开接驳（终点待补充）" if outbound_required or departure_today else "返回住宿"
        timeline.append(dict(activity_id="hotel:return", title=title, kind="travel", start_at=instant(cursor), end_at=instant(cursor+travel), status="confirmed" if known else "estimated", source="map" if known else "conservative_allowance", evidence_refs=[], notes=_route_notes(travel, known, edge_unknown[previous, 0])))
        attach_route_observation(timeline[-1], edge_keys[previous, 0])
    timeline.extend(connections)
    timeline.extend(bridges)
    timeline.sort(key=lambda item: datetime.fromisoformat(item["start_at"]))
    unknown.update(_transport_buffer_gaps(timeline,inputs))
    report["unknown"]=sorted(unknown)
    expiry = min((fact["expires_at"] for fact in selected_facts), key=route_instant) if selected_facts else None
    observed = min((fact["observed_at"] for fact in selected_facts), key=route_instant) if selected_facts and all(fact.get("observed_at") for fact in selected_facts) else None
    report.update(status="unverified" if unknown else "feasible", route_minutes=total_travel+travel+connection_minutes,
                  finish_at=instant(cursor+travel), route_fact_expires_at=expiry, route_fact_observed_at=observed)
    if "route_lookup_deferred" in unknown:
        report.update(status="not_found", conflicts=["Resume to continue scheduling deferred routes"])
    return timeline, report, order
