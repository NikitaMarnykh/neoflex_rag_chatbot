"""Проверки метрик и поисковых сценариев, без запуска Chroma."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from evaluate.run import EVALUATION_DIR, build_requests, evaluate, retrieve
from evaluate.metrics import calculate_metrics, summarize_metrics


@pytest.mark.parametrize(
    ("hits", "k", "expected"),
    [
        (["x", "a", "b"], 3, (1, 0.5, 2 / 3, 1.0)),
        (["x", "a", "b"], 2, (1, 0.5, 0.5, 0.5)),
        (["a"], 10, (1, 1.0, 1.0, 0.5)),
        (["x", "a"], 1, (0, 0.0, 0.0, 0.0)),
        ([], 10, (0, 0.0, 0.0, 0.0)),
    ],
)
def test_calculate_metrics(hits: list[str], k: int, expected: tuple) -> None:
    result = calculate_metrics(hits, {"positive": ["a", "b"], "target": ["a", "b"]}, k)
    assert tuple(result[key] for key in ("hit", "rr", "precision", "recall")) == expected


def test_recall_averages_only_fully_labeled_lists() -> None:
    incomplete = calculate_metrics(["a"], {"positive": ["a"], "target": []}, 10)
    missed = calculate_metrics(["a"], {"positive": ["b"], "target": ["b"]}, 10)
    assert incomplete["recall"] is None
    assert summarize_metrics([incomplete, missed])["list_recall"] == 0.0


def test_requires_positive_cutoff() -> None:
    with pytest.raises(ValueError, match="больше нуля"):
        calculate_metrics([], {"positive": [], "target": []}, 0)


def test_filtered_search_falls_back_to_unfiltered_search() -> None:
    document = SimpleNamespace(metadata={"node_id": "record"})
    calls = []

    async def search(query: str, k: int, doc_types: list[str] | None = None) -> list:
        calls.append((query, k, doc_types))
        return [] if doc_types else [document]

    reader = SimpleNamespace(asimilarity_search=search)
    requests = [dict(id="T01", mode="filter", query="Вопрос", types=["news"])]
    result = asyncio.run(retrieve(reader, requests))
    assert result == [dict(requests[0], fallback=True, hits=["record"])]
    assert calls == [("Вопрос", 10, ["news"]), ("Вопрос", 10, None)]


def test_unknown_hits_are_not_treated_as_irrelevant() -> None:
    questions = [dict(id="T01", topic=1)]
    request = dict(id="T01", mode="all", query="Вопрос", types=[])
    with pytest.raises(ValueError, match="разметить"):
        evaluate(questions, [request], {"1": {"positive": [], "negative": [], "target": []}},
                 [dict(request, hits=["unknown"])])


def test_reference_experiment() -> None:
    questions = json.loads((EVALUATION_DIR / "data" / "queries.json").read_bytes())
    qrels = json.loads((EVALUATION_DIR / "data" / "qrels.json").read_bytes())
    reference = json.loads((EVALUATION_DIR / "results" / "ranking.json").read_bytes())
    requests = build_requests(questions)
    rows, summary = evaluate(questions, requests, qrels["topics"], reference["runs"])
    assert len(questions) == 30
    assert len(requests) == 67
    assert sum(len(run["hits"]) for run in reference["runs"]) == 662
    assert len(rows) == 268
    totals = {row["mode"]: row for row in summary if row["group"] == "total" and row["k"] == 10}
    assert [totals[mode]["hits"] for mode in ("all", "filter")] == [25, 28]
    assert [totals[mode]["mrr"] for mode in ("all", "filter")] == pytest.approx([0.6902777778, 0.8551851852], abs=0.001)
