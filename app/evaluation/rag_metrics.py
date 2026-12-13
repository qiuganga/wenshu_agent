from __future__ import annotations

from math import log2

from app.evaluation.metrics import MetricResult


def evaluate_retrieval(retrieved: list[str], expected: list[str]) -> list[MetricResult]:
    actual = {item for item in retrieved if item}
    expected_set = {item for item in expected if item}
    recall = len(actual & expected_set) / len(expected_set) if expected_set else 1.0
    precision = len(actual & expected_set) / len(actual) if actual else (1.0 if not expected_set else 0.0)
    relevance = (recall + precision) / 2
    scores = [
        MetricResult("retrieval_recall", recall),
        MetricResult("retrieval_precision", precision),
        MetricResult("context_relevance", relevance),
    ]
    if expected_set:
        top = list(dict.fromkeys(item for item in retrieved if item))[:5]
        hits = [rank for rank, item in enumerate(top, 1) if item in expected_set]
        dcg = sum(1 / log2(rank + 1) for rank in hits)
        ideal = sum(1 / log2(rank + 1) for rank in range(1, min(5, len(expected_set)) + 1))
        scores.extend(
            [
                MetricResult("retrieval_recall_at_5", len(hits) / len(expected_set)),
                MetricResult("retrieval_mrr_at_5", 1 / hits[0] if hits else 0.0),
                MetricResult("retrieval_ndcg_at_5", dcg / ideal),
            ]
        )
    return scores
