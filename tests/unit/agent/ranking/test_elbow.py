import pytest

from app.agent.ranking.elbow import elbow_threshold


def test_elbow_uses_score_curve_not_input_order():
    scores = [0.15, 0.92, 0.89, 0.86, 0.25, 0.22, 0.20, 0.19, 0.18, 0.17, 0.16, 0.96]
    assert elbow_threshold(scores, 1) == 0.22
    assert elbow_threshold(scores, 0.5) > 0.22
    assert elbow_threshold(scores, 1.5) < 0.22


@pytest.mark.parametrize("scores", [[0.4], [0.4, 0.4, 0.4]])
def test_flat_scores_keep_all_ties(scores):
    assert elbow_threshold(scores, 1) == 0.4


@pytest.mark.parametrize(("scores", "alpha"), [([], 1), ([float("nan")], 1), ([1], 0), ([1], float("inf"))])
def test_invalid_elbow_inputs(scores, alpha):
    with pytest.raises(ValueError):
        elbow_threshold(scores, alpha)
