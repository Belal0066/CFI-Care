#!/usr/bin/env python3
"""
Blind judge-vs-human check (audit EV P0-5).

    python eval/handcheck.py build     # normally called by eval/score.py
    python eval/handcheck.py analyze   # after the sheets are filled in

Design:
  * Correctness sheet: n = 100 rows (default) from Blocks A and B only (Block C and D
    have no correct/incorrect verdict), drawn from BOTH arms (E001 full and naive_rag),
    stratified over arm x (answered | declined). Shortfalls in a stratum are filled from
    the others. Each row gets an opaque id; the sheet shows the question, the reference
    answer and the answer, and NOTHING from the judge or the arm. The key
    (hand_check_key.jsonl: opaque id -> row id, arm, judge verdict) is read only by `analyze`.
  * Faithfulness sheet (separate): answered rows from the same sample, with the context the
    generator was given. Human verdict: is every claim supported by the context?
  * Must-have sheet (separate): Block C rows, one line per (answer, statement), human verdict
    ENTAILED / CONTRADICTED / NEITHER.
  * analyze: raw agreement with Wilson CI, 2x2 confusion, Cohen's kappa with a bootstrap CI,
    Gwet's AC1 and per-class agreement. Rows with a missing human label or a judge failure are
    dropped from kappa and counted. Block C/D rows can never enter the correctness analysis.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import QUESTION_SET, RESULTS_DIR, read_jsonl, write_jsonl  # noqa: E402
from eval.stats_extra import agreement_summary  # noqa: E402

ARMS = ("E001__full", "E001__naive_rag")
N_DEFAULT = 100


def opaque_id(arm: str, qid: str, seed: int) -> str:
    return "h" + hashlib.sha256(f"{seed}|{arm}|{qid}".encode()).hexdigest()[:10]


def stratified_sample(pool: list[dict], n: int, seed: int = 0) -> list[dict]:
    """
    pool rows carry `arm` and `declined`. Equal allocation over the four arm x declined
    strata; a stratum smaller than its share gives everything it has and the rest is
    redistributed over the strata that still have rows.
    """
    rng = random.Random(seed)
    strata: dict[tuple, list[dict]] = {}
    for r in pool:
        strata.setdefault((r["arm"], bool(r["declined"])), []).append(r)
    for rows in strata.values():
        rng.shuffle(rows)
    take = {k: 0 for k in strata}
    remaining = min(n, len(pool))
    while remaining > 0:
        open_ = [k for k in strata if take[k] < len(strata[k])]
        if not open_:
            break
        share = max(1, remaining // len(open_))
        for k in open_:
            add = min(share, len(strata[k]) - take[k], remaining)
            take[k] += add
            remaining -= add
            if remaining == 0:
                break
    chosen = [r for k, rows in strata.items() for r in rows[: take[k]]]
    rng.shuffle(chosen)
    return chosen


def build_sheets(scores_dir: Path, runs_dir: Path, items: dict, n: int = N_DEFAULT, seed: int = 0) -> dict:
    pool = []
    runs = {}
    for arm in ARMS:
        path = scores_dir / f"{arm}.jsonl"
        runs[arm] = {r["id"]: r for r in read_jsonl(runs_dir / f"{arm}.jsonl")}
        for s in read_jsonl(path):
            if s["block"] in ("A", "B") and not s.get("crashed") and not s.get("exclude_from_scoring") \
                    and s.get("judged_raw") is not None:
                pool.append({**s, "arm": arm})
    sample = stratified_sample(pool, n, seed)
    correctness, faith, key = [], [], []
    for s in sample:
        it = items[s["id"]]
        oid = opaque_id(s["arm"], s["id"], seed)
        correctness.append({"hc_id": oid, "question": it["question"], "reference_answer": it.get("expected_answer"),
                            "answer": s["answer"], "human_correct": None})
        key.append({"hc_id": oid, "id": s["id"], "arm": s["arm"], "block": s["block"], "declined": s["declined"],
                    "judge_correct": s["judged_raw"], "judge_faithfulness": s.get("faithfulness")})
        if not s["declined"]:
            ctx = runs[s["arm"]].get(s["id"], {}).get("context_texts") or []
            faith.append({"hc_id": oid, "question": it["question"], "answer": s["answer"],
                          "context": ctx, "human_faithful": None})
    musthave = []
    for arm in ARMS:
        for s in read_jsonl(scores_dir / f"{arm}.jsonl"):
            if s["block"] != "C" or s.get("crashed") or s.get("exclude_from_scoring"):
                continue
            for i, m in enumerate(items[s["id"]].get("must_have") or []):
                oid = opaque_id(arm, f"{s['id']}#{i}", seed)
                musthave.append({"hc_id": oid, "statement": m["statement"], "answer": s["answer"], "human_verdict": None})
                key.append({"hc_id": oid, "id": s["id"], "arm": arm, "block": "C", "statement_index": i,
                            "judge_verdict": (s.get("must_have_verdicts") or [""] * (i + 1))[i]})
    random.Random(seed + 1).shuffle(musthave)
    write_jsonl(scores_dir / "hand_check_correctness.jsonl", correctness)
    write_jsonl(scores_dir / "hand_check_faithfulness.jsonl", faith)
    write_jsonl(scores_dir / "hand_check_musthave.jsonl", musthave)
    write_jsonl(scores_dir / "hand_check_key.jsonl", key)
    return {"correctness": len(correctness), "faithfulness": len(faith), "musthave": len(musthave),
            "strata": _strata_counts(sample)}


def _strata_counts(sample: list[dict]) -> dict:
    out: dict[str, int] = {}
    for r in sample:
        k = f"{r['arm']}|{'declined' if r['declined'] else 'answered'}"
        out[k] = out.get(k, 0) + 1
    return out


def analyze(scores_dir: Path) -> dict:
    key = {k["hc_id"]: k for k in read_jsonl(scores_dir / "hand_check_key.jsonl")}
    out: dict = {}

    rows = read_jsonl(scores_dir / "hand_check_correctness.jsonl")
    j, h, dropped = [], [], 0
    for r in rows:
        k = key[r["hc_id"]]
        if r.get("human_correct") is None or k["judge_correct"] is None or k["block"] not in ("A", "B"):
            dropped += 1
            continue
        j.append(int(k["judge_correct"]))
        h.append(int(r["human_correct"]))
    if j:
        out["correctness"] = {**agreement_summary(j, h), "dropped_unlabelled_or_judge_failed": dropped,
                              "publish_judge_numbers": None}
        out["correctness"]["publish_judge_numbers"] = out["correctness"]["kappa_ci95"][0] >= 0.6
        for arm in sorted({key[r["hc_id"]]["arm"] for r in rows}):
            ja = [int(key[r["hc_id"]]["judge_correct"]) for r in rows if key[r["hc_id"]]["arm"] == arm
                  and r.get("human_correct") is not None and key[r["hc_id"]]["judge_correct"] is not None]
            ha = [int(r["human_correct"]) for r in rows if key[r["hc_id"]]["arm"] == arm
                  and r.get("human_correct") is not None and key[r["hc_id"]]["judge_correct"] is not None]
            if ja:
                out.setdefault("correctness_by_arm", {})[arm] = {
                    "n": len(ja), "judge_says_correct": sum(ja) / len(ja), "human_says_correct": sum(ha) / len(ha)}

    f_rows = [r for r in read_jsonl(scores_dir / "hand_check_faithfulness.jsonl") if r.get("human_faithful") is not None]
    jf = [(int((key[r["hc_id"]].get("judge_faithfulness") or 0) >= 0.999), int(r["human_faithful"]))
          for r in f_rows if key[r["hc_id"]].get("judge_faithfulness") is not None]
    if jf:
        out["faithfulness"] = agreement_summary([a for a, _ in jf], [b for _, b in jf])

    m_rows = [r for r in read_jsonl(scores_dir / "hand_check_musthave.jsonl") if r.get("human_verdict")]
    pairs = [(key[r["hc_id"]]["judge_verdict"] or "NEITHER", str(r["human_verdict"]).upper()) for r in m_rows]
    if pairs:
        out["musthave"] = agreement_summary([a for a, _ in pairs], [b for _, b in pairs])
    return out


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "analyze"
    scores = RESULTS_DIR / "scores"
    if cmd == "build":
        items = {x["id"]: x for x in read_jsonl(QUESTION_SET)}
        print(build_sheets(scores, RESULTS_DIR / "runs", items))
    else:
        print(json.dumps(analyze(scores), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
