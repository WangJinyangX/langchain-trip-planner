"""Java-owned execution journal and fail-closed request reservations."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import httpx
from uuid import uuid4
from functools import wraps
from threading import RLock

execution_id_var = ContextVar("durable_execution_id", default=None)
outbound_execution_var = ContextVar("outbound_execution_id", default=None)
outbound_operation_var = ContextVar("outbound_operation", default=None)
journal_cache_var = ContextVar("durable_journal_cache", default=None)


def new_journal_cache():
    return {"lock":RLock(),"rows":None}


@contextmanager
def durable_execution(identity):
    token = execution_id_var.set(str(identity))
    cache_token = journal_cache_var.set(new_journal_cache())
    try:
        yield
    finally:
        execution_id_var.reset(token)
        journal_cache_var.reset(cache_token)


def _call(method, path, payload=None, *, accounting=False):
    import httpx
    from .execution import remaining
    base = os.environ.get("BUSINESS_URL", "").rstrip("/")
    key = os.environ.get("INTERNAL_SERVICE_KEY", "")
    if not base or len(key.encode()) < 32:
        raise RuntimeError("Durable execution requires Java journal and service authentication")
    # Neither SDK retry nor a redirect can send a paid call without another
    # reservation; this internal request is deliberately not hooked as outbound.
    with httpx.Client(timeout=5 if accounting else min(10, remaining()), follow_redirects=False) as client:
        response = client.request(method, base+path, headers={"X-Service-Key":key}, json=payload)
        response.raise_for_status()
        return response.json() if response.content else {}


def reserve_outbound(kind, *, reserved_tokens=None,map_protocol="rest"):
    identity = execution_id_var.get() or outbound_execution_var.get()
    operation = outbound_operation_var.get()
    # Capabilities and indexing also require the central acceptance ledger when a
    # run is pinned. Outside controlled runs, old v1 deployments remain compatible.
    required = os.getenv("OUTBOUND_LEDGER_REQUIRED", "false").lower() in {"1","true","yes"}
    if identity is None and operation is None and not os.getenv("FINAL_RUN_ID") and not os.getenv("FINAL_ACCEPTANCE_RUN_ID") and not required:
        return
    payload={"execution_id":identity,"kind":"text" if kind=="vision" else kind,"request_key":str(uuid4())}
    if operation:
        payload["operation_id"] = operation
    if reserved_tokens is not None:
        payload["reserved_tokens"]=reserved_tokens
    if kind=="amap":payload["map_protocol"]=map_protocol
    # The business service pins the campaign. Caller-provided run IDs never select a budget.
    try:
        receipt=_call("POST", "/internal/v2/outbound/reserve",payload)
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        if status in (409, 429):
            from .call_budget import CallBudgetExceeded, OutboundRejected
            try:
                rejection = error.response.json()
            except ValueError:
                raise error from None
            code = rejection.get("code") if isinstance(rejection, dict) else None
            if status == 409 and code in (
                "CAMPAIGN_SAMPLE_NOT_REGISTERED", "CAMPAIGN_PHASE_MISMATCH",
                "CAMPAIGN_SAMPLE_MISMATCH", "CAMPAIGN_SAMPLE_REUSED",
                "CAMPAIGN_ID_MISMATCH", "CAMPAIGN_SAMPLE_REGISTRY_CHANGED",
                "CAMPAIGN_SAMPLE_REGISTRY_EXHAUSTED", "CAMPAIGN_REST_REQUIRED",
            ):
                raise OutboundRejected("Campaign rejected the reservation",
                                       status_code=409, code=code) from None
            if status == 429 and code in (
                "OUTBOUND_BUDGET_EXHAUSTED", "CAMPAIGN_BUDGET_EXHAUSTED",
                "CAMPAIGN_WORKFLOW_EXHAUSTED", "USER_OUTBOUND_QUOTA",
            ):
                raise CallBudgetExceeded("External call budget exhausted; execution stopped",
                                         code=code) from None
        raise
    return {"request_key":payload["request_key"],"run_id":receipt.get("run_id","")}


def report_outbound_usage(receipt, usage):
    if not receipt or not isinstance(usage,dict):return
    inputs=usage.get("prompt_tokens",usage.get("input_tokens"))
    outputs=usage.get("completion_tokens",usage.get("output_tokens",0))
    if type(inputs) is not int or type(outputs) is not int or min(inputs,outputs)<0:return
    import httpx
    try:
        _call("POST","/internal/v2/outbound/report",{**receipt,"input_tokens":inputs,"output_tokens":outputs},accounting=True)
    except (httpx.HTTPError,TimeoutError) as error:
        # The provider already answered. A reporting outage must not initiate another paid call.
        import logging
        logging.getLogger(__name__).warning("supplier_usage_report_failed error_type=%s; reservation remains unreported",type(error).__name__)


def input_hash(request, original=None, instruction="", day_index=None):
    value = {"request":request.model_dump(mode="json"), "original":original.model_dump(mode="json") if original else None,
        "instruction":instruction, "day_index":day_index}
    if original is not None:
        from .assistant_intent import mentions_meal_choice
        if mentions_meal_choice(instruction):
            value["meal_preference_policy"] = "current-turn-v1"
    # Additive empty fact collections have the same meaning as absent collections
    # in saved v1 inputs. Nonempty declarations always change the stage digest.
    for item in (value["request"],value["original"]):
        if isinstance(item,dict) and isinstance(item.get("planning_input"),dict):
            if item["planning_input"].get("attraction_count") is None:
                item["planning_input"].pop("attraction_count", None)
            for field in ("reservation_facts","transport_buffers","poi_relations","meal_resolutions","visit_entrances"):
                if item["planning_input"].get(field)==[]:
                    item["planning_input"].pop(field)
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def compatibility():
    from pathlib import Path
    from ..config import get_settings
    from ..agents.candidates import GENERATION_POLICY_VERSION
    from .scheduling.constraints import RULE_VERSION
    cfg=get_settings()
    prompt_hash=hashlib.sha256((Path(__file__).parents[1]/"agents"/"prompts.py").read_bytes()).hexdigest()
    return {"protocol":2, "rules":RULE_VERSION, "generation":GENERATION_POLICY_VERSION, "model":cfg.llm_model,"temperature":None if cfg.llm_model.startswith("gpt-6") else cfg.llm_temperature,
        "reasoning_effort":cfg.llm_reasoning_effort,"api":"chat_completions",
        "max_tokens":cfg.llm_day_max_tokens,"embedding_model":cfg.embedding_model,"prompt":prompt_hash,"schema":"planning-v1"}


def read_checkpoint(stage, digest):
    identity = execution_id_var.get()
    if not identity:
        return None
    cache = journal_cache_var.get()
    if cache is None:
        rows = _call("GET",f"/internal/v2/executions/{identity}/checkpoints").get("checkpoints",[])
    else:
        with cache["lock"]:
            if cache["rows"] is None:
                cache["rows"] = _call("GET",f"/internal/v2/executions/{identity}/checkpoints").get("checkpoints",[])
            rows = list(cache["rows"])
    now = datetime.now(timezone.utc)
    for row in reversed(rows):
        try:
            expiry = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
            if row.get("stage") == stage and row.get("input_hash") == digest and checkpoint_compatible(stage,row.get("compatibility"),compatibility()) and expiry > now:
                return row.get("payload")
        except (KeyError, ValueError, TypeError):
            continue
    return None


def checkpoint_compatible(stage, saved, current):
    if saved == current:
        return True
    if not isinstance(saved,dict) or not isinstance(current,dict):
        return False
    if current.get("rules") == "time-windows-v14-meal-entry":
        return not stage.startswith("schedule") and checkpoint_compatible(
            stage, saved, {**current, "rules": "time-windows-v13-meal-comparison"})
    if current.get("rules") == "time-windows-v13-meal-comparison":
        return not stage.startswith("schedule") and checkpoint_compatible(
            stage, saved, {**current, "rules": "time-windows-v12-fact-recovery"})
    if current.get("generation") == "day-candidates-v5-meal-coverage":
        # Raw provider POIs/weather are unchanged; prior derived meal/day
        # choices and route/schedule evidence must not revive the clipped pool.
        raw_facts = stage.startswith(("attractions:", "hotels:", "restaurants:", "weather:"))
        prior = {**current, "generation": "day-candidates-v4-named-preference"}
        return raw_facts and checkpoint_compatible(stage, saved, prior)
    if current.get("generation") == "day-candidates-v4-named-preference":
        # Named POI discovery changes the attraction snapshot and downstream choices only.
        raw_facts = stage == "routes" or stage.startswith(("hotels:", "restaurants:", "weather:"))
        prior = {**current, "generation": "day-candidates-v3-single-day-count"}
        return raw_facts and checkpoint_compatible(stage, saved, prior)
    if current.get("rules") == "time-windows-v12-fact-recovery":
        if stage.startswith("schedule"):
            return False
        # The candidate prompt/data contracts did not change in this revision.
        prior = {**current, "rules": "time-windows-v11-independent-visits"}
        return checkpoint_compatible(stage, saved, prior)
    if current.get("rules") == "time-windows-v11-independent-visits" and current.get("generation") in {
        "day-candidates-v2-independent-window", "day-candidates-v3-single-day-count"} and (
        (saved.get("rules") in {
            "time-windows-v3-hotel-nights", "time-windows-v4-meal-candidates", "time-windows-v5-hotel-departure",
            "time-windows-v6-conflict-classification", "time-windows-v7-whole-day-budget", "time-windows-v8-fact-completion",
            "time-windows-v9-route-evidence", "time-windows-v10-adjustment-resume"} and "generation" not in saved)
        or (saved.get("rules") == current.get("rules")
            and saved.get("generation") == "day-candidates-v2-independent-window"
            and current.get("generation") == "day-candidates-v3-single-day-count")):
        # Changed grouping or quantity prompts invalidate choices and drafts;
        # unchanged raw provider facts keep their original TTLs.
        raw_facts = stage == "routes" or stage.startswith(("hotels:", "restaurants:", "weather:"))
        changed = {"rules", "generation", "prompt"}
        return raw_facts and {key:value for key,value in saved.items() if key not in changed} == {key:value for key,value in current.items() if key not in changed}
    # v4-v7 change only deterministic scheduling and classification.
    # Provider facts and drafts retain the same models, prompts, schema and input
    # hashes; reusing them must not trigger another paid generation. A solved
    # schedule is deliberately excluded and has to run under the new rules.
    unaffected = stage in {"draft","routes"} or stage.startswith(("day_draft:","attractions:","hotels:","restaurants:","weather:"))
    allowed_upgrade=(saved.get("rules"),current.get("rules")) in {
        ("time-windows-v3-hotel-nights","time-windows-v4-meal-candidates"),
        ("time-windows-v3-hotel-nights","time-windows-v5-hotel-departure"),
        ("time-windows-v4-meal-candidates","time-windows-v5-hotel-departure"),
        ("time-windows-v3-hotel-nights","time-windows-v6-conflict-classification"),
        ("time-windows-v4-meal-candidates","time-windows-v6-conflict-classification"),
        ("time-windows-v5-hotel-departure","time-windows-v6-conflict-classification"),
        ("time-windows-v3-hotel-nights","time-windows-v7-whole-day-budget"),
        ("time-windows-v4-meal-candidates","time-windows-v7-whole-day-budget"),
        ("time-windows-v5-hotel-departure","time-windows-v7-whole-day-budget"),
        ("time-windows-v6-conflict-classification","time-windows-v7-whole-day-budget")}
    if current.get("rules")=="time-windows-v8-fact-completion" and saved.get("rules") in {
        "time-windows-v3-hotel-nights","time-windows-v4-meal-candidates","time-windows-v5-hotel-departure",
        "time-windows-v6-conflict-classification","time-windows-v7-whole-day-budget"}:
        allowed_upgrade=True
    if current.get("rules") == "time-windows-v9-route-evidence" and saved.get("rules") in {
        "time-windows-v3-hotel-nights", "time-windows-v4-meal-candidates", "time-windows-v5-hotel-departure",
        "time-windows-v6-conflict-classification", "time-windows-v7-whole-day-budget", "time-windows-v8-fact-completion"}:
        allowed_upgrade = True
    if current.get("rules") == "time-windows-v10-adjustment-resume" and saved.get("rules") in {
        "time-windows-v3-hotel-nights", "time-windows-v4-meal-candidates", "time-windows-v5-hotel-departure",
        "time-windows-v6-conflict-classification", "time-windows-v7-whole-day-budget", "time-windows-v8-fact-completion",
        "time-windows-v9-route-evidence"}:
        allowed_upgrade = True
    return bool(unaffected and isinstance(saved,dict) and allowed_upgrade
        and {key:value for key,value in saved.items() if key!="rules"}=={key:value for key,value in current.items() if key!="rules"})


def save_checkpoint(stage, digest, payload, ttl=1800, *, recovery=None):
    identity = execution_id_var.get()
    if identity:
        row = {"stage":stage,"input_hash":digest,"payload":payload,"expires_at":(datetime.now(timezone.utc)+timedelta(seconds=ttl)).isoformat(),"compatibility":compatibility()}
        if recovery is not None:
            row["recovery"] = recovery
        _call("POST", f"/internal/v2/executions/{identity}/checkpoints",row)
        cache=journal_cache_var.get()
        if cache is not None:
            with cache["lock"]:
                if cache["rows"] is not None:
                    cache["rows"] = [old for old in cache["rows"] if old.get("stage") != stage] + [row]


def checkpoint_node(stage, ttl=1800):
    """Cache trusted provider results, not permission-sensitive research context."""
    def decorate(fn):
        @wraps(fn)
        def wrapped(self, state):
            from ..models.schemas import POIInfo, WeatherInfo
            digest = input_hash(state["request"])
            key = stage+":"+digest[:16]
            value = read_checkpoint(key,digest)
            # An empty attraction checkpoint may represent a provider outage.
            if value is not None and (stage != "attractions" or value["attraction_pois"]):
                for name,model in (("attraction_pois",POIInfo),("restaurant_pois",POIInfo),("hotel_pois",POIInfo),("weather_info",WeatherInfo)):
                    if name in value:
                        value[name] = [model.model_validate(row) for row in value[name]]
                return value
            value = fn(self,state)
            payload = {key:[row.model_dump(mode="json") if hasattr(row,"model_dump") else row for row in item] if isinstance(item,list) else item for key,item in value.items()}
            save_checkpoint(key,digest,payload,ttl)
            return value
        return wrapped
    return decorate
