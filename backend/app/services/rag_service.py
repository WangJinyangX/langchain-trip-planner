"""RAG 知识库服务: 城市旅游知识文档 + 历史行程 的向量化存储与检索

数据源:
1. backend/data/knowledge/*.md — 预设城市旅游知识库 (启动时自动索引, 可手动重建)
2. 历史行程记录 (TripRecord)   — 每次生成行程后增量入库

嵌入模型: OpenAI 兼容接口 (默认复用 LLM 的 base_url/api_key，可通过 EMBEDDING_BASE_URL 和 EMBEDDING_API_KEY 覆盖)
         默认: text-embedding-3-large (3072 维)
向量库:   ChromaDB (持久化到 backend/data/chroma)

降级策略: 未配置可用的嵌入 key/base_url 或初始化失败时, RAG 整体禁用,
          所有检索返回空, 不影响旅行规划主流程。
注意:     Chroma 集合的向量维度与嵌入模型绑定。切换嵌入模型后,
          旧集合(如 bge-m3 的 1024 维)需重建, 否则入库会报维度冲突
          (Collection expecting embedding with dimension of X, got Y)。
"""
import logging
import json
import os
import re
from pathlib import Path
from typing import List, Optional
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from ..config import get_settings
from ..core.rag_metrics import observe_rag_operation
from ..models.schemas import TripRequest
from .rag_runtime import EVENTS
from .knowledge_chunks import sections, complete_excerpt, entity_excerpt
from .chroma_boundary import embedded_settings
from .agent_paths import DATA_DIR
from .retrieval.embeddings import _OpenAICompatEmbeddings
from .retrieval.hybrid_search import HybridSearch
from .retrieval.indexing import (
    IndexWriter, serialized, _GAODE_SOURCE_PREFIX, _KNOWLEDGE_COLLECTION, _HISTORY_COLLECTION,
)

logger = logging.getLogger(__name__)


# 知识库文件名(英文) → 城市中文名 (与前端请求的城市保持一致, 用于检索过滤)
_CITY_NAME_MAP = {
    "shenzhen": "深圳",
    "beijing": "北京",
    "shanghai": "上海",
    "guangzhou": "广州",
}

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"
CHROMA_DIR = Path(get_settings().chroma_dir).resolve() if get_settings().chroma_dir else DATA_DIR / "chroma"


