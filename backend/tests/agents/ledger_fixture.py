"""Synthetic ledger fixture. Serialization here does not prove PostgreSQL concurrency."""
from contextlib import contextmanager
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import RLock

from app.storage import database, ledger

# Use the already independently tested SQL contract double from the sibling
# storage tests, without requiring the real database or driver.
_spec = spec_from_file_location("_agent_ledger_contract_fixture", Path(__file__).resolve().parents[1] / "storage" / "test_ledger_contracts.py")
_module = module_from_spec(_spec)
_spec.loader.exec_module(_module)


class SerializedDatabase(_module.FakeDatabase):
    def __init__(self):
        super().__init__()
        self.mutex = RLock()

    @contextmanager
    def transaction(self, *, read_only=False, timeout_ms=None):
        with self.mutex:
            with super().transaction(read_only=read_only, timeout_ms=timeout_ms) as connection:
                yield connection


def install_database(monkeypatch):
    from app.services import call_budget
    from app.evals import provider_usage
    fake = SerializedDatabase()
    monkeypatch.setattr(database.DatabaseSettings, "from_env", classmethod(lambda cls: object()))
    for module in (call_budget, provider_usage):
        monkeypatch.setattr(module, "PostgresDatabase", lambda settings: fake)
    for key in ("ACCEPTANCE_BUDGET_FILE", "ACCEPTANCE_BUDGET_CAMPAIGN",
                "TRIP_EVAL_USAGE_LEDGER", "TRIP_EVAL_USAGE_CAMPAIGN"):
        monkeypatch.delenv(key, raising=False)
    return fake


def budget_campaign(monkeypatch, fake, identity="budget-fixture"):
    from app.services import call_budget
    monkeypatch.setenv("ACCEPTANCE_BUDGET_CAMPAIGN", identity)
    result = ledger.PostgresBudgetLedger(fake, identity, call_budget.LIMITS)
    result.create()
    return result
