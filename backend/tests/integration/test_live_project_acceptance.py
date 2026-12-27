"""Exercise the deployed HTTP sampler without network or provider calls."""
import importlib.util
import json
from pathlib import Path
import sys

import httpx
import pytest


@pytest.fixture
def sample(monkeypatch, tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts/live_project_acceptance.py"
    spec = importlib.util.spec_from_file_location("live_http", script)
    sampler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sampler)
    monkeypatch.setattr(sampler, "ROOT", tmp_path / "repository")
    private = tmp_path / "run"
    private.mkdir()
    result = tmp_path / "report.json"
    client = httpx.Client

    def run(outcome, *, applied=False, version=2, changed_request=False, pending=False, lost_poi=False):
        stage = "proposal" if applied else "plan"
        state = dict(username="test", password="offline", trip_task_id="t")
        confirmed = applied
        revised = preview if not lost_poi else {"days": [{"attractions": [{"name": "八达岭长城"}]}]}
        if pending:
            stage = "proposal"
            state.update(conversation_id="c", proposal_task_id="p")
        if applied:
            first = {"quality_outcome": "complete", "rules_passed": True, "must_visit_present": True,
                     "avoided_absent": True, "known_late_breakfasts": []}
            state.update(initial_plan=first)
            state.update(conversation_id="c", proposal_task_id="p", confirmation={
                "original_id": 7, "version": 1, "proposal_id": 8, "proposal_version": 1,
                "preview": revised, "plan": first})
        if changed_request:
            state.pop("trip_task_id")
            state.update(trip_request={"city": "北京", "start_date": "2026-01-01"}, trip_key="same")
        sampler.save(private / "state.json", state)
        monkeypatch.setattr(sys, "argv", [str(script), "--private-dir", str(private), "--stage", stage,
                                         "--base-url", "http://127.0.0.1:20123", "--output", str(result)])
        posts = []

        def handle(req):
            nonlocal confirmed
            path = req.url.path
            if req.method == "POST":
                posts.append(path)
            if path == "/healthz":
                return httpx.Response(200)
            if path == "/api/capabilities":
                return httpx.Response(200, json={"agent": "available"})
            if path == "/api/validation/fixture":
                return httpx.Response(404)
            if path == "/api/auth/login":
                return httpx.Response(200, json={"access_token": "offline"})
            if path == "/api/trip/tasks":
                assert json.loads(req.content) == state["trip_request"] and req.headers["Idempotency-Key"] == "same"
                return httpx.Response(202, json={"data": {"id": "t"}})
            if path == "/api/trip/tasks/t":
                data = {"status": "succeeded", "result": {"id": 7, "saved": True, "data": plan}}
            elif path == "/api/history/7":
                data = {"version": version if confirmed else 1, "plan": revised if confirmed else plan,
                        "quality": {"outcome": outcome, "rules_passed": True}}
            elif path == "/api/trips/7/planning-input":
                data = {"trip_version": 1, "planning_revision": 4}
            elif path == "/api/trip/tasks/p":
                data = {"status": "needs_attention", "result": {"id": 8}}
            elif path == "/api/history/8":
                data = {"plan": revised, "version": 2 if confirmed else 1, "quality": {
                        "assistant_proposal_status": "confirmed" if confirmed else "pending",
                        "assistant_confirmation_required": not confirmed,
                        "revision_parent": {"record_id": 7, "version": 1, "planning_revision": 4},
                        "applied_to": 7, "validated_outcome": outcome, "rules_passed": True}}
            elif path == "/api/assistant/conversations/c/proposals/8/confirm":
                if not confirmed:
                    assert req.headers["If-Match"] == "1"
                    confirmed = True
                    return httpx.Response(200, json={"success": True})
                return httpx.Response(409, json={"code": "VERSION_CONFLICT"})
            else:
                raise AssertionError(path)
            return httpx.Response(200, json={"data": data})

        monkeypatch.setattr(sampler.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
        code = sampler.main()
        return code, json.loads(result.read_text("utf8")), posts

    plan = {"days": [{"attractions": [{"name": "故宫博物院"}]}]}
    preview = {**plan, "summary": "少走路"}
    return run


@pytest.mark.parametrize("outcome", ["complete", "degraded"])
def test_transport_success_is_distinct_from_plan_quality(sample, outcome):
    code, report, _ = sample(outcome)
    assert report["workflow_passed"] is True
    assert report["passed"] is report["quality_passed"] is (outcome == "complete")
    assert code == (0 if outcome == "complete" else 1)


def test_replay_uses_the_original_dates_and_idempotency_key(sample):
    assert sample("complete", changed_request=True)[0] == 0


@pytest.mark.parametrize("outcome,version,expected", [("complete", 2, True), ("degraded", 2, False),
                                                        ("complete", 3, False)])
def test_confirmed_reentry_checks_applied_version_without_new_plan(sample, outcome, version, expected):
    code, report, posts = sample(outcome, applied=True, version=version)
    assert report["passed"] is expected
    assert code == (0 if expected else 1)
    assert posts == (["/api/auth/login", "/api/assistant/conversations/c/proposals/8/confirm"]
                     if version == 2 else ["/api/auth/login"])

def test_pending_applies_once_and_rejects_duplicate(sample):
    code, report, posts = sample("complete", pending=True)
    assert code == 0 and report["proposal"]["confirmed_once"]
    assert len([path for path in posts if path.endswith("/confirm")]) == 2


def test_changed_constraints_prevent_confirmation(sample):
    code, report, posts = sample("complete", pending=True, lost_poi=True)
    assert code == 1 and not report["passed"] and posts == ["/api/auth/login"]
