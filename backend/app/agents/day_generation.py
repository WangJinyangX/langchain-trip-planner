import logging
import asyncio
from ..services.execution import provider_deadline, remaining
import time
from typing import Callable
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import AIMessageChunk
from openai import APIError, APITimeoutError
import httpx
from ..services.llm_service import get_llm, raise_for_outbound_rejection
from ..core.trip_metrics import observe_daily_llm, observe_model_call, observe_model_first_token
from ..models.schemas import TripRequest, DayPlan, DayPlanDraft
from .prompts import DAY_PLANNER_SYSTEM_PROMPT
from .state import GraphState
from .day_completion import DayCompletion

logger = logging.getLogger(__name__)


class DayGeneration(DayCompletion):
    def _generate_one_day(
        self, day_query, day_index, current_date, request, state=None,
    ):
        from ..services.durable_execution import input_hash, read_checkpoint, save_checkpoint
        digest = input_hash(request, instruction=f"{day_query}\ninclude_last_night={request._include_last_night}", day_index=day_index)
        stage = f"day_draft:{current_date}"
        cached = read_checkpoint(stage, digest)
        if cached:
            return DayPlan.model_validate(cached["day"])
        day = self._generate_one_day_uncached(day_query, day_index, current_date, request, state)
        save_checkpoint(stage, digest, {"day":day.model_dump(mode="json")})
        return day

    def _generate_one_day_uncached(
        self,
        day_query: str,
        day_index: int,
        current_date: str,
        request: TripRequest,
        state: GraphState = None,
    ) -> DayPlan:
        """生成单日行程 (小 prompt, 快且稳)。失败降级为兜底日。

        每一天只让模型生成选择与文案，真实 POI 事实字段由候选集回填。
        """
        remaining()
        candidates = state or {}
        if not (candidates.get("attraction_pois") or candidates.get("restaurant_pois")):
            return self._fallback_day(
                request, day_index, current_date, state, fallback_reason="no_trusted_pois"
            )
        day_started_at = time.perf_counter()
        # 每个线程独立构建 (独立 LLM 实例 + bind max_tokens)
        prompt_template = ChatPromptTemplate.from_messages([
            ("system", DAY_PLANNER_SYSTEM_PROMPT),
            ("human", "{query}"),
        ])
        from ..config import get_settings

        settings = get_settings()
        day_timeout = min(settings.llm_timeout, settings.llm_day_timeout)
        day_chain = prompt_template | get_llm(timeout=day_timeout).bind(
            max_completion_tokens=settings.llm_day_max_tokens
        )

        day_deadline = time.monotonic() + remaining(day_timeout)
        last_parse_error_type = ""
        fallback_reason = "invalid_response"
        attempts = 0
        invoke_seconds = 0.0
        for attempt in range(2):
            remaining()
            if time.monotonic() >= day_deadline:
                fallback_reason = "timeout"
                break
            started_at = time.perf_counter()
            from ..services.eval_budget import reserve
            reserve(day_query, settings.llm_day_max_tokens)
            from ..services.execution import record_usage
            remaining()
            if time.monotonic() >= day_deadline:
                fallback_reason = "timeout"
                break
            record_usage()
            attempts += 1
            try:
                timeout = min(day_deadline - time.monotonic(), remaining(day_timeout))
                if timeout <= 0:
                    raise TimeoutError("单日模型调用已超时")
                response = self._stream_day_response(
                    day_chain,
                    {"query": day_query},
                    lambda: self._on_day_first_token(state, day_index, started_at),
                    timeout=timeout,
                )
            except (APIError, httpx.HTTPError, TimeoutError) as exc:
                remaining()
                raise_for_outbound_rejection(exc)
                invoke_seconds = time.perf_counter() - started_at
                total_seconds = time.perf_counter() - day_started_at
                error_type = type(exc).__name__
                self._emit_trace(
                    state,
                    "stage_duration",
                    stage="per_day_llm_call",
                    day_index=day_index,
                    attempt=attempt + 1,
                    seconds=invoke_seconds,
                )
                reason = "timeout" if self._is_timeout_error(exc) else "llm_error"
                self._emit_trace(
                    state,
                    "llm_day_result",
                    day_index=day_index,
                    attempt=attempt + 1,
                    seconds=invoke_seconds,
                    total_seconds=total_seconds,
                    outcome="fallback",
                    reason=reason,
                    error_type=error_type,
                )
                observe_daily_llm(invoke_seconds, reason)
                observe_model_call(
                    "trip_day",
                    invoke_seconds,
                    outcome="error",
                    input_price_per_million_usd=settings.llm_input_price_per_million_usd,
                    output_price_per_million_usd=settings.llm_output_price_per_million_usd,
                )
                logger.warning(
                    "daily_llm_result day=%s attempt=%s outcome=fallback reason=%s "
                    "elapsed_seconds=%.2f total_seconds=%.2f error_type=%s",
                    day_index + 1,
                    attempt + 1,
                    reason,
                    invoke_seconds,
                    total_seconds,
                    error_type,
                )
                return self._fallback_day(
                    request, day_index, current_date, state, fallback_reason=reason
                )
            usage = response.usage_metadata or {}
            record_usage(usage)
            remaining()
            invoke_seconds = time.perf_counter() - started_at
            total_seconds = time.perf_counter() - day_started_at
            self._emit_trace(
                state,
                "stage_duration",
                stage="per_day_llm_call",
                day_index=day_index,
                attempt=attempt + 1,
                seconds=invoke_seconds,
            )
            observe_daily_llm(invoke_seconds)
            content = response.content
            observe_model_call(
                "trip_day",
                invoke_seconds,
                usage,
                input_price_per_million_usd=settings.llm_input_price_per_million_usd,
                output_price_per_million_usd=settings.llm_output_price_per_million_usd,
            )
            try:
                data = self._extract_json(content)
                draft = DayPlanDraft.model_validate(data)
            except ValueError as exc:
                parse_error = exc
            else:
                day_plan = self._build_day_plan_from_draft(
                    draft, day_index, current_date, request, state
                )
                if day_plan.attractions:
                    logger.info(
                        "daily_llm_result day=%s attempt=%s outcome=success "
                        "elapsed_seconds=%.2f total_seconds=%.2f error_type=none tokens=%s",
                        day_index + 1,
                        attempt + 1,
                        invoke_seconds,
                        total_seconds,
                        usage or "未返回",
                    )
                    self._emit_trace(
                        state,
                        "llm_day_result",
                        day_index=day_index,
                        attempt=attempt + 1,
                        seconds=invoke_seconds,
                        total_seconds=total_seconds,
                        outcome="success",
                        reason="",
                        error_type="",
                    )
                    return day_plan
                parse_error = ValueError("没有可验证的高德 POI 景点")
            last_parse_error_type = type(parse_error).__name__
            logger.warning(
                "daily_llm_parse_failed day=%s attempt=%s elapsed_seconds=%.2f "
                "total_seconds=%.2f error_type=%s",
                day_index + 1,
                attempt + 1,
                invoke_seconds,
                total_seconds,
                last_parse_error_type,
            )
            # 自纠错: 把错误反馈给 LLM 重新生成
            day_query = (
                f"你上一次输出的 JSON 不符合要求, 错误: {parse_error}\n"
                f"上一次输出: {content[:1500]}\n"
                f"请重新输出该天的一个合法 JSON。\n原始需求:\n{day_query}"
            )

        total_seconds = time.perf_counter() - day_started_at
        logger.warning(
            "daily_llm_result day=%s attempt=%s outcome=fallback reason=%s "
            "elapsed_seconds=%.2f total_seconds=%.2f error_type=%s",
            day_index + 1,
            attempts,
            fallback_reason,
            invoke_seconds,
            total_seconds,
            last_parse_error_type,
        )
        self._emit_trace(
            state,
            "llm_day_result",
            day_index=day_index,
            attempt=attempts,
            seconds=invoke_seconds,
            total_seconds=total_seconds,
            outcome="fallback",
            reason=fallback_reason,
            error_type=last_parse_error_type,
        )
        return self._fallback_day(
            request, day_index, current_date, state, fallback_reason=fallback_reason
        )

    @staticmethod
    def _stream_day_response(day_chain, payload: dict, on_first_token: Callable[[], None], timeout=45):
        async def consume():
            response = None
            first = False
            async with asyncio.timeout(timeout):
                stream = day_chain.astream(payload)
                try:
                    async for chunk in stream:
                        remaining()
                        if getattr(chunk, "content", chunk) and not first:
                            first = True
                            on_first_token()
                        response = chunk if response is None else response + chunk
                finally:
                    await stream.aclose()
            if response is None:
                return AIMessageChunk(content="")
            return response
        # HTTP hooks can block on synchronous accounting before the event loop
        # delivers asyncio.timeout. Make the shorter day deadline visible there.
        with provider_deadline(timeout):
            return asyncio.run(consume())

    def _on_day_first_token(self, state: GraphState, day_index: int, started_at: float) -> None:
        """同时记录 Prometheus TTFT 与评测用事件，不泄露 prompt 或模型输出。"""
        seconds = time.perf_counter() - started_at
        observe_model_first_token("trip_day", seconds)
        self._emit_trace(state, "llm_first_token", day_index=day_index, seconds=seconds)

    @staticmethod
    def _is_timeout_error(exc: Exception) -> bool:
        """识别传输层与模型 SDK 的明确超时类型。"""
        return isinstance(exc, (httpx.TimeoutException, TimeoutError, APITimeoutError))

    @staticmethod
    def _extract_json(content: str) -> dict:
        """从 LLM 输出提取 JSON 对象"""
        if not isinstance(content, str):
            raise ValueError("LLM 响应必须是 JSON 文本")
        if "```" in content:
            import re as _re
            match = _re.search(r"```(?:json)?\s*([\s\S]*?)```", content)
            if match:
                content = match.group(1)
        start, end = content.find("{"), content.rfind("}")
        if start == -1 or end == -1:
            raise ValueError("LLM响应中未找到JSON对象")
        import json as _json
        return _json.loads(content[start:end + 1])
