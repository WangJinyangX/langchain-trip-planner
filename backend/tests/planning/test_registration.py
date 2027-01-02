from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from app.services import call_budget, durable_execution, time_planner
from app.core.exceptions import BizException
from test_time_planner import scenario


def test_unregistered_revision_stops_before_route_dispatch(monkeypatch):
    monkeypatch.setenv("OUTBOUND_LEDGER_REQUIRED", "true")
    attempts, sends = [], []

    def rejected(method, path, payload):
        attempts.append(path)
        httpx.Response(409, json={"code": "CAMPAIGN_SAMPLE_NOT_REGISTERED"},
                       request=httpx.Request(method, "http://business-test" + path)).raise_for_status()

    class Provider:
        def plan_route_by_locations(self, left, right, **kwargs):
            call_budget.reserve("amap")
            sends.append((left, right))
            return {"duration": 600}

    monkeypatch.setattr(durable_execution, "_call", rejected)
    request, plan = scenario()
    with pytest.raises(BizException) as rejection:
        time_planner.solve_day(plan.days[0], request, Provider())
    assert rejection.value.code == "CAMPAIGN_SAMPLE_NOT_REGISTERED"
    assert rejection.value.status_code == 409
    assert attempts == ["/internal/v2/outbound/reserve"]
    assert not sends


def test_v2_rejected_revision_emits_error_without_draft_or_provider_send(monkeypatch, tmp_path):
    from app.agent_api import main
    from app.agents import trip_planner_agent

    request, plan = scenario()
    identity = str(uuid4())
    writes, sends = [], []

    def journal(method, path, payload=None):
        if method == "GET":
            return {"checkpoints": []}
        writes.append((path, payload.get("execution_id")))
        if path == "/internal/v2/outbound/reserve":
            httpx.Response(409, json={"code": "CAMPAIGN_SAMPLE_NOT_REGISTERED"},
                           request=httpx.Request(method, "http://business-test" + path)).raise_for_status()
        return {"success": True}

    class Maps:
        def search_poi(self, *args, **kwargs):
            call_budget.reserve("amap")
            sends.append(args)
            return []

    planner = object.__new__(trip_planner_agent.MultiAgentTripPlanner)
    planner.amap_service = Maps()
    key = "0123456789abcdefghijklmnopqrstuv"
    monkeypatch.setattr(trip_planner_agent, "get_trip_planner_agent", lambda: planner)
    monkeypatch.setattr(durable_execution, "_call", journal)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("INTERNAL_SERVICE_KEY", key)
    monkeypatch.setenv("BUSINESS_URL", "http://java.test")
    body = {
        "protocol_version": 2, "task_id": str(uuid4()), "execution_id": identity,
        "request_id": "unregistered-revision", "user_id": 1,
        "deadline_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
        "request": request.model_dump(mode="json"), "original_plan": plan.model_dump(mode="json"),
        "day_index": 0, "instruction": "保留早餐",
    }
    with TestClient(main.app) as client:
        response = client.post("/internal/v2/executions", json=body, headers={"X-Service-Key": key})
    assert response.status_code == 200
    assert "event: error" in response.text and '"code": "CAMPAIGN_SAMPLE_NOT_REGISTERED"' in response.text
    assert "event: result" not in response.text
    assert writes == [("/internal/v2/outbound/reserve", identity)]
    assert sends == []
