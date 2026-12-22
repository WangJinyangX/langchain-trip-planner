"""Offline report isolation for repeat Java acceptance invocations."""
import json
from types import SimpleNamespace

import httpx
import pytest

from scripts import java_live_acceptance as live


def test_resumed_acceptance_preserves_reports_and_private_state(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    evidence = repo / "docs/evidence/java-migration/live.json"
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"historical")
    monkeypatch.setattr(live, "ROOT", repo)
    monkeypatch.setenv("APP_PORT", "8380")
    monkeypatch.setattr(live, "budget_ledger", lambda: (tmp_path / "no-calls", "offline"))
    monkeypatch.setattr(live.subprocess, "check_output", lambda *args, **kw: "offline")
    private = tmp_path / "private"
    private.mkdir()
    state = private / "live-state.json"
    cases = {"beijing_one_day": {}, "shanghai_two_days": {}}
    state.write_text(json.dumps({"token": "offline-only", "cases": cases}), encoding="utf-8")
    args = SimpleNamespace(action="plans", private=private, output=private / "sample.json")
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"sources": []})

    client = httpx.Client
    monkeypatch.setattr(live.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    live.run(args)
    raw = args.output.read_bytes()
    assert b"offline-only" not in raw
    assert json.loads(raw)["cases"]["public_research"]["response"] == {"sources": []}
    with pytest.raises(FileExistsError):
        live.run(args)
    assert args.output.read_bytes() == raw
    args.output = private / "resumed.json"
    live.run(args)
    assert json.loads(args.output.read_bytes()) == json.loads(raw)
    assert requests == ["/healthz", "/api/research", "/healthz"]
    assert json.loads(state.read_bytes())["token"] == "offline-only"
    assert evidence.read_bytes() == b"historical"


@pytest.mark.parametrize("destination", ["repo/response.json", "private/live-state.json", "elsewhere/report.json"])
def test_invalid_report_path_fails_before_runtime_access(monkeypatch, tmp_path, destination):
    monkeypatch.setattr(live, "ROOT", tmp_path / "repo")
    monkeypatch.setattr(live, "budget_ledger", lambda: pytest.fail("unexpected runtime access"))
    args = SimpleNamespace(private=tmp_path / "private", output=tmp_path / destination)
    with pytest.raises(ValueError, match="new report"):
        live.run(args)
    assert not args.output.exists()
