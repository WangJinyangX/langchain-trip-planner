"""RAG 服务测试: 维度自愈 + 任意城市动态增强

用 mock 避免真实高德/嵌入网络调用, 并隔离临时 Chroma 目录。
"""
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document
from rag_fixtures import FakeEmbedding, fake_visibility, published_document, _published


@pytest.mark.parametrize("already_degraded", [False, True])
def test_dimension_probe_timeout_does_not_latch_outage(rag, already_degraded):
    rag._knowledge_store.add_documents([Document(page_content="北京攻略")])
    rag._degraded = already_degraded
    with patch.object(rag._embedding, "embed_query", side_effect=TimeoutError):
        rag._ensure_collections_consistent()
    assert rag._degraded is already_degraded
    assert rag._knowledge_store._collection.count() == 1
    if not already_degraded:
        assert rag.enabled
        recovered = rag._knowledge_store.similarity_search_by_vector(
            rag._embedding.embed_query("北京"), k=1,
        )
        assert [doc.page_content for doc in recovered] == ["北京攻略"]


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

    assert rag.add_history_plan(49, 7, request, plan, record_version=1) is False
    assert "history_index_failed record_id=49 user_id=7" in caplog.text
    assert "error_type=TimeoutError" in caplog.text


def test_ensure_collections_consistent_same_dim(rag):
    """维度一致时不应重建集合"""
    # 预写一条 3072 维数据
    from langchain_core.documents import Document
    rag._knowledge_store.add_documents([
        Document(page_content="北京故宫", metadata={"city": "北京", "source": "beijing.md"})
    ])
    with patch.object(rag, "_embedding") as emb:
        emb.embed_query.return_value = [0.1] * 3072
        rag._ensure_collections_consistent()
    # 数据仍在 (未被清空)
    assert rag._knowledge_store._collection.count() == 1


def test_ensure_collections_consistent_dim_mismatch_preserves_data(rag, tmp_path):
    """维度不一致时应清空重建"""
    from langchain_chroma import Chroma
    from app.services.chroma_boundary import embedded_settings
    from langchain_core.documents import Document

    # 用 1024 维的独立 store 预写一条旧数据 (模拟旧嵌入模型写入)
    old_store = Chroma(
        collection_name="trip_knowledge",
        embedding_function=FakeEmbedding(dim=1024),
        persist_directory=str(tmp_path / "chroma"),
        client_settings=embedded_settings(tmp_path / "chroma"),
    )
    old_store.add_documents([
        Document(page_content="旧维度数据", metadata={"city": "北京", "source": "old.md"})
    ])
    assert old_store._collection.count() == 1

    # 当前嵌入是 3072 维 → 触发维度校验 → 应清空重建
    rag._ensure_collections_consistent()

    # 用 3072 维重连, 旧数据应不存在
    fresh = Chroma(
        collection_name="trip_knowledge",
        embedding_function=FakeEmbedding(dim=3072),
        persist_directory=str(tmp_path / "chroma"),
        client_settings=embedded_settings(tmp_path / "chroma"),
    )
    assert fresh._collection.count() == 1
    assert rag.enabled is False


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
    src = rag._knowledge_store.get(where={"source": "gaode:成都"})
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
    indexed = rag._knowledge_store.get(where={"city": "南京"})
    assert len(indexed["ids"]) == 1
    assert "09:00-17:00" in indexed["documents"][0]
    assert "出行日期和临时调整仍需核实" in indexed["documents"][0]
    evidence = rag.retrieve_research_evidence("公园", "南京", local_only=True)
    assert evidence and evidence[0]["source"] == "gaode:南京"


