"""
Retrieval metrics for rankings with binary gold labels. This measures SEARCH only: whether the right records were found.
It says nothing about whether the final answer is right (that is eval/exact_value.py), and the two are never combined.

Notation, for one question: G = set of gold records, R = |G| > 0; d_1, d_2, ... = the ranking (no repeats);
rel_i = 1 if d_i is in G, else 0; hits(k) = rel_1 + ... + rel_k.

  Recall@k     = hits(k) / R
  Success@k    = 1 if hits(k) = R, else 0        EVERY gold record is in the top k ("full recall@k" in earlier reports).
                                                 Much IR literature uses "success@k" for "at least one": not here.
  Precision@k  = hits(k) / k                     k is fixed, also when fewer than k records are returned
  R-Precision  = hits(R) / R                     needs a ranking at least R deep; left out (and counted) when there is none
  MRR@10       = 1 / min{ i <= 10 : rel_i = 1 }, or 0 when there is no such i; the mean over questions is the MRR
  nDCG@10      = DCG / IDCG,  DCG = sum_{i=1..10} rel_i / log2(i + 1),  IDCG = sum_{i=1..min(R,10)} 1 / log2(i + 1)

Averaging: macro. Each question has weight 1, however many gold records it has. Intervals: 95% percentile bootstrap over
questions (10,000 resamples, seed 0). Differences between two systems are paired by question.

`ceiling` is the score of a perfect ranking. With R > k, Recall@k cannot exceed k/R and Success@k is always 0, and with
R < 20, Precision@20 cannot exceed R/20, so every table prints the ceiling next to the score.

    python -m eval.ir_metrics --system NAME=RUNS.jsonl:CONFIG ... --out FILE.json [--audit audit.jsonl]
"""
from __future__ import annotations

import argparse
import json
from math import log2
from pathlib import Path
from typing import Optional, Sequence

from eval.common import read_jsonl
from eval.stats import bootstrap_mean_ci, paired_bootstrap_diff

PRIMARY = ("recall@5", "recall@20", "mrr@10", "ndcg@10", "success@5", "success@20")
ADDITIONAL = ("r_precision", "precision@20")
BY_GROUP = ("recall@5", "recall@20", "success@5", "success@20")
GROUPS = (("1", 1, 1), ("2-5", 2, 5), ("6-20", 6, 20), ("21+", 21, None))


def group_of(n_gold: int) -> str:
    return next(name for name, lo, hi in GROUPS if n_gold >= lo and (hi is None or n_gold <= hi))


def question_metrics(ranking: Sequence[str], gold: Sequence[str], deep: Optional[Sequence[str]] = None) -> dict:
    """All metrics of one question. `deep`: the ranking of a separate search at depth R, used for R-Precision only."""
    g, R = set(gold), len(set(gold))
    if not g:
        raise ValueError("a question without gold records has no defined recall; exclude it and count it")
    for r in (ranking, deep or []):
        if len(set(r)) != len(r):
            raise ValueError("a ranking repeats a record")
    rel = [d in g for d in ranking]
    out = {f"recall@{k}": sum(rel[:k]) / R for k in (5, 20)}
    out |= {f"success@{k}": float(sum(rel[:k]) == R) for k in (5, 20)}
    out["mrr@10"] = next((1 / i for i, x in enumerate(rel[:10], 1) if x), 0.0)
    out["ndcg@10"] = (sum(1 / log2(i + 1) for i, x in enumerate(rel[:10], 1) if x)
                      / sum(1 / log2(i + 1) for i in range(1, min(R, 10) + 1)))
    out["precision@20"] = sum(rel[:20]) / 20
    at_r = ranking if R <= 20 else deep      # rankings are saved 20 deep; a deeper cut needs its own search
    out["r_precision"] = None if at_r is None else sum(d in g for d in at_r[:R]) / R
    return out


def _mean(xs: list, ci: bool = True) -> dict:
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0, "mean": None}
    out = {"n": len(xs), "mean": round(sum(xs) / len(xs), 4)}
    if ci:
        out["ci95"] = [round(v, 4) for v in bootstrap_mean_ci(xs)]
    return out


def _table(per_q: dict, ideal: dict, qids: list[str], names: Sequence[str]) -> dict:
    return {m: {"ceiling": _mean([ideal[q][m] if all(per_q[s][q][m] is not None for s in per_q) else None for q in qids], ci=False)["mean"],
                **{s: _mean([per_q[s][q][m] for q in qids]) for s in per_q}} for m in names}


