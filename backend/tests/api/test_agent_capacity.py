import threading
import time

import pytest
from fastapi import HTTPException

from app.agent_api import main


def test_slow_capability_bulkhead_rejects_without_waiting(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    acquire = slots.acquire

    def nonblocking_acquire(blocking=True, timeout=None):
        # A blocking regression would otherwise deadlock on the permit held by this test.
        assert blocking is False
        return acquire(blocking, timeout)

    with slots:
        monkeypatch.setattr(slots, "acquire", nonblocking_acquire)
        with pytest.raises(HTTPException) as rejected:
            with main.capacity("fixture", slots):
                raise AssertionError("must not enter saturated capacity")
        assert rejected.value.status_code == 429
        assert not acquire(blocking=False)


def test_completed_execution_registrations_expire(monkeypatch):
    old = main.ExecutionRegistration("old", threading.Event(), completed_at=time.monotonic() - 10)
    active = main.ExecutionRegistration("active", threading.Event())
    monkeypatch.setattr(main, "_executions", {"old": old, "active": active})
    monkeypatch.setattr(main, "_execution_retention_seconds", 1)
    monkeypatch.setattr(main, "_execution_registry_max", 10)
    main._purge_executions(time.monotonic())
    assert "old" not in main._executions
    assert main._executions["active"] is active
