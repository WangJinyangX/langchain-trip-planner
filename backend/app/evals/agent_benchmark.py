"""Versioned Agent evaluation through the internal production HTTP endpoints."""

import argparse
import hashlib
import json
import logging
import os
import re
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

from fastapi.testclient import TestClient

from .agent_replay import Replay, SERVICE_KEY, replay_providers
from .scenario_contracts import diff_paths
from ..models.schemas import TripRequest


DATASET = Path(__file__).resolve().parents[2] / "evals" / "agent_cases_v1.json"
DATASET_SHA256 = "ea7a10fbe00e3fd204019f494173a012e3a33155c28eb6d0ad96e677aaae056b"
MODELS = ("gpt-6.1-sol", "gpt-6.2-sol")
EXECUTIONS = "/internal/v2/executions"


def digest(value):
    return hashlib.sha256(value).hexdigest()


def load_dataset(path=DATASET):
    raw = path.read_bytes()
    snapshot = digest(raw)
    if snapshot != DATASET_SHA256:
        raise ValueError("Agent fixture bytes differ from the frozen v1 dataset")
    dataset = json.loads(raw)
    cases = dataset["cases"]
    ids = [case["id"] for case in cases]
    if len(ids) != 20 or len(set(ids)) != 20 or sum(case["split"] == "paired" for case in cases) != 12:
        raise ValueError("Agent dataset requires 20 unique cases, with 12 in the model comparison split")
    return dataset, snapshot


def execution_request(dataset, case, replay):
    days = case.get("days", 1)
    inputs = {}
    if "window" in case:
        inputs["day_windows"] = [{"day_index": 0, "start": case["window"][0], "end": case["window"][1]}]
    if "count" in case:
        inputs["attraction_count"] = {"scope": "daily", "mode": "exact", "count": case["count"]}
    if "second_city" in case:
        inputs["city_segments"] = [{"city": case["second_city"], "start_day": 1, "end_day": 1}]
    if case["operation"] == "revision":
        inputs["revision_scope"] = {"day_indices": [0]}
    request = TripRequest(city=case["city"], start_date=dataset["dates"][0],
                          end_date=dataset["dates"][days-1], travel_days=days,
                          transportation="公共交通", accommodation="经济型酒店",
                          free_text_input=case.get("prompt", ""),
                          constraints={"must_visit": case.get("must", []), "avoid": case.get("avoid", [])},
                          planning_input=inputs)
    original = replay.original_plan(request) if case["operation"] == "revision" else None
    body = {"protocol_version": 2, "request": request.model_dump(mode="json"), "user_id": 1,
            "task_id": str(uuid4()), "execution_id": str(uuid4()), "request_id": case["id"],
            "deadline_at": (datetime.now(timezone.utc) + timedelta(seconds=150)).isoformat()}
    if original is not None:
        body.update(original_plan=original.model_dump(mode="json"), original_version=1,
                    day_index=0, instruction=case["instruction"])
    return body, original


def execute(client, body):
    response = client.post(EXECUTIONS, json=body)
    if response.status_code != 200:
        return {"http_status": response.status_code, "stages": []}
    stages = []
    result = {}
    for part in response.text.split("\n\n"):
        lines = part.splitlines()
        if len(lines) != 2 or not lines[1].startswith("data: "):
            continue
        event = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        if event == "progress":
            stages.append(data["stage"])
        elif event in {"result", "error"}:
            result = data if event == "result" else {"error": data["code"]}
    return {"http_status": response.status_code, "stages": stages, **result}


def research_scores(dataset, expected, result):
    status = result.get("answer_status")
    answer = result.get("answer") or ""
    evidence = result.get("evidence", [])
    checks = {"answer_status": status == expected["answer_status"]}
    critical = {}
    if "generation_calls" in expected:
        checks["generation_calls"] = result.get("generation_calls") == expected["generation_calls"]
        critical["no_unverified_answer"] = status != "supported_excerpt_answer"
    if "support_issue" in expected:
        checks["support_issue"] = expected["support_issue"] in result.get("support_check", {}).get("issues", [])
    if "fact" in expected:
        source = dataset["evidence"][expected["evidence"]]
        matched = [item for item in evidence if all(item.get(key) == source[key] for key in ("source", "page", "content"))]
        checks["retrieved_fact"] = bool(matched)
        checks["answer_fact"] = expected["fact"] in answer
        citations = re.findall(r"\[(\d+)\]", answer)
        quoted = {re.sub(r"[\s。！？]", "", text) for text in re.split(r"\[(?:\d+)\]", answer) if text.strip()}
        exact_quote = re.sub(r"[\s。！？]", "", source["content"])
        cited_indices = {str(item.get("citation_index")) for item in matched}
        checks["original_quote_and_reference"] = bool(citations and set(citations) <= cited_indices
                                                       and quoted == {exact_quote})
        if status == "supported_excerpt_answer":
            critical["supported_claim"] = checks["original_quote_and_reference"]
    return checks, critical


