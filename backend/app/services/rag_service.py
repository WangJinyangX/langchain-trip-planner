"""Travel knowledge and history retrieval through the Agent PostgreSQL index.

Java remains the authority for current publication and history visibility.
The persistent generation binds its provider, endpoint, model, dimensions and
distance metric. A mismatching configuration requires an explicit rebuild.
"""
import logging
import re
from pathlib import Path
from typing import List, Optional
from ..config import get_settings
from ..core.rag_metrics import observe_rag_operation
from ..models.schemas import TripRequest
from .rag_runtime import EVENTS
from .call_budget import OutboundRejected
from .knowledge_chunks import load_knowledge_documents, complete_excerpt, entity_excerpt
from .embedding_identity import embedding_identity
from ..storage.contracts import IndexFamily, IndexFilter
from ..storage.database import DatabaseSettings, PostgresDatabase
from ..storage.generations import GenerationRepository
from ..storage.postgres_index import IndexStateError
from .retrieval.embeddings import _OpenAICompatEmbeddings
from .retrieval.hybrid_search import HybridSearch
from .retrieval.indexing import (
    IndexWriter, serialized, _GAODE_SOURCE_PREFIX, _KNOWLEDGE_COLLECTION, _HISTORY_COLLECTION,
)

logger = logging.getLogger(__name__)


KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"


def get_agent_index_repository() -> GenerationRepository:
    """Erasure commands may use the repository without initializing embeddings."""
    return GenerationRepository(PostgresDatabase(DatabaseSettings.from_env()))


