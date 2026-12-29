"""景点、天气和酒店的数据节点。

复用规划器注入的高德客户端、进度回调和名称解析；不调用模型。
节点只返回自己的状态字段，由 LangGraph 合并并行结果。
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import datetime, timedelta
from typing import List

import httpx

from ..models.schemas import TripRequest, WeatherInfo
from .state import GraphState
from ..services.assistant_intent import named_attraction_preference
from ..services.amap_mcp_client import AmapMCPError
from ..services.attraction_names import valid_attraction
from ..services.durable_execution import checkpoint_node
from ..services.call_budget import CallBudgetExceeded
from ..services.execution import remaining
from .candidates import day_candidate_limit, independent_candidate_count, preferred_attraction

logger = logging.getLogger(__name__)


class TravelDataNodes:
    @checkpoint_node("attractions")
    def _search_attractions(self, state: GraphState) -> dict:
        """节点1: 搜索景点 (服务直调, 不走LLM)

        1. 按用户首个偏好用高德搜索景点
        2. 用 RAG 知识库补充当地必打卡景点 (按名搜索拿真实坐标),
           让 LLM 能真正采用知识库推荐的景点, 而不只是"参考"
        """
        request = state["request"]
        self._emit_progress(state, "search_attractions", 10, "正在搜索真实景点")
        logger.info("📍 步骤1: 搜索景点...")
        started_at = time.perf_counter()
        try:
            # 关键词: 优先用"城市+景点/必去景点", 避免用"美食"等偏好搜出餐馆
            keywords = request.preferences[0] if request.preferences else "景点"
            from ..services.planning_constraints import name_key
            avoided = {name_key(name) for name in request.constraints.avoid}
            if any(k in keywords for k in ("美食", "小吃", "餐厅", "购物")):
                keywords = "必去景点"
            try:
                pois = self.amap_service.search_poi(keywords, request.city)
            except (AmapMCPError, httpx.HTTPError, TimeoutError) as exc:
                remaining()
                logger.warning("首选景点查询失败，继续查询其他景点候选: %s", type(exc).__name__)
                pois = []
            # 过滤明显非景点的 POI (餐饮/酒店/购物/银行等), 避免把餐馆当景点
            _NON_ATTRACTION_TYPES = ("餐饮", "中餐厅", "餐厅", "酒店", "宾馆", "住宿", "购物", "超市", "银行", "KTV", "酒吧", "足疗", "洗浴", "火锅", "烤肉", "快餐")
            def attraction_candidates(items):
                return [p for p in items if valid_attraction(p, request.city)
                    and name_key(p.name) not in avoided
                    and not any(t in (p.type or "") for t in _NON_ATTRACTION_TYPES)]

            pois = attraction_candidates(pois)
            # Nested POIs do not create independent alternatives. Reuse the
            # bounded broad searches to leave daily choices beyond the target.
            desired = min(120, request.travel_days * day_candidate_limit(request))
            fallback_keywords = [k for k in ("景点", "博物馆", "公园") if k != keywords]
            if independent_candidate_count(pois, request) < desired and fallback_keywords:
                with ThreadPoolExecutor(max_workers=min(3, len(fallback_keywords))) as executor:
                    futures = {
                        executor.submit(copy_context().run, self.amap_service.search_poi, keyword, request.city): keyword
                        for keyword in fallback_keywords
                    }
                    for future in as_completed(futures):
                        try:
                            pois.extend(attraction_candidates(future.result()))
                            pois = list({p.id: p for p in pois}.values())
                        except CallBudgetExceeded:
                            raise
                        except Exception:
                            remaining()
                            logger.warning("补充景点候选失败 keyword=%s", futures[future])
            logger.info(f"   找到 {len(pois)} 个景点")

            # 后续 RAG 节点复用本分支的可信候选建库，这里只读取已有知识。
            knowledge_names = []
            try:
                from ..services.rag_service import get_rag_service
                knowledge_names = get_rag_service().get_knowledge_attractions(
                    request.city, ensure_city=False
                )
                knowledge_names = [name for name in knowledge_names if name_key(name) not in avoided]
            except CallBudgetExceeded:
                raise
            except Exception as e:
                remaining()
                logger.warning(f"   ⚠️ 知识库景点补充失败(不影响主流程): {e}")

            must_visit = list(request.constraints.must_visit)
            preferred_name = named_attraction_preference(request.free_text_input)
            known_names = {p.name for p in pois if p.name}
            lookup_names = list(dict.fromkeys([
                *([preferred_name] if preferred_name and name_key(preferred_name) not in avoided
                  and preferred_name != keywords and preferred_attraction(request, pois) is None else []),
                *[name for name in knowledge_names if not any(name in known for known in known_names)],
                *must_visit,
            ]))
            lookups = {}
            if lookup_names:
                with ThreadPoolExecutor(max_workers=min(3, len(lookup_names))) as executor:
                    futures = {
                        executor.submit(copy_context().run, self.amap_service.search_poi, name, request.city): name
                        for name in lookup_names
                    }
                    for future in as_completed(futures):
                        try:
                            lookups[futures[future]] = future.result()
                        except CallBudgetExceeded:
                            raise
                        except Exception:
                            remaining()
                            logger.warning("指定景点查询失败 name=%s", futures[future])

            preferred = preferred_attraction(request, [*pois, *attraction_candidates(lookups.get(preferred_name, []))])
            if preferred and preferred.id not in {p.id for p in pois}:
                pois.append(preferred)
                known_names.add(preferred.name)

            for name in knowledge_names:
                if any(name in known for known in known_names):
                    continue
                candidates = [p for p in lookups.get(name, []) if valid_attraction(p, request.city)]
                match = self._resolve_required_poi(name, candidates, request.city)
                if match:
                    pois.append(match)
                    known_names.add(match.name or "")
                    logger.info("   + 知识库补充景点: %s", name)

            for name in must_visit:
                try:
                    candidates = list({p.id: p for p in [*pois, *lookups.get(name, [])]
                        if valid_attraction(p, request.city)}.values())
                    match = self._resolve_required_poi(name, candidates, request.city)
                    if match:
                        match = match.model_copy(deep=True)
                        match.requested_names = list(dict.fromkeys([*match.requested_names, name]))
                        pois = [p for p in pois if p.id != match.id]
                        pois.append(match)
                except Exception:
                    logger.warning("必去景点查询失败，保留其它已取得的候选")
            unique = {p.id: p for p in pois if valid_attraction(p, request.city) and name_key(p.name) not in avoided}
            return {"attraction_pois": list(unique.values())}
        except CallBudgetExceeded:
            raise
        except Exception as e:
            remaining()
            logger.warning(f"   ⚠️ 景点搜索失败: {e}")
            return {"attraction_pois": []}
        finally:
            self._emit_trace(state, "stage_duration", stage="attraction_search", seconds=time.perf_counter() - started_at)

    @checkpoint_node("weather", ttl=3600)
    def _get_weather(self, state: GraphState) -> dict:
        """节点2: 查询天气 (服务直调, 不走LLM)"""
        request = state["request"]
        self._emit_progress(state, "get_weather", 30, "正在查询天气")
        logger.info("🌤️  步骤2: 查询天气...")
        started_at = time.perf_counter()
        try:
            weather = self.amap_service.get_weather(request.city)
            relevant_weather, weather_notice = self._filter_weather_for_trip(weather, request)
            logger.info(f"   获取 {len(weather)} 天预报，其中 {len(relevant_weather)} 天与行程日期匹配")
            return {"weather_info": relevant_weather, "weather_notice": weather_notice}
        except CallBudgetExceeded:
            raise
        except Exception as e:
            remaining()
            logger.warning(f"   ⚠️ 天气查询失败: {e}")
            return {"weather_info": [], "weather_notice": "暂时无法获取天气预报，请出行前再次确认。"}
        finally:
            self._emit_trace(state, "stage_duration", stage="weather_query", seconds=time.perf_counter() - started_at)

    @staticmethod
    def _filter_weather_for_trip(weather: List[WeatherInfo], request: TripRequest) -> tuple[List[WeatherInfo], str]:
        """只保留行程日期的真实预报，避免把不相干的四天预报展示为整段行程天气。"""
        relevant = [item for item in weather if request.start_date <= item.date <= request.end_date]
        trip_dates = {
            (datetime.strptime(request.start_date, "%Y-%m-%d") + timedelta(days=index)).strftime("%Y-%m-%d")
            for index in range(request.travel_days)
        }
        covered_dates = {item.date for item in relevant}
        missing_days = len(trip_dates - covered_dates)
        if missing_days:
            return relevant, f"高德天气接口仅提供近期 4 天预报；本次行程仍有 {missing_days} 天暂无可靠预报。"
        return relevant, ""

    def _search_hotels(self, state: GraphState) -> dict:
        # The private segment flag is absent from the persisted checkpoint key.
        request = state["request"]
        if request.travel_days == 1 and not request._include_last_night:
            return {"hotel_pois": []}
        return self._load_hotels(state)

    @checkpoint_node("hotels")
    def _load_hotels(self, state: GraphState) -> dict:
        """节点3: 搜索酒店 (服务直调, 不走LLM)"""
        request = state["request"]
        self._emit_progress(state, "search_hotels", 45, "正在搜索住宿")
        logger.info("🏨 步骤3: 搜索酒店...")
        started_at = time.perf_counter()
        try:
            hotels = self.amap_service.search_poi(request.accommodation, request.city)
            logger.info(f"   找到 {len(hotels)} 个酒店")
            return {"hotel_pois": hotels}
        except CallBudgetExceeded:
            raise
        except Exception as e:
            remaining()
            logger.warning(f"   ⚠️ 酒店搜索失败: {e}")
            return {"hotel_pois": []}
        finally:
            self._emit_trace(state, "stage_duration", stage="hotel_search", seconds=time.perf_counter() - started_at)

    @checkpoint_node("restaurants")
    def _search_restaurants(self, state: GraphState) -> dict:
        """查询可信餐饮候选；模型只能选择 POI ID，不能自行编造餐厅事实。"""
        from ..services.plan_quality import expected_meal_types
        request = state["request"]
        start = datetime.fromisoformat(request.start_date)
        if not any(expected_meal_types(request, i, (start + timedelta(days=i)).date().isoformat())
                   for i in range(request.travel_days)):
            return {"restaurant_pois": []}
        self._emit_progress(state, "search_restaurants", 50, "正在搜索真实餐厅")
        started_at = time.perf_counter()
        try:
            food_tags = [p for p in request.preferences if any(k in p for k in ("美食", "小吃", "火锅", "餐"))]
            keyword = food_tags[0] if food_tags else "当地美食 餐厅"
            restaurants = self.amap_service.search_poi(keyword, request.city)
            restaurant_types = ("餐饮", "餐厅", "小吃", "火锅", "咖啡", "快餐", "甜品")
            restaurants = [p for p in restaurants if any(t in (p.type or "") for t in restaurant_types)]
            return {"restaurant_pois": list({p.id: p for p in restaurants if p.id}.values())[:12]}
        except CallBudgetExceeded:
            raise
        except Exception as exc:
            remaining()
            logger.warning("餐饮候选查询失败: %s", type(exc).__name__)
            return {"restaurant_pois": []}
        finally:
            self._emit_trace(state, "stage_duration", stage="restaurant_search", seconds=time.perf_counter() - started_at)