class RagService(IndexWriter, HybridSearch):
    """RAG 检索服务 (单例)"""

    def __init__(self):
        self.settings = get_settings()
        self._embedding = None
        self._knowledge_store = None
        self._history_store = None
        self._collection_names = {}
        self._degraded = False
        self._text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=300,
            chunk_overlap=50,
            separators=["\n## ", "\n### ", "\n- ", "\n", "。", "；", " "],
        )
        self._init()

    def _init(self) -> None:
        """初始化嵌入模型与向量库 (失败则降级禁用)"""
        if not self.settings.rag_enabled:
            return
        manifest = CHROMA_DIR / "active-index.json"
        if manifest.exists():
            self._collection_names = json.loads(manifest.read_text(encoding="utf-8"))
            from .embedding_identity import embedding_identity
            self._degraded = self._collection_names.get("embedding_identity") != embedding_identity(self.settings)
        api_key = self.settings.embedding_api_key or self.settings.llm_api_key
        base_url = self.settings.embedding_base_url or self.settings.llm_base_url or "https://api.openai.com/v1"
        if not api_key or not base_url:
            logger.warning(
                "⚠️  RAG 嵌入未配置 (缺少 EMBEDDING_API_KEY/LLM_API_KEY 或 EMBEDDING_BASE_URL/LLM_BASE_URL), "
                "RAG 知识库功能已禁用 (不影响旅行规划主流程)"
            )
            return
        try:
            from langchain_chroma import Chroma

            os.makedirs(CHROMA_DIR, exist_ok=True)
            self._embedding = _OpenAICompatEmbeddings(
                api_key=api_key,
                base_url=base_url,
                model=self.settings.embedding_model,
                dimensions=self.settings.embedding_dimensions,
            )
            if not self._degraded:
                self._ensure_collections_consistent(allow_probe=False, verified_identity=manifest.exists())
            self._knowledge_store = Chroma(
                collection_name=self._collection_names.get(_KNOWLEDGE_COLLECTION, _KNOWLEDGE_COLLECTION),
                embedding_function=self._embedding,
                persist_directory=str(CHROMA_DIR),
                client_settings=embedded_settings(CHROMA_DIR),
            )
            self._history_store = Chroma(
                collection_name=self._collection_names.get(_HISTORY_COLLECTION, _HISTORY_COLLECTION),
                embedding_function=self._embedding,
                persist_directory=str(CHROMA_DIR),
                client_settings=embedded_settings(CHROMA_DIR),
            )
            if not manifest.exists() and not self._degraded:
                self._collection_names = {_KNOWLEDGE_COLLECTION:_KNOWLEDGE_COLLECTION,
                    _HISTORY_COLLECTION:_HISTORY_COLLECTION,"embedding_model":self._embedding.model,
                    "embedding_identity":self._embedding.identity}
                temporary=manifest.with_suffix(".tmp")
                temporary.write_text(json.dumps(self._collection_names),encoding="utf-8")
                os.replace(temporary,manifest)
            logger.info(
                f"✅ RAG 知识库初始化成功 (嵌入: {self.settings.embedding_model} @ {base_url} | "
                f"向量库: ChromaDB@{CHROMA_DIR})"
            )
        except Exception as e:
            logger.warning(f"⚠️  RAG 初始化失败, 已降级禁用: {e}")
            self._embedding = None
            self._knowledge_store = None
            self._history_store = None

    def _ensure_collections_consistent(self, *, allow_probe=True, verified_identity=False) -> None:
        """校验并修复持久化集合的向量维度与当前嵌入模型一致。

        切换嵌入模型(如 bge-m3 1024 维 → text-embedding-3-large 3072 维)后,
        旧的 Chroma 集合仍按旧维度建表, 新向量写入会报
        "Collection expecting embedding with dimension of X, got Y"。
        此处每次启动探测集合维度, 不一致时禁用当前检索，保留集合并等待管理员显式重建。
        """
        import httpx
        try:
            from langchain_chroma import Chroma

            for name in (_KNOWLEDGE_COLLECTION, _HISTORY_COLLECTION):
                store = Chroma(
                    collection_name=self._collection_names.get(name, name),
                    embedding_function=self._embedding,
                    persist_directory=str(CHROMA_DIR),
                    client_settings=embedded_settings(CHROMA_DIR),
                )
                try:
                    col = store._collection
                    count = col.count()
                    if count == 0:
                        # 空集合没有向量, 无需维度校验, 首次写入时会按当前嵌入自动建表
                        continue
                    if not allow_probe:
                        stored_dim = len(col.peek(limit=1)["embeddings"][0])
                        if not verified_identity or stored_dim != self.settings.embedding_dimensions:
                            self._degraded = True
                            logger.warning("Existing vectors have no matching provider identity; rebuild required")
                        continue
                    probe = col.peek(limit=1)
                    stored_dim = len(probe["embeddings"][0])
                    sample = self._embedding.embed_query("维度探测")
                    if stored_dim != len(sample):
                        logger.warning(
                            f"⚠️  集合 [{name}] 向量维度 {stored_dim} 与当前嵌入 {len(sample)} 不一致, "
                            f"保留原集合，等待管理员重建"
                        )
                        self._degraded = True
                        logger.error("Index rebuild required; existing collection retained")
                except (TimeoutError, httpx.TransportError) as e:
                    # A failed probe proves no dimension mismatch. Chroma still
                    # checks each query/write vector; allow the next request to
                    # recover instead of latching an outage until restart.
                    logger.warning("Index dimension probe temporarily unavailable (%s); defer validation to next request", type(e).__name__)
                except Exception as e:
                    logger.warning(f"⚠️  集合 [{name}] 维度探测失败, 保留集合并降级: {e}")
                    self._degraded = True
        except Exception as e:
            logger.warning(f"⚠️  集合一致性校验失败: {e}")

    @property
    def enabled(self) -> bool:
        """RAG 是否可用"""
        return self._embedding is not None and not self._degraded

    def _new_store(self, collection_name: str):
        """(重建用) 创建新的 Chroma 实例"""
        from langchain_chroma import Chroma

        return Chroma(
            collection_name=self._collection_names.get(collection_name, collection_name),
            embedding_function=self._embedding,
            persist_directory=str(CHROMA_DIR),
            client_settings=embedded_settings(CHROMA_DIR),
        )

    def _refresh_store(self, attribute: str, collection_name: str) -> None:
        """删除/重建集合后，丢弃可能持有旧 collection ID 的 Chroma 实例。"""
        store = getattr(self, attribute)
        try:
            store._collection.count()
        except Exception as exc:
            logger.warning("RAG 集合句柄失效，重新连接: %s", collection_name)
            setattr(self, attribute, self._new_store(collection_name))

    def is_ready(self) -> bool:
        """验证本地 Chroma 句柄可用；RAG 未配置时不阻塞核心服务就绪。"""
        if not self.enabled:
            return True
        self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
        self._refresh_store("_history_store", _HISTORY_COLLECTION)
        self._knowledge_store._collection.count()
        self._history_store._collection.count()
        return True

    # ============ 知识文档索引 ============

    def _load_knowledge_documents(self) -> List[Document]:
        """读取 data/knowledge/*.md 并按段落切块"""
        documents: List[Document] = []
        for md_path in sorted(KNOWLEDGE_DIR.glob("*.md")):
            city = _CITY_NAME_MAP.get(md_path.stem, md_path.stem)
            content = md_path.read_text(encoding="utf-8")
            for index, section in enumerate(sections(content)):
                chunk = section["text"]
                documents.append(
                    Document(
                        page_content=chunk,
                        metadata={
                            "city": city,
                            "source": md_path.name,
                            "chunk_id": f"{md_path.name}:{index}",
                            "source_type": "markdown",
                            "data_classification": "demonstration" if any(marker in content for marker in ("演示数据", "示例数据", "合成数据", "离线样例")) else "live_or_curated",
                            "entity_name": section["entity_name"],
                            "heading_path": section["heading_path"],
                        },
                    )
                )
        return documents

    def ensure_knowledge_index(self) -> bool:
        """确保知识索引存在 (空库时自动构建, 幂等)

        用集合 count 判断是否已有数据(不走嵌入API, 避免网络抖动误判),
        非空则跳过; 空库才触发构建(构建失败自动重试)。
        """
        if not self.enabled:
            return False
        self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
        try:
            if self._knowledge_store._collection.count() > 0:
                return True  # 已有数据, 无需重建
        except Exception:
            pass
        return self.build_knowledge_index()["success"]

    def build_knowledge_index(self, retries: int = 2) -> dict:
        from ..agent_api.rebuild import rebuild
        try:
            return rebuild(self)
        except Exception:
            logger.exception("Index rebuild failed; active generation retained")
            return {"success": False, "message": "索引重建失败，原索引保留，请查看服务日志", "chunks": 0}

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

    @serialized
    def retrieve_research_evidence(self, query: str, city: str, k: int = 5, *, local_only: bool = False) -> List[dict]:
        """返回可直接展示的公开资料证据，不读取任何用户私有历史。"""
        if not self.enabled or not query.strip() or not city.strip():
            return []
        try:
            if not local_only:
                self.ensure_city_index(city)
            self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
            embedding = None
            if not local_only:
                try:
                    with observe_rag_operation("research_query_embedding"):
                        embedding = self._embedding.embed_query(f"{city} {query}")
                except Exception as exc:
                    logger.warning("研究查询向量生成失败，降级到关键词检索: %s", type(exc).__name__)
            docs = self._hybrid_public_search(
                query, city, max(1, min(k, 8)), embedding
            )
            return [
                {
                    "content": document.page_content,
                    "source": document.metadata.get("source", "未知来源"),
                    "page": document.metadata.get("page"),
                    "source_type": document.metadata.get("source_type", "unknown"),
                    "source_tier": self._source_tier_for_document(document.metadata),
                    "chunk_id": document.metadata.get("chunk_id", ""),
                    **{key: document.metadata[key] for key in ("observed_at", "expires_at", "updated_at", "verified_at", "demo", "is_demo", "is_fixture", "data_classification") if key in document.metadata},
                    **self._research_file_classification(document.metadata),
                }
                for document in self._visible_documents(docs)
            ]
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
        self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
        # 任意城市增强: 未覆盖城市先用高德自动建知识, 使景点补充也生效
        if ensure_city:
            self.ensure_city_index(city)
        try:
            docs = self._knowledge_store.similarity_search(
                f"{city} 必去景点 门票 交通 打卡",
                k=3,
                filter={"city": city},
            )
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

    def get_attraction_rag_text(self, name: str, city: str, max_chars: int = 320) -> str:
        """检索知识库中某景点的详细信息 (门票/开放时间/交通/打卡/避坑)

        供行程生成后回填到景点描述, 让知识库内容真正落到前端每个景点上。
        只取最相关的一段, 避免把其他景点的内容拼进来。
        """
        return self.get_attraction_rag_texts([name], city, max_chars).get(name, "")

    @serialized
    def get_attraction_rag_texts(
        self, names: List[str], city: str, max_chars: int = 320, poi_ids: Optional[dict] = None,
        *, raise_on_error: bool = False,
    ) -> dict[str, str]:
        """批量获取景点详情。

        先把所有景点查询一次性向量化，再用向量在 Chroma 中本地检索，避免 N 个景点
        串行发 N 次 embedding 请求而阻塞行程接口返回。
        """
        unique_names = list(dict.fromkeys(name for name in names if name))
        if not unique_names:
            return {}
        if not self.enabled:
            if raise_on_error:
                raise RuntimeError("RAG unavailable")
            return {}
        self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
        try:
            if not self._knowledge_store.get(where={"city": city}, limit=1, include=[])["ids"]:
                return {}
            queries = [f"{city} {name} 门票 开放时间 交通 避坑 打卡" for name in unique_names]
            with observe_rag_operation("attraction_detail_embedding"):
                embeddings = self._embedding.embed_documents(queries)
            details: dict[str, str] = {}
            for name, embedding in zip(unique_names, embeddings):
                identity = (poi_ids or {}).get(name)
                narrowed = self._knowledge_store.similarity_search_by_vector(embedding, k=5,
                    filter={"$and":[{"city":city},{"poi_id":identity}]} if identity else {"$and":[{"city":city},{"entity_name":name}]})
                docs = narrowed or self._knowledge_store.similarity_search_by_vector(embedding, k=5, filter={"city":city})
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
