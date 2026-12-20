from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from app.services import durable_execution, time_planner
from app.services.route_facts import note_route_dispatch
from test_time_planner import scenario


class RouteProvider:
    def __init__(self, interrupted=False):
        self.interrupted = interrupted
        self.calls = []

    def plan_route_by_locations(self, left, right, **kwargs):
        if self.interrupted and len(self.calls) == 1:
            raise InterruptedError("injected route-stage interruption")
        note_route_dispatch()
        self.calls.append(time_planner._route_key(left, right, kwargs["city"], kwargs["route_type"]))
        return {"duration": 600, "distance": 1000, "walking_distance": 1000}


@pytest.fixture
def journal(monkeypatch):
    saved = {}
    monkeypatch.setattr(durable_execution, "read_checkpoint", lambda stage, digest: saved.get((stage, digest)))
    monkeypatch.setattr(durable_execution, "save_checkpoint",
                        lambda stage, digest, data, **kwargs: saved.__setitem__((stage, digest), deepcopy(data)))
    return saved


def test_interrupted_day_reuses_a_route_that_finished_before_interruption(journal):
    request, plan = scenario()
    original = plan.model_copy(deep=True)
    provider = RouteProvider(interrupted=True)
    with pytest.raises(InterruptedError):
        time_planner.plan_time_windows(plan, request, provider)
    first = provider.calls[0]
    assert any(tuple(row["key"]) == first for (stage, _), payload in journal.items()
               if stage == "routes" for row in payload["routes"])

    provider.interrupted = False
    recovery = {}
    time_planner.plan_time_windows(original, request, provider, recovery=recovery)
    assert recovery["routes_reused"] == 1
    assert recovery["provider_dispatches"] == len(provider.calls) - 1
    assert len(provider.calls) > 1
    assert provider.calls.count(first) == 1
    assert original.days[0].feasibility["status"] == "feasible"


def test_resume_rechecks_only_an_expired_observed_edge(journal):
    request, plan = scenario()
    original = plan.model_copy(deep=True)
    provider = RouteProvider()
    time_planner.plan_time_windows(plan, request, provider)
    initial_calls = list(provider.calls)
    for (stage, _), payload in journal.items():
        if stage == "routes":
            row = next(item for item in payload["routes"] if tuple(item["key"]) == initial_calls[0])
            row["observed_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            row["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    recovery = {}
    time_planner.plan_time_windows(original, request, provider, recovery=recovery)
    assert recovery["expired_rechecked"] == 1
    assert provider.calls[len(initial_calls):] == initial_calls[:1]
    assert original.days[0].feasibility["status"] == "feasible"



def test_budget_deferral_and_transport_failure_are_distinct(journal, monkeypatch):
    monkeypatch.setenv("PLANNER_ROUTE_LOOKUPS", "1")
    request, plan = scenario()

    class FailingRoute(RouteProvider):
        def plan_route_by_locations(self, *args, **kwargs):
            super().plan_route_by_locations(*args, **kwargs)
            raise TimeoutError("injected route provider timeout")

    provider = FailingRoute()
    recovery = {}
    time_planner.plan_time_windows(plan, request, provider, recovery=recovery)
    assert recovery["provider_dispatches"] == recovery["sent_failed"] == 1
    assert recovery["budget_unsent"] > 0
    assert recovery["dispatch_outcome_unknown"] == 0
    checked = [row for (stage, _), payload in journal.items() if stage == "routes" for row in payload["routes"]]
    assert [row["outcome"] for row in checked] == ["sent_failed"]


def test_cached_schedule_cannot_extend_an_expiring_reservation(journal, monkeypatch):
    request, plan = scenario()
    original = plan.model_copy(deep=True)
    now = datetime.now(timezone.utc)
    request.planning_input.reservation_facts[0]["expires_at"] = (now + timedelta(seconds=20)).isoformat()
    provider = RouteProvider()
    time_planner.plan_time_windows(plan, request, provider)
    assert plan.days[0].feasibility["status"] == "feasible"
    original_calls = provider.calls[:]

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return (now + timedelta(minutes=1)).astimezone(tz)

    from app.services.scheduling import constraints
    monkeypatch.setattr(time_planner, "datetime", Later)
    monkeypatch.setattr(constraints, "datetime", Later)
    recovery = {}
    time_planner.plan_time_windows(original, request, provider, recovery=recovery)
    assert not recovery["schedule_days_reused"]
    assert provider.calls == original_calls
    assert original.days[0].feasibility["status"] == "unverified"
    assert any(gap.startswith("reservation_unverified:") for gap in original.days[0].feasibility["unknown"])
