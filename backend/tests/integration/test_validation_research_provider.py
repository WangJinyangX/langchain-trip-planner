"""Provider-only fixture checks; real Java visibility remains an HTTP E2E concern."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest
from app.services.research_evidence import check_answer_support,evidence_contract


def load(monkeypatch,enabled=True):
    monkeypatch.setenv("APP_ENV","validation" if enabled else "production")
    monkeypatch.setenv("VALIDATION_ALLOW_FIXTURES","yes")
    spec=importlib.util.spec_from_file_location("offline_research_fixture_test",Path(__file__).parents[2]/"scripts"/"fixtures"/"validation_research_provider.py")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_research_fixture_cannot_load_in_production(monkeypatch):
    with pytest.raises(RuntimeError,match="isolated validation"):
        load(monkeypatch,enabled=False)


def test_offline_index_retains_java_visibility_metadata_and_never_embeds(monkeypatch):
    module=load(monkeypatch);index=module.FixtureIndex();seen=[];published=False
    def visibility(documents):
        seen.extend(doc.metadata for doc in documents)
        return documents if published else []
    monkeypatch.setattr(module,"visible",visibility)
    from app.agent_api import indexing, main
    monkeypatch.setattr(indexing, "get_rag_service", lambda: index)
    monkeypatch.setattr(indexing, "get_agent_index_repository", lambda: index.repository)
    body = {"operation": "upsert", "document_id": 9, "document_version": 3, "document": {
        "id": 9, "city": "北京", "title": "review-title", "source_tier": "community", "version": 3,
        "extracted_pages_json": '["### unique-marker\\n出发前请核对景区官方公告。"]',
    }}
    assert main.index("document", body) == {"success": True}
    assert main.index("document", body) == {"success": True, "ignored": True}
    assert index.retrieve_research_evidence("unique-marker","北京",local_only=True)==[]
    published=True
    evidence=index.retrieve_research_evidence("unique-marker","北京",local_only=True)
    assert evidence[0]["document_id"]==9 and evidence[0]["document_version"]==3
    assert seen and all(meta["source_type"]=="multimodal" for meta in seen)
    assert index.embedding_calls==0
    assert main.index("history", {"operation": "delete", "user_id": 1, "record_id": 9, "job_id": 7}) == {"success": True}
    assert index.retrieve_research_evidence("unique-marker", "北京") == evidence
    assert main.index("document", {"operation": "delete", "document_id": 9, "document_version": 4}) == {"success": True}
    assert main.index("document", body) == {"success": True, "ignored": True}
    assert index.retrieve_research_evidence("unique-marker","北京")==[]
    body["document_version"] = body["document"]["version"] = 5
    assert main.index("document", body) == {"success": True}
    assert index.retrieve_research_evidence("unique-marker", "北京")[0]["document_version"] == 5


def test_offline_answer_is_an_actual_supported_excerpt_not_an_unchecked_fixture_conclusion(monkeypatch):
    module=load(monkeypatch)
    content="### unique-marker\n出发前请核对景区官方公告。"
    answer=module.answer_from_public_excerpt([SimpleNamespace(content="城市：北京\n公开资料：\n[1] 来源：review-title\n"+content)])
    accepted,_=evidence_contract([{"content":content,"source":"review-title","source_tier":"community","page":1}])
    assert answer=="出发前请核对景区官方公告。[1]"
    assert check_answer_support(answer,accepted)["passed"]


@pytest.mark.parametrize("heading",["#","###"])
def test_offline_provider_handles_real_prompt_preserved_markdown_title(monkeypatch,heading):
    from app.services.research_answer import _messages,build_research_answer
    from app.services import research_answer
    module=load(monkeypatch)
    title="review-title [bounded]"
    content=f"{heading} {title}\n\n出发前请核对景区官方公告。请保留预约凭证。"
    evidence=[{"content":content,"source":title,"source_tier":"reviewed","page":1}]
    accepted,_=evidence_contract(evidence)
    messages=_messages("出发前注意事项","北京",accepted,"")
    assert f"{heading} {title}\n\n出发前请核对景区官方公告。" in messages[-1].content
    answer=module.answer_from_public_excerpt(messages)
    assert answer=="出发前请核对景区官方公告。[1]"
    assert check_answer_support(answer,accepted)["passed"]
    monkeypatch.setattr(research_answer,"get_llm",lambda **_:SimpleNamespace(
        invoke=lambda prompt:SimpleNamespace(content=module.answer_from_public_excerpt(prompt))))
    result=build_research_answer("出发前注意事项","北京",evidence)
    assert result["answer_status"]=="supported_excerpt_answer"
    assert result["generation_calls"]==1
    assert result["support_check"]["passed"]
    assert result["answer"]==answer


def test_real_prompt_supports_single_token_section_distinct_from_reviewed_title(monkeypatch):
    from app.services import research_answer
    module=load(monkeypatch)
    evidence=[{"content":"### 核验标记mvp123\n出发前请核对景区官方公告。",
               "source":"复核资料核验标记mvp123","source_tier":"reviewed","page":1}]
    accepted,_=evidence_contract(evidence)
    messages=research_answer._messages("出发前","北京",accepted,"")
    assert "### 核验标记mvp123\n出发前请核对景区官方公告。" in messages[-1].content
    answer=module.answer_from_public_excerpt(messages)
    assert answer=="出发前请核对景区官方公告。[1]"
    assert check_answer_support(answer,accepted)["passed"]
    monkeypatch.setattr(research_answer,"get_llm",lambda **_:SimpleNamespace(
        invoke=lambda prompt:SimpleNamespace(content=module.answer_from_public_excerpt(prompt))))
    result=research_answer.build_research_answer("出发前","北京",evidence)
    assert result["answer_status"]=="supported_excerpt_answer"
    assert result["generation_calls"]==1
    assert result["support_check"]["passed"]
    assert result["answer"]==answer


def test_real_answer_path_preserves_multiword_heading_separately_from_facts(monkeypatch):
    from app.services import research_answer
    module=load(monkeypatch)
    evidence=[{"content":"# unknown multiword heading\n\n出发前请核对景区官方公告。",
               "source":"source-title","source_tier":"reviewed","page":1}]
    accepted,_=evidence_contract(evidence)
    messages=research_answer._messages("注意事项","北京",accepted,"")
    candidate=module.answer_from_public_excerpt(messages)
    assert check_answer_support(candidate,accepted)["passed"]
    monkeypatch.setattr(research_answer,"get_llm",lambda **_:SimpleNamespace(
        invoke=lambda prompt:SimpleNamespace(content=module.answer_from_public_excerpt(prompt))))
    result=research_answer.build_research_answer("注意事项","北京",evidence)
    assert result["answer_status"]=="supported_excerpt_answer"
    assert result["support_check"]["passed"]
    assert result["generation_calls"]==1
    assert result["answer"]=="出发前请核对景区官方公告。[1]"


def test_offline_provider_never_extracts_from_second_source_with_first_citation(monkeypatch):
    from app.services.research_answer import _messages
    module=load(monkeypatch)
    accepted,_=evidence_contract([
        {"content":"# unknown-heading","source":"first","source_tier":"reviewed"},
        {"content":"出发前请核对景区官方公告。","source":"second","source_tier":"reviewed"}])
    with pytest.raises(ValueError,match="public source excerpt"):
        module.answer_from_public_excerpt(_messages("注意事项","北京",accepted,""))
