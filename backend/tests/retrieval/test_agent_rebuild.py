"""Rebuild orchestration with the in-process repository and synthetic authority.

Database CAS, persistence and vector binary behavior are covered separately by
the explicit PostgreSQL integration suite, not claimed by this fixture.
"""
from langchain_core.documents import Document
import pytest

from app.agent_api import rebuild as module
from app.services.retrieval import embeddings as embedding_module
from app.storage.contracts import IndexFamily, IndexFilter
from app.storage.postgres_index import StaleGeneration
from rag_fixtures import rag


_K = IndexFamily.KNOWLEDGE
_H = IndexFamily.HISTORY


def _snapshot(revision=10):
    return {"revision": revision, "records": [], "documents": []}


def _stable_post(path, body):
    if path == "/evidence/snapshot":
        return _snapshot()
    assert path == "/evidence/revision"
    return {"revision": 10}


def _public(text):
    return Document(page_content=text, metadata={"city": "合成城市", "source": "fixture-guide", "source_type": "markdown"})


def _history(text, user=7, record=42):
    return Document(page_content=text, metadata={"city": "合成城市", "user_id": user,
                                                 "record_id": record, "record_version": 1})


def _seed_old(rag):
    repository = rag.repository
    repository.seed(_K, [_public("原合成公开知识")], ids=["old-k"])
    repository.seed(_H, [_history("原合成历史")], ids=["old-h"])
    return repository.active_refs()


def test_business_revision_conflict_retains_old_manifest(rag, monkeypatch):
    repository = rag.repository
    old = _seed_old(rag)
    before = repository.revision
    rag._degraded = True
    monkeypatch.setattr(rag, "_load_knowledge_documents", lambda: [])
    def changed_authority(path, body):
        if path == "/evidence/snapshot":
            return _snapshot(10)
        assert path == "/evidence/revision"
        return {"revision": 11}
    monkeypatch.setattr(module, "post", changed_authority)
    with pytest.raises(StaleGeneration, match="Business evidence"):
        module.rebuild(rag)
    assert repository.active_refs() == old
    assert repository.revision == before
    assert [hit.vector_id for hit in repository.list_scope(old[_K], IndexFilter(city="合成城市"))] == ["old-k"]
    assert [hit.vector_id for hit in repository.list_scope(old[_H], IndexFilter(user_id=7))] == ["old-h"]
    assert rag._degraded


def test_index_mutation_conflict_retains_old_manifest(rag, monkeypatch):
    repository = rag.repository
    old = _seed_old(rag)
    before = repository.revision
    monkeypatch.setattr(rag, "_load_knowledge_documents", lambda: [_public("待构建的新合成知识")])
    monkeypatch.setattr(module, "post", _stable_post)
    original_embed = rag._embedding.embed_documents
    def embed_after_interleaved_index_change(texts):
        # Represents an independent local mutation while an embedding batch is
        # built. It is real domain fixture state, not an artificial CAS return.
        repository.seed(_H, [_history("并发保留的合成记录", record=43)], ids=["interleaved-h"])
        return original_embed(texts)
    monkeypatch.setattr(rag._embedding, "embed_documents", embed_after_interleaved_index_change)
    with pytest.raises(StaleGeneration, match="Agent index changed"):
        module.rebuild(rag)
    refs = repository.active_refs()
    assert refs[_K] == old[_K]
    assert refs[_H].generation_id == old[_H].generation_id
    assert refs[_H].mutation_revision == old[_H].mutation_revision + 1
    assert repository.revision == before + 1
    assert [hit.vector_id for hit in repository.list_scope(refs[_H], IndexFilter(user_id=7))] == [
        "old-h", "interleaved-h",
    ]


