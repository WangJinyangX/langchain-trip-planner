"""数据模型定义"""

from typing import Annotated, List, Literal, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator
from datetime import date
from .planning import PlanningInput


# ============ 请求模型 ============

class PlanningConstraints(BaseModel):
    """Human names are resolved against trusted candidates by the planning service."""
    must_visit: List[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=8)
    avoid: List[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=8)
    daily_minutes: int = Field(default=600, ge=120, le=900)
    max_inter_stop_walking_km: float | None = Field(default=None, gt=0, le=30)

    @field_validator("must_visit", "avoid", mode="before")
    @classmethod
    def split_names(cls, value):
        import re
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return value
        if any(not isinstance(item, str) for item in value):
            return value
        if any(not item.strip() for item in value):
            raise ValueError("景点名称不能为空")
        return list(dict.fromkeys(part.strip() for item in value
            for part in re.split(r"[,，、;；\n\r]+", item) if part.strip()))

    @model_validator(mode="after")
    def validate_names(self):
        self.must_visit = list(dict.fromkeys(name.strip() for name in self.must_visit))
        self.avoid = list(dict.fromkeys(name.strip() for name in self.avoid))
        if any(not name for name in self.must_visit + self.avoid):
            raise ValueError("景点名称不能为空")
        if {name.casefold() for name in self.must_visit} & {name.casefold() for name in self.avoid}:
            raise ValueError("同一景点不能同时必去和不去")
        return self


class TripRequest(BaseModel):
    """旅行规划请求"""
    _include_last_night: bool = PrivateAttr(default=False)
    departure_city: str = Field(default="", max_length=32, description="出发地；仅用于跨城提示，不参与市内路线计算")
    city: str = Field(..., max_length=32, description="目的地城市", json_schema_extra={"example": "北京"})
    start_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="开始日期 YYYY-MM-DD", json_schema_extra={"example": "2025-06-01"})
    end_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="结束日期 YYYY-MM-DD", json_schema_extra={"example": "2025-06-03"})
    travel_days: int = Field(..., description="旅行天数", ge=1, le=30, json_schema_extra={"example": 3})
    transportation: str = Field(..., max_length=32, description="交通方式", json_schema_extra={"example": "公共交通"})
    accommodation: str = Field(..., max_length=64, description="住宿偏好", json_schema_extra={"example": "经济型酒店"})
    traveler_count: int = Field(default=1, ge=1, le=20, description="同行总人数")
    room_count: int = Field(default=1, ge=1, le=10, description="住宿房间数")
    budget_total: Optional[int] = Field(default=None, ge=100, le=10_000_000, description="整段行程总预算（元）")
    preferences: List[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=12, description="旅行偏好标签")
    constraints: PlanningConstraints = Field(default_factory=PlanningConstraints)
    planning_input: PlanningInput = Field(default_factory=PlanningInput)
    free_text_input: Optional[str] = Field(
        default="", max_length=500,
        description="额外要求", json_schema_extra={"example": "希望多安排一些博物馆"},
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "city": "北京",
                "departure_city": "上海",
                "start_date": "2025-06-01",
                "end_date": "2025-06-03",
                "travel_days": 3,
                "transportation": "公共交通",
                "accommodation": "经济型酒店",
                "traveler_count": 2,
                "room_count": 1,
                "budget_total": 5000,
                "preferences": ["历史文化", "美食"],
                "free_text_input": "希望多安排一些博物馆"
            }
        }
    )

    @model_validator(mode="after")
    def _check_dates(self):
        """校验真实日期及天数，避免字符串比较或前端绕过造成脏计划。"""
        try:
            start = date.fromisoformat(self.start_date)
            end = date.fromisoformat(self.end_date)
        except ValueError as exc:
            raise ValueError("日期必须是有效的 YYYY-MM-DD") from exc
        if end < start:
            raise ValueError("结束日期不能早于开始日期")
        if (end - start).days + 1 != self.travel_days:
            raise ValueError("travel_days 必须与开始和结束日期（含首尾）一致")
        if self.room_count > self.traveler_count:
            raise ValueError("room_count 不能大于 traveler_count")
        if any(s.end_day >= self.travel_days for s in self.planning_input.city_segments):
            raise ValueError("City segment exceeds travel dates")
        count = self.planning_input.attraction_count
        if count and count.count > 20 * (self.travel_days if count.scope == "trip" else 1):
            raise ValueError("景点数量超出行程范围")
        if any(entrance.day_index >= self.travel_days for entrance in self.planning_input.visit_entrances):
            raise ValueError("入口日期超出行程范围")
        if any(w.day_index >= self.travel_days for w in self.planning_input.day_windows):
            raise ValueError("Daily window exceeds travel dates")
        return self