def test_rebuild_markdown_preserves_reviewed_multimodal_knowledge(rag, monkeypatch):
    """管理员已发布的资料与静态 Markdown 共用 collection 时不能被重建误删。"""
    rag._knowledge_store.add_documents([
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
    multimodal = rag._knowledge_store.get(where={"document_id": 9})
    assert multimodal["documents"] == ["审核通过的图片事实"]
    static = rag._knowledge_store.get(where={"source_type": "markdown"})
    assert static["documents"] == ["新静态资料"]


def test_multimodal_knowledge_keeps_declared_source_tier(rag):
    """管理员选择的来源等级必须跟随 chunk 写入，供检索结果追溯。"""
    assert rag.replace_public_knowledge_document(
        document_id=12,
        city="北京",
        title="故宫官方参观须知",
        page_texts=["## 故宫\n- 请提前预约"],
        source_tier="official",
    ) is True

    stored = rag._knowledge_store.get(where={"document_id": 12})
    assert stored["metadatas"][0]["source_tier"] == "official"


def test_retrieve_embeds_shared_query_once(rag):
    """城市知识与个人历史检索应复用同一条查询向量。"""
    embedding = MagicMock()
    embedding.embed_query.return_value = [0.1] * 3072
    rag._embedding = embedding
    rag._knowledge_store = MagicMock()
    rag._history_store = MagicMock()
    rag._knowledge_store.similarity_search_by_vector.return_value = [
        Document(page_content="故宫信息", metadata={"city": "北京", "source": "beijing.md"})
    ]
    rag._history_store.similarity_search_by_vector.return_value = [
        Document(page_content="我的历史", metadata={})
    ]

    results = rag.retrieve("北京 两天旅行", city="北京", user_id=7)

    embedding.embed_query.assert_called_once_with("北京 两天旅行")
    assert rag._knowledge_store.similarity_search_by_vector.call_count == 1
    assert rag._history_store.similarity_search_by_vector.call_count == 1
    assert len(results) == 2


def test_hybrid_retrieval_uses_keywords_to_rescue_exact_local_fact(rag):
    """专名/营业规则即使向量排序不理想，也应能被关键词通道召回。"""
    rag._knowledge_store.add_documents([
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

    rag._knowledge_store.add_documents([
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

    rag._knowledge_store.add_documents([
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
    """研究入口只查询公共 collection，不读取个人历史向量。"""
    embedding = MagicMock()
    embedding.embed_query.return_value = [0.1] * 3072
    rag._embedding = embedding
    rag.ensure_city_index = MagicMock(return_value=True)
    rag._knowledge_store = MagicMock()
    rag._history_store = MagicMock()
    rag._knowledge_store.similarity_search_by_vector.return_value = [
        Document(page_content="故宫需提前预约", metadata={
            "source": "故宫参观须知.pdf", "page": 2, "source_type": "multimodal", "source_tier": "official", "document_id": 10,
        })
    ]

    published_document(10, "故宫需提前预约")
    evidence = rag.retrieve_research_evidence("预约要求", "北京")

    embedding.embed_query.assert_called_once_with("北京 预约要求")
    rag._history_store.similarity_search_by_vector.assert_not_called()
    assert evidence == [{
        "content": "故宫需提前预约", "source": "故宫参观须知.pdf", "page": 2,
        "source_type": "multimodal", "source_tier": "official", "chunk_id": "",
    }]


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


def test_delete_history_plan_removes_only_targeted_vector(rag, caplog):
    """删除历史记录必须调用用户和记录号组成的稳定向量 ID。"""
    store = MagicMock()
    rag._history_store = store
    caplog.set_level("INFO")

    assert rag.delete_history_plan(record_id=42, user_id=7) is True

    store.delete.assert_called_once_with(ids=["history-7-42"])
    assert "history_index_deleted record_id=42 user_id=7" in caplog.text


def test_delete_history_plan_returns_false_when_vector_store_fails(rag):
    rag._history_store = MagicMock()
    rag._history_store.delete.side_effect = RuntimeError("collection unavailable")

    assert rag.delete_history_plan(record_id=42, user_id=7) is False


def test_batch_attraction_details_embeds_once(rag):
    """多个景点详情应批量嵌入，而非每个景点单独请求外部服务。"""
    embedding = MagicMock()
    embedding.embed_documents.return_value = [[0.1] * 3072, [0.2] * 3072]
    rag._embedding = embedding
    rag._knowledge_store = MagicMock()
    rag._knowledge_store.similarity_search_by_vector.return_value = [
        Document(page_content="### 故宫\n- 门票: 60元\n- 开放时间: 08:30", metadata={})
    ]

    details = rag.get_attraction_rag_texts(["故宫", "天坛", "故宫"], "北京")

    embedding.embed_documents.assert_called_once_with([
        "北京 故宫 门票 开放时间 交通 避坑 打卡",
        "北京 天坛 门票 开放时间 交通 避坑 打卡",
    ])
    assert rag._knowledge_store.similarity_search_by_vector.call_count == 2
    assert details["故宫"] == "### 故宫\n- 门票: 60元\n- 开放时间: 08:30"
    assert "天坛" not in details


def test_entity_gate_continues_after_wrong_first_candidate(rag):
    rag._embedding = MagicMock()
    rag._embedding.embed_documents.return_value = [[.1]]
    rag._knowledge_store = MagicMock()
    rag._knowledge_store.similarity_search_by_vector.return_value = [
        Document(page_content="### 天坛\n天坛开放时间08:00",metadata={"city":"北京","entity_name":"天坛"}),
        Document(page_content="### 故宫\n故宫需预约",metadata={"city":"北京","entity_name":"故宫"}),
    ]
    details=rag.get_attraction_rag_texts(["故宫"],"北京")
    assert "故宫需预约" in details["故宫"]
    assert "天坛" not in details["故宫"]


def test_lexical_statistics_reused_and_invalidated_on_mutation(rag):
    rag._knowledge_store = MagicMock()
    rag._knowledge_store.get.return_value={"documents":["故宫预约"],"metadatas":[{"city":"北京"}]}
    assert rag._lexical_public_search("故宫","北京",2)
    assert rag._lexical_public_search("预约","北京",2)
    assert rag._knowledge_store.get.call_count==1
    rag._mutation_version=getattr(rag,"_mutation_version",0)+1
    rag._knowledge_store.get.return_value={"documents":["天坛参观"],"metadatas":[{"city":"北京"}]}
    assert not rag._lexical_public_search("故宫","北京",2)
    assert rag._knowledge_store.get.call_count==2


def test_readiness_reconnects_a_stale_chroma_collection_handle(rag, monkeypatch):
    stale = MagicMock()
    stale._collection.count.side_effect = RuntimeError("collection does not exist")
    fresh = MagicMock()
    fresh._collection.count.return_value = 0
    rag._knowledge_store = stale
    monkeypatch.setattr(rag, "_new_store", lambda _name: fresh)

    assert rag.is_ready() is True
    assert rag._knowledge_store is fresh
