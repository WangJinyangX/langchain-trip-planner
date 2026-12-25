from concurrent.futures import ThreadPoolExecutor
import pytest

from app.services.call_budget import reserve, CallBudgetExceeded
from app.storage.database import StorageUnavailable
from app.storage.ledger import LedgerConflict
from ledger_fixture import budget_campaign, install_database


def test_durable_atomic_per_category_stop(monkeypatch):
    fake = install_database(monkeypatch)
    ledger = budget_campaign(monkeypatch, fake)

    def call(_):
        try:
            reserve("text")
            return True
        except CallBudgetExceeded:
            return False

    # This fixture serializes requests; real concurrent PG transactions are a
    # separate integration test. Here prove the runtime reserve uses the ledger.
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(call, range(30))) == 12
    assert ledger.counts()["text"] == 12
    with pytest.raises(CallBudgetExceeded):
        reserve("text")
    reserve("amap")
    reserve("vision")
    with pytest.raises(CallBudgetExceeded):
        reserve("vision")
    reserve("embedding")
    assert ledger.counts() == {"text": 12, "vision": 1, "embedding": 1, "amap": 1}


def test_missing_or_corrupt_campaign_fails_closed(monkeypatch):
    fake = install_database(monkeypatch)
    monkeypatch.setenv("ACCEPTANCE_BUDGET_CAMPAIGN", "unknown")
    with pytest.raises(LedgerConflict):
        reserve("vision")
    assert fake.budgets == {}
    ledger = budget_campaign(monkeypatch, fake)
    del fake.counters[(ledger.campaign_id, "embedding")]
    with pytest.raises(LedgerConflict):
        reserve("vision")


@pytest.mark.parametrize("with_new_campaign", [False, True])
def test_legacy_file_setting_never_falls_back_or_is_modified(tmp_path, monkeypatch, with_new_campaign):
    fake = install_database(monkeypatch)
    if with_new_campaign:
        budget_campaign(monkeypatch, fake)
    old = tmp_path / "budget.sqlite3"
    old.write_bytes(b"immutable synthetic legacy ledger")
    monkeypatch.setenv("ACCEPTANCE_BUDGET_FILE", str(old))
    with pytest.raises(StorageUnavailable, match="explicitly migrate"):
        reserve("vision")
    assert old.read_bytes() == b"immutable synthetic legacy ledger"
    if with_new_campaign:
        assert fake.counters[("budget-fixture", "vision")]["used"] == 0


def test_disabled_without_acceptance_setting(monkeypatch):
    fake = install_database(monkeypatch)
    reserve("text")
    assert fake.events == []
