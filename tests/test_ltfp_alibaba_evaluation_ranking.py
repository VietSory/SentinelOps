"""Alibaba evaluation ranking keeps frozen comparisons and resamples whole services."""
import pytest

np = pytest.importorskip('numpy')
pytest.importorskip('sklearn')
pytest.importorskip('torch')
pytest.importorskip('xgboost')

from scripts.rank_ltfp_alibaba_evaluation import MODELS, flagged, metrics, paired_bootstrap


def test_slope_uses_strict_threshold_and_learned_models_inclusive():
    assert not flagged('slope', .05, .05) and flagged('slope', .0501, .05)
    assert flagged('xgboost', .85, .85) and flagged('ltfp_graph', .61, .61)


def test_metrics_report_recall_and_negative_flag_fraction():
    labels = np.array([1, 1, 0, 0, 0, 0])
    result = metrics(labels, np.array([.9, .2, .8, .1, .1, .1]), np.array([1, 0, 1, 0, 0, 0], dtype=bool))
    assert result['recall'] == .5 and result['negative_flag_fraction'] == .25
    assert 0 < result['average_precision'] <= 1


def test_bootstrap_is_seeded_and_identical_models_have_zero_difference():
    services = [f's{index // 4}' for index in range(40)]
    labels = np.array([1 if index % 4 == 0 and index < 24 else 0 for index in range(40)])
    score = np.linspace(0, 1, 40)
    scores = {model: score for model in MODELS}
    flags = {model: score >= .5 for model in MODELS}
    first = paired_bootstrap(services, labels, scores, flags)
    assert first == paired_bootstrap(services, labels, scores, flags)
    assert first['groups'] == 10 and first['positive_groups'] == 6 and first['unit'] == 'service'
    for pair in first['intervals'].values():
        for interval in pair.values():
            assert interval['lower'] == interval['upper'] == 0
