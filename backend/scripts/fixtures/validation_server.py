"""Explicit offline HTTP fixture server. Never imported by the production application."""
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from fastapi import Request
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

if os.environ.get("APP_ENV") != "validation" or os.environ.get("VALIDATION_ALLOW_FIXTURES") != "yes":
    raise SystemExit("Only run inside the isolated validation stack")

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from app.models.schemas import POIInfo, Location, WeatherInfo
from app.services import amap_service, llm_service
from app.agents import day_generation, trip_planner_agent


class FixtureMap:
    api_key = "fixture"
    transport = "fixture"
    details = {}
    fault_dispatches = 0

    def close(self):
        pass

    def search_poi(self, keywords, city, *args, **kwargs):
        if city == "无候选":
            return []
        count = 1 if city == "稀疏城市" else 3 if city == "部分失效" else 90
        default_code = {"北京":"beijing", "上海":"shanghai", "稀疏城市":"sparse", "路线失败":"route", "天气失败":"weather", "跨城候选":"cross", "部分失效":"partial"}.get(city, "beijing")
        is_meal=any(token in keywords for token in ("餐","美食","小吃","火锅","咖啡"))
        is_hotel=not is_meal and any(token in keywords for token in ("酒店","住宿","宾馆","经济型","豪华","民宿"))
        kind="restaurant" if is_meal else "hotel" if is_hotel else "attraction"
        kind_suffix=f"-{kind}" if kind!="attraction" else ""
        base_longitude,base_latitude = (121.47,31.23) if city=="上海" else (118,39.9) if city=="路线失败" else (116.4,39.9)
        result = []
        for i in range(count):
            candidate_city = city
            city_code = default_code
            result.append(POIInfo(id=f"fixture-{city_code}{kind_suffix}-{i}", city=candidate_city,
                name=f"验证{'餐厅' if is_meal else '酒店' if is_hotel else '景点'}{i}",type="餐饮服务" if is_meal else "住宿服务" if is_hotel else "风景名胜",address=f"{candidate_city}地址{i}",
                location=Location(longitude=base_longitude+i*.0001,latitude=base_latitude),opening_hours="07:00-23:00"))
        self.details.update({item.id: item for item in result})
        return result
    def get_poi_detail(self, poi_id):
        poi = self.details.get(poi_id)
        if poi is None:
            code = poi_id.split("-")[1] if poi_id.count("-") >= 2 else "beijing"
            city = {"beijing":"北京", "shanghai":"上海", "sparse":"稀疏城市", "route":"路线失败",
                    "weather":"天气失败", "cross":"跨城候选", "partial":"部分失效"}.get(code, "北京")
            poi = POIInfo(id=poi_id, city=city, name="验证景点", type="风景名胜",
                          address=f"{city}地址", location=Location(longitude=116.4, latitude=39.9))
        return {"id": poi.id, "name": poi.name, "type": poi.type, "address": poi.address,
                "cityname": poi.city, "photos": []}
    def get_weather(self, city):
        if city == "天气失败":
            raise TimeoutError("fixture weather failure")
        return [WeatherInfo(date="2026-09-11", day_weather="晴", day_temp=25)]
    def plan_route_by_locations(self, left, right, **kwargs):
        from app.services.route_facts import note_route_dispatch
        note_route_dispatch()
        pause = int(os.environ.get("VALIDATION_ROUTE_PAUSE_SECONDS", "0"))
        if pause and kwargs.get("city") == "路线恢复":
            key = (left.longitude, left.latitude, right.longitude, right.latitude, kwargs["city"], kwargs["route_type"])
            identity = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
            print(f"fixture_route_dispatch {identity}", flush=True)
            self.fault_dispatches += 1
            if self.fault_dispatches == 2:
                try:
                    Path("/tmp/trip-fixture-route-pause").touch(exist_ok=False)
                except FileExistsError:
                    pass
                else:
                    print("fixture_route_pause", flush=True)
                    time.sleep(min(pause, 60))
        if 118 <= left.longitude < 119:
            raise TimeoutError("fixture route failure")
        # A new invocation is a fresh synthetic provider observation. The solver
        # and checkpoint caches must preserve these stamps rather than renew them.
        observed=datetime.now(timezone.utc)
        return {"distance":600,"duration":600,"walking_distance":200,"source":"offline_fixture",
            "observed_at":observed.isoformat(),"expires_at":(observed+timedelta(minutes=30)).isoformat()}


