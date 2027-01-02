"""RAG application contracts using a synthetic repository and no provider network."""
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document
from rag_fixtures import FakeEmbedding, fake_visibility, published_document, _published
from app.storage.contracts import IndexFamily, IndexFilter, IndexCommand, EmbeddingSpace, GenerationRef


def seed_public(rag,docs):
    rag.repository.seed(IndexFamily.KNOWLEDGE,docs)


def test_research_does_not_replace_campaign_rejection_with_keyword_results(rag, monkeypatch):
    from app.services.call_budget import CallBudgetExceeded

    seed_public(rag, [Document(page_content="北京攻略", metadata={"city": "北京"})])
    monkeypatch.setattr(rag, "ensure_city_index", lambda city: True)
    refusal = CallBudgetExceeded("Quota refused", code="CAMPAIGN_BUDGET_EXHAUSTED")
    with patch.object(rag._embedding, "embed_query", side_effect=refusal) as embed:
        with pytest.raises(CallBudgetExceeded) as error:
            rag.retrieve_research_evidence("攻略", "北京")
    assert error.value is refusal
    embed.assert_called_once()


def read_public(rag,city="北京",**criteria):
    ref=rag._active_ref(IndexFamily.KNOWLEDGE)
    rows=rag.repository.list_scope(ref,IndexFilter(city=city,**criteria))
    return {"ids":[r.vector_id for r in rows],"documents":[r.content for r in rows],"metadatas":[r.metadata for r in rows]}


def history_command(record_id,user_id,version=1):
    return IndexCommand(IndexFamily.HISTORY,IndexFilter(record_id=record_id,user_id=user_id),version)



@pytest.mark.parametrize("already_degraded",[False,True])
def test_identity_check_requires_no_provider_probe(rag,already_degraded):
    seed_public(rag,[Document(page_content="北京攻略",metadata={"city":"北京"})])
    rag._degraded=already_degraded
    with patch.object(rag._embedding,"embed_query",side_effect=TimeoutError) as embed:
        assert rag.is_ready()
        embed.assert_not_called()
    assert rag.enabled and read_public(rag)["documents"]==["北京攻略"]



def test_history_index_timeout_log_keeps_identity_and_error_type(rag, monkeypatch, caplog):
    def fail(*_args, **_kwargs):
        raise TimeoutError()

    monkeypatch.setattr(rag, "_write_documents", fail)
    request = SimpleNamespace(
        city="成都",
        travel_days=4,
        start_date="2026-09-18",
        end_date="2026-09-21",
        transportation="公共交通",
        accommodation="经济型酒店",
        preferences=["美食"],
    )
    plan = SimpleNamespace(days=[], budget=None)

    assert rag.add_history_plan(49, 7, request, plan, record_version=1, command=history_command(49,7)) is None
    assert "history_index_failed record_id=49 user_id=7" in caplog.text
    assert "error_type=TimeoutError" in caplog.text


def test_matching_embedding_identity_preserves_generation_without_probe(rag):
    seed_public(rag,[Document(page_content="北京故宫",metadata={"city":"北京","source":"beijing.md"})])
    before=rag.repository.active_refs()
    with patch.object(rag._embedding,"embed_query") as embed:
        assert rag.is_ready()
        embed.assert_not_called()
    assert rag.repository.active_refs()==before
    assert read_public(rag)["documents"]==["北京故宫"]



def test_mismatched_embedding_identity_preserves_old_generation_and_disables_retrieval(rag):
    seed_public(rag,[Document(page_content="旧维度数据",metadata={"city":"北京","source":"old.md"})])
    before=rag.repository.active_refs()
    rag.settings.embedding_dimensions=1024
    with patch.object(rag._embedding,"embed_query") as embed:
        assert not rag.is_ready()
        embed.assert_not_called()
    assert not rag.enabled
    assert rag.repository.active_refs()==before
    ref=before[IndexFamily.KNOWLEDGE]
    assert [r.content for r in rag.repository.list_scope(ref,IndexFilter(city="北京"))]==["旧维度数据"]



