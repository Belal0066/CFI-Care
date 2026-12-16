"""
Recall@5 on the held-out A-large questions: baseline hybrid search against rag-v2's planned search. Run ONCE, after
the freeze. Retriever-level (no LLM). The steps were chosen on dev; no reranker, because both rerankers lowered
recall@5 on dev (see memory-harness, 2026-12-16).

    python -m eval.recall_heldout --questions block-a-large.jsonl --concepts concepts.json --out-dir DIR [--resume]
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from eval.common import read_jsonl
from eval.retrieval_study import install_embedding_cache
from eval.retrieval_wins import CONFIGS, metrics, run

FINAL = {"base@20": None, "+order": CONFIGS["+order"]}


def load(path: Path) -> list[dict]:
    """Questions with gold records. Excluded: no gold ids (recall is undefined); the count is reported."""
    return [{"qid": r["id"], "patient_id": r["patient_id"], "text": r["question"], "gold": sorted({x.split("/")[-1] for x in r["gold_resource_ids"]})}
            for r in read_jsonl(path) if r.get("gold_resource_ids")]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--concepts", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    a.out_dir.mkdir(parents=True, exist_ok=True)
    install_embedding_cache()
    qs = load(a.questions)
    res = metrics(run(qs, a.concepts, a.out_dir / "runs_heldout.jsonl", a.resume, None, FINAL))
    res["n_questions_file"], res["n_without_gold"] = (n := len(read_jsonl(a.questions))), n - len(qs)
    (a.out_dir / "metrics_heldout.json").write_text(json.dumps(res, indent=1))
    print("done", len(qs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