def test_verified_generation_switches_once(rag, monkeypatch):
    repository = rag.repository
    old = _seed_old(rag)
    before = repository.revision
    rag._degraded = True
    monkeypatch.setattr(rag, "_load_knowledge_documents", lambda: [_public("新的合成公开知识")])
    monkeypatch.setattr(module, "post", _stable_post)
    original_activate = repository.activate_pair
    switched = []
    def observe_activation(refs, **kwargs):
        switched.append((tuple(refs), kwargs["previous"].copy()))
        return original_activate(refs, **kwargs)
    monkeypatch.setattr(repository, "activate_pair", observe_activation)
    outcome = module.rebuild(rag)
    assert outcome["success"]
    refs = repository.active_refs()
    assert len(switched) == 1 and switched[0][1] == old
    assert {ref.family for ref in switched[0][0]} == {_K, _H}
    assert {ref.generation_id for ref in refs.values()} == {outcome["generation"]}
    assert all(refs[family].generation_id != old[family].generation_id for family in (_K, _H))
    assert repository.revision == before + 1
    assert [hit.content for hit in repository.list_scope(refs[_K], IndexFilter(city="合成城市"))] == [
        "新的合成公开知识",
    ]
    assert not repository.list_scope(refs[_H], IndexFilter(user_id=7))
    assert list(repository.generations[(old[_K].generation_id, _K)]) == ["old-k"]
    assert list(repository.generations[(old[_H].generation_id, _H)]) == ["old-h"]
    assert not rag._degraded


def test_preview_does_not_create_collections_or_replace_manifest(rag, monkeypatch):
    repository = rag.repository
    old = _seed_old(rag)
    before = repository.revision
    generations = {key: dict(rows) for key, rows in repository.generations.items()}
    monkeypatch.setattr(rag, "_load_knowledge_documents", lambda: [])
    monkeypatch.setattr(module, "post", _stable_post)
    def unexpected_write(*args, **kwargs):
        pytest.fail("Preview may neither stage nor activate or embed")
    for name in ("pending_pair", "create_pair", "append", "verify_source_documents", "activate_pair"):
        monkeypatch.setattr(repository, name, unexpected_write)
    monkeypatch.setattr(rag._embedding, "embed_documents", unexpected_write)
    monkeypatch.setattr(rag._embedding, "embed_query", unexpected_write)
    outcome = module.rebuild(rag, preview=True)
    assert outcome["success"] and outcome["preview"]
    assert outcome["estimated_embedding_requests"] == 0
    assert repository.active_refs() == old
    assert repository.revision == before
    assert repository.generations == generations
    assert not repository.stages


def test_preview_counts_adapter_batches_within_resume_batches(rag, monkeypatch):
    repository = rag.repository
    before = repository.current_state()
    # 17 source chunks belong to restart batches of 16 and 1. For an adapter
    # limit of 10 the actual adapter sends batches of 10, 6, 1. Production no
    # longer emits the two Chroma initialization/probe requests.
    monkeypatch.setattr(rag, "_load_knowledge_documents", lambda: [_public(f"page {i}") for i in range(17)])
    monkeypatch.setattr(module, "post", _stable_post)
    monkeypatch.setattr(module, "_EMBED_BATCH_SIZE", 10)
    monkeypatch.setattr(embedding_module, "_EMBED_BATCH_SIZE", 10)
    adapter = embedding_module._OpenAICompatEmbeddings(
        "fixture-only-not-a-credential", "http://fixture.invalid", dimensions=3072,
    )
    batches = []
    def bounded_stub(texts, timeout_seconds):
        # Exercise real adapter batching while replacing only outbound I/O.
        batches.append(list(texts))
        return [[0.1] * adapter.dimensions for _ in texts]
    monkeypatch.setattr(adapter, "_embed_bounded", bounded_stub)
    monkeypatch.setattr(rag, "_embedding", adapter)
    estimate = module.rebuild(rag, preview=True)
    assert estimate["chunks"] == 17
    assert estimate["history_records"] == 0
    assert estimate["estimated_embedding_requests"] == 3
    assert estimate["input_utf8_bytes"] == 109
    assert batches == []
    assert repository.current_state() == before
    assert not repository.stages
    result = module.rebuild(rag)
    assert result["success"] and result["chunks"] == 17
    assert [len(batch) for batch in batches] == [10, 6, 1]
    assert [text for batch in batches for text in batch] == [f"page {i}" for i in range(17)]
    assert len(batches) == estimate["estimated_embedding_requests"]
