from types import SimpleNamespace

import pytest
import httpx

from app.services import research_answer


def test_campaign_refusal_is_not_counted_as_a_failed_model_send(monkeypatch):
    from app.services import durable_execution, llm_service
    from app.services.call_budget import CallBudgetExceeded

    monkeypatch.setenv("OUTBOUND_LEDGER_REQUIRED", "true")
    attempts, sends, metrics = [], [], []

    def reject(method, path, payload):
        attempts.append(payload["kind"])
        httpx.Response(429, json={"code": "CAMPAIGN_BUDGET_EXHAUSTED"},
                       request=httpx.Request(method, "http://business-test" + path)).raise_for_status()

    def transport(self, request):
        sends.append(request.url.path)
        raise AssertionError("Provider request after rejection")

    model = llm_service.build_chat_model(model="test-model", api_key="offline",
        base_url="http://fixture.invalid", timeout=5, max_tokens=200,
        kind="text", reasoning_effort=None, temperature=0)
    monkeypatch.setattr(durable_execution, "_call", reject)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: model)
    monkeypatch.setattr(research_answer, "observe_model_call", lambda *a, **kw: metrics.append(a))
    with pytest.raises(CallBudgetExceeded) as error:
        research_answer.build_research_answer("故宫如何预约？", "北京", [
            {"content": "故宫实行预约参观。", "source": "北京旅行资料", "source_tier": "curated_static"}])
    assert error.value.code == "CAMPAIGN_BUDGET_EXHAUSTED"
    assert attempts == ["text"] and not sends and not metrics


def test_research_answer_returns_direct_grounded_text_and_sources(monkeypatch):
    class Llm:
        def invoke(self, _messages):
            return SimpleNamespace(content="故宫实行预约参观。[1]")

    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: Llm())
    result = research_answer.build_research_answer(
        "故宫如何预约？",
        "北京",
        [{"content": "故宫实行预约参观。", "source": "北京旅行资料", "page": 2, "source_tier": "curated_static"}],
    )

    assert result["answer"] == "故宫实行预约参观。[1]"
    assert result["answer_status"] == "supported_excerpt_answer"
    assert result["sources"][0]["source"] == "北京旅行资料"
    assert result["sources"][0]["freshness"] == "unknown"
    assert result["support_check"]["independent_semantic_evaluation"] is False


def test_research_answer_without_evidence_explains_the_gap_without_model_call(monkeypatch):
    monkeypatch.setattr(
        research_answer,
        "get_llm",
        lambda timeout: (_ for _ in ()).throw(AssertionError("model must not be called")),
    )
    result = research_answer.build_research_answer("冷门地点开放吗？", "北京", [])

    assert "没有找到足以回答" in result["answer"]
    assert result["answer_status"] == "insufficient_evidence"
    assert result["sources"] == []


def test_research_answer_degrades_to_readable_evidence_when_model_fails(monkeypatch):
    monkeypatch.setattr(
        research_answer,
        "get_llm",
        lambda timeout: (_ for _ in ()).throw(TimeoutError("fixture")),
    )
    result = research_answer.build_research_answer(
        "怎么安排？", "北京", [{"content": "建议预留半天参观。", "source": "资料"}]
    )

    assert "建议预留半天参观" in result["answer"]
    assert result["answer_status"] == "extractive_fallback"


@pytest.mark.parametrize(("content", "status", "issue"), [
    ("资料不足", "insufficient_evidence", "NO_DIRECT_SUPPORT"),
    ("", "extractive_fallback", "EMPTY_MODEL_ANSWER"),
])
def test_research_answer_distinguishes_no_direct_support_from_empty_output(monkeypatch, content, status, issue):
    class Llm:
        def invoke(self, messages):
            assert "资料不足" in messages[0].content
            return SimpleNamespace(content=content)

    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: Llm())
    result = research_answer.build_research_answer(
        "是否需要预约？", "杭州", [{"content": "景区靠近码头。", "source": "旅行资料"}])

    assert result["answer_status"] == status
    assert result["support_check"]["issues"] == [issue]
    assert result["support_check"]["passed"] is False
    assert result["sources"][0]["source"] == "旅行资料"


def test_stream_research_answer_never_exposes_unchecked_provider_tokens(monkeypatch):
    class Llm:
        def invoke(self, _messages):
            return SimpleNamespace(content="无需预约而且永久免费。[1]")

    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: Llm())
    events = list(research_answer.stream_research_answer(
        "如何预约？", "北京", [{"content": "实行预约。", "source": "资料"}]
    ))

    assert [event for event, _ in events] == ["progress", "result"]
    assert events[-1][1]["answer_status"] == "extractive_fallback"
    assert "永久免费" not in events[-1][1]["answer"]


def test_valid_citation_does_not_establish_support(monkeypatch):
    class Llm:
        def invoke(self, _messages):
            return SimpleNamespace(content="景区免预约、免门票。[1]")
    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: Llm())
    result = research_answer.build_research_answer("预约吗", "北京", [{"source": "官方声明", "source_tier": "official", "content": "景区实行实名预约。"}])
    assert result["answer_status"] == "extractive_fallback"
    assert "UNSUPPORTED_CLAIM" in result["support_check"]["issues"]
    assert "免门票" not in result["answer"]
    assert result["semantic_truth_status"] == "not_independently_evaluated"


def test_demo_and_expired_evidence_are_not_promoted_to_generated_facts(monkeypatch):
    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: (_ for _ in ()).throw(AssertionError("no generation")))
    result = research_answer.build_research_answer("门票", "北京", [
        {"source": "演示资料", "content": "门票十元。", "is_demo": True},
        {"source": "旧规则", "content": "无需预约。", "expires_at": "2020-01-01T00:00:00Z"}])
    assert result["answer_status"] == "insufficient_evidence"
    assert result["generation_calls"] == 0
    assert result["data_classification"] == "mixed"
    assert result["evidence"][0]["data_classification"] == "demonstration"
    assert result["evidence"][1]["freshness"] == "expired"


def test_answer_citation_numbers_match_visible_eligible_evidence(monkeypatch):
    class Llm:
        def invoke(self, _messages):
            return SimpleNamespace(content="实行实名预约。[1]")
    monkeypatch.setattr(research_answer, "get_llm", lambda timeout: Llm())
    result = research_answer.build_research_answer("如何预约", "北京", [
        {"source": "旧规则", "content": "无需预约。", "expires_at": "2020-01-01T00:00:00Z"},
        {"source": "当前资料", "content": "实行实名预约。"}])
    assert result["sources"][0]["source"] == result["evidence"][0]["source"] == "当前资料"
    assert result["evidence"][0]["citation_index"] == 1
    assert result["evidence"][1]["citation_index"] is None


def test_prompt_preserves_quotable_line_boundaries_and_never_offers_clipped_facts():
    content = "## 散步安排\n- 预留90分钟。\n- 票价1.0元，不能省略预约。"
    messages = research_answer._messages("安排", "南京", [{"source": "旅行笔记", "content": content}], "")
    assert content in messages[-1].content
    assert "一行一句" in messages[0].content
    excerpt = research_answer._clean_excerpt("完整原句。\n" + "不可引用的长句" * 20, 30, preserve_lines=True)
    assert excerpt == "完整原句。"
    assert research_answer._clean_excerpt("没有完整边界" * 20, 30, preserve_lines=True) == ""