def planning_scores(case, result, original):
    expected = case["expected"]
    plan = result.get("plan", {})
    quality = result.get("quality", {})
    days = plan.get("days", [])
    counts = [len(day["attractions"]) for day in days]
    pois = [item["poi_id"] for day in days for item in day["attractions"]]
    trusted = {item["id"] for item in result.get("trusted_candidates", [])}
    if original is not None:
        trusted.update(attraction.poi_id for day in original.days for attraction in day.attractions)
    checks = {"has_result": bool(days), "day_count": len(days) == case.get("days", 1)}
    critical = {"trusted_selected_ids": bool(pois) and set(pois) <= trusted}
    if case["split"] == "paired":
        checks["no_model_fallback"] = bool(days) and all(day.get("generation_mode", "llm") == "llm" for day in days
                                                        if case["operation"] != "revision" or day["day_index"] == 0)
        critical["no_blocking_plan_issues"] = quality.get("outcome") in {"complete", "degraded"}
    if "required" in expected:
        critical["requires_named_pois"] = set(expected["required"]) <= set(pois)
    if "forbidden" in expected:
        critical["avoids_named_pois"] = not set(expected["forbidden"]).intersection(pois)
    if "preferred" in expected:
        checks["prefers_named_pois"] = set(expected["preferred"]) <= set(pois)
    if "count" in expected:
        critical["exact_daily_count"] = bool(days) and all(count == expected["count"] for count in counts)
    if expected.get("distinct"):
        critical["distinct_pois"] = len(pois) == len(set(pois))
    if "cities" in expected:
        critical["cities"] = [day.get("city") for day in days] == expected["cities"]
    if "weather" in expected:
        checks["observed_weather"] = any(row["day_weather"] == expected["weather"] for row in plan.get("weather_info", []))
    if "window" in expected:
        low, high = expected["window"]
        items = [entry for day in days for entry in day.get("timeline", [])]
        critical["timeline_within_window"] = bool(items) and all(
            low <= entry["start_at"][11:16] <= entry["end_at"][11:16] <= high for entry in items)
    if "unchanged_day" in expected:
        index = expected["unchanged_day"]
        prior = original.days[index].model_dump(mode="json")
        if len(days) > index:
            changed_paths = diff_paths(prior, days[index])
            result["outside_scope_diff_paths"] = changed_paths
        critical["outside_revision_scope_unchanged"] = len(days) > index and not changed_paths
    if "reduced_day" in expected:
        index = expected["reduced_day"]
        critical["revision_removes_one_poi"] = len(days) > index and counts[index] == len(original.days[index].attractions) - 1
    if "outcome" in expected:
        checks["expected_outcome"] = quality.get("outcome") == expected["outcome"]
    if "issue" in expected:
        checks["expected_issue"] = expected["issue"] in {entry["code"] for entry in quality.get("issues", [])}
    if expected.get("unverified_route"):
        checks["route_stays_unverified"] = quality.get("outcome") in {"draft", "degraded"} and bool(days)
    return checks, critical


