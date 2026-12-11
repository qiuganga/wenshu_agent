import sqlite3

import pytest

from app.evaluation.dataset import EvaluationCase, EvaluationDataset
from app.evaluation.grounding import physical_tables
from app.evaluation.verified_sql import consensus, matches_reference, observe, open_snapshot
from evals.verified import Prediction, evaluate, regressions


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / "test.sqlite"
    db = sqlite3.connect(path)
    try:
        db.executescript("CREATE TABLE sales(amount INT); INSERT INTO sales VALUES (10),(10),(20);")
    finally:
        db.close()
    return path


def test_reference_preserves_duplicates_and_required_order(snapshot):
    with open_snapshot(snapshot) as db:
        ref = observe(db, "SELECT amount FROM sales ORDER BY amount DESC")
        asc = observe(db, "SELECT amount FROM sales ORDER BY amount")
        distinct = observe(db, "SELECT DISTINCT amount FROM sales ORDER BY amount DESC")
        same = observe(db, "select amount from sales order by amount desc")
        assert not matches_reference(asc, ref)
        assert not matches_reference(distinct, ref)
        assert matches_reference(same, ref)


def test_agreement_ignores_empty_results_but_reference_can_match_them(snapshot):
    with open_snapshot(snapshot) as db:
        empty = observe(db, "SELECT amount FROM sales WHERE amount < 0")
        assert matches_reference(empty, empty)
        assert consensus(empty, [empty, empty]) == {"execution_agreement": 0, "clause_consistency": 0}


def test_entropy_penalizes_same_result_from_different_clauses(snapshot):
    with open_snapshot(snapshot) as db:
        primary = observe(db, "SELECT SUM(amount) FROM sales")
        equivalent_here = observe(db, "SELECT SUM(amount) FROM sales WHERE amount > 0")
        mixed = consensus(primary, [primary, equivalent_here, None])
        consistent = consensus(primary, [primary, primary, None])
        assert mixed["execution_agreement"] == consistent["execution_agreement"] == 2 / 3
        assert mixed["clause_consistency"] == pytest.approx(0)
        assert consistent["clause_consistency"] > 0
        assert consensus(primary, [primary]) == {}


def test_read_only_execution_rejects_non_select_and_limits_rows(snapshot):
    with open_snapshot(snapshot) as db:
        assert observe(db, "DELETE FROM sales") is None
        assert observe(db, "SELECT amount FROM sales; SELECT 1") is None
        assert observe(db, "SELECT load_extension('not-a-library')") is None
        assert observe(db, "SELECT 1 FROM " + " CROSS JOIN ".join(f"sales s{i}" for i in range(7))) is None
        assert observe(db, "SELECT COUNT(*) FROM sales").rows == [(3,)]


def test_regressions_track_result_errors_even_for_executable_sql(snapshot):
    dataset = EvaluationDataset(
        "v1",
        [EvaluationCase("total", "Total sales?", expected_sql="SELECT SUM(amount) FROM sales")],
        "hash",
    )
    baseline = evaluate(dataset, {"total": Prediction(action="answer", sql="SELECT SUM(amount) FROM sales")}, snapshot)
    current = evaluate(dataset, {"total": Prediction(action="answer", sql="SELECT AVG(amount) FROM sales")}, snapshot)
    assert baseline["verified_result_accuracy"] == 1
    assert current["verified_result_accuracy"] == 0
    assert regressions(baseline, current) == ["total"]
    assert "SELECT" not in str(current)
    with pytest.raises(ValueError, match="incompatible"):
        regressions(baseline, {**current, "snapshot_hash": "changed"})


def test_multiple_snapshots_catch_an_accidental_match(snapshot, tmp_path):
    refunds = tmp_path / "refunds.sqlite"
    with sqlite3.connect(refunds) as db:
        db.executescript("CREATE TABLE sales(amount INT); INSERT INTO sales VALUES (10),(10),(20),(-5);")
    dataset = EvaluationDataset(
        "v1",
        [EvaluationCase("total", "Total sales?", expected_sql="SELECT SUM(amount) FROM sales")],
        "hash",
    )
    predictions = {"total": Prediction(action="answer", sql="SELECT SUM(amount) FROM sales WHERE amount > 0")}
    assert evaluate(dataset, predictions, snapshot)["verified_result_accuracy"] == 1
    report = evaluate(dataset, predictions, [snapshot, refunds])
    assert report["cases"]["total"]["snapshot_result_matches"] == [True, False]
    assert report["verified_result_accuracy"] == 0
    with pytest.raises(ValueError, match="incompatible"):
        regressions(report, evaluate(dataset, predictions, [refunds, snapshot]))


def test_grounding_distinguishes_correct_queries_from_missing_context(snapshot):
    dataset = EvaluationDataset(
        "v1", [EvaluationCase("total", "Total sales?", expected_sql="SELECT SUM(amount) FROM sales")], "hash"
    )
    sql = "WITH bucket AS (SELECT amount FROM sales) SELECT SUM(amount) FROM bucket"
    assert physical_tables(sql, "sqlite") == {"sales"}
    prediction = Prediction(action="answer", sql=sql, shown_tables=[])
    report = evaluate(dataset, {"total": prediction}, snapshot)
    assert report["verified_result_accuracy"] == 1
    assert report["grounded_result_accuracy"] == 0
    assert report["cases"]["total"]["required_table_recall"] == 0
    assert report["cases"]["total"]["out_of_context_table_count"] == 1
    prediction.shown_tables = ["sales"]
    report = evaluate(dataset, {"total": prediction}, snapshot)
    assert report["grounded_result_accuracy"] == 1
