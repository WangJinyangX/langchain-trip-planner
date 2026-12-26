import json
from unittest.mock import Mock

import pytest
from langchain_core.documents import Document
from app.storage.contracts import IndexFamily

from app.evals.rag_benchmark import (
    DEFAULT_CASES,
    RetrievalResult,
    _live_rankings,
    _offline_rankings,
    compare_reports,
    evaluate,
    load_dataset,
    markdown_report,
    summarize_latencies,
)


def test_rag_benchmark_calculates_ranked_metrics():
    cases = [{
        "id": "case-1", "query": "故宫", "city": "北京",
        "relevant_chunk_ids": ["beijing.md:0", "beijing.md:2"],
        "expected_facts": ["故宫"],
    }]
    rankings = {"case-1": [
        RetrievalResult("other.md:0", "无关内容", "other.md"),
        RetrievalResult("beijing.md:2", "故宫开放时间", "beijing.md"),
        RetrievalResult("beijing.md:0", "故宫门票", "beijing.md"),
    ]}

    report = evaluate(cases, rankings, k_values=(3,))

    assert report["metrics"]["recall_at_3"] == 1.0
    assert report["metrics"]["precision_at_3"] == 2 / 3
    assert report["metrics"]["mrr_at_3"] == 0.5
    assert report["metrics"]["fact_coverage"] == 1.0
    assert report["category_metrics"]["other"]["cases"] == 1
    assert report["category_metrics"]["other"]["recall_at_3"] == 1.0


def test_dataset_loader_requires_unique_complete_cases(tmp_path):
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps({
        "dataset_id": "test-v1",
        "schema_version": "1",
        "cases": [{
            "id": "same", "query": "故宫", "city": "北京", "relevant_chunk_ids": ["beijing.md:1"],
        }, {
            "id": "same", "query": "长城", "city": "北京", "relevant_chunk_ids": ["beijing.md:2"],
        }],
    }), encoding="utf-8")

    with pytest.raises(ValueError, match="重复"):
        load_dataset(dataset)


def test_latency_summary_and_markdown_report_expose_sample_count():
    summary = summarize_latencies([0.1, 0.2, 0.3, 0.4])
    assert summary["samples"] == 4
    assert summary["p50_seconds"] == 0.25
    assert summary["p95_seconds"] == pytest.approx(0.385)

    report = {
        "mode": "live",
        "cases": 20,
        "metrics": {"recall_at_3": 0.8},
        "timings": {"query_embedding": summary},
        "dataset_snapshot": {"dataset_id": "travel-rag-static-v1", "cases_sha256": "abc"},
    }
    rendered = markdown_report(report)
    assert "案例数：20" in rendered
    assert "n=4" in rendered
    assert "最终 LLM 答案正确率" in rendered


def test_report_comparison_rejects_different_snapshots():
    baseline = {"dataset_snapshot": {"cases_sha256": "old"}, "metrics": {"recall_at_3": 0.5}}
    current = {"dataset_snapshot": {"cases_sha256": "new"}, "metrics": {"recall_at_3": 0.8}}

    with pytest.raises(ValueError, match="不一致"):
        compare_reports(baseline, current)

def test_offline_cases_use_current_knowledge_sections():
    cases, _ = load_dataset(DEFAULT_CASES)
    results = _offline_rankings(cases)
    for case in cases:
        passages = "\n".join(hit.text for hit in results[case["id"]])
        for fact in case["expected_facts"]:
            assert fact in passages, case["id"]


def test_offline_rejects_stale_annotation():
    cases, _ = load_dataset(DEFAULT_CASES)
    stale = dict(cases[0], expected_facts=["此标注已过时"])
    with pytest.raises(ValueError, match=stale["id"]):
        _offline_rankings([stale])


@pytest.mark.parametrize("stale", [False, True])
def test_live_rejects_empty_or_stale_index_before_external_calls(rag, monkeypatch, stale):
    from app.services import rag_service
    from app.agent_api import rebuild
    monkeypatch.setattr("app.evals.rag_benchmark.KNOWLEDGE_DIR", rag_service.KNOWLEDGE_DIR)
    rag_service.KNOWLEDGE_DIR.mkdir()
    (rag_service.KNOWLEDGE_DIR / "beijing.md").write_text("新资料", encoding="utf-8")
    cases = [{"id": "museum", "city": "北京", "query": "故宫", "relevant_chunk_ids": ["beijing.md:0"]}]
    monkeypatch.setattr(rag_service, "get_rag_service", lambda: rag)
    if stale:
        rag.repository.seed(IndexFamily.KNOWLEDGE,[Document(page_content="旧资料",metadata={
            "city":"北京","source_type":"markdown","source":"beijing.md","chunk_id":"beijing.md:0"})])
    monkeypatch.setattr(rebuild, "post", Mock(side_effect=AssertionError("禁止读取业务快照")))
    monkeypatch.setattr(rag._embedding, "embed_query", Mock(side_effect=AssertionError("禁止查询嵌入")))
    with pytest.raises(RuntimeError, match="静态知识"):
        _live_rankings(cases, 3)
    rebuild.post.assert_not_called()
    rag._embedding.embed_query.assert_not_called()

def test_live_search_is_limited_to_the_verified_static_corpus(rag, monkeypatch):
    from app.services import rag_service

    rag_service.KNOWLEDGE_DIR.mkdir()
    (rag_service.KNOWLEDGE_DIR / "beijing.md").write_text("故宫预约", encoding="utf-8")
    (rag_service.KNOWLEDGE_DIR / "shanghai.md").write_text("上海资料", encoding="utf-8")
    monkeypatch.setattr("app.evals.rag_benchmark.KNOWLEDGE_DIR", rag_service.KNOWLEDGE_DIR)
    rag.repository.seed(IndexFamily.KNOWLEDGE,rag._load_knowledge_documents())
    rag.repository.seed(IndexFamily.KNOWLEDGE,[Document(page_content="动态资料",metadata={"city":"北京","source_type":"multimodal"})])
    monkeypatch.setattr(rag_service, "get_rag_service", lambda: rag)
    case = {"id": "museum", "city": "北京", "query": "故宫", "relevant_chunk_ids": ["beijing.md:0"]}
    rankings, timings = _live_rankings([case], 3)
    assert rankings["museum"] == [RetrievalResult("beijing.md:0", "故宫预约", "beijing.md")]
    assert timings["knowledge_vector_search"]["samples"] == 1

def test_cli_does_not_report_metrics_beyond_requested_depth(tmp_path, monkeypatch):
    from app.evals.rag_benchmark import main

    output = tmp_path / "results.json"
    monkeypatch.setattr("sys.argv", ["rag_benchmark", "--top-k", "2", "--output", str(output)])
    assert main() == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["category_metric_k"] == 2
    assert set(report["details"][0]) == {"2"}
