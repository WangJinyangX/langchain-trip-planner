"""高德地图服务封装 (httpx 直调高德 REST API)"""

import logging
from math import isfinite
from .execution import remaining
from .call_budget import amap_request
from .route_facts import observation
import time
from copy import deepcopy
from threading import RLock

import httpx
from typing import List, Dict, Any, Optional
from ..config import get_settings
from ..models.schemas import Location, POIInfo, WeatherInfo

logger = logging.getLogger(__name__)

# 高德 REST API 基础地址
AMAP_BASE_URL = "https://restapi.amap.com"


class _RateLimited(ValueError):
    """The one Amap business failure eligible for a bounded retry."""


def route_distance(value) -> float:
    if isinstance(value, bool):
        raise ValueError("Invalid route distance")
    meters = float(value)
    if not isfinite(meters) or meters < 0:
        raise ValueError("Invalid route distance")
    return meters


class AmapService:
    """高德地图服务封装类

    通过高德开放平台 Web 服务 API 提供: POI搜索、天气查询、路线规划、地理编码、POI详情。
    REST 实现供显式回退与离线夹具使用；默认工厂选择 AmapMCPService。
    """

    transport = "rest"

    def close(self):
        self.client.close()

    def __init__(self):
        """初始化服务"""
        settings = get_settings()
        self.api_key = settings.amap_api_key
        if not self.api_key:
            raise ValueError("高德地图API Key未配置,请在.env文件中设置AMAP_API_KEY")

        self.client = httpx.Client(timeout=10)
        self._request_lock = RLock()
        self._last_requests: dict[str, float] = {}
        # 热点请求的事实缓存只在当前后端进程内保存：POI 可短时复用，天气 TTL 更短。
        # 返回深拷贝，避免调用方修改 POI/天气对象污染后续请求。
        self._poi_cache: Dict[tuple[str, str, bool], tuple[List[POIInfo], float]] = {}
        self._weather_cache: Dict[str, tuple[List[WeatherInfo], float]] = {}
        self._cache_lock = RLock()
        self._poi_cache_ttl_seconds = settings.amap_poi_cache_ttl_seconds
        self._weather_cache_ttl_seconds = settings.amap_weather_cache_ttl_seconds
        self._cache_hits = {"poi": 0, "weather": 0}
        self._cache_misses = {"poi": 0, "weather": 0}

    def _get(self, path: str, params: Dict[str, Any]) -> dict:
        """GET 请求高德 API, 统一注入 key 并校验响应

        Args:
            path: API路径, 如 /v3/place/text
            params: 查询参数

        Returns:
            高德响应JSON(dict)

        Raises:
            ValueError: 高德返回 status != 1 时
        """
        request_params = {**params, "key": self.api_key}
        for attempt in range(2):
            if not self._request_lock.acquire(timeout=remaining()):
                raise TimeoutError("高德请求排队超时")
            try:
                wait = self._last_requests.get(path, 0) + 0.4 - time.monotonic()
                if wait > 0:
                    if remaining() <= wait:
                        raise TimeoutError("Task deadline exceeded")
                    time.sleep(wait)
                remaining()
                self._last_requests[path] = time.monotonic()
            finally:
                self._request_lock.release()
            try:
                with amap_request(path) as response:
                    if path.startswith("/v3/direction/"):
                        from .route_facts import note_route_dispatch
                        note_route_dispatch()
                    resp = self.client.get(f"{AMAP_BASE_URL}{path}", params=request_params, timeout=remaining(10))
                    response["http_status"] = resp.status_code
                    resp.raise_for_status()
                    data = resp.json()
                    if data.get("status") != "1":
                        info = data.get("info", "未知错误")
                        if info == "CUQPS_HAS_EXCEEDED_THE_LIMIT":
                            raise _RateLimited(f"高德API错误: {info}")
                        raise ValueError(f"高德API错误: {info}")
            except _RateLimited:
                if attempt:
                    raise
                if remaining() <= 0.6:
                    raise TimeoutError("Task deadline exceeded")
                time.sleep(0.6)
                continue
            remaining()
            return data

    def _read_fact_cache(self, cache: dict, key: Any, ttl_seconds: int, cache_name: str):
        """读取未过期的事实缓存；TTL=0 时显式禁用。"""
        if ttl_seconds <= 0:
            return None
        now = time.monotonic()
        with self._cache_lock:
            cached = cache.get(key)
            if cached and cached[1] > now:
                self._cache_hits[cache_name] += 1
                return deepcopy(cached[0])
            if cached:
                cache.pop(key, None)
            self._cache_misses[cache_name] += 1
        return None

    def _write_fact_cache(self, cache: dict, key: Any, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        with self._cache_lock:
            cache[key] = (deepcopy(value), time.monotonic() + ttl_seconds)

    def cache_stats(self) -> Dict[str, int]:
        """返回进程内高德事实缓存计数，供低频评测与运行排障使用。"""
        with self._cache_lock:
            return {
                "poi_hits": self._cache_hits["poi"],
                "poi_misses": self._cache_misses["poi"],
                "weather_hits": self._cache_hits["weather"],
                "weather_misses": self._cache_misses["weather"],
            }

    @staticmethod   # 静态方法装饰器，无需实例化即可调用，不需要读取或修改类里面的任何属性（所以连 self 参数都不需要传）
    def _parse_location(location: str) -> Location:
        """解析高德坐标字符串 "经度,纬度" 为 Location"""
        lon, lat = location.split(",")
        return Location(longitude=float(lon), latitude=float(lat))

    def search_poi(self, keywords: str, city: str, citylimit: bool = True) -> List[POIInfo]:
        """搜索POI (兴趣点)

        Args:
            keywords: 搜索关键词, 如 "故宫" / "酒店"
            city: 城市, 如 "北京"
            citylimit: 是否仅搜索城市范围内

        Returns:
            POI信息列表
        """
        cache_key = (keywords.strip().lower(), city.strip().lower(), citylimit)
        cached = self._read_fact_cache(
            self._poi_cache, cache_key, self._poi_cache_ttl_seconds, "poi"
        )
        if cached is not None:
            return cached

        data = self._get("/v3/place/text", {
            "keywords": keywords,
            "city": city,
            "citylimit": str(citylimit).lower(),
            "offset": 10,
            "page": 1,
            "extensions": "all",
        })

        pois = []
        for item in data.get("pois", []):
            location = item.get("location", "")

            def _to_str(v, default=""):
                # 高德部分 POI 的 address/type 可能返回空列表 [] (而非字符串),
                # Pydantic 校验 str 字段会失败, 这里统一兜底转字符串。
                if isinstance(v, str):
                    return v
                if isinstance(v, (list, dict)):
                    return default
                return str(v) if v is not None else default

            pois.append(POIInfo(
                city=_to_str(item.get("cityname")),
                id=_to_str(item.get("id")),
                name=_to_str(item.get("name")),
                type=_to_str(item.get("type")),
                address=_to_str(item.get("address")),
                location=self._parse_location(location) if location else Location(longitude=0, latitude=0),
                tel=item.get("tel") or None,
                photos=[p["url"] for p in (item.get("photos") or []) if isinstance(p, dict) and p.get("url")],
                opening_hours=_to_str((item.get("biz_ext") or {}).get("opentime2") or
                    (item.get("biz_ext") or {}).get("open_time") or
                    (item.get("biz_ext") or {}).get("opentime")) if isinstance(item.get("biz_ext"), dict) else "",
            ))
        self._write_fact_cache(self._poi_cache, cache_key, pois, self._poi_cache_ttl_seconds)
        return pois

    def get_weather(self, city: str) -> List[WeatherInfo]:
        """查询天气 (未来4天预报)

        高德天气接口需要城市编码(adcode), 因此先地理编码城市名获取 adcode。

        Args:
            city: 城市名称, 如 "北京"

        Returns:
            天气信息列表
        """
        cache_key = city.strip().lower()
        cached = self._read_fact_cache(
            self._weather_cache, cache_key, self._weather_cache_ttl_seconds, "weather"
        )
        if cached is not None:
            return cached

        # 1. 地理编码获取城市 adcode
        geocodes = self.geocode(city)
        if not geocodes:
            return []
        adcode = geocodes[0].get("adcode", "")

        # 2. 查询天气预报
        data = self._get("/v3/weather/weatherInfo", {
            "city": adcode,
            "extensions": "all",
        })

        weather_list = []
        for forecast in data.get("forecasts", []):
            for cast in forecast.get("casts", []):
                weather_list.append(WeatherInfo(
                    date=cast.get("date", ""),
                    day_weather=cast.get("dayweather", ""),
                    night_weather=cast.get("nightweather", ""),
                    day_temp=cast.get("daytemp"),
                    night_temp=cast.get("nighttemp"),
                    wind_direction=cast.get("daywind", ""),
                    wind_power=cast.get("daypower", ""),
                ))
        self._write_fact_cache(
            self._weather_cache, cache_key, weather_list, self._weather_cache_ttl_seconds
        )
        return weather_list

    def plan_route(
        self,
        origin_address: str,
        destination_address: str,
        origin_city: Optional[str] = None,
        destination_city: Optional[str] = None,
        route_type: str = "walking",
    ) -> Dict[str, Any]:
        """规划路线

        高德路线接口需要经纬度, 因此先对起终点地址做地理编码。

        Args:
            origin_address: 起点地址
            destination_address: 终点地址
            origin_city: 起点城市 (可提高地理编码精度)
            destination_city: 终点城市
            route_type: 路线类型 (walking/driving/transit)

        Returns:
            路线信息 (distance/duration/route_type/description)
        """
        # 1. 地理编码起终点
        origin_geocodes = self.geocode(origin_address, origin_city)
        dest_geocodes = self.geocode(destination_address, destination_city)
        if not origin_geocodes or not dest_geocodes:
            return {}
        origin = origin_geocodes[0].get("location", "")
        destination = dest_geocodes[0].get("location", "")
        if not origin or not destination:
            return {}

        return self._plan_route_by_coordinates(
            origin,
            destination,
            route_type=route_type,
            city=origin_city or destination_city,
            destination_city=destination_city,
        )

    def plan_route_by_locations(
        self,
        origin: Location,
        destination: Location,
        route_type: str = "walking",
        city: Optional[str] = None,
    ) -> Dict[str, Any]:
        """使用已验证 POI 坐标规划路线，避免对地址重复地理编码。"""
        route = self._plan_route_by_coordinates(
            f"{origin.longitude},{origin.latitude}",
            f"{destination.longitude},{destination.latitude}",
            route_type=route_type,
            city=city,
        )
        if not route and route_type == "transit":
            # Nearby attractions often have no transit itinerary. Verify a short
            # walk instead of reporting an unknown route or inventing a duration.
            walking = self._plan_route_by_coordinates(
                f"{origin.longitude},{origin.latitude}",
                f"{destination.longitude},{destination.latitude}", "walking", city)
            if walking and walking["distance"] <= 1500:
                return {**walking, "fallback_from": "transit"}
        return route

    def _plan_route_by_coordinates(
        self,
        origin: str,
        destination: str,
        route_type: str,
        city: Optional[str] = None,
        destination_city: Optional[str] = None,
    ) -> Dict[str, Any]:
        """调用路线 API 并统一解析步行、驾车和公交返回结构。"""
        # 根据路线类型选择接口
        if route_type == "driving":
            path = "/v3/direction/driving"
        elif route_type == "transit":
            path = "/v3/direction/transit/integrated"
        else:
            path = "/v3/direction/walking"

        params = {
            "origin": origin,
            "destination": destination,
        }
        # 公交接口需要城市名；缺失时仍让高德按坐标尝试，但不伪造结果。
        if route_type == "transit" and city:
            params["city"] = city
            if destination_city:
                params["cityd"] = destination_city
        data = self._get(path, params)

        route = data.get("route")
        if not isinstance(route, dict):
            return {}
        candidates = route.get("transits" if route_type == "transit" else "paths")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            return {}
        first = candidates[0]
        try:
            distance = route_distance(first.get("distance"))
            seconds = first.get("duration")
            if isinstance(seconds, bool) or (isinstance(seconds, float) and not seconds.is_integer()):
                return {}
            duration = int(seconds)
            if duration <= 0:
                return {}
            walking = distance if route_type == "walking" else None
            if walking is None and first.get("walking_distance") not in (None, "", []):
                walking = route_distance(first["walking_distance"])
        except (TypeError, ValueError, OverflowError):
            return {}

        estimate = "不足1分钟" if duration < 60 else f"{duration // 60}分钟"
        result = {
            "distance": distance,
            "duration": duration,
            "walking_distance": walking,
            "route_type": route_type,
            "description": f"全程约{distance / 1000:.1f}公里,预计{estimate}",
        }
        result.update(observation({**data, "source": f"amap_{self.transport}"}, fresh=True))
        return result

    def geocode(self, address: str, city: Optional[str] = None) -> List[dict]:
        """地理编码 (地址/城市名转经纬度与adcode)

        Args:
            address: 地址或城市名
            city: 城市 (可选, 提高解析精度)

        Returns:
            高德 geocodes 列表, 每项含 location/adcode 等字段
        """
        params = {"address": address}
        if city:
            params["city"] = city
        data = self._get("/v3/geocode/geo", params)
        return data.get("geocodes", [])

    def get_poi_detail(self, poi_id: str) -> Dict[str, Any]:
        """获取POI详情 (含图片等扩展信息)

        Args:
            poi_id: POI ID

        Returns:
            POI详情原始数据(dict)
        """
        data = self._get("/v3/place/detail", {
            "id": poi_id,
            "extensions": "all",
        })
        pois = data.get("pois", [])
        return pois[0] if pois else {}


# 创建全局服务实例
_amap_service = None
_service_lock = RLock()


def get_amap_service() -> AmapService:
    """获取高德地图服务实例(单例模式)"""
    global _amap_service

    with _service_lock:
        if _amap_service is None:
            if get_settings().amap_transport == "mcp":
                from .amap_mcp_service import AmapMCPService
                _amap_service = AmapMCPService()
            else:
                _amap_service = AmapService()

    return _amap_service


def close_amap_service() -> None:
    global _amap_service
    with _service_lock:
        if _amap_service is not None:
            _amap_service.close()
            _amap_service = None
