"""Agreement, percentile, power and selective-prediction statistics."""
import pytest

from eval import stats, stats_extra as sx


def test_kappa_hand_value_and_ci_contains_it():
    # po = 0.8, pe = 0.5, kappa = 0.6
    j = [1] * 50 + [0] * 50
    h = [1] * 40 + [0] * 10 + [0] * 40 + [1] * 10
    assert stats.cohen_kappa(j, h) == pytest.approx(0.6)
    lo, hi = sx.kappa_bootstrap_ci(j, h, n_resamples=500)
    assert lo < 0.6 < hi and hi - lo < 0.5


def test_kappa_ci_is_wide_at_n20():
    j = [1] * 10 + [0] * 10
    h = [1] * 9 + [0] + [0] * 9 + [1]
    lo, hi = sx.kappa_bootstrap_ci(j, h, n_resamples=500)
    assert hi - lo > 0.3   # the audit's point: n=20 cannot decide kappa >= 0.6


def test_gwet_ac1():
    assert sx.gwet_ac1([1, 0, 1, 0], [1, 0, 1, 0]) == pytest.approx(1.0)
    j = [1] * 18 + [0, 0]
    h = [1] * 17 + [0, 0, 1]
    assert sx.gwet_ac1(j, h) > stats.cohen_kappa(j, h)   # kappa collapses under skewed prevalence


def test_agreement_summary_counts():
    s = sx.agreement_summary([1, 1, 0, 0], [1, 0, 0, 0])
    assert s["n"] == 4 and s["agreement"]["k"] == 3
    assert s["confusion"]["judge=1|human=0"] == 1 and s["per_class"]["0"]["human_n"] == 3


def test_percentile_bounds():
    assert sx.min_n_for_percentile(0.95) == 59
    assert sx.min_n_for_percentile(0.99) == 299
    r = sx.percentile_ci([float(i) for i in range(1, 301)], 0.99, n_resamples=300)
    assert r["reliable"] and r["value"] == pytest.approx(297.03, abs=0.1)
    assert not sx.percentile_ci([1.0] * 50, 0.99)["reliable"]


def test_mcnemar_power_matches_audit_table():
    assert sx.mcnemar_power(50, 0.25) == pytest.approx(0.85, abs=0.05)
    assert sx.mcnemar_power(30, 0.10) == pytest.approx(0.10, abs=0.05)
    assert sx.mcnemar_power(150, 0.11) == pytest.approx(0.80, abs=0.06)


def test_selective_metrics():
    out = sx.selective_metrics([0.9, 0.8, 0.7, 0.2], [1, 1, 0, 0], [True, True, True, False])
    assert out["coverage"]["k"] == 3
    assert out["selective_accuracy"]["k"] == 2 and out["auroc_confidence_vs_correct"] == 1.0
    assert out["risk_coverage"][0] == {"coverage": 0.25, "risk": 0.0}