def test_ensure_city_index_idempotent(rag, monkeypatch):
    """动态城市增强应幂等: 同一城市只写一次"""
    _published.clear()
    monkeypatch.setattr("app.agent_api.business_client.post", fake_visibility)
    fake_amap = MagicMock()
    fake_poi = MagicMock(id="test-poi")
    fake_poi.name = "都江堰"
    fake_poi.address = "公园路"
    fake_poi.type = "风景名胜"
    fake_poi.location = MagicMock(longitude=103.6, latitude=30.99)
    fake_amap.search_poi.return_value = [fake_poi, fake_poi]  # 2个景点

    with patch("app.services.amap_service.get_amap_service", return_value=fake_amap):
        ok1 = rag.ensure_city_index("成都")
        ok2 = rag.ensure_city_index("成都")  # 第二次应直接命中, 不再写

    assert ok1 is True
    assert ok2 is True
    # 只写了一次 (2个POI → 2块)
    src = read_public(rag,"成都",source="gaode:成都")
    assert len(src.get("ids", [])) == 2
    # 且 search_poi 只被调用一次 (幂等)
    assert fake_amap.search_poi.call_count == 1


def test_ensure_city_index_no_poi_returns_false(rag, monkeypatch):
    """高德搜不到 POI 时不应强写知识库"""
    _published.clear()
    monkeypatch.setattr("app.agent_api.business_client.post", fake_visibility)
    fake_amap = MagicMock()
    fake_amap.search_poi.return_value = []
    with patch("app.services.amap_service.get_amap_service", return_value=fake_amap):
        ok = rag.ensure_city_index("华盛顿")
    assert ok is False


def test_city_index_reuses_trusted_candidates_and_updates_stable_poi_identity(rag):
    poi = SimpleNamespace(id="real-provider-poi", name="公园", address="公园路", type="风景名胜",
                          location=SimpleNamespace(longitude=118.8, latitude=32.1), opening_hours="08:00-18:00")
    with patch("app.services.amap_service.get_amap_service") as amap:
        assert rag.ensure_city_index("南京", pois=[poi])
        poi.opening_hours = "09:00-17:00"
        assert rag.ensure_city_index("南京", pois=[poi, poi])
        amap.assert_not_called()
    indexed = read_public(rag,"南京")
    assert len(indexed["ids"]) == 1
    assert "09:00-17:00" in indexed["documents"][0]
    assert "出行日期和临时调整仍需核实" in indexed["documents"][0]
    evidence = rag.retrieve_research_evidence("公园", "南京", local_only=True)
    assert evidence and evidence[0]["source"] == "gaode:南京"


def test_rebuild_markdown_preserves_reviewed_multimodal_knowledge(rag, monkeypatch):
    """管理员已发布的资料与静态 Markdown 共用 collection 时不能被重建误删。"""
    seed_public(rag,[
        Document(page_content="旧静态资料", metadata={"city": "北京", "source": "beijing.md", "source_type": "markdown"}),
        Document(page_content="审核通过的图片事实", metadata={
            "city": "北京", "source": "故宫攻略.webp", "source_type": "multimodal", "document_id": 9, "page": 1,
        }),
    ])
    monkeypatch.setattr(rag, "_load_knowledge_documents", lambda: [
        Document(page_content="新静态资料", metadata={"city": "北京", "source": "beijing.md", "source_type": "markdown"}),
    ])

    published_document(9)
    from app.agent_api.rebuild import rebuild
    result = rebuild(rag)

    assert result["success"] is True
    multimodal = read_public(rag,document_id=9)
    assert multimodal["documents"] == ["审核通过的图片事实"]
    static = read_public(rag,source_type="markdown")
    assert static["documents"] == ["新静态资料"]


def test_multimodal_knowledge_keeps_declared_source_tier(rag):
    """管理员选择的来源等级必须跟随 chunk 写入，供检索结果追溯。"""
    command=IndexCommand(IndexFamily.KNOWLEDGE,IndexFilter(document_id=12),1)
    assert rag.repository.begin_command(command)
    assert rag.replace_public_knowledge_document(
        document_id=12,
        city="北京",
        title="故宫官方参观须知",
        page_texts=["## 故宫\n- 请提前预约"],
        source_tier="official", command=command,
    ).applied is True

    stored = read_public(rag,document_id=12)
    assert stored["metadatas"][0]["source_tier"] == "official"


def test_retrieve_embeds_shared_query_once(rag):
    seed_public(rag,[Document(page_content="故宫信息",metadata={"city":"北京","source":"beijing.md"})])
    rag.repository.seed(IndexFamily.HISTORY,[
        Document(page_content="我的历史",metadata={"city":"北京","user_id":7,"record_id":3,"record_version":1}),
        Document(page_content="他人历史",metadata={"city":"北京","user_id":8,"record_id":3,"record_version":1})])
    with patch.object(rag._embedding,"embed_query",return_value=[0.1]*3072) as embedding:
        with patch.object(rag.repository,"nearest",wraps=rag.repository.nearest) as nearest:
            results=rag.retrieve("北京 两天旅行",city="北京",user_id=7)
    embedding.assert_called_once_with("北京 两天旅行")
    assert [c.args[0].family for c in nearest.call_args_list]==[IndexFamily.KNOWLEDGE,IndexFamily.HISTORY]
    assert len(results)==2 and any("我的历史" in result for result in results)
    assert all("他人历史" not in result for result in results)



