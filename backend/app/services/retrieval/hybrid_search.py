import logging
import math
from collections import Counter
import re
from typing import List, Optional
from langchain_core.documents import Document
from ...core.rag_metrics import observe_rag_operation
from .indexing import serialized
from ..call_budget import OutboundRejected
from ...storage.contracts import IndexFamily, IndexFilter

logger = logging.getLogger(__name__)


class HybridSearch:
    @staticmethod
    def _lexical_terms(text: str) -> List[str]:
        """为中文本地知识生成轻量检索词，不引入额外分词服务。"""
        normalized = (text or "").lower()
        terms = re.findall(r"[a-z0-9]+", normalized)
        for run in re.findall(r"[\u4e00-\u9fff]+", normalized):
            terms.extend(run)
            terms.extend(run[index:index + 2] for index in range(max(0, len(run) - 1)))
        return [term for term in terms if term]

    def _lexical_public_search(self, query: str, city: str, k: int, *, ref=None) -> List[Document]:
        """对指定城市已入库文档做 BM25 风格的本地关键词召回。"""
        # Cache tokenization/statistics only; a persisted generation/mutation
        # reference is the cache key across all Agent processes.
        # Java visibility is revalidated on every request.
        ref = self._active_ref(IndexFamily.KNOWLEDGE) if ref is None else ref
        version = ref
        if getattr(self, "_lexical_cache_version", None) != version:
            self._lexical_cache_version, self._lexical_cache = version, {}
        if city not in self._lexical_cache:
            with observe_rag_operation("knowledge_lexical_search"):
                stored = self.repository.list_scope(ref, IndexFilter(city=city))
            rows = [(hit.content, hit.metadata, hit.vector_id) for hit in stored if hit.content]
            tokenized = [self._lexical_terms(content) for content, _, _ in rows]
            document_frequency = Counter(term for terms in tokenized for term in set(terms))
            average_length = sum(len(terms) for terms in tokenized) / max(1,len(tokenized))
            self._lexical_cache[city] = (rows, tokenized, document_frequency, average_length)
        rows, tokenized, document_frequency, average_length = self._lexical_cache[city]
        query_terms = self._lexical_terms(f"{city} {query}")
        if not rows or not query_terms:
            return []

        scored = []
        for row_index, terms in enumerate(tokenized):
            frequencies = Counter(terms)
            length_norm = 1.0 - 0.75 + 0.75 * len(terms) / max(1.0, average_length)
            score = 0.0
            for term in query_terms:
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                inverse_frequency = math.log(
                    1.0 + (len(rows) - document_frequency[term] + 0.5)
                    / (document_frequency[term] + 0.5)
                )
                score += inverse_frequency * (frequency * 2.5) / (frequency + 1.5 * length_norm)
            if score > 0:
                content, metadata, identity = rows[row_index]
                scored.append((score, Document(id=identity, page_content=content, metadata=metadata)))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [document for _, document in scored[:k]]

    @staticmethod
    def _rrf_documents(*rankings: List[Document], limit: int) -> List[Document]:
        """用 Reciprocal Rank Fusion 合并向量与关键词排序并稳定去重。"""
        scores = Counter()
        documents = {}
        for ranking_index, ranking in enumerate(rankings):
            # 词面命中略高于单路向量首位，避免两路平票时丢失专名或营业规则。
            weight = 1.2 if ranking_index == 1 else 1.0
            for rank, document in enumerate(ranking, start=1):
                metadata = document.metadata or {}
                identity = (
                    metadata.get("chunk_id"), metadata.get("document_id"),
                    metadata.get("source"), metadata.get("page"), document.page_content,
                )
                scores[identity] += weight / (60 + rank)
                documents.setdefault(identity, document)
        ordered = sorted(scores, key=lambda identity: scores[identity], reverse=True)
        return [documents[identity] for identity in ordered[:limit]]

    def _nearest_documents(self, ref, embedding, criteria, limit):
        return [
            Document(id=hit.vector_id, page_content=hit.content, metadata=hit.metadata)
            for hit in self.repository.nearest(ref, embedding, criteria, limit=limit)
        ]

    def _hybrid_public_search(
        self, query: str, city: str, k: int, query_embedding: Optional[List[float]] = None, *, ref=None
    ) -> List[Document]:
        vector_documents: List[Document] = []
        ref = self._active_ref(IndexFamily.KNOWLEDGE) if ref is None else ref
        lexical_documents = self._lexical_public_search(query, city, max(k * 2, k), ref=ref)
        if query_embedding is not None:
            with observe_rag_operation("knowledge_vector_search"):
                vector_documents = self._nearest_documents(ref, query_embedding, IndexFilter(city=city), max(k * 2, k))
        return self._rrf_documents(vector_documents, lexical_documents, limit=k)

    @serialized
    def retrieve(
        self, query: str, city: Optional[str] = None, k: int = 3, user_id: Optional[int] = None
    ) -> List[str]:
        """检索城市知识及当前用户的历史；缺少用户身份时绝不检索历史。"""
        if not self.enabled:
            return []
        results: List[str] = []
        try:
            refs = self._snapshot_refs()
            public_ref = refs[IndexFamily.KNOWLEDGE]
            history_ref = refs[IndexFamily.HISTORY]
            # Empty scoped data must not make a provider request.
            has_city_docs = bool(city and self.repository.has_scope(public_ref, IndexFilter(city=city)))
            has_history_docs = bool(user_id is not None and self.repository.has_scope(history_ref, IndexFilter(user_id=user_id)))
            if not has_city_docs and not has_history_docs:
                return []
            # 城市知识与个人历史使用同一查询文本；只做一次远程嵌入，再在PostgreSQL
            # 对两个集合检索，避免一次规划产生两次相同的 embedding HTTP 请求。
            query_embedding = None
            try:
                with observe_rag_operation("query_embedding"):
                    query_embedding = self._embedding.embed_query(query)
            except OutboundRejected:
                raise
            except Exception as exc:
                logger.warning("查询向量生成失败，降级到关键词检索: %s", type(exc).__name__)
                from ..execution import note_rag_degradation
                note_rag_degradation("embedding_fallback")
            # 1. 城市知识库 (限定城市, 相关性最高)
            if city:
                docs = self._hybrid_public_search(query, city, k, query_embedding, ref=public_ref)
                for doc in self._visible_documents(docs):
                    source = doc.metadata.get("source", "未知来源")
                    page = doc.metadata.get("page")
                    source_label = f"{source} 第{page}页" if page else source
                    tier = doc.metadata.get("source_tier")
                    if tier:
                        source_label = f"{source_label} / 来源等级:{tier}"
                    results.append(f"[知识库-{doc.metadata.get('city')} / {source_label}] {doc.page_content}")
            # 2. 历史行程（仅限当前用户；旧版无 user_id 的向量不会被命中）
            if user_id is not None and query_embedding is not None:
                with observe_rag_operation("history_vector_search"):
                    docs = self._nearest_documents(history_ref, query_embedding, IndexFilter(user_id=user_id), 2)
                results.extend(f"[我的历史行程] {doc.page_content}" for doc in self._visible_documents(docs, user_id))
        except OutboundRejected:
            raise
        except Exception as e:
            logger.warning(f"⚠️  RAG 检索失败: {e}")
            from ..execution import note_rag_degradation
            note_rag_degradation()
        return results

    @staticmethod
    def _visible_documents(documents, user_id=None):
        from ...agent_api.business_client import visible
        return visible(documents, user_id)
