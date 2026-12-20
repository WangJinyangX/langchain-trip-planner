"""Provider fixtures used only by the explicit Agent evaluation command."""

import json
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from ..models.schemas import Attraction, DayPlan, Location, POIInfo, TripPlan, WeatherInfo


SERVICE_KEY = "agent-benchmark-synthetic-service-key"


class ReplayMiss(AssertionError):
    pass


class Replay:
    """A closed catalog, an explicit route matrix rule, and versioned evidence."""

    def __init__(self, dataset, case):
        self.case = case
        self.clock = datetime.fromisoformat(dataset["clock"])
        self.dates = dataset["dates"]
        self.sources = [dataset["evidence"][name] for name in case.get("evidence", [])]
        self.enabled = True
        self.settings = SimpleNamespace(rag_enabled=True)
        self.events = []
        self.lock = Lock()
        self.misses = []
        self.pois = {}
        self.catalog = {}
        self.journal = {}
        self.interrupt = case["operation"] == "recovery"
        for city, fixture in dataset["map"].items():
            longitude, latitude = fixture["origin"]
            prefix = fixture["attractions"][0][0].split("-")[0]
            kinds = {
                "attraction": fixture["attractions"],
                "hotel": [[prefix + "-hotel", city + "旅行酒店"]],
                "restaurant": [[prefix + "-restaurant", city + "旅行餐厅"]],
            }
            self.pois[city] = {}
            for kind, names in kinds.items():
                values = []
                for index, (poi_id, name) in enumerate(names):
                    offset = {"attraction": 0.005, "hotel": 0.0, "restaurant": 0.001}[kind]
                    location = Location(longitude=round(longitude + offset + index * 0.007, 6), latitude=latitude)
                    poi = POIInfo(id=poi_id, city=city, name=name, address=city + "评测路",
                                  type={"attraction": "风景名胜", "hotel": "住宿服务", "restaurant": "餐饮服务"}[kind],
                                  location=location, opening_hours="07:00-22:00")
                    self.catalog[poi_id] = poi
                    values.append(poi)
                self.pois[city][kind] = values
        self.city_by_location = {(poi.location.longitude, poi.location.latitude): poi.city
                                 for poi in self.catalog.values()}

    def event(self, operation, **details):
        with self.lock:
            self.events.append({"operation": operation, **details})

    def miss(self, operation):
        with self.lock:
            self.misses.append(operation)
        raise ReplayMiss(operation)

    def search_poi(self, keywords, city, *args, **kwargs):
        self.event("search_poi", city=city, keyword=keywords)
        if city not in self.pois:
            self.miss("unknown city in POI lookup")
        if any(token in keywords for token in ("餐", "美食", "小吃")):
            return self.pois[city]["restaurant"]
        if any(token in keywords for token in ("酒店", "住宿", "宾馆", "经济型")):
            return self.pois[city]["hotel"]
        attractions = self.pois[city]["attraction"]
        if keywords in {"景点", "必去景点", "历史文化", "博物馆", "公园"}:
            # The broad search deliberately misses the bottom item. Targeted
            # queries can still find real fixture candidates by name.
            return attractions[:5]
        matches = [poi for poi in attractions if poi.name == keywords]
        if not matches:
            self.miss("unknown keyword in POI lookup")
        return matches

    def get_weather(self, city):
        self.event("get_weather", city=city)
        if city not in self.pois:
            self.miss("unknown city in forecast")
        return [WeatherInfo(date=date, day_weather=self.case.get("weather", "晴"), day_temp=20)
                for date in self.dates]

    def plan_route_by_locations(self, left, right, **kwargs):
        from ..services.route_facts import note_route_dispatch

        note_route_dispatch()
        origin = (left.longitude, left.latitude)
        destination = (right.longitude, right.latitude)
        city = kwargs.get("city")
        self.event("route", city=city, origin=origin, destination=destination,
                   mode=kwargs.get("route_type"))
        if origin not in self.city_by_location or destination not in self.city_by_location:
            self.miss("unknown route endpoint")
        if self.city_by_location[origin] != self.city_by_location[destination]:
            self.miss("route crosses fixture cities")
        if self.case.get("route_failure") == "all":
            raise TimeoutError("replayed route outage")
        return {"distance": 600, "duration": 600, "walking_distance": 200,
                "source": "offline_fixture", "route_type": kwargs.get("route_type"),
                "observed_at": self.clock.isoformat(),
                "expires_at": (self.clock + timedelta(minutes=30)).isoformat()}

    def build_rag_context(self, *args, **kwargs):
        self.event("planning_retrieval")
        return ""

    def get_knowledge_attractions(self, *args, **kwargs):
        return []

    def get_attraction_rag_texts(self, names, *args, **kwargs):
        return {name: f"{name}的开放和预约情况请查阅官方资料。" for name in names}

    def retrieve_research_evidence(self, query, city, k=5, local_only=False):
        self.event("research_retrieval", city=city, local_only=local_only)
        if query != self.case["query"] or city != self.case["city"]:
            self.miss("unknown research request")
        return [dict(row) for row in self.sources[:k]]

    def invoke_model(self, prompt, **kwargs):
        """Replay a representative provider response with independent assertions in the runner."""
        self.event("fixture_model")
        messages = prompt.to_messages() if hasattr(prompt, "to_messages") else prompt
        user = messages[-1].content
        if self.case["operation"] == "research":
            content = self.case.get("model_response")
            if content is None:
                content = self.sources[0]["content"] + "[1]"
        else:
            attractions = re.search(r"本天可选景点[^\n]*\n(.*?)(?=\n请生成|\n本天可选餐厅|\n请输出|$)", user, re.S)
            if not attractions:
                self.miss("missing day model whitelist")
            ids = list(dict.fromkeys(re.findall(r"poi_id=([^\s|]+)", attractions.group(1))))
            restaurants = re.search(r"(?:可选餐厅|本天可选餐厅)[^\n]*\n(.*?)(?=\n\*\*|\n用户结构化|\n本天可选景点|\n请输出|$)", user, re.S)
            meals = re.findall(r"poi_id=([^\s|]+)", restaurants.group(1)) if restaurants else []
            count = self.case.get("count", 2)
            target = re.search(r"(?:明确目标为|最多安排)(\d+)个景点", user)
            if target and self.case["operation"] == "revision":
                count = int(target.group(1))
            content = json.dumps({
                "description": "评测行程",
                "attractions": [{"poi_id": poi_id, "visit_duration": 60, "description": "游览", "ticket_price": 0}
                                for poi_id in ids[:count]],
                "meals": [{"type": kind, "poi_id": meals[0], "estimated_cost": 20} for kind in
                          ("breakfast", "lunch", "dinner")] if meals else [],
            }, ensure_ascii=False)
        return AIMessage(content=content)

    def journal_request(self, method, path, payload=None, *, accounting=False):
        if path == "/internal/v2/outbound/reserve":
            return {"run_id": "agent-eval"}
        if path == "/internal/v2/outbound/report":
            return {"success": True}
        match = re.fullmatch(r"/internal/v2/executions/([^/]+)/checkpoints", path)
        if not match:
            self.miss("unknown journal operation")
        identity = match.group(1)
        with self.lock:
            rows = self.journal.setdefault(identity, {})
            if method == "GET":
                return {"checkpoints": list(rows.values())}
            if method == "POST":
                if self.interrupt and payload["stage"] == "schedule":
                    self.interrupt = False
                    raise TimeoutError("fixture interrupted before committing the schedule")
                rows[payload["stage"]] = payload
                return {"success": True}
        self.miss("unsupported journal method")

    def counts(self):
        return dict(Counter(event["operation"] for event in self.events))

    def original_plan(self, request):
        identities = (("bj-museum", "bj-forbidden"), ("bj-garden",))
        return TripPlan(city=request.city, start_date=request.start_date, end_date=request.end_date,
                        overall_suggestions="已保存的行程",
                        days=[DayPlan(date=self.dates[day], day_index=day, description="原行程",
                                      transportation=request.transportation, accommodation=request.accommodation,
                                      attractions=[Attraction(poi_id=poi.id, name=poi.name, address=poi.address,
                                                              location=poi.location, category=poi.type,
                                                              visit_duration=60, description="原活动")
                                                   for poi in (self.catalog[key] for key in keys)])
                              for day, keys in enumerate(identities)])