def response(prompt, **kwargs):
    messages=prompt.to_messages() if hasattr(prompt,"to_messages") else prompt
    text = messages[-1].content
    if "公开资料：" in text:
        from validation_research_provider import answer_from_public_excerpt
        return AIMessage(content=answer_from_public_excerpt(messages),usage_metadata={"input_tokens":100,"output_tokens":30,"total_tokens":130})
    if "fixture:slow" in text:
        import time
        time.sleep(max(0.1, min(60.0, float(os.environ.get("VALIDATION_SLOW_SECONDS", "20")))))
    if "fixture:invalid-json" in text:
        return AIMessage(content="invalid")
    # The real prompt includes hotel and restaurant IDs before the per-day POI
    # whitelist. Parsing the entire prompt made later days select day0 hotels.
    # Select from the explicit scoped section, preserving production validation.
    section=re.search(r"本天可选景点[^\n]*\n(.*?)(?=\n请生成|\n本天可选餐厅|\n请输出|$)",text,re.S)
    if not section:
        raise ValueError("Offline day fixture requires an explicit attraction whitelist")
    ids=list(dict.fromkeys(re.findall(r"poi_id=([^\s|]+)",section.group(1))))
    restaurant_section=re.search(r"(?:可选餐厅|本天可选餐厅)[^\n]*\n(.*?)(?=\n\*\*|\n用户结构化|\n本天可选景点|\n请输出|$)",text,re.S)
    restaurant_ids=list(dict.fromkeys(re.findall(r"poi_id=([^\s|]+)",restaurant_section.group(1)))) if restaurant_section else []
    if "fixture:unknown-poi" in text:
        ids = ["not-in-candidates"]
    replacement_target=re.search(r"fixture:replace=([^\s<，,]+)",text)
    if replacement_target:
        target=replacement_target.group(1)
        # Incremental prompts list the three current activities first. The
        # requested mutable POI need not occupy position 1 after earlier solves.
        # Replace it in place using a different, already whitelisted candidate.
        if target not in ids[:3] or len(ids)<4:
            raise ValueError("Offline replacement target/spare must be in the current whitelist")
        current=ids[:3]
        replacement=next(identity for identity in ids if identity not in current)
        ids=[replacement if identity==target else identity for identity in current]
    elif "fixture:replace" in text and len(ids)>=4:
        ids=[ids[0],ids[3],ids[2]]
    draft = {"description": "离线验证行程", "attractions": [
        {"poi_id": item, "name": "模型篡改名称", "address": "模型错误地址",
         "location": {"longitude": 0, "latitude": 0}, "visit_duration": 60,
         "description": "fixture", "ticket_price": 0} for item in ids[:3]],
        "meals": [{"type": kind, "poi_id":restaurant_ids[index%len(restaurant_ids)] if restaurant_ids else "", "estimated_cost": 20} for index,kind in enumerate(("breakfast", "lunch", "dinner"))]}
    return AIMessage(content=json.dumps(draft), usage_metadata={"input_tokens": 100, "output_tokens": 100, "total_tokens": 200})


fixture_map = FixtureMap()
amap_service._amap_service = fixture_map
amap_service.get_amap_service = lambda: fixture_map
trip_planner_agent.get_amap_service = lambda: fixture_map
llm_service.get_llm = lambda timeout=None: RunnableLambda(response)
trip_planner_agent.get_llm = day_generation.get_llm = llm_service.get_llm

