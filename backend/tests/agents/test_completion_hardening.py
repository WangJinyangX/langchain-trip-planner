"""Fault injection against completion, publication and RAG entity boundaries."""
import json
from datetime import timedelta
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from langchain_core.documents import Document
from app.core.exceptions import BizException
from app.models.schemas import TripRequest, Location
from app.services.knowledge_chunks import entity_excerpt, complete_excerpt, sections
from app.services.attraction_names import valid_attraction, resolve_name
from app.services.planning_constraints import finalize_plan
from app.services.rag_runtime import index_lock, deadline, slots, operation
from app.storage.contracts import IndexFamily, IndexFilter, IndexCommand
from planning_fixtures import VALID_REQUEST, make_fake_trip_plan, make_complete_trip_plan


def test_rule_fallback_can_finish_when_constraints_hold():
    plan = make_complete_trip_plan()
    plan.days[0].generation_mode = "fallback"
    report = finalize_plan(plan, TripRequest(**VALID_REQUEST))
    assert report["outcome"] == "degraded"
    assert any(i["code"] == "RULE_FALLBACK" for i in report["issues"])
    assert not any(i["blocking"] for i in report["issues"])


def test_fixed_product_boundaries_are_not_counted_as_runtime_outage():
    report = finalize_plan(make_complete_trip_plan(), TripRequest(**VALID_REQUEST))
    assert report["outcome"] == "complete"
    assert not report["facts_complete"]
    assert "reservation_unverified" in report["data_gaps"]


def test_missing_route_cannot_pass_user_walking_limit():
    body = TripRequest(**(VALID_REQUEST | {"constraints": {"max_inter_stop_walking_km": 1}}))
    plan = make_complete_trip_plan()
    plan.days[0].attractions.append(
        plan.days[1].attractions[0].model_copy(update={"poi_id": "third-poi", "name": "颐和园"})
    )
    report = finalize_plan(plan, body, MagicMock(plan_route_by_locations=MagicMock(side_effect=TimeoutError())))
    assert report["outcome"] == "draft"
    assert {i["code"] for i in report["issues"]} >= {"WALKING_LIMIT_UNVERIFIED", "ROUTE_UNAVAILABLE"}
    assert report["day_checks"][0]["route_minutes"] is None


def test_missing_route_does_not_block_an_otherwise_usable_agent_plan():
    body = TripRequest(**VALID_REQUEST)
    plan = make_complete_trip_plan()
    plan.days[0].attractions.append(
        plan.days[1].attractions[0].model_copy(update={"poi_id": "third-poi", "name": "颐和园"})
    )

    report = finalize_plan(
        plan,
        body,
        MagicMock(plan_route_by_locations=MagicMock(side_effect=TimeoutError())),
    )

    route_issue = next(i for i in report["issues"] if i["code"] == "ROUTE_UNAVAILABLE")
    assert report["outcome"] == "degraded"
    assert route_issue["scope"] == "plan"
    assert route_issue["blocking"] is False
    assert "TIME_LIMIT_UNVERIFIED" not in {i["code"] for i in report["issues"]}


@pytest.mark.parametrize("body", ["### 天坛\n门票60元", "故宫附近的天坛门票60元", "### 故宫售票处\n无需预约"])
def test_same_city_wrong_entity_never_enriches_attraction(body):
    assert entity_excerpt(Document(page_content=body, metadata={}), "故宫", "北京", 320) == ""


def test_sections_keep_ownership_and_poi_id_precedence():
    text = "## 北京\n### 故宫\n需要预约\n### 天坛\n开放时间未知"
    doc = Document(page_content=text, metadata={})
    assert "天坛" not in entity_excerpt(doc, "故宫博物院", "北京", 320)
    assert "需要预约" in entity_excerpt(doc, "故宫博物院", "北京", 320)
    doc.metadata = {"poi_id": "wrong"}
    assert entity_excerpt(doc, "故宫", "北京", 320, "expected") == ""


def test_excerpt_does_not_cut_off_negation_or_table_conditions():
    text = "| 景点 | 预约 |\n| 故宫 | 无预约不得进入，请核对日期 |"
    assert complete_excerpt(text, 20) == ""
    assert complete_excerpt(text, 100) == text


@pytest.mark.parametrize("name,lon,lat", [("故宫售票处", 116,39), ("故宫",0,0), ("故宫",181,39), ("故宫",float('nan'),39)])
def test_candidate_gate_rejects_bad_identity_or_coordinates(name, lon, lat):
    p = SimpleNamespace(id="poi", name=name, type="", location=Location(longitude=lon, latitude=lat))
    assert not valid_attraction(p)


def test_ambiguous_alias_is_rejected():
    candidates = [SimpleNamespace(id=str(i), name=n) for i,n in enumerate(["博物馆(东馆)", "博物馆(西馆)"])]
    assert resolve_name("博物馆", candidates, "北京") is None


