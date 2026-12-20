from math import ceil, isfinite
import os
import time
from ..planning_semantics import CONTRACT
from ..route_facts import (
    route_dispatch, observation as route_observation, current as route_current,
    EPOCH as ROUTE_EPOCH,
)


def _location(value):
    from ...models.schemas import Location
    if value is None:
        return None
    try:
        return value if isinstance(value, Location) else Location.model_validate(value)
    except Exception:
        return None


def _route_key(left, right, city, route_type):
    if not left or not right or left == right:
        return None
    return (left.longitude, left.latitude, right.longitude, right.latitude, city, route_type)


def _route_notes(minutes, known, unknown):
    if known:
        return []
    if "route_fact_expired_or_unobserved" in unknown:
        return ["路线证据已过期或缺少观测时间，原时长仅供参考；尚未核验可行性"]
    return [f"路线未核实，暂以{minutes}分钟占位；尚未核验可行性"]


def _route(left, right, planner, city, route_type, cache, unknown):
    from ..execution import remaining
    from ..amap_mcp_client import AmapMCPError
    from ..call_budget import CallBudgetExceeded
    import httpx

    remaining()
    if not left or not right:
        unknown.add("route_endpoint_unknown")
        return 30, False
    if left == right:
        return 0, True
    key = _route_key(left, right, city, route_type)
    outcomes = cache.setdefault("_route_outcomes", {})
    recovery = cache.get("_recovery")
    persist = cache.get("_persist_routes")
    if key not in cache:
        result = {}
        # A valid observation can expire between runs. Legacy rows with no
        # observation and responses lost after dispatch keep their prior status.
        expired = key in cache.get("_expired_route_facts", set())
        limit = max(1, int(os.getenv("PLANNER_ROUTE_LOOKUPS", "120")))
        if planner and cache.get("_lookups", 0) < limit and time.monotonic() < cache.get("_deadline", float("inf")):
            cache["_lookups"] = cache.get("_lookups", 0) + 1
            dispatched = False

            def dispatch():
                nonlocal dispatched
                first = not dispatched
                dispatched = True
                if recovery is not None:
                    recovery["provider_dispatches"] += 1
                    if expired and first:
                        recovery["expired_rechecked"] += 1
                    outcomes[key] = "dispatch_outcome_unknown"
                    persist(pending=key)

            token = route_dispatch.set(dispatch)
            try:
                result = planner.plan_route_by_locations(left, right, route_type=route_type, city=city)
            except CallBudgetExceeded:
                if recovery is not None:
                    recovery["budget_unsent"] += 1
                    persist(pending=key if dispatched else None)
                raise
            except (httpx.HTTPError, AmapMCPError, TimeoutError, ValueError):
                # The adapter can fail before reaching transport, for example
                # while connecting to MCP or waiting for a route rate limit.
                pass
            finally:
                route_dispatch.reset(token)
            try:
                seconds = float(result["duration"])
                if not isfinite(seconds) or seconds <= 0:
                    raise ValueError("Invalid route duration")
            except (KeyError, TypeError, ValueError):
                cache[key] = (CONTRACT["unknown_route_minutes"], False)
                cache.setdefault("_route_facts", {})[key] = {"observed_at": None, "expires_at": ROUTE_EPOCH}
                if dispatched:
                    outcomes[key] = "sent_failed"
                else:
                    outcomes[key] = "not_dispatched" if getattr(planner, "transport", None) in {"rest", "mcp", "fixture"} else "lookup_failed"
                if recovery is not None:
                    counter = "sent_failed" if dispatched else "not_dispatched"
                    recovery[counter] += 1
            else:
                fact = route_observation(result, fresh=True)
                verified = route_current(fact)
                cache[key] = (ceil(seconds / 60), verified)
                cache.setdefault("_route_facts", {})[key] = fact
                outcomes[key] = "observed"
                if verified:
                    cache.get("_expired_route_facts", set()).discard(key)
                else:
                    cache.setdefault("_expired_route_facts", set()).add(key)
            if persist:
                persist()
            remaining()
        else:
            # A route with no dispatch can be attempted on resume.
            cache[key] = (CONTRACT["unknown_route_minutes"], False)
            cache.setdefault("_deferred_routes", set()).add(key)
            cache.setdefault("_route_facts", {}).setdefault(key, {"observed_at": None, "expires_at": ROUTE_EPOCH})
            if recovery is not None:
                recovery["budget_unsent" if planner else "not_dispatched"] += 1
    elif cache[key][1]:
        fact=cache.get("_route_facts",{}).get(key)
        if not fact:
            fact=route_observation({},fresh=False)
            cache.setdefault("_route_facts",{})[key]=fact
        if not fact or not route_current(fact):
            cache[key]=(cache[key][0],False)
            cache.setdefault("_expired_route_facts",set()).add(key)
    if cache[key][1] and key in cache.get("_restored_current", set()):
        cache["_restored_current"].remove(key)
        recovery["routes_reused"] += 1
    if not cache[key][1]:
        if outcomes.get(key) == "dispatch_outcome_unknown":
            unknown.add("route_dispatch_outcome_unknown")
        unknown.add("route_fact_expired_or_unobserved" if key in cache.get("_expired_route_facts",set()) else "route_duration_estimated_30_minutes")
        if key in cache.get("_deferred_routes",set()):
            unknown.add("route_lookup_deferred")
        if key in cache.get("_restored_unverified",set()):
            unknown.add("route_failure_not_retried_on_resume")
    return cache[key]
