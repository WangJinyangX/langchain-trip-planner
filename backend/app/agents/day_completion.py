import logging
import re
from typing import List
from ..models.schemas import (
    TripRequest, DayPlan, DayPlanDraft, Attraction, Meal, Location, Hotel, POIInfo,
)
from .state import GraphState

logger = logging.getLogger(__name__)


def _restaurant_open_for_meal(opening_hours: str | None, meal_type: str) -> bool:
    """Reject a known incompatible time range; unknown hours remain unverified."""
    if not opening_hours:
        return True
    ranges = re.findall(r"(\d{1,2}):(\d{2})\s*[-~–—至]\s*(\d{1,2}):(\d{2})", opening_hours)
    if not ranges:
        return True
    meal_windows = {"breakfast": (6 * 60, 10 * 60), "lunch": (11 * 60, 14 * 60), "dinner": (17 * 60, 21 * 60)}
    if meal_type not in meal_windows:
        return True
    start, end = meal_windows[meal_type]
    for sh, sm, eh, em in ranges:
        opened = int(sh) * 60 + int(sm)
        closed = int(eh) * 60 + int(em)
        if closed <= opened:
            closed += 24 * 60
        if max(opened, start) < min(closed, end):
            return True
    return False


class DayCompletion:
    @staticmethod
    def _validate_attractions_against_pois(day_plan: DayPlan, state: GraphState) -> None:
        """只保留高德候选 POI ID，并以候选事实字段覆盖模型输出。"""
        if not day_plan.attractions:
            return
        candidates = {
            poi.id: poi
            for poi in (state or {}).get("attraction_pois") or []
            if poi.id
        }
        kept = []
        for attr in day_plan.attractions:
            poi = candidates.get(attr.poi_id)
            if poi is None:
                logger.warning("   过滤未知或缺失的 POI ID: %s", attr.poi_id or "<empty>")
                continue
            attr.name = poi.name
            attr.address = poi.address or ""
            attr.location = Location(
                longitude=poi.location.longitude,
                latitude=poi.location.latitude,
            )
            kept.append(attr)
        day_plan.attractions = kept

    @staticmethod
    def _build_day_plan_from_draft(
        draft: DayPlanDraft,
        day_index: int,
        current_date: str,
        request: TripRequest,
        state: GraphState | None,
    ) -> DayPlan:
        """用 LLM 草稿的 poi_id 选择候选，并由后端写入真实字段。"""
        candidates = {
            poi.id: poi
            for poi in (state or {}).get("attraction_pois") or []
            if poi.id
        }
        attractions = []
        for item in draft.attractions:
            poi = candidates.get(item.poi_id)
            if poi is None:
                logger.warning("   过滤未知或缺失的 POI ID: %s", item.poi_id or "<empty>")
                continue
            attractions.append(
                Attraction(
                    poi_id=poi.id,
                    name=poi.name,
                    address=poi.address or "",
                    location=Location(
                        longitude=poi.location.longitude,
                        latitude=poi.location.latitude,
                    ),
                    visit_duration=item.visit_duration,
                    description=item.description or f"游览{poi.name}，建议合理安排时间。",
                    category=item.category or "景点",
                    **({"ticket_price": item.ticket_price} if "ticket_price" in item.model_fields_set else {}),
                )
            )
        restaurant_candidates = {
            poi.id: poi for poi in (state or {}).get("restaurant_pois") or [] if poi.id
        }
        meals = []
        used_restaurants = set()
        for item in draft.meals:
            poi = restaurant_candidates.get(item.poi_id)
            if poi is None or poi.id in used_restaurants or not _restaurant_open_for_meal(poi.opening_hours, item.type):
                continue
            used_restaurants.add(poi.id)
            meals.append(Meal(
                type=item.type, poi_id=poi.id, name=poi.name, address=poi.address or "",
                location=poi.location, description=item.description or None,
                estimated_cost=item.estimated_cost, opening_hours=poi.opening_hours,
                fact_source="高德 POI",
            ))
        day = DayPlan(
            date=current_date,
            day_index=day_index,
            description=draft.description or f"第{day_index + 1}天行程",
            theme=draft.theme or f"{request.city}城市探索",
            activities=draft.activities,
            transportation=request.transportation,
            accommodation=request.accommodation,
            attractions=attractions,
            meals=meals,
        )
        DayCompletion._complete_day(day, request, state)
        return day

    @staticmethod
    def _resolve_required_poi(name: str, candidates: List[POIInfo], city: str = "") -> POIInfo | None:
        from ..services.attraction_names import resolve_name
        return resolve_name(name, candidates, city)

    @staticmethod
    def _complete_day(day: DayPlan, request: TripRequest, state) -> None:
        """Enforce required POIs and attach searched facts independently of model output."""
        from ..models.schemas import Hotel
        from ..services.planning_constraints import name_key
        pois = (state or {}).get("attraction_pois") or []
        from ..services.attraction_names import resolve_name
        for name in request.constraints.must_visit:
            matched = resolve_name(name, pois, request.city)
            if matched:
                matched.requested_names = list(dict.fromkeys([*matched.requested_names, name]))
        required = {name_key(n) for n in request.constraints.must_visit}
        selected = {a.poi_id for a in day.attractions}
        for poi in pois:
            if ({name_key(poi.name), *(name_key(n) for n in poi.requested_names)} & required) and poi.id not in selected:
                day.attractions.append(Attraction(poi_id=poi.id, name=poi.name,
                    address=poi.address, location=poi.location, visit_duration=120,
                    description="按必去要求安排，请结合开放与预约情况确认游览时间。"))
                selected.add(poi.id)
        by_id = {p.id: p for p in pois}
        preferred_id = (state or {}).get("preferred_poi_id")
        preferred = by_id.get(preferred_id)
        if preferred and preferred.id not in selected:
            day.attractions.append(Attraction(poi_id=preferred.id, name=preferred.name,
                address=preferred.address, location=preferred.location, visit_duration=120,
                description="按你的偏好优先考虑，请结合开放与预约情况确认。"))
        for attraction in day.attractions:
            if attraction.poi_id == preferred_id:
                attraction.priority = 100
            poi = by_id.get(attraction.poi_id)
            if poi:
                attraction.requested_names = poi.requested_names
                attraction.photos = poi.photos
                attraction.opening_hours = poi.opening_hours
                attraction.fact_source = "高德 POI"
            if any(n in attraction.name for n in ("迪士尼乐园", "环球影城")):
                attraction.visit_duration = max(480, attraction.visit_duration)
            if "ticket_price" in attraction.model_fields_set and attraction.price_source == "unknown":
                attraction.price_source = "model_estimate"
        restaurants = (state or {}).get("restaurant_pois") or []
        from ..services.plan_quality import expected_meal_types
        meal_types = expected_meal_types(request, day.day_index, day.date)
        day.meals = [meal for meal in day.meals if meal.type not in {"breakfast", "lunch", "dinner"} or meal.type in meal_types]
        existing_meal_types = {meal.type for meal in day.meals}
        used_restaurant_ids = {meal.poi_id for meal in day.meals if meal.poi_id}
        available_restaurants = [p for p in restaurants if p.id not in used_restaurant_ids]
        for meal_type, default_cost in (("breakfast", 30), ("lunch", 60), ("dinner", 90)):
            if meal_type in existing_meal_types or meal_type not in meal_types:
                continue
            poi = next((p for p in available_restaurants if _restaurant_open_for_meal(p.opening_hours, meal_type)), None)
            if poi is None:
                continue
            available_restaurants.remove(poi)
            day.meals.append(Meal(
                type=meal_type, poi_id=poi.id, name=poi.name, address=poi.address or "",
                location=poi.location, estimated_cost=default_cost,
                opening_hours=poi.opening_hours, fact_source="高德 POI",
            ))
        hotels = (state or {}).get("hotel_pois") or []
        needs_night = day.day_index < request.travel_days - 1 or request._include_last_night
        if not needs_night:
            day.hotel = None
        elif hotels and not day.hotel:
            hotel = hotels[0]
            day.hotel = Hotel(name=hotel.name, address=hotel.address, location=hotel.location,
                              type=request.accommodation)

    def _fallback_day(
        self,
        request: TripRequest,
        day_index: int,
        current_date: str,
        state: GraphState = None,
        fallback_reason: str = "llm_error",
    ) -> DayPlan:
        """兜底单日只使用已验证的高德 POI，绝不构造虚拟景点。"""
        from ..models.schemas import Attraction, Location, Meal

        # 用真实高德 POI 兜底 (而非"城市景点N"占位), 保证有真实坐标可上地图
        real_pois = (state or {}).get("attraction_pois") or []
        start_j = (day_index * 2) % max(len(real_pois), 1)
        chosen = real_pois[start_j:start_j + 2] if real_pois else []

        if chosen:
            attractions = [
                Attraction(
                    name=p.name,
                    poi_id=p.id,
                    address=p.address or "",
                    location=Location(longitude=p.location.longitude, latitude=p.location.latitude),
                    visit_duration=120,
                    description=f"这是{request.city}的著名景点",
                )
                for j, p in enumerate(chosen)
            ]
        else:
            attractions = []

        day = DayPlan(
            date=current_date,
            day_index=day_index,
            description=f"第{day_index + 1}天行程",
            theme=f"{request.city}城市探索",
            transportation=request.transportation,
            accommodation=request.accommodation,
            attractions=attractions,
            meals=[],
            generation_mode="fallback",
            fallback_reason=fallback_reason,
        )
        self._complete_day(day, request, state)
        return day