class TravelResearchRequest(BaseModel):
    """来源优先研究请求；行程上下文由 Java 在鉴权后按需注入。"""

    city: str = Field(..., min_length=1, max_length=64)
    query: str = Field(..., min_length=2, max_length=300)
    trip_context: str = Field(default="", max_length=8000)


class POISearchRequest(BaseModel):
    """POI搜索请求"""
    keywords: str = Field(..., min_length=1, max_length=100, description="搜索关键词", json_schema_extra={"example": "故宫"})
    city: str = Field(..., min_length=1, max_length=64, description="城市", json_schema_extra={"example": "北京"})
    citylimit: bool = Field(default=True, description="是否限制在城市范围内")


class POIDetailRequest(BaseModel):
    poi_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,64}$")


class RouteRequest(BaseModel):
    """路线规划请求"""
    origin_address: str = Field(..., description="起点地址", json_schema_extra={"example": "北京市朝阳区阜通东大街6号"})
    destination_address: str = Field(..., description="终点地址", json_schema_extra={"example": "北京市海淀区上地十街10号"})
    origin_city: Optional[str] = Field(default=None, description="起点城市")
    destination_city: Optional[str] = Field(default=None, description="终点城市")
    route_type: str = Field(default="walking", description="路线类型: walking/driving/transit")


# ============ 响应模型 ============

class Location(BaseModel):
    """地理位置"""
    longitude: float = Field(..., description="经度")
    latitude: float = Field(..., description="纬度")


class Attraction(BaseModel):
    """景点信息"""
    name: str = Field(..., description="景点名称")
    activity_id: str = ""
    optional: bool = True
    priority: int = Field(default=50, ge=1, le=100)
    model_config = ConfigDict(extra="allow")
    address: str = Field(..., description="地址")
    location: Location = Field(..., description="经纬度坐标")
    visit_duration: int = Field(..., description="建议游览时间(分钟)")
    description: str = Field(..., description="景点描述")
    category: Optional[str] = Field(default="景点", description="景点类别")
    rating: Optional[float] = Field(default=None, description="评分")
    photos: Optional[List[str]] = Field(default_factory=list, description="景点图片URL列表")
    # 成功行程中的景点必须能追溯到高德候选 POI；不接受模型自行编造的名称或坐标。
    poi_id: str = Field(..., min_length=1, description="高德 POI ID")
    image_url: Optional[str] = Field(default=None, description="图片URL")
    ticket_price: int = Field(default=0, description="门票价格(元)")
    price_source: str = "unknown"
    requested_names: List[str] = Field(default_factory=list)
    opening_hours: str = ""
    fact_source: str = ""


class AttractionDraft(BaseModel):
    """LLM 的轻量景点草稿；真实 POI 事实字段由后端候选集回填。"""
    poi_id: str = Field(..., min_length=1, description="高德候选 POI ID")
    visit_duration: int = Field(default=120, ge=30, le=480, description="建议游览时间(分钟)")
    description: str = Field(default="", max_length=240, description="游览建议")
    category: Optional[str] = Field(default="景点", description="景点类别")
    ticket_price: int = Field(default=0, ge=0, description="门票估算(元)")


class Meal(BaseModel):
    """餐饮信息"""
    type: str = Field(..., description="餐饮类型: breakfast/lunch/dinner/snack")
    activity_id: str = ""
    model_config = ConfigDict(extra="allow")
    name: str = Field(..., description="餐饮名称")
    address: Optional[str] = Field(default=None, description="地址")
    location: Optional[Location] = Field(default=None, description="经纬度坐标")
    description: Optional[str] = Field(default=None, description="描述")
    estimated_cost: int = Field(default=0, description="预估费用(元)")
    poi_id: str = Field(default="", description="高德餐饮 POI ID；空值表示上游未取得可信餐厅")
    opening_hours: str = Field(default="", description="餐厅营业时间原始文本")
    fact_source: str = Field(default="", description="餐饮信息来源")


class MealDraft(BaseModel):
    """LLM 只选择可信餐饮候选，不生成餐厅事实。"""
    type: Literal["breakfast", "lunch", "dinner", "snack"]
    poi_id: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=160)
    estimated_cost: int = Field(default=0, ge=0, le=100_000)


class DayPlanDraft(BaseModel):
    """单日 LLM 轻量输出，解析后再构造完整 DayPlan。"""
    description: str = Field(default="", max_length=300, description="当日概述")
    theme: str = Field(default="", max_length=80, description="当日主题")
    activities: List[Annotated[str, Field(max_length=120)]] = Field(default_factory=list, max_length=8)
    attractions: List[AttractionDraft] = Field(default_factory=list, description="景点草稿")
    meals: List[MealDraft] = Field(default_factory=list, description="餐食候选选择")


