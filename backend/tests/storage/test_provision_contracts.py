"""Pure disposable provisioning and retained dataset-marker contracts."""
from unittest.mock import MagicMock,Mock
import pytest
from app.services import dataset_identity
from app.storage.database import DatabaseSettings,StorageUnavailable,reject_ambient_connection_options
from scripts.provision_agent_database import fixture_identity


def test_disposable_database_modes_cannot_cross_or_reuse_real_database_prefix():
    suffix=("trip_agent_runtime_test_n1","trip_agent_migrator_test_n1")
    fixture_identity("fixture","trip_agent_test_n1",*suffix,"synthetic-trip-agent-test:n1","127.0.0.1")
    fixture_identity("legacy-fixture","trip_agent_import_test_n1",*suffix,"synthetic-trip-agent-import-test:n1","::1")
    for args in (
        ("legacy-fixture","trip_agent_test_n1",*suffix,"synthetic-trip-agent-test:n1","127.0.0.1"),
        ("fixture","trip_agent_import_test_n1",*suffix,"synthetic-trip-agent-import-test:n1","127.0.0.1"),
        ("legacy-fixture","trip_agent_import_test_n1",*suffix,"synthetic-trip-agent-import-test:n2","127.0.0.1"),
        ("fixture","trip_agent_test_n1","trip_agent_runtime_test_n2",suffix[1],"synthetic-trip-agent-test:n1","127.0.0.1"),
        ("fixture","trip_agent_test_n1",*suffix,"synthetic-trip-agent-test:n1","external.invalid"),
        ("fresh","trip_agent",*suffix,"synthetic-trip-agent-test:n1","127.0.0.1"),
    ):
        with pytest.raises(ValueError):
            fixture_identity(*args)


def test_ambient_management_and_runtime_options_fail_instead_of_redirecting():
    reject_ambient_connection_options({})
    for key in ("PGSERVICE","PGHOSTADDR","PGOPTIONS","PGSSLROOTCERT","PGSSLMODE","PGCHANNELBINDING"):
        with pytest.raises(StorageUnavailable):
            reject_ambient_connection_options({key:"synthetic-setting"})


def test_previous_dataset_markers_are_still_required_before_pg_verification(tmp_path,monkeypatch):
    runtime=tmp_path/"runtime"
    legacy=tmp_path/"legacy"
    runtime.mkdir();legacy.mkdir()
    (runtime/".dataset-id").write_text("synthetic-dataset\n",encoding="utf-8")
    (legacy/".dataset-id").write_text("different-dataset\n",encoding="utf-8")
    for name,value in {"DATASET_ID":"synthetic-dataset","BUSINESS_URL":"http://fixture.invalid",
                       "INTERNAL_SERVICE_KEY":"synthetic-only","CHROMA_DIR":str(legacy),"DATASET_ENROLL_NEW":"false"}.items():
        monkeypatch.setenv(name,value)
    fake=MagicMock()
    fake.__enter__.return_value.get.return_value.json.return_value={"dataset_id":"synthetic-dataset","allow_initialize":False}
    monkeypatch.setattr(dataset_identity.httpx,"Client",lambda **kwargs:fake)
    pg=MagicMock()
    monkeypatch.setattr("app.storage.database.DatabaseSettings.from_env",Mock(return_value=Mock()))
    monkeypatch.setattr("app.storage.database.PostgresDatabase",pg)
    with pytest.raises(RuntimeError,match="another dataset"):
        dataset_identity.verify_dataset(runtime)
    pg.assert_not_called()
    (legacy/".dataset-id").write_text("synthetic-dataset\n",encoding="utf-8")
    dataset_identity.verify_dataset(runtime)
    pg.assert_called_once()
    pg.return_value.transaction.assert_called_once_with(read_only=True)