def report(systems: dict[str, dict[str, dict]], evidence_type: Optional[dict[str, str]] = None) -> dict:
    """systems: name -> {qid: {"gold": [...], "ranking": [...], "deep": [...] or None}}. The first system is the
    reference of the paired differences. Every system must have exactly the same questions with the same gold."""
    first = next(iter(systems))
    ref = systems[first]
    for s, qs in systems.items():
        if qs.keys() != ref.keys():
            raise ValueError(f"{s} and {first} do not have the same questions")
        if any(set(qs[q]["gold"]) != set(ref[q]["gold"]) for q in ref):
            raise ValueError(f"{s} and {first} do not have the same gold records")
    qids = sorted(ref)
    per_q = {s: {q: question_metrics(x["ranking"], x["gold"], x.get("deep")) for q, x in qs.items()} for s, qs in systems.items()}
    ideal = {q: question_metrics(g := sorted(set(ref[q]["gold"])), g, g) for q in qids}
    size = {q: group_of(len(set(ref[q]["gold"]))) for q in qids}
    out = {"n": len(qids), "averaging": "macro", "primary": _table(per_q, ideal, qids, PRIMARY),
           "additional": _table(per_q, ideal, qids, ADDITIONAL), "by_gold_records": {}}
    for name, _, _ in GROUPS:
        ids = [q for q in qids if size[q] == name]
        out["by_gold_records"][name] = {"n": len(ids), "metrics": _table(per_q, ideal, ids, BY_GROUP) if ids else {}}
    if evidence_type:
        out["by_evidence_type"] = {}
        for t in sorted({evidence_type[q] for q in qids}):
            ids = [q for q in qids if evidence_type[q] == t]
            out["by_evidence_type"][t] = {"n": len(ids), "metrics": _table(per_q, ideal, ids, PRIMARY)}
    out["paired_vs_" + first] = {}
    for s in list(systems)[1:]:
        d = {}
        for m in PRIMARY + ADDITIONAL:
            ids = [q for q in qids if per_q[first][q][m] is not None and per_q[s][q][m] is not None]
            a, b = [per_q[first][q][m] for q in ids], [per_q[s][q][m] for q in ids]
            d[m] = {"n": len(ids), **paired_bootstrap_diff(a, b), "better": sum(y > x for x, y in zip(a, b)),
                    "worse": sum(y < x for x, y in zip(a, b))}
        out["paired_vs_" + first][s] = d
    return out


def load_system(path: Path, config: str, keep: Optional[set[str]] = None) -> dict[str, dict]:
    return {r["qid"]: {"gold": r["gold"], "ranking": r["configs"][config], "deep": (r.get("deep") or {}).get(config)}
            for r in read_jsonl(path) if keep is None or r["qid"] in keep}


def to_markdown(rep: dict) -> str:
    """Plain tables: score [95% interval], with the best possible score beside it."""
    def cell(c):
        return "not available" if c["mean"] is None else f"{c['mean']:.3f} [{c['ci95'][0]:.3f}, {c['ci95'][1]:.3f}]"

    def table(t):
        names = [k for k in next(iter(t.values())) if k != "ceiling"]
        rows = [f"| {m} | " + " | ".join(cell(v[s]) for s in names) + f" | {'' if v['ceiling'] is None else format(v['ceiling'], '.3f')} | {v[names[0]]['n']} |"
                for m, v in t.items()]
        return "\n".join(["| Metric | " + " | ".join(names) + " | Best possible | n |", "|---" * (len(names) + 3) + "|"] + rows)
    parts = [f"**All {rep['n']} questions**", table(rep["primary"] | rep["additional"])]
    for title, key in (("gold records", "by_gold_records"), ("evidence type", "by_evidence_type")):
        for g, v in (rep.get(key) or {}).items():
            parts += [f"**{title}: {g}** (n = {v['n']})", table(v["metrics"]) if v["metrics"] else "No questions."]
    return "\n\n".join(parts) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", action="append", required=True, help="NAME=RUNS.jsonl:CONFIG; the first one is the reference")
    ap.add_argument("--common", action="store_true", help="keep only the questions every file has (counts are printed)")
    ap.add_argument("--audit", type=Path, default=None, help="gold_audit output: adds the split by evidence type")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    spec = {s.split("=", 1)[0]: s.split("=", 1)[1].rsplit(":", 1) for s in a.system}
    systems = {n: load_system(Path(p), c) for n, (p, c) in spec.items()}
    if a.common:
        keep = set.intersection(*(set(v) for v in systems.values()))
        print({n: f"{len(v)} -> {len(keep)}" for n, v in systems.items()})
        systems = {n: {q: x for q, x in v.items() if q in keep} for n, v in systems.items()}
    types = {r["qid"]: r["evidence_type"] for r in read_jsonl(a.audit)} if a.audit else None
    rep = report(systems, types)
    a.out.write_text(json.dumps(rep, indent=1))
    a.out.with_suffix(".md").write_text(to_markdown(rep))
    print("questions", rep["n"], "groups", {g: v["n"] for g, v in rep["by_gold_records"].items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
