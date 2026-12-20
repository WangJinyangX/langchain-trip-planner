from app.evals.agent_benchmark import MODELS, comparison, load_dataset, trials
from app.evals.provider_usage import summarize_usage


def test_frozen_model_split_alternates_order_without_dropping_repeats():
    dataset, _ = load_dataset()
    paired = [case for case in dataset["cases"] if case["split"] == "paired"]
    executions = list(trials(paired, "paired", 2))
    assert len(executions) == 48
    for index, case in enumerate(paired):
        assert [model for selected, model, _ in executions if selected == case] == (
            [*MODELS, *MODELS[::-1]] if index % 2 == 0 else [*MODELS[::-1], *MODELS]
        )


def test_adoption_requires_repeatable_gain_and_complete_cost_data():
    dataset, _ = load_dataset()
    cases = [case for case in dataset["cases"] if case["split"] == "paired"]
    rows = []
    for case, model, attempt in trials(cases, "paired", 2):
        rows.append({
            "case_id": case["id"], "operation": case["operation"], "model": model, "attempt": attempt,
            "passed": case["id"] != cases[0]["id"] or model == MODELS[1],
            "critical_checks": {"service_contract": True}, "elapsed_seconds": 4,
            "provider_requests": [{"kind": "text", "estimated_usd": 0.02, "reserved_usd": 0.03,
                                   "input_tokens": 100, "output_tokens": 10}],
        })
    assert comparison(rows, summarize_usage)["recommendation"] == "switch"
    rows[-1]["provider_requests"][0]["estimated_usd"] = None
    incomplete = comparison(rows, summarize_usage)
    assert incomplete["recommendation"] == "keep_baseline"
    assert not incomplete["adoption_checks"]["comparable_cost"]