def test_hybrid_retrieval_uses_keywords_to_rescue_exact_local_fact(rag):
    """专名/营业规则即使向量排序不理想，也应能被关键词通道召回。"""
    seed_public(rag,[
        Document(page_content="洪崖洞夜景适合傍晚游览", metadata={
            "city": "重庆", "source": "chongqing.md", "chunk_id": "cq-1",
        }),
        Document(page_content="李子坝观景平台开放时间为每日08:00至22:00", metadata={
            "city": "重庆", "source": "official.pdf", "chunk_id": "cq-2",
        }),
    ])
    # 固定假向量无法表达查询差异，精确事实应由关键词检索补进结果。
    results = rag.retrieve("李子坝开放时间", city="重庆", k=1)

    assert len(results) == 1
    assert "李子坝观景平台开放时间" in results[0]


def test_public_retrieval_falls_back_to_keywords_when_embedding_fails(rag):
    from app.services.execution import rag_degradation_var

    seed_public(rag,[
        Document(page_content="磁器口古镇周末客流较大", metadata={
            "city": "重庆", "source": "guide.md", "chunk_id": "cq-3",
        })
    ])
    notices = []
    token = rag_degradation_var.set(notices)
    try:
        with patch.object(rag._embedding, "embed_query", side_effect=TimeoutError):
            results = rag.retrieve("磁器口客流", city="重庆", k=2)
    finally:
        rag_degradation_var.reset(token)

    assert any("磁器口古镇周末客流较大" in item for item in results)
    assert notices == ["向量检索暂不可用，已改用关键词检索；攻略资料可能不完整"]


def test_city_without_indexed_evidence_is_a_normal_empty_result(rag):
    from app.services.execution import rag_degradation_var

    notices = []
    token = rag_degradation_var.set(notices)
    try:
        with patch.object(rag._embedding, "embed_query") as embed:
            assert rag.retrieve("三天旅游", city="尚无资料城市") == []
            embed.assert_not_called()
    finally:
        rag_degradation_var.reset(token)
    assert notices == []


def test_attraction_enrichment_can_distinguish_timeout_from_no_match(rag):
    with patch.object(rag._embedding, "embed_documents") as embed:
        assert rag.get_attraction_rag_texts(["故宫"], "尚无资料城市", raise_on_error=True) == {}
        embed.assert_not_called()

    seed_public(rag,[
        Document(page_content="故宫开放信息", metadata={
            "city": "北京", "source": "guide.md", "chunk_id": "bj-1",
        })
    ])
    with patch.object(rag._embedding, "embed_documents", side_effect=TimeoutError):
        assert rag.get_attraction_rag_texts(["故宫"], "北京") == {}
        with pytest.raises(TimeoutError):
            rag.get_attraction_rag_texts(["故宫"], "北京", raise_on_error=True)


@pytest.mark.parametrize("configured", [False, True])
def test_disabled_configuration_is_distinguished_from_failed_rag_initialization(rag, configured):
    from app.services.execution import rag_degradation_var
    rag.settings.rag_enabled = configured
    rag._embedding = None
    notices = []
    token = rag_degradation_var.set(notices)
    try:
        assert rag.build_rag_context(SimpleNamespace()) == ""
    finally:
        rag_degradation_var.reset(token)
    assert notices == (["资料检索或可见性校验暂不可用，受影响资料已排除"] if configured else [])


def test_research_evidence_uses_only_public_city_knowledge(rag):
    seed_public(rag,[Document(page_content="故宫需提前预约",metadata={
        "city":"北京","source":"故宫参观须知.pdf","page":2,"source_type":"multimodal",
        "source_tier":"official","document_id":10,"document_version":1})])
    published_document(10,"故宫需提前预约")
    rag.ensure_city_index=MagicMock(return_value=True)
    with patch.object(rag._embedding,"embed_query",return_value=[0.1]*3072) as embedding:
        with patch.object(rag.repository,"nearest",wraps=rag.repository.nearest) as nearest:
            evidence=rag.retrieve_research_evidence("预约要求","北京")
    embedding.assert_called_once_with("北京 预约要求")
    assert all(c.args[0].family is IndexFamily.KNOWLEDGE for c in nearest.call_args_list)
    assert evidence==[{"content":"故宫需提前预约","source":"故宫参观须知.pdf","page":2,
                       "source_type":"multimodal","source_tier":"official","chunk_id":""}]
    _published[10]["status"]="withdrawn"
    assert rag.retrieve_research_evidence("预约要求","北京",local_only=True)==[]



