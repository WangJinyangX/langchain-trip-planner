"""Pure storage setup/accounting command contracts; never open a real database."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
import hashlib
import json

import pytest

from app.storage.database import StorageUnavailable
from scripts import initialize_agent_storage as init
from scripts import prepare_agent_campaign as campaign


class FakeDB:
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.transactions = []
    @contextmanager
    def transaction(self, *, read_only=False):
        self.transactions.append(read_only)
        value = next(self.steps)
        if isinstance(value, Exception):
            raise value
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = value
        yield conn


def setup_env(monkeypatch, mode="fresh", allow=True):
    for key, value in {"AGENT_DB_INIT_MODE":mode, "DATASET_ID":"synthetic-setup-dataset",
                       "DATASET_ENROLL_NEW":"true" if allow else "false",
                       "AGENT_DB_ADMIN_ROLE":"postgres"}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr(init,"authority",Mock(return_value={"dataset_id":"synthetic-setup-dataset","allow_initialize":allow}))
    monkeypatch.setattr(init,"DatabaseSettings",Mock(side_effect=lambda *a,**k: SimpleNamespace(purpose=k.get("purpose","runtime"))))
    create=Mock(return_value={"created_new_database":True,"enrollment_state":"legacy_pending" if mode=="legacy" else "fresh_ready"})
    monkeypatch.setattr(init,"provision",create)
    return create


def test_fresh_setup_explicit_existing_runtime_does_not_create(monkeypatch):
    create=setup_env(monkeypatch)
    db=FakeDB({"enrollment_state":"fresh_ready"})
    monkeypatch.setattr(init,"PostgresDatabase",lambda _:db)
    result=init.initialize()
    assert result=={"created":False,"verified_existing_runtime":True,"enrollment_state":"fresh_ready"}
    assert db.transactions==[True]
    create.assert_not_called()


def test_legacy_verified_cannot_be_used_as_fresh(monkeypatch):
    create=setup_env(monkeypatch)
    db=FakeDB({"enrollment_state":"legacy_verified"})
    monkeypatch.setattr(init,"PostgresDatabase",lambda _:db)
    with pytest.raises(ValueError,match="Existing enrollment mode differs"):
        init.initialize()
    create.assert_not_called()


def test_fresh_setup_new_requires_authority_and_local_enrollment(monkeypatch):
    create=setup_env(monkeypatch,allow=False)
    db=FakeDB(StorageUnavailable())
    monkeypatch.setattr(init,"PostgresDatabase",lambda _:db)
    with pytest.raises(ValueError,match="not authorized"):
        init.initialize()
    create.assert_not_called()


def test_fresh_setup_provisions_once_and_verifies_runtime(monkeypatch):
    create=setup_env(monkeypatch)
    db=FakeDB(StorageUnavailable(),{"enrollment_state":"fresh_ready"})
    monkeypatch.setattr(init,"PostgresDatabase",lambda _:db)
    result=init.initialize()
    assert result["created_new_database"] and result["enrollment_state"]=="fresh_ready"
    assert db.transactions==[True,True]
    create.assert_called_once()
    assert create.call_args.args[0].mode=="fresh"


def test_legacy_pending_is_not_runtime_ready_and_is_not_recreated(monkeypatch):
    create=setup_env(monkeypatch,mode="legacy",allow=False)
    runtime=FakeDB(StorageUnavailable())
    migration=FakeDB({"enrollment_state":"legacy_pending"})
    monkeypatch.setattr(init,"PostgresDatabase",lambda settings: migration if settings.purpose=="migration" else runtime)
    result=init.initialize()
    assert result=={"created":False,"legacy_pending":True,"runtime_ready":False}
    create.assert_not_called()


def test_existing_wrong_legacy_enrollment_refuses_reset(monkeypatch):
    create=setup_env(monkeypatch,mode="legacy",allow=False)
    runtime=FakeDB(StorageUnavailable())
    migration=FakeDB({"enrollment_state":"fresh_ready"})
    monkeypatch.setattr(init,"PostgresDatabase",lambda settings: migration if settings.purpose=="migration" else runtime)
    with pytest.raises(ValueError,match="Existing legacy Agent storage needs independent review"):
        init.initialize()
    create.assert_not_called()


def campaign_args(**changes):
    values=dict(kind="acceptance",campaign="reviewed-synthetic-run",confirm_isolated_campaign=True,
                text_limit=None,map_limit=None,rate_card=None,rate_card_sha256=None)
    return SimpleNamespace(**(values|changes))


@pytest.fixture
def fake_campaign(monkeypatch):
    for key in ("ACCEPTANCE_BUDGET_FILE","TRIP_EVAL_USAGE_LEDGER"):
        monkeypatch.delenv(key,raising=False)
    settings=Mock();db=Mock()
    monkeypatch.setattr(campaign.DatabaseSettings,"from_env",Mock(return_value=settings))
    monkeypatch.setattr(campaign,"PostgresDatabase",Mock(return_value=db))
    budget=Mock();evaluation=Mock()
    budget.return_value.create.return_value=False
    budget.return_value.counts.return_value=dict(text=3,vision=0,embedding=1,amap=4)
    evaluation.return_value.create.return_value=False
    evaluation.return_value.records.return_value=[Mock()]
    monkeypatch.setattr(campaign,"PostgresBudgetLedger",budget)
    monkeypatch.setattr(campaign,"PostgresEvaluationLedger",evaluation)
    return budget,evaluation


def test_accounting_setup_requires_explicit_permission_and_never_uses_old_file(fake_campaign):
    budget,evaluation=fake_campaign
    with pytest.raises(ValueError,match="approved isolated"):
        campaign.prepare(campaign_args(confirm_isolated_campaign=False))
    budget.assert_not_called();evaluation.assert_not_called()


def test_accounting_setup_old_sqlite_requires_migration(fake_campaign,monkeypatch):
    budget,evaluation=fake_campaign
    monkeypatch.setenv("ACCEPTANCE_BUDGET_FILE","synthetic-old.sqlite")
    with pytest.raises(ValueError,match="Migrate the old ledger"):
        campaign.prepare(campaign_args())
    budget.assert_not_called();evaluation.assert_not_called()


def test_acceptance_caps_are_fixed_and_retry_keeps_existing_counts(fake_campaign):
    budget,evaluation=fake_campaign
    with pytest.raises(ValueError,match="cannot exceed"):
        campaign.prepare(campaign_args(text_limit=campaign.LIMITS["text"]+1))
    with pytest.raises(ValueError,match="cannot exceed"):
        campaign.prepare(campaign_args(map_limit=0))
    result=campaign.prepare(campaign_args(text_limit=6,map_limit=10))
    assert result["created"] is False and result["provider_requests"]==0
    assert result["counts"]=={"text":3,"vision":0,"embedding":1,"amap":4}
    assert budget.call_args.args[2]=={"text":6,"vision":1,"embedding":40,"amap":10}
    evaluation.assert_not_called()


def test_evaluation_requires_frozen_rate_hash_and_preserves_existing_record_count(fake_campaign,monkeypatch,tmp_path):
    budget,evaluation=fake_campaign
    card=tmp_path/"rate.json"
    card.write_bytes(b"private synthetic test pricing")
    sha=hashlib.sha256(card.read_bytes()).hexdigest()
    monkeypatch.setattr(campaign,"_rate_card",Mock(return_value=(sha,"2026-01-01",{})))
    args=campaign_args(kind="evaluation",rate_card=card,rate_card_sha256="0"*64)
    with pytest.raises(ValueError,match="differs"):
        campaign.prepare(args)
    evaluation.assert_not_called()
    args.rate_card_sha256=sha
    result=campaign.prepare(args)
    assert result["created"] is False and result["record_count"]==1 and result["provider_requests"]==0
    assert result["cost_limit_nano_usd"]==campaign.LIMIT_NANO and result["rate_card_sha256"]==sha
    budget.assert_not_called()
