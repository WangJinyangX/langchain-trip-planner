"""Actual PostgreSQL storage + RAG entrypoints, explicitly synthetic provider/Java.

This test requires its own disposable database. It never uses the storage-contract
fixture, production data, an external model/Java request, or creates a database.
The owner provisions the exact new fixture and retires it separately.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.storage.contracts import (DistanceMetric, EmbeddingSpace, GenerationRef,
    IndexDocument, IndexFamily, IndexFilter, manifest_digest, ordered_manifest_digest)
from app.storage.database import PostgresDatabase
from app.storage.generations import GenerationRepository, StageSource
from app.services import rag_service
from test_postgres_integration import _ENV_KEYS, _fixture_settings


K,H=IndexFamily.KNOWLEDGE,IndexFamily.HISTORY
SPACE=EmbeddingSpace("compatible","https://example.invalid/v1","synthetic-3072",3072,DistanceMetric.L2)
def vector(first):
    return (float(first),)+(0.0,)*3071


def rag_fixture_settings(env):
    # Independent explicit nonce; an ordinary AGENT_DB_TEST_* fixture cannot
    # accidentally opt into this separate application-read/write case.
    if any(env.get(key) for key in _ENV_KEYS):
        raise ValueError("RAG runtime needs its own separate fixture settings")
    return _fixture_settings({key:env.get(key.replace("AGENT_DB_TEST_","AGENT_DB_RAG_TEST_")) for key in _ENV_KEYS})


def test_rag_fixture_guard_is_independent():
    assert rag_fixture_settings({}) is None
    with pytest.raises(ValueError,match="own separate"):
        rag_fixture_settings({"AGENT_DB_TEST_DISPOSABLE":"1"})
    path=Path(__file__).resolve().parent/"not-opened-synthetic-rag.dsn"
    keys=[key.replace("AGENT_DB_TEST_","AGENT_DB_RAG_TEST_") for key in _ENV_KEYS]
    values=("1",str(path),"127.0.0.1","19840","trip_agent_test_ragfixture",
            "trip_agent_runtime_test_ragfixture","synthetic-trip-agent-test:ragfixture","1.0.0")
    env=dict(zip(keys,values))
    settings,version=rag_fixture_settings(env)
    assert settings.database.endswith("_ragfixture") and version=="1.0.0"
    for key,value in (("AGENT_DB_RAG_TEST_HOST","example.invalid"),("AGENT_DB_RAG_TEST_NAME","trip_agent"),
                      ("AGENT_DB_RAG_TEST_DISPOSABLE","0"),("AGENT_DB_RAG_TEST_ROLE","trip_agent_runtime")):
        with pytest.raises(ValueError): rag_fixture_settings({**env,key:value})


@pytest.fixture
def real_rag_repo():
    configured=rag_fixture_settings(os.environ)
    if configured is None:
        pytest.skip("Explicit independent synthetic AGENT_DB_RAG_TEST_* fixture not supplied")
    settings,version=configured
    db=PostgresDatabase(settings)
    with db.transaction(read_only=True) as connection:
        metadata=connection.execute("""SELECT current_setting('server_version_num')::int AS server,
            (SELECT extversion FROM pg_extension WHERE extname='vector') AS vector,
            (SELECT count(*) FROM agent_storage.index_generation) AS generations,
            (SELECT count(*) FROM agent_storage.index_chunk) AS chunks,
            (SELECT count(*) FROM agent_storage.active_index) AS active,
            (SELECT count(*) FROM agent_storage.index_command) AS commands,
            (SELECT count(*) FROM agent_storage.index_erasure) AS erasures,
            (SELECT mutation_revision FROM agent_storage.dataset WHERE singleton) AS revision""").fetchone()
        assert metadata=={"server":170012,"vector":version,"generations":0,"chunks":0,"active":0,
                         "commands":0,"erasures":0,"revision":0}
    return GenerationRepository(db)


def public(identifier,doc,city,text,first):
    return IndexDocument.checked(K,SPACE,identifier,text,{"city":city,"document_id":doc,"document_version":1,
        "source":"synthetic-guide.md","source_tier":"synthetic","page":doc,"chunk_id":identifier,
        "poi_id":"fixture-poi-"+identifier,"entity_name":"synthetic-"+identifier},vector(first))


def history(identifier,user,first,*,old=False):
    values={"record_id":7,"record_version":1,"city":"SyntheticA"}
    if user is not None: values["user_id"]=user
    return IndexDocument.checked(H,SPACE,identifier,identifier+" content",values,vector(first),legacy_import=old)


def install(repo,label,knowledge,history_rows):
    previous=repo.active_refs()
    before=repo.dataset_revision()
    fingerprint=hashlib.sha256(("synthetic-rag:"+label).encode()).hexdigest()
    revision="fixture-source-"+label
    refs=[]
    for family,docs in ((K,knowledge),(H,history_rows)):
        ref=GenerationRef(label+"-"+family.value,family,SPACE,0)
        repo.create(ref,StageSource(fingerprint,revision,before,len(docs)),label+"-physical-"+family.value)
        if docs:
            assert repo.append(ref,0,docs,legacy_import=True)==len(docs)
        repo.verify(ref,manifest_digest(docs,SPACE),ordered_manifest_digest(docs,SPACE))
        refs.append(ref)
    repo.activate_pair(refs,source_fingerprint=fingerprint,source_revision=revision,previous=previous)


def test_real_postgres_rag_exact_scope_fusion_current_visibility_and_degradation(real_rag_repo,monkeypatch):
    repo=real_rag_repo
    install(repo,"empty",[],[])
    settings=SimpleNamespace(rag_enabled=True,embedding_api_key="synthetic-only",
        llm_api_key=None,embedding_base_url=SPACE.endpoint,llm_base_url=None,
        embedding_model=SPACE.model,embedding_dimensions=SPACE.dimensions)
    fake=Mock()
    fake.embed_query.return_value=list(vector(1))
    monkeypatch.setattr(rag_service,"get_settings",lambda:settings)
    monkeypatch.setattr(rag_service,"_OpenAICompatEmbeddings",Mock(return_value=fake))
    authority_calls=[]
    allowed_doc_versions={1:1,2:1,3:1}
    def authority(path,payload):
        assert path=="/evidence/visible"
        authority_calls.append(payload)
        indices=[]
        for index,row in enumerate(payload["candidates"]):
            if payload["user_id"] is None:
                if allowed_doc_versions.get(row.get("document_id"))==row.get("document_version"):
                    indices.append(index)
            elif row.get("user_id")==payload["user_id"] and row.get("record_version")==1:
                indices.append(index)
        return {"allowed":indices}
    monkeypatch.setattr("app.agent_api.business_client.post",authority)
    rag=rag_service.RagService(repository=repo)
    assert rag.is_ready()
    assert rag.retrieve("museum",city="SyntheticA",user_id=7)==[]
    fake.embed_query.assert_not_called()
    assert authority_calls==[]
    # Same phrase belongs most strongly to B lexical, while A is closest
    # vector. Cross-city and other/legacy-unscoped histories remain isolated.
    rows=[public("A",1,"SyntheticA","A gallery",1),
          public("B",2,"SyntheticA","B museum museum museum",2),
          public("C",3,"SyntheticA","C river",3),
          public("D",4,"SyntheticB","D museum forbidden city",1)]
    histories=[history("own-record",7,1),history("other-record",8,1),history("legacy-unscoped",None,1,old=True)]
    install(repo,"filled",rows,histories)
    assert rag.is_ready()
    refs=repo.active_refs()
    assert [row.vector_id for row in repo.nearest(refs[K],vector(1),IndexFilter(city="SyntheticA"),limit=3)]==["A","B","C"]
    result=rag.retrieve("museum",city="SyntheticA",k=3,user_id=7)
    fake.embed_query.assert_called_once_with("museum")
    assert any("B museum" in value for value in result)
    assert any("A gallery" in value for value in result)
    assert "B museum" in result[0]  # actual BM25 + exact PG vector + RRF
    assert any("own-record content" in value for value in result)
    assert not any(any(hidden in value for hidden in ("other-record","legacy-unscoped","forbidden city")) for value in result)
    assert len(authority_calls)==2
    assert {row["user_id"] for row in authority_calls[1]["candidates"]}=={7}
    # Existing lexical cache/reference cannot replace current Java visibility.
    cache_ref=rag._lexical_cache_version
    allowed_doc_versions[2]=2
    fake.embed_query.reset_mock()
    next_result=rag.retrieve("museum",city="SyntheticA",k=3,user_id=7)
    fake.embed_query.assert_called_once_with("museum")
    assert rag._lexical_cache_version==cache_ref
    assert not any("B museum" in value for value in next_result)
    assert len(authority_calls)==4
    # Restore Java approval; provider failure returns public lexical only.
    allowed_doc_versions[2]=1
    fake.embed_query.reset_mock()
    fake.embed_query.side_effect=TimeoutError("synthetic timeout")
    degraded=rag.retrieve("museum",city="SyntheticA",k=3,user_id=7)
    assert any("B museum" in value for value in degraded)
    assert not any("record content" in value for value in degraded)
    fake.embed_query.assert_called_once_with("museum")
    assert len(authority_calls)==5 and authority_calls[-1]["user_id"] is None
