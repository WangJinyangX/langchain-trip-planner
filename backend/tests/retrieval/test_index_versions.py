"""Versioned runtime command orchestration using the in-process repository.

These are not tests of a retired SQLite file or claims of actual PG durability;
the PostgreSQL integration suite proves persisted command effects independently.
"""
import json

from fastapi import HTTPException
import pytest

from app.agent_api import indexing
from app.storage.contracts import IndexFamily, IndexFilter
from rag_fixtures import rag


def test_delete_tombstone_rejects_old_and_duplicate_commands(rag, monkeypatch):
    repository = rag.repository
    def unexpected(*args, **kwargs):
        pytest.fail("Deletion must not initialize RAG")
    monkeypatch.setattr(indexing, "get_rag_service", unexpected)
    def delete(version):
        return indexing.history({"operation": "delete", "record_id": 5, "user_id": 1, "job_id": version})
    before = repository.revision
    assert delete(8) == {"success": True}
    assert repository.commands["history:1:5"] == (8, True)
    assert repository.erased["history:1:5"] == 8
    assert delete(7) == {"success": True, "ignored": True}
    assert delete(8) == {"success": True, "ignored": True}
    assert repository.revision == before + 1
    assert delete(9) == {"success": True}
    assert repository.commands["history:1:5"] == (9, True)
    assert repository.erased["history:1:5"] == 9
    assert repository.revision == before + 2


def test_uncertain_write_can_repeat_but_older_write_cannot(rag, monkeypatch):
    repository = rag.repository
    text = "合成数据：示例博物馆的课程演示时段为上午九点；这不是现实地点。"
    body = {"operation": "upsert", "document_id": 9, "document_version": 4, "document": {
        "city": "合成城市", "title": "合成指南", "source_tier": "community", "version": 4,
        "extracted_pages_json": json.dumps([text], ensure_ascii=False),
    }}
    original_embed = rag._embedding.embed_documents
    attempts = []
    def interrupted_once(texts):
        attempts.append(list(texts))
        if len(attempts) == 1:
            raise RuntimeError("synthetic embedding interruption")
        return original_embed(texts)
    monkeypatch.setattr(rag._embedding, "embed_documents", interrupted_once)
    before = repository.revision
    with pytest.raises(HTTPException) as error:
        indexing.document(body)
    assert error.value.status_code == 503
    assert repository.commands["document:9"] == (4, False)
    assert repository.revision == before
    # An older completion/delete attempt must neither consume the pending
    # version nor change the current index.
    assert indexing.document({"operation": "delete", "document_id": 9, "document_version": 3}) == {
        "success": True, "ignored": True,
    }
    assert repository.commands["document:9"] == (4, False)
    assert repository.revision == before and len(attempts) == 1
    assert indexing.document(body) == {"success": True}
    assert repository.commands["document:9"] == (4, True)
    assert repository.revision == before + 1
    ref = repository.active_refs()[IndexFamily.KNOWLEDGE]
    indexed = repository.list_scope(ref, IndexFilter(city="合成城市", document_id=9))
    assert len(indexed) == 1
    assert indexed[0].content == text
    assert indexed[0].metadata["document_version"] == 4
    assert indexing.document(body) == {"success": True, "ignored": True}
    assert len(attempts) == 2 and repository.revision == before + 1


def test_positive_version_required(rag, monkeypatch):
    repository = rag.repository
    def unexpected(*args, **kwargs):
        pytest.fail("An invalid command must not initialize RAG")
    monkeypatch.setattr(indexing, "get_rag_service", unexpected)
    before = repository.current_state()
    with pytest.raises(ValueError, match="positive"):
        indexing.document({"operation": "delete", "document_id": 9, "document_version": 0})
    assert repository.current_state() == before
    assert not repository.commands and not repository.erased