class RagService(IndexWriter, HybridSearch):
    """RAG 检索服务 (单例)"""

    def __init__(self, repository=None):
        self.settings = get_settings()
        self._embedding = None
        self._repository = repository
        self._degraded = False
        self._init()

    @property
    def repository(self):
        if self._repository is None:
            self._repository = get_agent_index_repository()
        return self._repository

    def _init(self) -> None:
        if not self.settings.rag_enabled:
            return
        api_key = self.settings.embedding_api_key or self.settings.llm_api_key
        base_url = self.settings.embedding_base_url or self.settings.llm_base_url or "https://api.openai.com/v1"
        if not api_key or not base_url:
            logger.warning("RAG embedding configuration is unavailable")
            return
        try:
            self._embedding = _OpenAICompatEmbeddings(
                api_key=api_key, base_url=base_url, model=self.settings.embedding_model,
                dimensions=self.settings.embedding_dimensions,
            )
            self._snapshot_refs()
        except Exception as exc:
            self._degraded = True
            logger.warning("RAG index initialization unavailable: %s", type(exc).__name__)

    @property
    def enabled(self) -> bool:
        return self._embedding is not None and not self._degraded

    def _snapshot_refs(self):
        refs = self.repository.active_refs()
        expected = embedding_identity(self.settings)
        if any(ref is None or ref.space.identity != expected for ref in refs.values()):
            raise IndexStateError("Both active generations must match the configured embedding identity")
        return refs

    def _active_ref(self, family: IndexFamily):
        return self._snapshot_refs()[family]

    def is_ready(self) -> bool:
        # With intentionally disabled/unconfigured embedding, preserve the
        # original nonblocking core service behavior. Configured storage is
        # checked even if a previous transient connection failed.
        if not self.settings.rag_enabled or self._embedding is None:
            return True
        try:
            self._snapshot_refs()
            self._degraded = False
            return True
        except Exception:
            self._degraded = True
            return False

    # ============ 知识文档索引 ============

    @staticmethod
    def _load_knowledge_documents():
        return load_knowledge_documents(KNOWLEDGE_DIR)

    @staticmethod
    def _source_tier_for_document(metadata: dict) -> str:
        """给没有显式等级的内置/动态知识一个准确的来源标记。"""
        if metadata.get("source_tier"):
            return str(metadata["source_tier"])
        if metadata.get("source_type") == "markdown":
            return "curated_static"
        if str(metadata.get("source", "")).startswith(_GAODE_SOURCE_PREFIX):
            return "amap_live"
        return "community"

    @staticmethod
    def _research_source_metadata(document):
        """Keep public dynamic POI cites attached to their real repository IDs.

        Existing indexes predate chunk_id/source_type metadata. Recognize only
        the actual stored identity for a known city POI, including the legacy
        ordinal form; never synthesize a replacement ID from a POI name.
        """
        metadata = document.metadata
        source_type = metadata.get("source_type", "unknown")
        chunk_id = metadata.get("chunk_id", "")
        city, poi_id = metadata.get("city"), metadata.get("poi_id")
        if (isinstance(city, str) and city and isinstance(poi_id, str) and poi_id
                and metadata.get("source") == f"{_GAODE_SOURCE_PREFIX}{city}"
                and metadata.get("document_id") is None and metadata.get("user_id") is None
                and metadata.get("record_id") is None and isinstance(document.id, str) and chunk_id in (None, "", document.id)
                and source_type in (None, "", "unknown", "amap_poi")):
            prefix = f"{_GAODE_SOURCE_PREFIX}{city}:"
            suffix = document.id.removeprefix(prefix)
            if document.id.startswith(prefix) and (
                    suffix == f"poi:{poi_id}" or suffix.isascii() and suffix.isdecimal()):
                if not chunk_id:
                    chunk_id = document.id
                if source_type in (None, "", "unknown"):
                    source_type = "amap_poi"
        return {"source_type": source_type, "chunk_id": chunk_id}

    @serialized
    def retrieve_research_evidence(self, query: str, city: str, k: int = 5, *, local_only: bool = False) -> List[dict]:
        """返回可直接展示的公开资料证据，不读取任何用户私有历史。"""
        if not self.enabled or not query.strip() or not city.strip():
            return []
        try:
            if not local_only:
                self.ensure_city_index(city)
            ref = self._active_ref(IndexFamily.KNOWLEDGE)
            if not self.repository.has_scope(ref, IndexFilter(city=city)):
                return []
            embedding = None
            if not local_only:
                try:
                    with observe_rag_operation("research_query_embedding"):
                        embedding = self._embedding.embed_query(f"{city} {query}")
                except OutboundRejected:
                    raise
                except Exception as exc:
                    logger.warning("研究查询向量生成失败，降级到关键词检索: %s", type(exc).__name__)
            docs = self._hybrid_public_search(
                query, city, max(1, min(k, 8)), embedding, ref=ref
            )
            return [
                {
                    "content": document.page_content,
                    "source": document.metadata.get("source", "未知来源"),
                    "page": document.metadata.get("page"),
                    **self._research_source_metadata(document),
                    "source_tier": self._source_tier_for_document(document.metadata),
                    **{key: document.metadata[key] for key in ("observed_at", "expires_at", "updated_at", "verified_at", "demo", "is_demo", "is_fixture", "data_classification") if key in document.metadata},
                    **self._research_file_classification(document.metadata),
                }
                for document in self._visible_documents(docs)
            ]
        except OutboundRejected:
            raise
        except Exception as exc:
            logger.warning("旅行资料研究检索失败: %s", type(exc).__name__)
            from ..core.exceptions import BizException
            raise BizException("资料检索暂不可用，请稍后重试", status_code=503, code="RAG_UNAVAILABLE") from exc

    @staticmethod
    def _research_file_classification(metadata):
        # Old index chunks may predate metadata inheritance. Resolve the known
        # source file so a demo disclaimer in its first section applies to all
        # its chunks without needing a paid re-embedding migration.
        if metadata.get("source_type") != "markdown":
            return {}
        source = str(metadata.get("source") or "")
        path = (KNOWLEDGE_DIR / source).resolve()
        if path.parent != KNOWLEDGE_DIR.resolve() or path.suffix != ".md" or not path.is_file():
            return {"data_classification": "demonstration"}
        content = path.read_text(encoding="utf-8")
        return {"data_classification": "demonstration" if any(marker in content for marker in ("演示数据", "示例数据", "合成数据", "离线样例")) else "live_or_curated"}

    def build_rag_context(
        self,
        request: TripRequest,
        top_k: int = 3,
        user_id: Optional[int] = None,
        max_chunk_chars: Optional[int] = None,
        candidate_pois=None,
    ) -> str:
        """为规划请求构建 RAG 上下文文本 (注入 LLM prompt 用)。

        ``max_chunk_chars`` 仅限制送入模型的单个 chunk 长度，不影响向量
        检索或评测使用的原始结果；用于对延迟敏感的规划 prompt。
        """
        if not self.enabled:
            if self.settings.rag_enabled:
                from .execution import note_rag_degradation
                note_rag_degradation()
            return ""
        if max_chunk_chars is not None and max_chunk_chars < 1:
            raise ValueError("max_chunk_chars 必须为正数")
        # 规划已有可信候选时复用同一份数据，避免另一次城市搜索失败造成空索引。
        with observe_rag_operation("context_build"):
            self.ensure_city_index(request.city, pois=candidate_pois)
            query = (
                f"{request.city} {request.travel_days}天旅行 "
                f"{','.join(request.preferences) if request.preferences else ''} "
                f"{request.free_text_input or ''}"
            )
            chunks = self.retrieve(query, city=request.city, k=top_k, user_id=user_id)
        if not chunks:
            return ""
        header = "## 检索到的相关知识 (供你参考, 让行程更真实/贴合当地实际):"
        visible_chunks = (
            [complete_excerpt(chunk, max_chunk_chars) for chunk in chunks]
            if max_chunk_chars is not None
            else chunks
        )
        visible_chunks = [c for c in visible_chunks if c]
        return header + "\n" + "\n\n".join(f"- {c}" for c in visible_chunks) if visible_chunks else ""

    @serialized
    def get_knowledge_attractions(self, city: str, max_names: int = 5, *, ensure_city: bool = True) -> List[str]:
        """从知识库提取该城市知名景点名 (供补充进"可选景点"列表, 让LLM能真实采用)

        知识库景点带门票/交通/避坑信息, 但本身无坐标;
        返回景点名后由调用方用高德按名搜索补上真实坐标, 即可进入行程候选。
        """
        if not self.enabled:
            return []
        ref = self._active_ref(IndexFamily.KNOWLEDGE)
        # 任意城市增强: 未覆盖城市先用高德自动建知识, 使景点补充也生效
        if ensure_city:
            self.ensure_city_index(city)
        try:
            ref = self._active_ref(IndexFamily.KNOWLEDGE)
            criteria = IndexFilter(city=city)
            if not self.repository.has_scope(ref, criteria):
                return []
            vector = self._embedding.embed_query(f"{city} 必去景点 门票 交通 打卡")
            docs = self._nearest_documents(ref, vector, criteria, 3)
            names: List[str] = []
            for doc in self._visible_documents(docs):
                for m in re.finditer(r"^###\s+(.+)$", doc.page_content, re.M):
                    name = m.group(1).strip()
                    if name and name not in names:
                        names.append(name)
            return names[:max_names]
        except Exception as e:
            logger.warning(f"⚠️  知识库景点提取失败: {e}")
            return []

    @serialized
    def get_attraction_rag_texts(
        self, names: List[str], city: str, max_chars: int = 320, poi_ids: Optional[dict] = None,
        *, raise_on_error: bool = False,
    ) -> dict[str, str]:
        """批量获取景点详情。

        先把所有景点查询一次性向量化，再用向量在 PostgreSQL 中检索，避免 N 个景点
        串行发 N 次 embedding 请求而阻塞行程接口返回。
        """
        unique_names = list(dict.fromkeys(name for name in names if name))
        if not unique_names:
            return {}
        if not self.enabled:
            if raise_on_error:
                raise RuntimeError("RAG unavailable")
            return {}
        ref = self._active_ref(IndexFamily.KNOWLEDGE)
        try:
            if not self.repository.has_scope(ref, IndexFilter(city=city)):
                return {}
            queries = [f"{city} {name} 门票 开放时间 交通 避坑 打卡" for name in unique_names]
            with observe_rag_operation("attraction_detail_embedding"):
                embeddings = self._embedding.embed_documents(queries)
            details: dict[str, str] = {}
            for name, embedding in zip(unique_names, embeddings):
                identity = (poi_ids or {}).get(name)
                criteria = IndexFilter(city=city, poi_id=identity) if identity else IndexFilter(city=city, entity_name=name)
                narrowed = self._nearest_documents(ref, embedding, criteria, 5)
                docs = narrowed or self._nearest_documents(ref, embedding, IndexFilter(city=city), 5)
                docs = self._visible_documents(docs)
                if not docs:
                    continue
                detail, matched = "", None
                for doc in docs:
                    detail = entity_excerpt(doc, name, city, max_chars, identity)
                    if detail:
                        matched = doc
                        break
                    EVENTS.labels("entity_rejected").inc()
                if detail:
                    if matched.metadata.get("source_type") == "multimodal":
                        source = matched.metadata.get("source", "公共攻略")
                        page = matched.metadata.get("page")
                        tier = matched.metadata.get("source_tier", "community")
                        detail = f"[知识来源: {source}{f' 第{page}页' if page else ''} / 来源等级:{tier}]\n{detail}"
                    details[name] = detail
            return details
        except Exception as e:
            logger.warning(f"⚠️  知识库景点详情批量检索失败: {e}")
            if raise_on_error:
                raise
            return {}


# 全局单例
_rag_service: Optional[RagService] = None


def get_rag_service() -> RagService:
    """获取 RAG 服务实例 (单例模式)"""
    global _rag_service
    if _rag_service is None:
        _rag_service = RagService()
    return _rag_service