class Hotel(BaseModel):
    """酒店信息"""
    name: str = Field(..., description="酒店名称")
    address: str = Field(default="", description="酒店地址")
    location: Optional[Location] = Field(default=None, description="酒店位置")
    price_range: str = Field(default="", description="价格范围")
    rating: str = Field(default="", description="评分")
    distance: str = Field(default="", description="距离景点距离")
    type: str = Field(default="", description="酒店类型")
    estimated_cost: int = Field(default=0, description="预估费用(元/晚)")


class DayPlan(BaseModel):
    model_config = ConfigDict(extra="allow")
    city: str = ""
    timeline: list[dict] = Field(default_factory=list)
    feasibility: dict = Field(default_factory=dict)
    """单日行程"""
    date: str = Field(..., description="日期 YYYY-MM-DD")
    day_index: int = Field(..., description="第几天(从0开始)")
    description: str = Field(..., description="当日行程描述")
    theme: str = Field(default="", description="当日主题")
    activities: List[str] = Field(default_factory=list, description="除景点外的当日活动建议")
    transportation: str = Field(..., description="交通方式")
    accommodation: str = Field(..., description="住宿")
    hotel: Optional[Hotel] = Field(default=None, description="推荐酒店")
    attractions: List[Attraction] = Field(default=[], description="景点列表")
    meals: List[Meal] = Field(default=[], description="餐饮列表")
    # 降级信息为兼容性新增字段：真实 POI 兜底时让前端和质量报告明确可见。
    generation_mode: str = Field(default="llm", description="生成来源: llm 或 fallback")
    fallback_reason: Optional[str] = Field(default=None, description="降级原因（如 timeout）")


class WeatherInfo(BaseModel):
    """天气信息"""
    date: str = Field(..., description="日期 YYYY-MM-DD")
    day_weather: str = Field(default="", description="白天天气")
    night_weather: str = Field(default="", description="夜间天气")
    day_temp: Optional[int] = Field(default=None, description="白天温度；缺失时为未知")
    night_temp: Optional[int] = Field(default=None, description="夜间温度；缺失时为未知")
    wind_direction: str = Field(default="", description="风向")
    wind_power: str = Field(default="", description="风力")

    @field_validator('day_temp', 'night_temp', mode='before')
    @classmethod
    def parse_temperature(cls, v):
        """解析温度单位；缺失保持未知，非法温度交由边界校验拒绝。"""
        if v is None:
            return None
        if isinstance(v, str):
            # 移除°C, ℃等单位符号
            v = v.replace('°C', '').replace('℃', '').replace('°', '').strip()
            return int(v) if v else None
        return v


class Budget(BaseModel):
    """预算信息"""
    total_attractions: int = Field(default=0, description="景点门票总费用")
    total_hotels: int = Field(default=0, description="酒店总费用")
    total_meals: int = Field(default=0, description="餐饮总费用")
    total_transportation: int = Field(default=0, description="交通总费用")
    total: int = Field(default=0, description="总费用")
    estimated: bool = True
    unknown_items: List[str] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    limit_total: Optional[int] = Field(default=None, description="用户整段行程预算上限")
    within_limit: Optional[bool] = Field(default=None, description="估算总额是否在预算内")


class TripPlan(BaseModel):
    model_config = ConfigDict(extra="allow")
    planning_input: PlanningInput = Field(default_factory=PlanningInput)
    """旅行计划"""
    city: str = Field(..., description="目的地城市")
    departure_city: str = Field(default="", description="出发地")
    traveler_count: int = Field(default=1, ge=1, le=20)
    room_count: int = Field(default=1, ge=1, le=10)
    start_date: str = Field(..., description="开始日期")
    end_date: str = Field(..., description="结束日期")
    days: List[DayPlan] = Field(..., description="每日行程")
    weather_info: List[WeatherInfo] = Field(default=[], description="天气信息")
    weather_notice: str = Field(default="", description="天气预报覆盖范围说明")
    enrichment_notices: List[str] = Field(default_factory=list, description="可选资料增强缺口")
    overall_suggestions: str = Field(..., description="总体建议")
    budget: Optional[Budget] = Field(default=None, description="预算信息")
    constraints: PlanningConstraints = Field(default_factory=PlanningConstraints)


class POIInfo(BaseModel):
    """POI信息"""
    city: str = Field(default="", description="上游明确返回的所属城市；缺失时不猜测")
    id: str = Field(..., description="POI ID")
    name: str = Field(..., description="名称")
    type: str = Field(..., description="类型")
    address: str = Field(..., description="地址")
    location: Location = Field(..., description="经纬度坐标")
    tel: Optional[str] = Field(default=None, description="电话")
    photos: List[str] = Field(default_factory=list)
    opening_hours: str = ""
    requested_names: List[str] = Field(default_factory=list)
