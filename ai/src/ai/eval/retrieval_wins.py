"""
Retrieval easy wins for rag-v2, measured on DEV patients only (FHIR-AgentBench dev split, 463 questions
with gold record ids). Refuses any test-split patient. Each step is added on top of the last:

  base@5        hybrid, k=5 (today's setting)
  base@20       hybrid, k=20
  +types        resource-type filter from the question
  +dates        + date range from the question
  +concepts     + concept boost (cohort concept names named in the question)
  +order        + first/last ordering of concept-matched records

Metrics per config: recall@5, recall@20, full recall@5 and @20 (every gold record in the top k), MRR@10,
with bootstrap 95% intervals; paired counts of questions fixed and broken against base@20 (full recall@20).

    python -m eval.retrieval_wins --agentbench-csv CSV --concepts concepts.json --out-dir DIR [--limit N] [--resume]
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

from eval.build_questions import agentbench_question_text, load_agentbench
from eval.common import SPLITS_FILE, append_jsonl, read_jsonl
from eval.retrieval_study import gold_raw_ids, install_embedding_cache
from eval.stats import bootstrap_mean_ci

K = 20
CONFIGS = {
    "base@20": None,
    "+types": ("types",),
    "+dates": ("types", "dates"),
    "+concepts": ("types", "dates", "concepts"),
    "+order": ("types", "dates", "concepts", "order"),
}
RERANK_CONFIGS = {   # added with --reranker; the pool of 50 is re-scored before the concept boost
    "+dates+rerank": ("types", "dates", "rerank"),
    "+all+rerank": ("types", "dates", "rerank", "concepts", "order"),
}


def load_dev(csv: Path) -> list[dict]:
    dev = set(json.load(open(SPLITS_FILE))["dev"])
    out = []
    for row in load_agentbench(csv):
        ids = gold_raw_ids(row["gold"])
        if ids and row["patient_id"] in dev:
            out.append({"qid": row["question_id"], "patient_id": row["patient_id"],
                        "text": agentbench_question_text(row), "gold": sorted(ids)})
    out.sort(key=lambda q: q["qid"])
    assert all(q["patient_id"] in dev for q in out), "dev only"
    return out


def run(questions: list[dict], concepts_path: Path, out_path: Path, resume: bool,
        reranker_name: str | None = None, configs: dict | None = None) -> list[dict]:
    from src.retrieval.planned_search import CrossEncoderReranker, planned_ids
    from src.retrieval.query_plan import ConceptIndex, plan
    from src.retrieval.service import HybridRetriever

    done = {r["qid"] for r in read_jsonl(out_path)} if resume else set()
    if not resume and out_path.exists():
        out_path.unlink()
    retriever, cidx = HybridRetriever(), ConceptIndex.load(concepts_path)
    reranker = CrossEncoderReranker(reranker_name) if reranker_name else None
    configs = configs or CONFIGS
    started = time.time()
    for i, q in enumerate(questions, 1):
        if q["qid"] in done:
            continue
        p = plan(q["text"], cidx)
        row = {"qid": q["qid"], "patient_id": q["patient_id"], "gold": q["gold"],
               "plan": {"types": p.resource_types, "date_from": p.date_from, "date_to": p.date_to,
                        "concepts": p.concepts, "order": p.order}, "configs": {}}
        for name, steps in configs.items():
            t0 = time.time()
            row["configs"][name] = planned_ids(retriever, q["patient_id"], q["text"], K,
                                               None if steps is None else p, steps or (), reranker=reranker)
            row.setdefault("seconds", {})[name] = round(time.time() - t0, 3)
        append_jsonl(out_path, row)
        if i % 25 == 0:
            logging.info(f"{i}/{len(questions)} ({(time.time() - started) / i:.1f}s each)")
    return read_jsonl(out_path)


def metrics(rows: list[dict]) -> dict:
    def per_q(ids: list[str], gold: set[str]) -> dict:
        rr = next((1 / (i + 1) for i, x in enumerate(ids[:10]) if x in gold), 0.0)
        return {"recall@5": len(gold & set(ids[:5])) / len(gold), "recall@20": len(gold & set(ids[:20])) / len(gold),
                "full_recall@5": float(gold <= set(ids[:5])), "full_recall@20": float(gold <= set(ids[:20])),
                "mrr@10": rr}
    out = {"n": len(rows), "configs": {}, "plan_coverage": {}}
    configs = [n for n in rows[0]["configs"]]
    names = ["base@5"] + configs
    vals = {n: [] for n in names}
    for r in rows:
        gold = set(r["gold"])
        vals["base@5"].append(per_q(r["configs"]["base@20"][:5], gold))
        for n in configs:
            vals[n].append(per_q(r["configs"][n], gold))
    for n in names:
        out["configs"][n] = {}
        for m in vals[n][0]:
            xs = [v[m] for v in vals[n]]
            lo, hi = bootstrap_mean_ci(xs)
            out["configs"][n][m] = {"mean": round(sum(xs) / len(xs), 4), "ci95": [round(lo, 4), round(hi, 4)]}
        if n not in ("base@5", "base@20"):
            a = [v["full_recall@20"] for v in vals["base@20"]]
            b = [v["full_recall@20"] for v in vals[n]]
            out["configs"][n]["vs_base@20_full_recall@20"] = {
                "fixed": sum(1 for x, y in zip(a, b) if y > x), "broken": sum(1 for x, y in zip(a, b) if y < x)}
    for key in ("types", "date_from", "concepts", "order"):
        out["plan_coverage"][key] = round(sum(1 for r in rows if r["plan"][key]) / len(rows), 3)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agentbench-csv", type=Path, required=True)
    ap.add_argument("--concepts", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--reranker", default=None, help="fastembed cross-encoder name; runs base@20 plus the rerank configs")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    for noisy in ("src.retrieval.service", "src.shared.db_clients", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    install_embedding_cache()
    qs = load_dev(a.agentbench_csv)[: a.limit]
    configs = ({"base@20": None} | RERANK_CONFIGS) if a.reranker else CONFIGS
    rows = run(qs, a.concepts, a.out_dir / "runs_dev.jsonl", a.resume, a.reranker, configs)
    res = metrics(rows)
    (a.out_dir / "metrics_dev.json").write_text(json.dumps(res, indent=1))
    print(json.dumps({"n": res["n"], "plan_coverage": res["plan_coverage"],
                      **{n: {m: v["mean"] for m, v in c.items() if isinstance(v, dict) and "mean" in v}
                         | ({"fixed/broken": c.get("vs_base@20_full_recall@20")} if c.get("vs_base@20_full_recall@20") else {})
                         for n, c in res["configs"].items()}}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