@contextmanager
def replay_providers(replay, *, live_model, model):
    """The production HTTP handlers and planner run; only I/O boundaries are fixtures."""
    from contextlib import ExitStack
    from ..agent_api import research
    from ..agents import day_generation, trip_planner_agent
    from ..config import settings
    from ..services import durable_execution, llm_service, rag_service, research_answer, research_evidence
    from ..services import route_facts, time_planner, travel_facts
    from ..services.scheduling import constraints

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return replay.clock.astimezone(tz) if tz else replay.clock.replace(tzinfo=None)

    def check_http(request):
        url = request.url
        if live_model and request.method == "POST" and str(url) == "https://api.openai.com/v1/chat/completions":
            return
        if url.scheme == "http" and url.host == "eval-agent.test":
            return
        replay.miss("unexpected outbound HTTP")

    send = httpx.Client.send
    send_async = httpx.AsyncClient.send

    def dispatch(client, request, *args, **kwargs):
        check_http(request)
        return send(client, request, *args, **kwargs)

    async def dispatch_async(client, request, *args, **kwargs):
        check_http(request)
        return await send_async(client, request, *args, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.dict("os.environ", {"INTERNAL_SERVICE_KEY": SERVICE_KEY}))
        for module in (durable_execution, research_evidence, route_facts, time_planner, constraints, travel_facts):
            stack.enter_context(patch.object(module, "datetime", FrozenDateTime))
        stack.enter_context(patch.object(durable_execution, "_call", replay.journal_request))
        stack.enter_context(patch.object(trip_planner_agent, "get_amap_service", lambda: replay))
        stack.enter_context(patch.object(trip_planner_agent, "_multi_agent_planner", None))
        stack.enter_context(patch.object(rag_service, "get_rag_service", lambda: replay))
        stack.enter_context(patch.object(research, "get_rag_service", lambda: replay))
        stack.enter_context(patch.object(httpx.Client, "send", dispatch))
        stack.enter_context(patch.object(httpx.AsyncClient, "send", dispatch_async))
        stack.enter_context(patch.object(settings, "llm_model", model))
        stack.enter_context(patch.object(settings, "llm_reasoning_effort", "low"))
        stack.enter_context(patch.object(settings, "llm_day_max_tokens", 1800))
        stack.enter_context(patch.object(settings, "live_eval_enabled", False))
        stack.enter_context(patch.object(llm_service, "_llm_instance", None))
        if not live_model:
            stack.enter_context(patch.object(day_generation, "get_llm", lambda **kwargs: RunnableLambda(replay.invoke_model)))
            stack.enter_context(patch.object(trip_planner_agent, "get_llm", lambda **kwargs: RunnableLambda(replay.invoke_model)))
            stack.enter_context(patch.object(research_answer, "get_llm", lambda **kwargs: RunnableLambda(replay.invoke_model)))
        yield
