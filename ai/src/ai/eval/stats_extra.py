"""
Agreement, percentile, power and selective-prediction statistics added by the
validity fixes (hand check, latency benchmark, power table, abstention view).
Pure Python; builds on eval.stats.
"""
from __future__ import annotations

import math
import random
from typing import Sequence

from eval.stats import _binom_cdf, cohen_kappa, rate


def kappa_bootstrap_ci(a: Sequence, b: Sequence, n_resamples: int = 2000, seed: int = 0) -> tuple[float, float]:
    """Percentile bootstrap interval for Cohen's kappa (items are resampled)."""
    if len(a) != len(b) or not a:
        raise ValueError("need two equal-length, non-empty label sequences")
    rng = random.Random(seed)
    n = len(a)
    vals = []
    for _ in range(n_resamples):
        idx = [rng.randrange(n) for _ in range(n)]
        vals.append(cohen_kappa([a[i] for i in idx], [b[i] for i in idx]))
    vals.sort()
    return (vals[int(0.025 * n_resamples)], vals[int(0.975 * n_resamples) - 1])


def gwet_ac1(a: Sequence, b: Sequence) -> float:
    """Gwet's AC1: agreement corrected for chance, less sensitive to prevalence than kappa."""
    if len(a) != len(b) or not a:
        raise ValueError("need two equal-length, non-empty label sequences")
    labels = sorted(set(a) | set(b), key=str)
    k, n = len(labels), len(a)
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    pi = [(list(a).count(l) + list(b).count(l)) / (2 * n) for l in labels]
    pe = sum(p * (1 - p) for p in pi) / (k - 1) if k > 1 else 1.0
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def agreement_summary(judge: Sequence, human: Sequence) -> dict:
    """Raw agreement (Wilson), kappa with a bootstrap CI, AC1, confusion counts and per-class agreement."""
    n = len(judge)
    labels = sorted(set(judge) | set(human), key=str)
    return {
        "n": n,
        "agreement": rate(sum(1 for x, y in zip(judge, human) if x == y), n),
        "cohen_kappa": cohen_kappa(judge, human),
        "kappa_ci95": list(kappa_bootstrap_ci(judge, human)),
        "gwet_ac1": gwet_ac1(judge, human),
        "confusion": {f"judge={x}|human={y}": sum(1 for p, q in zip(judge, human) if p == x and q == y)
                      for x in labels for y in labels},
        "per_class": {str(l): {"human_n": sum(1 for q in human if q == l),
                               "judge_agrees": sum(1 for p, q in zip(judge, human) if q == l and p == l)}
                      for l in labels},
    }


def percentile(values: Sequence[float], p: float) -> float:
    """Linear-interpolation percentile, p in [0, 1]."""
    vals = sorted(values)
    if not vals:
        return float("nan")
    k = (len(vals) - 1) * p
    f = int(k)
    return vals[f] + (vals[min(f + 1, len(vals) - 1)] - vals[f]) * (k - f)


def min_n_for_percentile(p: float, confidence: float = 0.95) -> int:
    """Smallest n for which the sample maximum bounds the p-quantile from above (p**n <= 1 - confidence)."""
    return math.ceil(math.log(1 - confidence) / math.log(p))


def percentile_ci(values: Sequence[float], p: float, n_resamples: int = 2000, seed: int = 0) -> dict:
    """A percentile with a bootstrap interval; `reliable` is False below the distribution-free minimum n."""
    vals = list(values)
    n = len(vals)
    if not n:
        return {"n": 0, "value": float("nan"), "ci95": [float("nan"), float("nan")], "reliable": False}
    rng = random.Random(seed)
    boots = sorted(percentile([vals[rng.randrange(n)] for _ in range(n)], p) for _ in range(n_resamples))
    return {"n": n, "value": percentile(vals, p),
            "ci95": [boots[int(0.025 * n_resamples)], boots[int(0.975 * n_resamples) - 1]],
            "reliable": n >= min_n_for_percentile(p)}


def mcnemar_power(n_pairs: int, gain: float, other_break: float = 0.05, alpha: float = 0.05) -> float:
    """
    Exact power of the two-sided exact McNemar test on `n_pairs` items when the
    better arm fixes `gain + other_break` of items and breaks `other_break`
    (net gain `gain`). Fixed / broke / unchanged counts are multinomial.
    """
    f, b = gain + other_break, other_break
    # For d discordant pairs, the test rejects when min(fixed, broke) <= m_d.
    crit = {}
    for d in range(1, n_pairs + 1):
        ms = [m for m in range(d + 1) if min(1.0, 2 * _binom_cdf(m, d)) <= alpha]
        crit[d] = max(ms) if ms else -1
    power = 0.0
    for fx in range(n_pairs + 1):
        for bk in range(n_pairs + 1 - fx):
            d = fx + bk
            if d == 0 or min(fx, bk) > crit[d]:
                continue
            power += (math.comb(n_pairs, fx) * math.comb(n_pairs - fx, bk)
                      * f**fx * b**bk * (1 - f - b) ** (n_pairs - fx - bk))
    return power


def selective_metrics(confidence: Sequence[float], correct: Sequence[int], answered: Sequence[bool]) -> dict:
    """
    Coverage, selective accuracy (accuracy among answered items) and the
    risk-coverage curve of a confidence score against correctness. `correct`
    is judged for every item. AURC is the mean risk (error rate of the kept
    items) over coverage levels; lower is better.
    """
    n = len(confidence)
    if not n:
        return {"n": 0}
    ans = [i for i in range(n) if answered[i]]
    out = {"n": n, "coverage": rate(len(ans), n),
           "selective_accuracy": rate(sum(correct[i] for i in ans), len(ans)),
           "overall_accuracy": sum(correct) / n}
    order = sorted(range(n), key=lambda i: -confidence[i])
    curve, errors = [], 0
    for rank, i in enumerate(order, 1):
        errors += 1 - correct[i]
        curve.append({"coverage": rank / n, "risk": errors / rank})
    out["risk_coverage"] = curve
    out["aurc"] = sum(p["risk"] for p in curve) / n
    pos = [confidence[i] for i in range(n) if correct[i]]
    neg = [confidence[i] for i in range(n) if not correct[i]]
    if pos and neg:
        out["auroc_confidence_vs_correct"] = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg) / (len(pos) * len(neg))
    return out
