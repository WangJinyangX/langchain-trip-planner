"""In-process RAG orchestration and synthetic Java visibility; no database or network."""
from unittest.mock import MagicMock

import pytest


_published = {}

def published_document(document_id, text="审核通过的图片事实"):
    _published[document_id] = {"status": "published", "version": 1, "text": text}


def fake_visibility(path, payload):
    if path == "/evidence/snapshot":
        return {"revision": 1, "records": [], "documents": [
            {"id": identity, "city": "北京", "title": "fixture", "source_tier": "reviewed",
             "version": record["version"], "source_text": record["text"],
             "extracted_pages_json": "[]"} for identity, record in _published.items()
            if record["status"] == "published"]}
    if path == "/evidence/revision":
        return {"revision": 1}
    assert path == "/evidence/visible"
    allowed = []
    for index, meta in enumerate(payload["candidates"]):
        if meta.get("source_type") == "multimodal":
            record = _published.get(meta.get("document_id"), {})
            if record.get("status") != "published" or record.get("version") != int(meta.get("document_version", 1)):
                continue
        if "record_id" in meta and meta.get("user_id") != payload.get("user_id"):
            continue
        allowed.append(index)
    return {"allowed": allowed}

class FakeEmbedding:
    """假的嵌入对象: 返回固定维度向量, 供维度校验测试"""

    def __init__(self, dim=3072):
        self.dim = dim
        self.model = "text-embedding-3-large"
        self.identity = {"provider":"compatible","endpoint":"http://fixture.invalid","model":self.model,"dimensions":dim}

    def embed_query(self, text):
        return [0.1] * self.dim

    def embed_documents(self, texts):
        return [[0.1] * self.dim for _ in texts]


@pytest.fixture()
def rag(tmp_path, monkeypatch):
    """Isolated domain fixture, not a PostgreSQL integration test."""
    from app.services import rag_service as rag_mod
    from app.storage.contracts import EmbeddingSpace
    from storage_memory_fixture import MemoryRepository

    _published.clear()
    monkeypatch.setattr("app.agent_api.business_client.post", fake_visibility)
    monkeypatch.setattr("app.agent_api.rebuild.post", fake_visibility)
    monkeypatch.setattr(rag_mod,"KNOWLEDGE_DIR",tmp_path/"knowledge")
    svc=rag_mod.RagService.__new__(rag_mod.RagService)
    svc.settings=MagicMock()
    svc.settings.rag_enabled=True
    svc.settings.embedding_base_url="http://fixture.invalid"
    svc.settings.embedding_model="text-embedding-3-large"
    svc.settings.embedding_dimensions=3072
    svc._degraded=False
    svc._embedding=FakeEmbedding(dim=3072)
    svc._repository=MemoryRepository(EmbeddingSpace.from_identity(svc._embedding.identity,"l2"))
    monkeypatch.setattr("app.agent_api.indexing.get_rag_service",lambda:svc)
    monkeypatch.setattr("app.agent_api.indexing.get_agent_index_repository",lambda:svc.repository)
    return svc