def test_build_rag_context_can_limit_prompt_chunk_size(rag):
    """Prompt 截断不改变检索本身，只限制送给规划模型的上下文体积。"""
    from app.models.schemas import TripRequest

    rag.ensure_city_index = MagicMock(return_value=True)
    rag.retrieve = MagicMock(return_value=["甲" * 700, "乙" * 700])
    request = TripRequest(
        city="北京", start_date="2026-08-01", end_date="2026-08-01", travel_days=1,
        transportation="公共交通", accommodation="经济型酒店",
    )

    context = rag.build_rag_context(request, top_k=2, user_id=7, max_chunk_chars=600)

    rag.retrieve.assert_called_once()
    assert context.count("甲") == 0
    assert context.count("乙") == 0
    assert len(context) < 1300


def test_delete_history_command_removes_only_targeted_identity(rag):
    from app.agent_api.indexing import history
    rag.repository.seed(IndexFamily.HISTORY,[
        Document(page_content="目标",metadata={"user_id":7,"record_id":42,"record_version":1}),
        Document(page_content="他人",metadata={"user_id":8,"record_id":42,"record_version":1})])
    with patch.object(rag._embedding,"embed_documents") as embedding:
        assert history({"operation":"delete","record_id":42,"user_id":7,"job_id":3})=={"success":True}
        embedding.assert_not_called()
    ref=rag._active_ref(IndexFamily.HISTORY)
    assert not rag.repository.list_scope(ref,IndexFilter(user_id=7))
    assert [r.content for r in rag.repository.list_scope(ref,IndexFilter(user_id=8))]==["他人"]



def test_delete_history_command_cannot_acknowledge_failed_repository(rag):
    from app.agent_api.indexing import history
    with patch.object(rag.repository,"apply_command_purge",side_effect=RuntimeError("storage unavailable")):
        with pytest.raises(RuntimeError,match="storage unavailable"):
            history({"operation":"delete","record_id":42,"user_id":7,"job_id":3})
    assert rag.repository.commands["history:7:42"]==(3,False)



def test_batch_attraction_details_embeds_once(rag):
    seed_public(rag,[Document(page_content="### 故宫\n- 门票: 60元\n- 开放时间: 08:30",
                              metadata={"city":"北京","entity_name":"故宫"})])
    with patch.object(rag._embedding,"embed_documents",return_value=[[0.1]*3072,[0.2]*3072]) as embedding:
        with patch.object(rag.repository,"nearest",wraps=rag.repository.nearest) as nearest:
            details=rag.get_attraction_rag_texts(["故宫","天坛","故宫"],"北京")
    embedding.assert_called_once_with(["北京 故宫 门票 开放时间 交通 避坑 打卡",
                                      "北京 天坛 门票 开放时间 交通 避坑 打卡"])
    # One exact hit, then one narrow miss and one city-only fallback.
    assert nearest.call_count==3
    assert details["故宫"]=="### 故宫\n- 门票: 60元\n- 开放时间: 08:30"
    assert "天坛" not in details



def test_entity_gate_continues_after_wrong_first_candidate(rag):
    seed_public(rag,[
        Document(page_content="### 天坛\n天坛开放时间08:00",metadata={"city":"北京","entity_name":"天坛"}),
        Document(page_content="### 故宫\n故宫需预约",metadata={"city":"北京"})])
    details=rag.get_attraction_rag_texts(["故宫"],"北京")
    assert "故宫需预约" in details["故宫"] and "天坛" not in details["故宫"]



def test_lexical_statistics_reused_and_invalidated_on_persisted_mutation(rag):
    seed_public(rag,[Document(page_content="故宫预约",metadata={"city":"北京"})])
    with patch.object(rag.repository,"list_scope",wraps=rag.repository.list_scope) as calls:
        assert rag._lexical_public_search("故宫","北京",2)
        assert rag._lexical_public_search("预约","北京",2)
        assert calls.call_count==1
        seed_public(rag,[Document(page_content="天坛参观",metadata={"city":"北京"})])
        assert rag._lexical_public_search("天坛","北京",2)
        assert calls.call_count==2



