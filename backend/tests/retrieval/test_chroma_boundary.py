"""Storage boundary contracts after the embedded index migration.

The actual PostgreSQL binary/vector round trip is covered separately in
test_postgres_integration.py. No legacy server endpoints or external provider
routes are used here.
"""
from unittest.mock import Mock
import pytest

from app.storage.contracts import IndexFamily,IndexFilter
from app.storage.database import DatabaseSettings,PostgresDatabase,StorageUnavailable


def test_agent_index_connection_rejects_ambient_target_configuration(monkeypatch,tmp_path):
    path=tmp_path/"synthetic-only.dsn"
    path.write_text("synthetic connection fixture",encoding="utf-8")
    settings=DatabaseSettings(path,"synthetic","isolated",5432,"trip_agent_test","trip_agent_runtime_test")
    driver=Mock()
    driver.Error=RuntimeError
    params={"host":"isolated","port":"5432","dbname":"trip_agent_test","user":"trip_agent_runtime_test",
            "password":"synthetic-only"}
    database=PostgresDatabase(settings)
    monkeypatch.setattr(database,"_driver",lambda: (driver,lambda _:params,None,None,None,None))
    monkeypatch.setenv("PGHOSTADDR","127.0.0.1")
    with pytest.raises(StorageUnavailable,match="Ambient PostgreSQL"):
        with database.transaction():
            pytest.fail("Ambiguous connection was accepted")
    driver.connect.assert_not_called()


def test_supplied_vector_retrieval_does_not_call_embedding_or_remote_loader(rag,monkeypatch):
    from langchain_core.documents import Document
    rag.repository.seed(IndexFamily.HISTORY,[Document(page_content="synthetic local evidence",
        metadata={"user_id":1,"record_id":2,"record_version":1})],vectors=[[1.0]+[0.0]*3071])
    rag._embedding.embed_query=Mock(side_effect=AssertionError("External embedding must not be called"))
    ref=rag._active_ref(IndexFamily.HISTORY)
    docs=rag._nearest_documents(ref,[1.0]+[0.0]*3071,IndexFilter(user_id=1),1)
    assert docs[0].metadata["user_id"]==1
    rag._embedding.embed_query.assert_not_called()


def test_agent_does_not_expose_legacy_vector_server_collection_routes():
    from app.agent_api import main
    paths=[route.path for route in main.app.routes if hasattr(route,"path")]
    assert paths
    assert not any(path.startswith("/api/v2/tenants") or "/collections" in path for path in paths)
