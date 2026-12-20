import logging
from functools import wraps
from typing import List
from langchain_core.documents import Document
from ...core.rag_metrics import observe_rag_operation
from ...models.schemas import TripPlan, TripRequest
from ..rag_runtime import operation, index_lock
from ..knowledge_chunks import sections

logger = logging.getLogger(__name__)


def serialized(method):
    @wraps(method)
    def wrapped(*args, **kwargs):
        with operation():
            return method(*args, **kwargs)
    return wrapped


# 高德动态入库的知识文档 source 标记前缀。source = f"{_GAODE_SOURCE_PREFIX}{城市}"
# 用于幂等判断: 同一城市的高德自动数据只写入一次, 避免每次查询重复入库膨胀向量库。
_GAODE_SOURCE_PREFIX = "gaode:"

# 高德动态入库: 单城市最多写入的景点知识块数(控制向量库膨胀与检索噪音)
_GAODE_CITY_MAX_CHUNKS = 12

_KNOWLEDGE_COLLECTION = "trip_knowledge"
_HISTORY_COLLECTION = "trip_history"


class IndexWriter:
    def _write_documents(self, attribute, documents, ids=None, replace_where=None):
        from uuid import uuid4
        store = getattr(self, attribute)
        vectors = self._embedding.embed_documents([d.page_content for d in documents])
        with index_lock():
            if getattr(self, attribute) is not store:
                raise RuntimeError("Index generation changed; retry publication")
            self._mutation_version = getattr(self, "_mutation_version", 0) + 1
            if replace_where:
                store.delete(where=replace_where)
            store._collection.upsert(ids=ids or [uuid4().hex for _ in documents], embeddings=vectors,
                documents=[d.page_content for d in documents], metadatas=[d.metadata for d in documents])

    # ============ 历史行程入库 ============

    @serialized
    def add_history_plan(
        self, record_id: int, user_id: int, request: TripRequest, trip_plan: TripPlan, record_version: int = 1
    ) -> bool:
        """把一份行程计划写入私有历史向量库（检索时必须按 user_id 过滤）。"""
        if not self.enabled:
            return False
        try:
            self._refresh_store("_history_store", _HISTORY_COLLECTION)
            text = self._plan_to_text(request, trip_plan)
            self._write_documents("_history_store",
                [
                    Document(
                        page_content=text,
                        metadata={"record_id": record_id, "user_id": user_id, "city": request.city, "record_version": record_version},
                    )
                ],
                ids=[f"history-{user_id}-{record_id}"],
            )
            logger.info(
                "history_index_succeeded record_id=%s user_id=%s record_version=%s",
                record_id,
                user_id,
                record_version,
            )
            return True
        except Exception as e:
            logger.warning(
                "history_index_failed record_id=%s user_id=%s record_version=%s "
                "error_type=%s error=%r",
                record_id,
                user_id,
                record_version,
                type(e).__name__,
                e,
            )
            return False

    @staticmethod
    def _plan_to_text(request: TripRequest, trip_plan: TripPlan) -> str:
        """把行程计划转为可检索的摘要文本"""
        lines = [
            f"{request.city} {request.travel_days}天旅行计划",
            f"日期: {request.start_date} 至 {request.end_date}",
            f"交通: {request.transportation}, 住宿: {request.accommodation}",
            f"偏好: {','.join(request.preferences) if request.preferences else '无'}",
        ]
        for day in trip_plan.days:
            attractions = "、".join(a.name for a in day.attractions)
            lines.append(f"第{day.day_index + 1}天: {attractions}")
        if trip_plan.budget:
            lines.append(f"总预算: {trip_plan.budget.total}元")
        return "\n".join(lines)

    # ============ 检索 ============

    @serialized
    def delete_history_plan(self, record_id: int, user_id: int) -> bool:
        """删除历史记录时同步移除其私有向量，遵守数据删除语义。"""
        if not self.enabled:
            return False
        try:
            self._refresh_store("_history_store", _HISTORY_COLLECTION)
            with index_lock():
                self._mutation_version = getattr(self, "_mutation_version", 0) + 1
                self._history_store.delete(ids=[f"history-{user_id}-{record_id}"])
            logger.info(
                "history_index_deleted record_id=%s user_id=%s",
                record_id,
                user_id,
            )
            return True
        except Exception as exc:
            logger.warning(
                "history_index_delete_failed record_id=%s user_id=%s error_type=%s error=%r",
                record_id,
                user_id,
                type(exc).__name__,
                exc,
            )
            return False

    @serialized
    def replace_public_knowledge_document(
        self,
        document_id: int,
        city: str,
        title: str,
        page_texts: List[str],
        source_tier: str = "community",
        document_version: int = 1,
    ) -> bool:
        """以来源文档为单位替换公共图文知识，保留页码与可追溯元数据。"""
        if not self.enabled:
            return False
        try:
            self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
            documents: List[Document] = []
            ids: List[str] = []
            for page, text in enumerate(page_texts, start=1):
                for index, section in enumerate(sections(text)):
                    chunk = section["text"]
                    chunk_id = f"submission:{document_id}:{page}:{index}"
                    documents.append(Document(
                        page_content=chunk,
                        metadata={
                            "city": city,
                            "source": title,
                            "source_type": "multimodal",
                            "source_tier": source_tier,
                            "data_classification": "demonstration" if any(marker in "\n".join(page_texts) for marker in ("演示数据", "示例数据", "合成数据", "离线样例")) else "live_or_curated",
                            "document_id": document_id,
                            "document_version": document_version,
                            "page": page,
                            "chunk_id": chunk_id,
                            "heading_path": section["heading_path"],
                            "entity_name": section["entity_name"],
                        },
                    ))
                    ids.append(chunk_id)
            if documents:
                with observe_rag_operation("multimodal_knowledge_embedding"):
                    self._write_documents("_knowledge_store", documents, ids=ids, replace_where={"document_id": document_id})
            return True
        except Exception as exc:
            logger.warning("公共图文知识写入失败: document_id=%s, error=%s", document_id, exc)
            return False

    @serialized
    def delete_public_knowledge_document(self, document_id: int) -> bool:
        if not self.enabled:
            return False
        try:
            self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
            with index_lock():
                self._mutation_version = getattr(self, "_mutation_version", 0) + 1
                self._knowledge_store.delete(where={"document_id": document_id})
            return True
        except Exception as exc:
            logger.warning("公共图文知识删除失败: document_id=%s, error=%s", document_id, exc)
            return False

    @serialized
    def ensure_city_index(self, city: str, *, pois=None) -> bool:
        """确保任意城市在知识库中有可检索数据 (幂等)。

        规划入口提供已取得的可信候选，按 POI 身份更新参考资料；独立研究入口
        无候选时才搜索城市景点。参考资料不自动成为已确认的营业或预约事实。

        Returns:
            True 表示该城市知识已可用; False 表示写入失败或无需写入
        """
        if not self.enabled or not city:
            return False
        supplied = pois is not None
        try:
            self._refresh_store("_knowledge_store", _KNOWLEDGE_COLLECTION)
            # 幂等: 该城市是否已有高德自动数据(或手写md数据)
            existing = self._knowledge_store.get(where={"source": f"{_GAODE_SOURCE_PREFIX}{city}"})
            if not supplied and existing and existing.get("ids"):
                return True

            from ...services.amap_service import get_amap_service

            if not supplied:
                amap = get_amap_service()
                with observe_rag_operation("city_index_build"):
                    pois = amap.search_poi(f"{city}必去景点", city)
                if not pois:
                    with observe_rag_operation("city_index_build"):
                        pois = amap.search_poi(city, city)
            else:
                pois = list({poi.id: poi for poi in pois}.values())
            if not pois:
                # 高德没搜到(输入可能是乡镇/国外等), 不强写, 退回现有检索
                return False

            # 过滤明显非景点的 POI (餐饮/住宿/购物等), 避免把餐馆当景点写进知识库
            _NON_ATTRACTION_TYPES = ("餐饮", "中餐厅", "餐厅", "酒店", "宾馆", "住宿", "购物", "超市", "银行", "KTV", "酒吧", "足疗", "洗浴")
            pois = [p for p in pois if not any(t in (p.type or "") for t in _NON_ATTRACTION_TYPES)]
            if not pois:
                return False

            # 生成该城市知识文本: 每个景点一段结构化信息(名称/地址/坐标/标签)
            chunks = []
            for poi in pois[:_GAODE_CITY_MAX_CHUNKS]:
                line = (
                    f"### {poi.name}\n"
                    f"- 地址: {poi.address or '不详'}\n"
                    f"- 坐标: {poi.location.longitude},{poi.location.latitude}\n"
                    f"- 类别: {poi.type or '景点'}\n"
                    f"- 高德参考开放时间: {poi.opening_hours or '未提供'}（出行日期和临时调整仍需核实）"
                )
                chunks.append(Document(
                    page_content=line,
                    metadata={"city": city, "source": f"{_GAODE_SOURCE_PREFIX}{city}", "entity_name": poi.name, "poi_id": poi.id},
                ))

            if chunks:
                with observe_rag_operation("city_index_embedding"):
                    identities = [f"gaode:{city}:poi:{poi.id}" for poi in pois[:_GAODE_CITY_MAX_CHUNKS]] if supplied else [f"gaode:{city}:{i}" for i in range(len(chunks))]
                    self._write_documents("_knowledge_store", chunks, ids=identities)
                logger.info(f"📍 任意城市增强: 已为「{city}」自动写入 {len(chunks)} 个景点知识块")
            return True
        except Exception as e:
            logger.warning(f"⚠️  任意城市增强失败(不影响主流程): {e}")
            from ..execution import note_rag_degradation
            note_rag_degradation()
            return False