def test_cross_city_candidate_is_rejected_when_upstream_reports_city():
    p = SimpleNamespace(id="poi", name="博物馆", type="", city="上海市", location=Location(longitude=121, latitude=31))
    assert not valid_attraction(p, "北京")
    assert valid_attraction(p, "上海")


def test_slow_embedding_does_not_hold_index_lock(rag):
    entered, release, finished = Event(), Event(), Event()
    repository = rag.repository
    before = repository.current_state()
    original = rag._embedding.embed_documents
    def slow(texts):
        entered.set()
        assert release.wait(3)
        return original(texts)
    rag._embedding.embed_documents = slow
    errors = []
    def write():
        try:
            rag._write_documents(IndexFamily.KNOWLEDGE,
                [Document(page_content="facts", metadata={"city":"SyntheticA", "source":"fixture-guide"})],
                ids=["slow-k"])
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()
    thread = Thread(target=write)
    thread.start()
    try:
        assert entered.wait(2)
        with index_lock():
            assert not finished.is_set()
            # The provider wait must precede storage mutation; the existing
            # active pair remains readable without the embedding result.
            assert repository.current_state() == before
            assert repository.list_scope(before[1][IndexFamily.KNOWLEDGE], IndexFilter(city="SyntheticA")) == []
    finally:
        release.set(); thread.join(5)
    assert not errors and finished.is_set() and not thread.is_alive()
    revision, refs = repository.current_state()
    assert revision == before[0] + 1
    assert refs[IndexFamily.HISTORY] == before[1][IndexFamily.HISTORY]
    assert [(hit.vector_id,hit.content) for hit in repository.list_scope(refs[IndexFamily.KNOWLEDGE],
            IndexFilter(city="SyntheticA"))] == [("slow-k","facts")]


def test_embedding_failure_preserves_existing_document(rag):
    repository = rag.repository
    target = IndexFilter(document_id=99)
    first = IndexCommand(IndexFamily.KNOWLEDGE,target,1)
    assert repository.begin_command(first)
    persisted = rag._write_documents(IndexFamily.KNOWLEDGE,[Document(page_content="old",metadata={
        "city":"SyntheticA", "source":"fixture-guide", "source_type":"multimodal",
        "document_id":99, "document_version":1})],ids=["old"],command=first)
    assert persisted.applied
    before = repository.current_state()
    pending = IndexCommand(IndexFamily.KNOWLEDGE,target,2)
    assert repository.begin_command(pending)
    rag._embedding.embed_documents = MagicMock(side_effect=TimeoutError())
    assert not rag.replace_public_knowledge_document(99,"SyntheticA","test",["Synthetic replacement content"],
                                                     document_version=2,command=pending)
    rag._embedding.embed_documents.assert_called_once()
    assert repository.current_state() == before
    assert repository.commands[pending.identity] == (2,False)
    actual=repository.list_scope(before[1][IndexFamily.KNOWLEDGE],IndexFilter(city="SyntheticA",document_id=99))
    assert [(hit.vector_id,hit.content,hit.metadata["document_version"]) for hit in actual] == [("old","old",1)]


def test_rag_capacity_is_bounded():
    assert slots.acquire(False) and slots.acquire(False)
    try:
        with pytest.raises(TimeoutError):
            with operation():
                pytest.fail("unbounded optional work")
    finally:
        slots.release(); slots.release()


def test_dripping_embedding_response_has_total_deadline(monkeypatch):
    import asyncio
    import httpx
    from app.services.retrieval import embeddings
    closed = Event()
    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.01)
                yield b" "
        async def aclose(self):
            closed.set()
    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(200, stream=Drip())
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=Transport(), **kw))
    monkeypatch.setattr(embeddings, "budget", lambda _default=3.0: 0.08)
    embedding = embeddings._OpenAICompatEmbeddings("test", "https://example.invalid/v1", "test")
    with pytest.raises(TimeoutError):
        embedding.embed_query("测试")
    assert closed.is_set()


def test_query_and_index_embeddings_have_separate_time_budgets(monkeypatch):
    from app.services.retrieval import embeddings

    embedding = embeddings._OpenAICompatEmbeddings(
        "test", "https://example.invalid/v1", "test"
    )
    calls = []

    def bounded(texts, timeout_seconds):
        calls.append((texts, timeout_seconds))
        return [[0.1] for _ in texts]

    monkeypatch.setattr(embedding, "_embed_bounded", bounded)
    embedding.embed_query("在线查询")
    embedding.embed_documents(["异步索引"])

    assert calls == [
        (["在线查询"], embeddings._QUERY_EMBED_TIMEOUT_SECONDS),
        (["异步索引"], embeddings._INDEX_EMBED_TIMEOUT_SECONDS),
    ]
