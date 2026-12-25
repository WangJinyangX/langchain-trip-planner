"""Erasure command routing against synthetic, in-process generations.

This verifies deletion orchestration and no embedding initialization. Actual
PostgreSQL multi-generation erasure and durability have a separate suite.
"""
from langchain_core.documents import Document
import pytest

from app.agent_api import indexing
from app.storage.contracts import IndexFamily, IndexFilter
from rag_fixtures import rag


def _without_embedding(rag, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Deletion must not initialize or call embedding")
    monkeypatch.setattr(indexing, "get_rag_service", unexpected)
    monkeypatch.setattr(rag._embedding, "embed_query", unexpected)
    monkeypatch.setattr(rag._embedding, "embed_documents", unexpected)


def _seed_generation_copies(repository, family, documents, names):
    repository.seed(family, documents, ids=["mine", "other"])
    ref = repository.active_refs()[family]
    active_key = (ref.generation_id, family)
    # Fixture preparation only: identical original vector IDs in separately
    # retained/building generations, the former Chroma physical collections.
    copies = [active_key]
    for name in names:
        key = (name, family)
        repository.generations[key] = dict(repository.generations[active_key])
        copies.append(key)
    return copies


def test_erasure_purges_retained_generations_without_embedding_service(rag, monkeypatch):
    repository = rag.repository
    family = IndexFamily.HISTORY
    keys = _seed_generation_copies(repository, family, [
        Document(page_content="合成用户七", metadata={"record_id": 42, "user_id": 7, "record_version": 1}),
        Document(page_content="合成用户八", metadata={"record_id": 42, "user_id": 8, "record_version": 1}),
    ], ["trip_history_retired", "trip_history_building"])
    _without_embedding(rag, monkeypatch)
    before = repository.revision
    assert indexing.history({"operation": "delete", "record_id": 42, "user_id": 7, "job_id": 9}) == {
        "success": True,
    }
    assert repository.revision == before + 1
    for key in keys:
        rows = repository.generations[key]
        assert list(rows) == ["other"]
        assert rows["other"].metadata["user_id"] == 8
    ref = repository.active_refs()[family]
    assert not repository.has_scope(ref, IndexFilter(user_id=7, record_id=42))
    assert [hit.vector_id for hit in repository.list_scope(ref, IndexFilter(user_id=8, record_id=42))] == ["other"]
    assert indexing.history({"operation": "delete", "record_id": 42, "user_id": 7, "job_id": 8}) == {
        "success": True, "ignored": True,
    }
    assert repository.revision == before + 1


def test_document_erasure_deletes_all_copies_and_keeps_other_documents(rag, monkeypatch):
    repository = rag.repository
    family = IndexFamily.KNOWLEDGE
    keys = _seed_generation_copies(repository, family, [
        Document(page_content="合成待删除资料", metadata={"city": "合成城市", "document_id": 3, "document_version": 4}),
        Document(page_content="合成保留资料", metadata={"city": "合成城市", "document_id": 4, "document_version": 1}),
    ], ["trip_knowledge_retired"])
    _without_embedding(rag, monkeypatch)
    before = repository.revision
    assert indexing.document({"operation": "delete", "document_id": 3, "document_version": 5}) == {
        "success": True,
    }
    assert repository.revision == before + 1
    for key in keys:
        rows = repository.generations[key]
        assert list(rows) == ["other"]
        assert rows["other"].metadata["document_id"] == 4
    ref = repository.active_refs()[family]
    assert not repository.has_scope(ref, IndexFilter(city="合成城市", document_id=3))
    assert [hit.vector_id for hit in repository.list_scope(ref, IndexFilter(city="合成城市", document_id=4))] == ["other"]
