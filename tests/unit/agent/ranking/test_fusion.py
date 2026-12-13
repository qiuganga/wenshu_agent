import pytest

from app.agent.ranking.fusion import RecallFusion, blend_scores
from app.evaluation.rag_metrics import evaluate_retrieval
from app.evaluation.sql_metrics import SQLEvaluationInput, evaluate_sql


def test_one_vote_per_table_per_keyword_and_peak_preserved():
    fusion = RecallFusion()
    fusion.add([("wide", 0.95), ("wide", 0.9), ("sales", 0.89)])
    fusion.add([("sales", 0.88)])
    assert fusion.peaks == {"wide": 0.95, "sales": 0.89}
    assert fusion.consensus() == pytest.approx({"wide": 0.5, "sales": 0.875})
    assert blend_scores(fusion.peaks, fusion.consensus(), 0) == fusion.peaks
    blended = blend_scores(fusion.peaks, fusion.consensus(), 0.2)
    assert blended["sales"] > blended["wide"]


def test_empty_failed_and_unscored_lists_do_not_change_single_query_scores():
    fusion = RecallFusion()
    fusion.add([])
    fusion.add([("a", 0.4)])
    fusion.add([("x", float("nan")), ("y", 0.0)])
    assert fusion.consensus() == {}
    assert blend_scores(fusion.peaks, fusion.consensus(), 1) == {"a": 0.4, "x": 0, "y": 0}


def test_rank_metrics_use_first_distinct_hits_and_cut_off_at_five():
    ranked = ["x", "a", "a", "y", "z", "w", "b"]
    scores = {m.name: m.score for m in evaluate_retrieval(ranked, ["a", "b"])}
    assert scores["retrieval_recall"] == 1
    assert scores["retrieval_recall_at_5"] == 0.5
    assert scores["retrieval_mrr_at_5"] == 0.5
    assert scores["retrieval_ndcg_at_5"] == pytest.approx(0.3868528)
    assert not any(m.name.endswith("_at_5") for m in evaluate_retrieval([], []))


@pytest.mark.parametrize("match", [None, True, False])
def test_unmeasured_result_match_is_not_counted_as_success(match):
    scores = {m.name: m.score for m in evaluate_sql(SQLEvaluationInput(result_match=match))}
    if match is None:
        assert "result_match" not in scores
    else:
        assert scores["result_match"] == float(match)
