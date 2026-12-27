"""Offline crash-window checks for the bounded live sampler; no Docker or HTTP I/O."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def sampler(monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("live_sampler_under_test", scripts / "final_live_acceptance.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path / "repository")
    def inspect(name):
        if name.endswith("backend-1"):
            return {"Config": {"Env": ["FINAL_ACCEPTANCE_RUN_ID=test-run", "JDBC_DATABASE_URL=jdbc:postgresql://postgres:5432/trip_business"]}}
        return {"Id": "offline-db", "Config": {"Env": ["POSTGRES_DB=bootstrap", "POSTGRES_USER=trip"]}}
    monkeypatch.setattr(module, "inspect", inspect)
    def sql(container, database, query, user):
        assert container == "offline-db" and database == "trip_business"
        assert "acceptance:test-run" in query
        return "text:0\nembedding:0\namap:0"
    monkeypatch.setattr(module, "sql", sql)
    return module


def record(identity=7, version=1):
    return {"id": identity, "version": version, "quality": {"outcome": "degraded"}, "plan": {"days": [
        {"city": "北京", "attractions": [{"poi_id": f"poi-{i}", "activity_id": f"a-{i}", "name": "景点"}],
         "timeline": [{"activity_id": f"a-{i}", "kind": "attraction"}], "feasibility": {"status": "unverified"}}
        for i in range(2)]}}


class Response:
    def __init__(self, status, data):
        self.status_code, self.data = status, data
        self.content, self.text = b"{}", "offline response"
    def json(self):
        return deepcopy(self.data)
    def raise_for_status(self):
        assert self.status_code < 400


def setup(monkeypatch, sampler, tmp_path, stage, state, handler):
    private = tmp_path / "private"
    private.mkdir()
    state = {"run_id": "test-run", "username": "offline-user", "password": "offline-only", **state}
    (private / "state.json").write_text(json.dumps(state), encoding="utf-8")
    calls = []
    class Client:
        def __init__(self, **kwargs):
            self.headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def request(self, method, path, **kwargs):
            calls.append((method, path, deepcopy(kwargs)))
            if path == "/api/validation/fixture":
                return Response(404, {})
            if path == "/api/auth/login":
                return Response(200, {"access_token": "offline-token"})
            return handler(method, path, kwargs)
        def get(self, path, **kwargs):
            return self.request("GET", path, **kwargs)
        def post(self, path, **kwargs):
            return self.request("POST", path, **kwargs)
    monkeypatch.setattr(sampler.httpx, "Client", Client)
    args = SimpleNamespace(private_dir=private, base_url="http://127.0.0.1:8380", run_id="test-run",
                           output=tmp_path / "report.json", stage=stage)
    return args, calls


@pytest.mark.parametrize("isolated", [False, True])
def test_generation_replays_saved_request_and_key_after_lost_submit_response(monkeypatch, sampler, tmp_path, isolated):
    saved = {"city": "北京", "start_date": "2020-01-01", "end_date": "2020-01-02", "travel_days": 2}
    def handler(method, path, kwargs):
        if path == "/api/trip/tasks":
            assert method == "POST" and kwargs["json"] == saved
            assert kwargs["headers"]["Idempotency-Key"] == "original-key"
            return Response(202, {"data": {"id": "existing-task"}})
        if path == "/api/trip/tasks/existing-task":
            return Response(200, {"data": {"status": "succeeded", "result": {"id": 7}}})
        if path == "/api/history/7":
            return Response(200, {"data": record()})
        raise AssertionError(f"Unexpected call: {method} {path}")
    args, calls = setup(monkeypatch, sampler, tmp_path, "plan", {"plan_request": saved, "plan_key": "original-key"}, handler)
    targets = []
    inspect = sampler.inspect
    def tracked_inspect(name):
        targets.append(name)
        return inspect(name)
    monkeypatch.setattr(sampler, "inspect", tracked_inspect)
    if isolated:
        args.backend_container = "trip-improvement-backend-1"
        args.database_container = "trip-improvement-postgres-1"
    result = sampler.run(args)
    assert result["workflow_passed"]
    assert result["quality_passed"] is False and result["passed"] is False
    assert targets == ([args.backend_container, args.database_container] if isolated else
        ["langchain-trip-planner-backend-1", "langchain-trip-planner-postgres-1"])
    persisted = json.loads((args.private_dir / "state.json").read_text(encoding="utf-8"))
    assert persisted["plan_request"] == saved and persisted["plan_task"] == "existing-task"
    assert sum(path == "/api/trip/tasks" for _, path, _ in calls) == 1


def test_unknown_research_response_is_not_implicitly_sent_again(monkeypatch, sampler, tmp_path):
    def handler(method, path, kwargs):
        raise AssertionError(f"Unexpected paid call: {method} {path}")
    args, calls = setup(monkeypatch, sampler, tmp_path, "research", {"research_attempted": True}, handler)
    with pytest.raises(RuntimeError, match="Research response is unknown"):
        sampler.run(args)
    assert not any(path.startswith("/api/research") for _, path, _ in calls)
    assert json.loads(args.output.read_text(encoding="utf-8"))["passed"] is False


@pytest.mark.parametrize("mismatch", [None, "id", "version", "preview", "unverified"])
def test_confirmation_recovers_server_success_before_local_flag_saved(monkeypatch, sampler, tmp_path, mismatch):
    before = record()
    slot = before["plan"]["days"][1]["timeline"][0]
    slot.update(start_at="2026-01-02T09:00:00+08:00", end_at="2026-01-02T10:00:00+08:00")
    preview = deepcopy(before["plan"])
    preview["days"][1]["description"] = "已确认的新安排"
    proposed = {"id": 8, "version": 2, "plan": preview,
                "quality": {"validated_outcome": "degraded", "assistant_proposal_status": "confirmed", "applied_to": 7}}
    def handler(method, path, kwargs):
        if path == "/api/trip/tasks/proposal-task":
            return Response(200, {"data": {"status": "needs_attention", "result": {"id": 8}}})
        if path == "/api/history/8":
            return Response(200, {"data": proposed})
        if path == "/api/history/7":
            return Response(200, {"data": {"id": 7, "version": 2, "plan": preview}})
        if path.endswith("/proposals/8/confirm"):
            return Response(409, {"success": False, "code": "VERSION_CONFLICT"})
        raise AssertionError(f"Unexpected setup or paid call: {method} {path}")
    state = {"plan_trip": 7, "proposal_task": "proposal-task", "proposal_before": before,
             "proposal_preview": preview, "proposal_version": 1, "conversation": "conversation"}
    state.update(proposal_id=8, proposal_locked=before["plan"]["days"][1]["attractions"][0], proposal_slot=slot)
    if mismatch:
        if mismatch == "unverified":
            state.pop("proposal_preview")
        else:
            state["proposal_" + mismatch] = 99
    args, calls = setup(monkeypatch, sampler, tmp_path, "proposal", state, handler)
    (args.private_dir / "plan-plan.json").write_text(json.dumps(before), encoding="utf8")
    if mismatch:
        with pytest.raises(AssertionError, match="recorded preview"):
            sampler.run(args)
        assert not any(path.endswith("/confirm") for _, path, _ in calls)
        return
    result = sampler.run(args)
    assert result["workflow_passed"]
    assert result["quality_passed"] is False and result["passed"] is False
    persisted = json.loads((args.private_dir / "state.json").read_text(encoding="utf-8"))
    assert persisted["confirmed"] is True
    assert len([path for method, path, _ in calls if method == "POST"]) == 2  # login and negative duplicate confirm

@pytest.mark.parametrize("status,valid", [
    ("supported_excerpt_answer", True), ("extractive_fallback", False), ("insufficient_evidence", False)
])
def test_research_generation_and_fallback_are_distinct(monkeypatch, sampler, tmp_path, status, valid):
    def handler(method, path, kwargs):
        assert (method, path) == ("POST", "/api/research/answer")
        return Response(200, {"data": {"answer": "核实开放日期。[1]", "answer_status": status,
            "generation_calls": 1, "support_check": {"passed": valid}, "sources": [{"index": 1, "source": "guide"}],
            "evidence": [{"eligible_for_answer": True, "source": "guide", "citation_index": 1}]}})
    args, calls = setup(monkeypatch, sampler, tmp_path, "research", {}, handler)
    for _ in range(2):
        report = sampler.run(args)
        assert report["workflow_passed"]
        assert report["passed"] is report["quality_passed"] is valid
    assert sum(path == "/api/research/answer" for _, path, _ in calls) == 1


@pytest.mark.parametrize("citation,source", [(2, "guide"), (1, "unrelated")])
def test_research_rejects_mismatched_citation(monkeypatch, sampler, tmp_path, citation, source):
    data = {"answer": f"核实开放日期。[{citation}]", "answer_status": "supported_excerpt_answer",
            "generation_calls": 1, "support_check": {"passed": True},
            "sources": [{"index": 1, "source": source}],
            "evidence": [{"eligible_for_answer": True, "source": "guide", "citation_index": 1}]}
    args, _ = setup(monkeypatch, sampler, tmp_path, "research", {"research": {"data": data}},
                    lambda *_: pytest.fail("must use the persisted response"))
    with pytest.raises(AssertionError, match="citations map"):
        sampler.run(args)
    assert not json.loads(args.output.read_text(encoding="utf-8"))["passed"]

def test_reentry_cannot_replace_original_quality_with_updated_plan(monkeypatch, sampler, tmp_path):
    frozen = record()
    current = record(version=2)
    current["quality"].update(outcome="complete", rules_passed=True)
    current["plan"]["days"][1]["description"] = "revised"

    def handler(method, path, kwargs):
        if path == "/api/trip/tasks/t":
            return Response(200, {"data": {"status": "succeeded", "result": {"id": 7}}})
        if path == "/api/history/7":
            return Response(200, {"data": current})
        pytest.fail("no new planning request expected")

    state = {"plan_task": "t", "plan_trip": 7, "confirmed": True, "proposal_preview": current["plan"]}
    args, _ = setup(monkeypatch, sampler, tmp_path, "plan", state, handler)
    path = args.private_dir / "plan-plan.json"
    path.write_text(json.dumps(frozen), encoding="utf8")
    report = sampler.run(args)
    assert report["workflow_passed"] and not report["passed"]
    assert json.loads(path.read_bytes()) == frozen

def test_tighter_durable_cap_blocks_research_before_post(monkeypatch, sampler, tmp_path):
    args, calls = setup(monkeypatch, sampler, tmp_path, "research", {}, lambda *_: pytest.fail("paid call"))
    monkeypatch.setattr(sampler, "sql", lambda *_: "campaign:1:0:0:50:1:40:120:800000")
    with pytest.raises(AssertionError, match="budget remains"):
        sampler.run(args)
    assert not any(path.startswith("/api/research") for _, path, _ in calls)


def test_current_run_id_precedes_legacy_id(monkeypatch, sampler, tmp_path):
    args, calls = setup(monkeypatch, sampler, tmp_path, "plan", {}, lambda *_: pytest.fail("no HTTP"))
    monkeypatch.setattr(sampler, "inspect", lambda _: {"Config": {
        "Env": ["FINAL_RUN_ID=current", "FINAL_ACCEPTANCE_RUN_ID=test-run"]}})
    with pytest.raises(RuntimeError, match="not pinned"):
        sampler.run(args)
    assert not calls


@pytest.mark.parametrize("bad", [None, "missing", "owner", "status", "version", "preview"])
def test_readback_requires_persisted_server_proposal(monkeypatch, sampler, tmp_path, bad):
    before = record()
    after = record(version=2)
    after["plan"]["days"][1]["description"] = "confirmed"
    cross = record(9)
    proposal = deepcopy(after)
    proposal.update(id=8, quality={"assistant_proposal_status": "confirmed", "applied_to": 7, "validated_outcome": "complete"})
    if bad == "owner":
        proposal["quality"]["applied_to"] = 9
    elif bad == "status":
        proposal["quality"]["assistant_proposal_status"] = "pending"
    elif bad == "version":
        proposal["version"] += 1
    elif bad == "preview":
        proposal["plan"] = before["plan"]

    def handler(method, path, kwargs):
        assert method == "GET"
        if path == "/api/history/8" and bad == "missing":
            return Response(404, {})
        return Response(200, {"data": {"/api/history/7": after, "/api/history/8": proposal, "/api/history/9": cross}[path]})

    state = {"plan_trip": 7, "crosscity_trip": 9, "proposal_before": before, "proposal_preview": after["plan"],
             "proposal_id": 8, "proposal_version": 1, "confirmed": True}
    args, calls = setup(monkeypatch, sampler, tmp_path, "readback", state, handler)
    for stage, data in (("plan", before), ("crosscity", cross)):
        (args.private_dir / (stage + "-plan.json")).write_text(json.dumps(data), encoding="utf8")
    if bad:
        with pytest.raises(AssertionError, match="HTTP 404|confirmed proposal belongs"):
            sampler.run(args)
        assert not json.loads(args.output.read_bytes())["passed"]
    else:
        assert sampler.run(args)["passed"]
    assert [path for _, path, _ in calls].count("/api/history/8") == 1


@pytest.mark.parametrize("stage", ["proposal", "plan"])
def test_missing_original_blocks_revision_and_reconstruction(monkeypatch, sampler, tmp_path, stage):
    def handler(method, path, kwargs):
        if path == "/api/trip/tasks/t":
            return Response(200, {"data": {"status": "succeeded", "result": {"id": 7}}})
        if path == "/api/history/7":
            return Response(200, {"data": record(version=2)})
        pytest.fail("must not start revision")

    state = {"plan_task": "t", "plan_trip": 7}
    if stage == "plan":
        state.update(confirmed=True, proposal_task="proposal-task")
    args, _ = setup(monkeypatch, sampler, tmp_path, stage, state, handler)
    with pytest.raises(AssertionError, match="original plan evidence"):
        sampler.run(args)
    assert not (args.private_dir / "plan-plan.json").exists()


def test_first_confirmation_rereads_before_duplicate_check(monkeypatch, sampler, tmp_path):
    before = record()
    slot = before["plan"]["days"][1]["timeline"][0]
    slot.update(start_at="2026-01-02T09:00:00+08:00", end_at="2026-01-02T10:00:00+08:00")
    preview = deepcopy(before["plan"])
    preview["days"][1]["description"] = "changed"
    attempts = []

    def handler(method, path, kwargs):
        if path == "/api/trip/tasks/task":
            return Response(200, {"data": {"status": "needs_attention", "result": {"id": 8}}})
        if path == "/api/history/7":
            return Response(200, {"data": {"id": 7, "version": 2, "plan": preview} if attempts else before})
        if path == "/api/history/8":
            quality = {"validated_outcome": "complete", "rules_passed": True,
                       "revision_parent": {"record_id": 7, "version": 1, "planning_revision": 3},
                       "assistant_proposal_status": "confirmed" if attempts else "pending"}
            if attempts:
                quality["applied_to"] = 7
            return Response(200, {"data": {"id": 8, "version": 2 if attempts else 1, "plan": preview, "quality": quality}})
        assert path.endswith("/proposals/8/confirm") and method == "POST"
        assert kwargs["headers"] == {"If-Match": "1"}
        attempts.append(path)
        return Response(200 if len(attempts) == 1 else 409, {})

    state = {"plan_trip": 7, "proposal_task": "task", "proposal_before": before, "proposal_input_revision": 3,
             "conversation": "session", "proposal_locked": before["plan"]["days"][1]["attractions"][0], "proposal_slot": slot}
    args, calls = setup(monkeypatch, sampler, tmp_path, "proposal", state, handler)
    (args.private_dir / "plan-plan.json").write_text(json.dumps(before), encoding="utf8")
    assert sampler.run(args)["passed"]
    assert len(attempts) == 2
    assert [path for _, path, _ in calls][-4:] == [attempts[0], "/api/history/8", attempts[1], "/api/history/7"]
