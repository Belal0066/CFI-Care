"""
The held-out search test on the A-large questions: baseline hybrid search against rag-v2's planned search. Run ONCE,
after the freeze. Retriever-level (no LLM). The steps were chosen on dev; no reranker, because both rerankers lowered
recall@5 on dev (ai/docs/RAG_DECISIONS.md).

The top 20 comes from the same call as every earlier run. A deeper search has a larger candidate pool and can order the
top 20 differently, so R-Precision for questions with more than 20 gold records uses a second, separate search of depth R.
Metrics: eval/ir_metrics.py; metrics_heldout.json keeps the earlier format.

    python -m eval.recall_heldout --questions block-a-large.jsonl --concepts concepts.json --out-dir DIR [--resume]
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from eval.common import append_jsonl, read_jsonl
from eval.ir_metrics import load_system, report, to_markdown
from eval.retrieval_study import install_embedding_cache
from eval.retrieval_wins import CONFIGS, metrics, run

FINAL = {"base@20": None, "+order": CONFIGS["+order"]}


def load(path: Path) -> list[dict]:
    """Questions with gold records. Excluded: no gold ids (recall is undefined); the count is reported."""
    return [{"qid": r["id"], "patient_id": r["patient_id"], "text": r["question"], "gold": sorted({x.split("/")[-1] for x in r["gold_resource_ids"]})}
            for r in read_jsonl(path) if r.get("gold_resource_ids")]


def add_deep(rows: list[dict], text: dict[str, str], concepts: Path, out: Path, search=None) -> list[dict]:
    """Copy the rows to `out`, adding row["deep"][config], a ranking of depth R, where R > 20."""
    from src.retrieval.planned_search import planned_ids
    from src.retrieval.query_plan import ConceptIndex, plan
    from src.retrieval.service import HybridRetriever

    search, cidx, retriever = search or planned_ids, None, None
    if out.exists():
        out.unlink()
    for r in rows:
        if (depth := len(set(r["gold"]))) > 20:
            retriever, cidx = retriever or HybridRetriever(), cidx or ConceptIndex.load(concepts)
            p = plan(text[r["qid"]], cidx)
            r = r | {"deep": {n: search(retriever, r["patient_id"], text[r["qid"]], depth, None if st is None else p, st or ())
                              for n, st in FINAL.items()}}
        append_jsonl(out, r)
    return read_jsonl(out)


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
    rows = run(qs, a.concepts, a.out_dir / "runs_heldout.jsonl", a.resume, None, FINAL)
    res = metrics(rows)
    res["n_questions_file"], res["n_without_gold"] = (n := len(read_jsonl(a.questions))), n - len(qs)
    (a.out_dir / "metrics_heldout.json").write_text(json.dumps(res, indent=1))
    full = a.out_dir / "runs_heldout_deep.jsonl"
    add_deep(rows, {q["qid"]: q["text"] for q in qs}, a.concepts, full)
    rep = report({"baseline": load_system(full, "base@20"), "planned": load_system(full, "+order")})
    (a.out_dir / "ir_heldout.json").write_text(json.dumps(rep, indent=1))
    (a.out_dir / "ir_heldout.md").write_text(to_markdown(rep))
    print("done", len(qs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
