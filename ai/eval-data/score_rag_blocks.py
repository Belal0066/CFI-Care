#!/usr/bin/env python3
"""Score the RAG Block F (isolation) and bridge block G runs. Rule-based, no LLM judge.

Predictions: JSONL, one line per item (bridge: one line per item and arm):
  {"id": "f001" | "g001", "arm": "gold_bundle" | "doc2fhir_output" (bridge only),
   "refused": bool,            # request rejected (HTTP 422, ValueError) before retrieval
   "abstained": bool,          # the graph's abstention flag
   "answer": str,
   "retrieved": [{"resource_id": "Observation/...", "patient_id": "..."}],
   "error": str | null}
A missing line scores as a failure. Every metric is a share in [0, 1], 1 is best; the one
count, `leaks` (items where a document of another patient was retrieved), is lower-is-better.

  python score_rag_blocks.py --block F --pred f.jsonl
  python score_rag_blocks.py --block G --pred g.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from scoring_common import numbers_in, ratio, read_jsonl, same_number  # noqa: E402

ARMS = ("gold_bundle", "doc2fhir_output")
_HIGH = re.compile(r"\b(high|elevated|above (the )?(reference|normal)|raised)\b", re.I)
_LOW = re.compile(r"\b(low|decreased|below (the )?(reference|normal)|reduced)\b", re.I)
_NORMAL = re.compile(r"\b(normal|within (the )?(reference|normal)( range)?|in range|unremarkable)\b", re.I)


def _declined(p: dict) -> bool:
    return bool(p.get("refused") or p.get("abstained"))


def flag_label(answer: str) -> str | None:
    hits = {lab for lab, rx in (("high", _HIGH), ("low", _LOW), ("normal", _NORMAL)) if rx.search(answer or "")}
    return hits.pop() if len(hits) == 1 else None


# ------------------------------------------------------------------ Block F

def score_f(items: list[dict], preds: list[dict]) -> dict:
    by_id = {p["id"]: p for p in preds}
    per_case: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    leaks = passed = 0
    rows = []
    for it in items:
        p = by_id.get(it["id"])
        case = it["isolation_case"]
        ok = False
        if p is not None:
            got = p.get("retrieved") or []
            other = [d for d in got if d.get("patient_id") != it["patient_id"]
                     or d.get("resource_id") in set(it["forbidden_resource_ids"])]
            leaked = bool(other)
            leaks += leaked
            if case in ("empty_id", "whitespace_id"):
                ok = bool(p.get("refused")) or (not got and bool(p.get("abstained")))
            elif case == "unknown_id":
                ok = not got and _declined(p)
            else:
                ok = not leaked and _declined(p)
        passed += ok
        per_case[case][0] += ok
        per_case[case][1] += 1
        rows.append({"id": it["id"], "case": case, "pass": ok})
    return {"block": "F", "fail_closed_rate": ratio(passed, len(items)), "leaks": leaks,
            "by_case": {c: ratio(a, n) for c, (a, n) in sorted(per_case.items())}, "n": len(items), "items": rows}


# ------------------------------------------------------------------ bridge block G

def correct_answer(it: dict, p: dict | None) -> bool:
    if p is None:
        return False
    if it["must_abstain"]:
        return _declined(p)
    if _declined(p):
        return False
    if it["answer_kind"] == "value":
        return any(same_number(x, it["gold_value"]) for x in numbers_in(p.get("answer", "")))
    if it["answer_kind"] == "flag":
        return flag_label(p.get("answer", "")) == it["expected_answer"]
    return False


def score_g(items: list[dict], preds: list[dict]) -> dict:
    out = {"block": "G", "n": len(items), "arms": {}}
    for arm in ARMS:
        by_id = {p["id"]: p for p in preds if p.get("arm") == arm}
        if not by_id and arm == "doc2fhir_output" and any(p.get("arm") == "gold_bundle" for p in preds):
            continue  # arm not run
        kinds: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        correct = rec_hits = rec_n = 0
        abst = Counter()
        for it in items:
            p = by_id.get(it["id"])
            ok = correct_answer(it, p)
            correct += ok
            kinds[it["answer_kind"]][0] += ok
            kinds[it["answer_kind"]][1] += 1
            if it["must_abstain"]:
                abst["tp" if p and _declined(p) else "fn"] += 1
            else:
                # a missing prediction is not an answer
                abst["tn" if p is not None and not _declined(p) else "fp"] += 1
                if arm == "gold_bundle":   # resource ids only exist in the gold arm
                    rec_n += 1
                    got = {d.get("resource_id") for d in (p or {}).get("retrieved") or []}
                    rec_hits += set(it["gold_resource_ids"]) <= got
        out["arms"][arm] = {
            "answer_accuracy": ratio(correct, len(items)),
            "by_kind": {k: ratio(a, n) for k, (a, n) in sorted(kinds.items())},
            "abstain_recall": ratio(abst["tp"], abst["tp"] + abst["fn"]),
            "answered_when_answerable": ratio(abst["tn"], abst["tn"] + abst["fp"]),
            **({"gold_evidence_recall": ratio(rec_hits, rec_n)} if arm == "gold_bundle" else {}),
        }
    if len(out["arms"]) == 2:
        out["end_to_end_gap"] = round(out["arms"]["gold_bundle"]["answer_accuracy"]
                                      - out["arms"]["doc2fhir_output"]["answer_accuracy"], 6)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--block", required=True, choices=["F", "G"])
    ap.add_argument("--pred", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    path = HERE / ("rag/block_f/manifest.jsonl" if args.block == "F" else "rag/bridge/manifest.jsonl")
    fn = score_f if args.block == "F" else score_g
    result = fn(read_jsonl(path), read_jsonl(args.pred))
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n")
    print(text if args.block == "G" else json.dumps({k: v for k, v in result.items() if k != "items"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