def test_readiness_recovers_after_transient_repository_unavailability(rag):
    before=rag.repository.active_refs()
    with patch.object(rag.repository,"active_refs",side_effect=RuntimeError("storage unavailable")):
        assert not rag.is_ready()
        assert not rag.enabled
    assert rag.is_ready() and rag.enabled
    assert rag.repository.active_refs()==before


@pytest.mark.parametrize("local_only", [True, False])
def test_public_amap_research_cites_existing_stable_repository_ids_without_reembedding(rag, local_only):
    from app.services.research_answer import _sources
    metadata = {"city": "北京", "source": "gaode:北京", "poi_id": "fixtureA"}
    docs = [
        Document(page_content="合成测试故宫甲", metadata=metadata.copy()),
        Document(page_content="合成测试故宫乙", metadata={**metadata, "poi_id": "fixtureB"}),
        Document(page_content="合成测试故宫丙", metadata=metadata.copy()),
        Document(page_content="合成测试故宫丁", metadata={"city": "北京", "source": "manual.md",
                                                      "source_type": "markdown", "chunk_id": "manual:1"}),
        Document(page_content="合成测试故宫冲突编号", metadata={**metadata, "poi_id": "fixtureC", "chunk_id": "prior:wrong"}),
        Document(page_content="合成测试故宫冲突类别", metadata={**metadata, "poi_id": "fixtureD", "source_type": "markdown"}),
        Document(page_content="合成测试故宫另一城", metadata={"city": "上海", "source": "gaode:上海", "poi_id":"fixtureA"}),
    ]
    rag.repository.seed(IndexFamily.KNOWLEDGE, docs,
                        ids=["gaode:北京:poi:fixtureA", "gaode:北京:4",
                             "gaode:北京:poi:different", "manual:1", "gaode:北京:poi:fixtureC",
                             "gaode:北京:poi:fixtureD", "gaode:上海:poi:fixtureA"])
    rag.repository.seed(IndexFamily.HISTORY, [Document(page_content="合成测试私人故宫",
        metadata={"city":"北京", "record_id":1, "user_id":8, "record_version":1})], ids=["history-8-1"])
    with patch.object(rag._embedding, "embed_query", wraps=rag._embedding.embed_query) as embedding, \
            patch.object(rag.repository, "nearest", wraps=rag.repository.nearest) as nearest:
        result = rag.retrieve_research_evidence("故宫", "北京", 8, local_only=local_only)
        assert embedding.call_count == nearest.call_count == (0 if local_only else 1)
    by_content = {x["content"]: x for x in result}
    assert set(by_content) == {x.page_content for x in docs[:6]}
    for content, identity in (("合成测试故宫甲", "gaode:北京:poi:fixtureA"), ("合成测试故宫乙", "gaode:北京:4")):
        assert by_content[content]["chunk_id"] == identity
        assert by_content[content]["source_type"] == "amap_poi"
        assert _sources([by_content[content]])[0]["chunk_id"] == identity
    assert by_content["合成测试故宫丙"]["chunk_id"] == ""
    assert by_content["合成测试故宫丙"]["source_type"] == "unknown"
    assert by_content["合成测试故宫丁"]["chunk_id"] == "manual:1"
    assert by_content["合成测试故宫丁"]["source_type"] == "markdown"
    assert by_content["合成测试故宫冲突编号"]["chunk_id"] == "prior:wrong"
    assert by_content["合成测试故宫冲突编号"]["source_type"] == "unknown"
    assert by_content["合成测试故宫冲突类别"]["chunk_id"] == ""
    assert by_content["合成测试故宫冲突类别"]["source_type"] == "markdown"
    # Even if a private record were incorrectly presented to this helper,
    # it must not be relabelled as a public POI.
    from app.services.rag_service import RagService
    private = Document(id="gaode:北京:poi:fixtureA", page_content="合成测试", metadata={**metadata, "user_id": 8})
    assert RagService._research_source_metadata(private) == {"chunk_id": "", "source_type": "unknown"}
    record_only = Document(id=private.id, page_content=private.page_content, metadata={**metadata, "record_id": 1})
    assert RagService._research_source_metadata(record_only) == {"chunk_id": "", "source_type": "unknown"}
    # Metadata is a read-time projection only: no persisted write or changed source.
    saved = read_public(rag)
    original = saved["metadatas"][saved["ids"].index("gaode:北京:poi:fixtureA")]
    assert original == metadata