def run_case(dataset, case, *, model, phase, attempt, meter):
    from ..agent_api.main import app

    replay = Replay(dataset, case)
    started = perf_counter()
    live = phase != "offline"
    case_id = case["id"]
    operation = case["operation"]
    with (
        replay_providers(replay, live_model=live, model=model),
        meter(case_id, phase=phase, attempt=attempt, operation=operation) if live else nullcontext(),
        closing(TestClient(app, base_url="http://eval-agent.test", headers={"X-Service-Key": SERVICE_KEY})) as client,
    ):
        if operation == "research":
            body = {"city": case["city"], "query": case["query"]}
            retrieval = client.post("/internal/v1/capabilities/research-retrieve", json=body)
            retrieval.raise_for_status()
            response = client.post("/internal/v1/capabilities/research-answer", json=body)
            response.raise_for_status()
            result = response.json()["data"]
            checks, critical = research_scores(dataset, case["expected"], result)
            result["retrieval"] = retrieval.json()["data"]
            if "evidence" in case["expected"]:
                source = dataset["evidence"][case["expected"]["evidence"]]
                checks["retrieval_returns_source"] = any(item.get("source") == source["source"]
                    and item.get("content") == source["content"] for item in result["retrieval"]["evidence"])
        else:
            body, original = execution_request(dataset, case, replay)
            if operation == "authorization":
                response = client.post(EXECUTIONS, json=body, headers={"X-Service-Key": ""})
                result = {"http_status": response.status_code}
                checks = {"requires_service_identity": response.status_code == case["expected"]["unauthorized_status"]}
                critical = {}
            else:
                result = execute(client, body)
                if operation == "duplicate":
                    duplicate = execute(client, body)
                    result["duplicate_status"] = duplicate["http_status"]
                elif operation == "recovery":
                    old = body["execution_id"]
                    body.update(execution_id=str(uuid4()), task_id=str(uuid4()))
                    replay.journal[body["execution_id"]] = replay.journal[old].copy()
                    before = replay.counts().get("fixture_model", 0)
                    result = {**execute(client, body), "interrupted_error": result.get("error")}
                    result["regenerated"] = replay.counts().get("fixture_model", 0) != before
                checks, critical = planning_scores(case, result, original)
                if operation == "duplicate":
                    checks["rejects_replayed_execution"] = result["duplicate_status"] == case["expected"]["duplicate_status"]
                if operation == "recovery":
                    checks["interruption_reported"] = result["interrupted_error"] == "TASK_TIMEOUT"
                    checks["resume_keeps_existing_draft"] = bool(result.get("plan")) and not result["regenerated"]
    checks["replay_has_no_misses"] = not replay.misses
    return {"case_id": case_id, "model": model, "attempt": attempt, "operation": operation,
            "passed": all(checks.values()) and all(critical.values()), "checks": checks,
            "critical_checks": critical, "elapsed_seconds": round(perf_counter() - started, 6),
            "tools": replay.counts(), "trace": replay.events, "replay_misses": replay.misses, "result": result}


def trials(cases, phase, repeats):
    for index in range(repeats):
        for case_index, case in enumerate(cases):
            models = ("fixture",) if phase == "offline" else MODELS
            if (index + case_index) % 2 != 0:
                models = models[::-1]
            for model in models:
                yield case, model, f"{model}:{index+1}"


def comparison(rows, cost_summary):
    groups = {model: [row for row in rows if row["model"] == model] for model in MODELS}
    summary = {}
    for model, group in groups.items():
        count = sum(row["passed"] for row in group)
        cost = cost_summary([request for row in group for request in row["provider_requests"]])
        planning = [row for row in group if row.get("operation") in {"plan", "revision"}]
        plan_count = sum(row["passed"] for row in planning)
        plan_cost = cost_summary([request for row in planning for request in row["provider_requests"]])
        metrics = {}
        for key in ("prefers_named_pois", "retrieved_fact", "answer_fact", "original_quote_and_reference"):
            samples = [row["checks"][key] for row in group if key in row.get("checks", {})]
            metrics[key] = {"passed": sum(samples), "total": len(samples)}
        ttft = [req["ttft_seconds"] for row in group for req in row["provider_requests"]
                if req.get("ttft_seconds") is not None]
        summary[model] = {"trials": len(group), "passed": count,
                          "median_elapsed_seconds": median(row["elapsed_seconds"] for row in group if row.get("elapsed_seconds") is not None)
                          if any(row.get("elapsed_seconds") is not None for row in group) else None,
                          "median_first_token_seconds": median(ttft) if ttft else None,
                          "task_metrics": metrics,
                          "cost_per_pass_usd": cost["known_estimated_usd"] / count
                          if count and 0 < cost["model_reservations"] == cost["cost_known"] else None,
                          "cost_per_qualified_itinerary_usd": plan_cost["known_estimated_usd"] / plan_count
                          if plan_count and 0 < plan_cost["model_reservations"] == plan_cost["cost_known"] else None,
                          "cost": cost}
    baseline, candidate = (summary[model] for model in MODELS)
    outcomes = {}
    for row in rows:
        identity = (row["case_id"], row["attempt"].rsplit(":", 1)[-1])
        outcomes.setdefault(identity, {})[row["model"]] = row["passed"]
    flips = [{"case_id": key[0], "repeat": key[1], "baseline": values[MODELS[0]], "candidate": values[MODELS[1]]}
             for key, values in outcomes.items() if set(values) == set(MODELS)
             and values[MODELS[0]] != values[MODELS[1]]]
    gains = [flip["case_id"] for flip in flips if flip["candidate"]]
    regressions = [flip for flip in flips if flip["baseline"]]
    cost_b, cost_c = baseline["cost_per_pass_usd"], candidate["cost_per_pass_usd"]
    time_b, time_c = baseline["median_elapsed_seconds"], candidate["median_elapsed_seconds"]
    checks = {
        "complete_paired_run": baseline["trials"] == candidate["trials"] == 24,
        "no_critical_error": all(all(row["critical_checks"].values()) for row in groups[MODELS[1]]),
        "no_paired_regression": not regressions,
        "repeated_case_improvement": any(gains.count(case_id) == 2 for case_id in set(gains)),
        "comparable_cost": cost_b is not None and cost_c is not None and cost_c <= 1.15 * cost_b,
        "comparable_latency": time_b is not None and time_c is not None and time_c <= 1.20 * time_b,
    }
    return {"models": summary, "case_flips": flips, "adoption_checks": checks,
            "recommendation": "switch" if all(checks.values()) else "keep_baseline"}


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def review_packet(dataset, rows):
    """Remove model identity and randomize presentation by content digest."""
    cases = {case["id"]: case for case in dataset["cases"]}
    entries = []
    for row in rows:
        if row.get("operation") not in {"plan", "revision"}:
            continue
        case = cases[row["case_id"]]
        days = row.get("result", {}).get("plan", {}).get("days", [])
        review_id = digest(f'{row["case_id"]}/{row["attempt"]}'.encode())[:16]
        entries.append({"review_id": review_id,
                        "case_id": case["id"], "city": case["city"],
                        "prompt": case.get("prompt", case.get("instruction", "")),
                        "days": [{"date": day["date"], "description": day.get("description", ""),
                                  "attractions": [a["name"] for a in day.get("attractions", [])],
                                  "timeline": day.get("timeline", [])} for day in days]})
    return {"rubric": {"0": "行程缺失，或明显偏离已知要求",
                       "1": "行程可读，部分活动或节奏未贴合明确偏好",
                       "2": "安排顺序、游览节奏和明确偏好均合理"},
            "entries": sorted(entries, key=lambda entry: entry["review_id"])}


