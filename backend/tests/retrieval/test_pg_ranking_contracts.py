"""Independent RRF/citation identity and current Java visibility contracts.

The rankings and Java authorization responses are synthetic. These exercise the
real RAG composition, not an external Java service, actual PG, or a model call.
"""
from langchain_core.documents import Document

from app.agent_api import business_client
from app.services.retrieval.hybrid_search import HybridSearch
from app.storage.contracts import IndexFamily
from rag_fixtures import rag


def _doc(label, *, page=1, source="source", document_id=5, chunk_id=None, content=None, **metadata):
    return Document(page_content=label if content is None else content, metadata={
        "chunk_id": label if chunk_id is None else chunk_id, "document_id": document_id,
        "source": source, "page": page, **metadata,
    })


def test_original_rrf_weights_reverse_distinct_single_channel_ranks():
    a, b, c = _doc("A"), _doc("B", provenance="vector-first"), _doc("C")
    repeated_b = _doc("B", provenance="lexical-second")
    # B=1/62 + 1.2/61; C=1.2/62; A=1/61. The historical lexical
    # weight therefore puts C above A, despite the latter's rank-one vector.
    result = HybridSearch._rrf_documents([a, b], [repeated_b, c], limit=4)
    assert [d.page_content for d in result] == ["B", "C", "A"]
    assert result[0] is b and result[0].metadata["provenance"] == "vector-first"
    assert [d.page_content for d in HybridSearch._rrf_documents([a, b], [repeated_b, c], limit=2)] == ["B", "C"]


def test_rrf_dedup_identity_preserves_chunk_document_source_page_and_exact_content():
    base = _doc("base", chunk_id="chunk", document_id=5, page=1, source="manual", content="合成原文")
    copy = _doc("copy", chunk_id="chunk", document_id=5, page=1, source="manual", content="合成原文",
                extra="dedup-should-keep-first")
    variants = [
        _doc("chunk", chunk_id="other", document_id=5, page=1, source="manual", content="合成原文"),
        _doc("doc", chunk_id="chunk", document_id=6, page=1, source="manual", content="合成原文"),
        _doc("source", chunk_id="chunk", document_id=5, page=1, source="other", content="合成原文"),
        _doc("page", chunk_id="chunk", document_id=5, page=2, source="manual", content="合成原文"),
        _doc("content", chunk_id="chunk", document_id=5, page=1, source="manual", content="另一合成原文"),
    ]
    results = HybridSearch._rrf_documents([base, *variants], [copy], limit=10)
    assert len(results) == 6 and results[0] is base
    assert all(any(actual is expected for actual in results) for expected in variants)
    assert all(actual is not copy for actual in results)


def test_current_java_visibility_rechecked_even_when_lexical_generation_does_not_change(rag, monkeypatch):
    repository = rag.repository
    city = "合成城市"
    transient = _doc("合成暂可见资料", city=city, source="guide-a", source_type="multimodal",
                     document_id=101, document_version=1, page=7)
    stable = _doc("合成仍可见资料", city=city, source="guide-b", source_type="multimodal",
                  document_id=102, document_version=1, page=8)
    repository.seed(IndexFamily.KNOWLEDGE, [transient, stable], ids=["public-101", "public-102"])
    repository.seed(IndexFamily.HISTORY, [
        Document(page_content="合成我的同编号记录", metadata={"city": city, "record_id": 42,
                  "user_id": 7, "record_version": 1}),
        Document(page_content="合成另一人的同编号记录", metadata={"city": city, "record_id": 42,
                  "user_id": 8, "record_version": 1}),
    ], ids=["history-7-42", "history-8-42"])
    authority_documents = {101: 1, 102: 1}
    authority_history = {(7, 42): 1, (8, 42): 1}
    observed = []
    def current_visibility(path, body):
        assert path == "/evidence/visible"
        observed.append((body["user_id"], [dict(meta) for meta in body["candidates"]]))
        allowed = []
        for index, meta in enumerate(body["candidates"]):
            if "record_id" in meta:
                key = (meta.get("user_id"), meta["record_id"])
                if body["user_id"] == key[0] and authority_history.get(key) == meta["record_version"]:
                    allowed.append(index)
            elif authority_documents.get(meta["document_id"]) == meta["document_version"]:
                allowed.append(index)
        return {"allowed": allowed}
    monkeypatch.setattr(business_client, "post", current_visibility)
    before = repository.current_state()
    first = rag.retrieve("合成资料", city=city, user_id=7, k=2)
    assert len(first) == 3
    assert any("guide-a" in line and "第7页" in line and "合成暂可见资料" in line for line in first)
    assert any("guide-b" in line and "第8页" in line and "合成仍可见资料" in line for line in first)
    assert any("合成我的同编号记录" in line for line in first)
    assert all("合成另一人的同编号记录" not in line for line in first)
    assert len(observed) == 2 and [call[0] for call in observed] == [None, 7]
    assert [record["user_id"] for record in observed[1][1]] == [7]
    cached_statistics = rag._lexical_cache[city]
    # Current Java version/visibility changes, without changing cached lexical
    # stats, generation ID or local repository mutation. Every request must
    # honor the latest authority response rather than rely on the earlier result.
    authority_documents[101] = 2
    authority_history.pop((7, 42))
    second = rag.retrieve("合成资料", city=city, user_id=7, k=2)
    assert repository.current_state() == before
    assert rag._lexical_cache[city] is cached_statistics
    assert len(observed) == 4 and [call[0] for call in observed] == [None, 7, None, 7]
    assert {meta["document_id"] for meta in observed[2][1]} == {101, 102}
    assert [meta["user_id"] for meta in observed[3][1]] == [7]
    assert len(second) == 1
    assert "guide-b" in second[0] and "第8页" in second[0] and "合成仍可见资料" in second[0]
    assert all("合成暂可见资料" not in line and "合成我的同编号记录" not in line
               and "合成另一人的同编号记录" not in line for line in second)