if os.environ.get("VALIDATION_AGENT_ONLY") == "yes":
    from app.agent_api.main import app
    from app.agent_api import extraction, indexing
    from app.agent_api import research
    from app.services import rag_service, research_answer
    from validation_research_provider import FixtureIndex
    extraction.extract = lambda body: {"pages": [f"## {body['title']}\n来源页: 1\n摘要: 离线资料解析夹具\n- 开放时间请向官方确认"]}
    if os.environ.get("VALIDATION_JOINT_PG") == "yes":
        # Keep the product repository, command fences and HTTP embedding client.
        if (not re.fullmatch(r"synthetic-trip-joint-[a-f0-9]{12}", os.environ.get("DATASET_ID", ""))
                or os.environ.get("AGENT_DB_DSN_FILE") != "/run/secrets/agent_runtime_dsn"
                or os.environ.get("EMBEDDING_BASE_URL") != "http://amap-fixture:9000/v1"
                or os.environ.get("EMBEDDING_MODEL") != "synthetic-3072"):
            raise RuntimeError("Expected the isolated joint PostgreSQL fixture")
    else:
        fixture_index=FixtureIndex()
        indexing.get_rag_service = lambda: fixture_index
        indexing.get_agent_index_repository = lambda: fixture_index.repository
        rag_service.get_rag_service = lambda: fixture_index
        research.get_rag_service = lambda: fixture_index
    research_answer.get_llm = llm_service.get_llm
elif os.environ.get("VALIDATION_AMAP_ONLY") == "yes":
    from fastapi import FastAPI
    app = FastAPI(title="isolated-amap-rest-fixture")

    if os.environ.get("VALIDATION_JOINT_PG") == "yes":
        @app.post("/v1/embeddings")
        def embeddings(body: dict):
            texts = body["input"]
            if (body["model"] != "synthetic-3072" or body["dimensions"] != 3072
                    or not isinstance(texts, list) or not 1 <= len(texts) <= 16):
                raise ValueError("Unexpected synthetic embedding request")
            # Exercise storage with stable vectors. These have no semantic quality.
            rows = []
            for index, text in enumerate(texts):
                vector = [0.0] * 3072
                position = int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big") % 3072
                vector[position] = 1.0
                rows.append({"index": index, "embedding": vector})
            return {"data": rows}

    @app.get("/readyz")
    def ready():
        return {"status": "ok", "offline_fixture": True}
else:
    raise SystemExit("Select exactly one isolated validation fixture role")
@app.get("/api/validation/fixture")
def fixture_marker():
    return {"offline_fixture": True}

@app.get("/amap-fixture/{path:path}")
def amap_rest_fixture(path: str, request: Request):
    query = dict(request.query_params)
    if path == "v3/place/text":
        city, keyword = query.get("city", "北京"), query.get("keywords", "景点")
        pois = fixture_map.search_poi(keyword, city)[:20]
        return {"status":"1","pois":[{"id":p.id,"name":p.name,"type":p.type,"address":p.address,
            "cityname":p.city,"location":f"{p.location.longitude},{p.location.latitude}","photos":[],"biz_ext":{}} for p in pois]}
    if path == "v3/place/detail":
        identity = query.get("id", "")
        code = identity.split("-")[1] if identity.count("-") >= 2 else "beijing"
        city = "上海" if identity in {"fixture-cross-1", "fixture-partial-1"} else {"beijing":"北京", "shanghai":"上海", "sparse":"稀疏城市", "route":"路线失败", "weather":"天气失败", "cross":"跨城候选", "partial":"部分失效"}.get(code, "北京")
        longitude = 118 if city == "路线失败" else 116.4
        poi = fixture_map.details.get(identity) or POIInfo(id=identity,name="验证景点",type="风景名胜",
            address=f"{city}地址",city=city,location=Location(longitude=longitude,latitude=39.9))
        return {"status":"1","pois":[{"id":poi.id,"name":poi.name,"type":poi.type,"address":poi.address,
            "cityname":poi.city,"location":f"{poi.location.longitude},{poi.location.latitude}","photos":[],"biz_ext":{}}]}
    if path == "v3/geocode/geo":
        return {"status":"1","geocodes":[{"location":"116.4,39.9","adcode":"110000"}]}
    if path == "v3/weather/weatherInfo":
        return {"status":"1","forecasts":[{"casts":[{"date":"2026-09-11","dayweather":"晴","nightweather":"晴","daytemp":"25","nighttemp":"18","daywind":"东","daypower":"3"}]}]}
    if path.startswith("v3/direction/"):
        if query.get("origin", "").startswith("118"):
            return {"status":"1","route":{"paths":[],"transits":[]}}
        return {"status":"1","route":{"paths":[{"distance":"600","duration":"600","walking_distance":"0"}],
            "transits":[{"distance":"600","duration":"600","walking_distance":"200"}]}}
    return {"status":"0","info":"UNKNOWN_FIXTURE_PATH"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=9000)