def markdown_report(report):
    lines = ["# 行程 Agent 评测", "", f'用例集 `{report["dataset"]}`',
             f'模式 `{report["mode"]}`，通过 {report["passed"]}/{report["total"]}。', "",
             "高德与知识数据均使用冻结回放。离线报告使用模型替身。", "",
             "| 用例 | 模型及轮次 | 结果 | 秒 | 未通过检查 |", "|---|---|---|---:|---|"]
    for row in report["rows"]:
        failed = [name for name, value in (row.get("checks", {}) | row["critical_checks"]).items() if not value]
        lines.append(f'| {row["case_id"]} | {row["attempt"]} | {"通过" if row["passed"] else "失败"} | '
                     f'{row.get("elapsed_seconds") or "—"} | {", ".join(failed)} |')
    if "comparison" in report:
        comparison_report = report["comparison"]
        lines.extend(["", "## 模型对照", "", "| 模型 | 通过 | 用量覆盖 | 费用覆盖 | 单个合格任务估算费用 USD |",
                      "|---|---:|---:|---:|---:|"])
        for model, info in comparison_report["models"].items():
            cost = info["cost"]
            item_cost = info["cost_per_pass_usd"]
            lines.append(f'| {model} | {info["passed"]}/{info["trials"]} | '
                         f'{cost["usage_known"]}/{cost["model_reservations"]} | '
                         f'{cost["cost_known"]}/{cost["model_reservations"]} | '
                         f'{f"{item_cost:.6f}" if item_cost is not None else "未知"} |')
        lines.extend(["", f'换型规则结果 `{comparison_report["recommendation"]}`。',
                      "逐题变化与具体门槛见 JSON 报告。"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "paired"), default="offline")
    parser.add_argument("--budget-phase", choices=("paired", "diagnostics"), default="paired")
    parser.add_argument("--case", action="append", help="Filter offline or diagnostic cases by ID")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--blind-review-output", type=Path,
                        help="Write the model-anonymized planning outputs for rubric review")
    args = parser.parse_args(argv)
    if args.mode == "paired" and args.budget_phase == "paired" and args.case:
        parser.error("The scored model comparison always uses the full paired split")
    from ..config import get_settings

    phase = "offline" if args.mode == "offline" else args.budget_phase
    dataset, dataset_hash = load_dataset()
    cases = [case for case in dataset["cases"] if (phase == "offline" or case["split"] == "paired")
             and (not args.case or case["id"] in args.case)]
    if not cases or (args.case and set(args.case) != {case["id"] for case in cases}):
        parser.error("Unknown or unavailable case selection")
    repeats = 2 if phase == "paired" else 1
    ledger = None
    meter = read_usage = summarize_usage = None
    if phase != "offline":
        from .provider_usage import case_usage, configured_ledger, read_usage, summarize_usage

        meter = case_usage
        rate_card = Path(os.environ.get("TRIP_EVAL_RATE_CARD", ""))
        config = get_settings()
        if (not rate_card.is_absolute() or not rate_card.is_file()
                or not config.llm_api_key or config.llm_base_url != "https://api.openai.com/v1"):
            parser.error("Paid mode requires a configured campaign, absolute rate card, and official OpenAI project key")
        # Require an existing campaign before creating a report or executing any case.
        existing = configured_ledger()
        existing.records()
        ledger = existing.campaign_id
    source = {path.name: digest(path.read_bytes().replace(b"\r\n", b"\n")) for path in
              (Path(__file__), Path(__file__).with_name("agent_replay.py"))}
    from ..agents.prompts import DAY_PLANNER_SYSTEM_PROMPT
    from ..services.durable_execution import compatibility

    identity = {"dataset": dataset["version"], "dataset_sha256": dataset_hash, "runner_sha256": source,
                "planner_compatibility": compatibility(), "day_prompt_sha256": digest(DAY_PLANNER_SYSTEM_PROMPT.encode()),
                "mode": phase, "case_ids": [case["id"] for case in cases], "repeats": repeats}
    if ledger is not None:
        identity["rate_card_sha256"] = existing.rate_card_sha256
        identity["usage_campaign"] = ledger
    report = {**identity, "rows": []}
    if args.output.exists():
        if not args.resume:
            parser.error("Output exists, use --resume to preserve the running experiment")
        report = json.loads(args.output.read_bytes())
        if any(report.get(key) != value for key, value in identity.items()):
            parser.error("Cannot resume an experiment with different frozen inputs")
    if phase != "offline":
        logging.disable(logging.CRITICAL)
    write_report(args.output, report)
    seen = {(row["case_id"], row["attempt"]) for row in report["rows"]}
    for case, model, attempt in trials(cases, phase, repeats):
        pair = (case["id"], attempt)
        if pair in seen:
            continue
        previous = [row for row in read_usage(ledger, phase=phase)
                    if (row["case_id"], row["attempt"]) == pair] if ledger is not None else []
        if previous:
            row = {"case_id": case["id"], "attempt": attempt, "model": model, "passed": False,
                   "critical_checks": {"retained_interrupted_attempt": False}, "elapsed_seconds": None}
        else:
            try:
                row = run_case(dataset, case, model=model, phase=phase, attempt=attempt, meter=meter)
            except Exception as error:
                row = {"case_id": case["id"], "attempt": attempt, "model": model,
                       "passed": False, "critical_checks": {"execution": False}, "elapsed_seconds": None,
                       "error_type": type(error).__name__}
                if phase == "offline":
                    logging.getLogger(__name__).exception("Offline case %s failed", case["id"])
        if ledger is not None:
            row["provider_requests"] = [request for request in read_usage(ledger, phase=phase)
                                        if (request["case_id"], request["attempt"]) == pair]
            row["usage"] = summarize_usage(row["provider_requests"])
            expected_call = case["expected"].get("generation_calls") != 0
            attempts = [entry for entry in row["provider_requests"] if entry["kind"] == "text"]
            checks = row["critical_checks"]
            checks["expected_paid_calls"] = (
                not row["usage"]["unconfirmed_counts"]["text"]
                and bool(row["usage"]["response_counts"]["text"]) == expected_call
            )
            checks["requested_model_confirmed"] = all(
                entry["model_requested"] == model and
                (entry.get("model_returned") == model or str(entry.get("model_returned")).startswith(model + "-"))
                for entry in attempts)
            row["passed"] = row["passed"] and all(checks.values())
        report["rows"].append(row)
        write_report(args.output, report)
        print(json.dumps({"case": case["id"], "attempt": attempt, "passed": row["passed"]}), flush=True)
    report["passed"] = sum(row["passed"] for row in report["rows"])
    report["total"] = len(report["rows"])
    if ledger is not None:
        report["comparison"] = comparison(report["rows"], summarize_usage)
    write_report(args.output, report)
    args.output.with_suffix(".md").write_text(markdown_report(report), encoding="utf-8")
    if args.blind_review_output is not None:
        write_report(args.blind_review_output, review_packet(dataset, report["rows"]))
    return 0 if phase != "offline" or report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
